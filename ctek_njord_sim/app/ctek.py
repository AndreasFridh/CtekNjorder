"""
MQTT client that impersonates the Nanogrid Air on the charger's own broker.

The charger IS the broker, so there is no separate MQTT server to configure.
paho runs its own network thread; everything it writes is guarded by a lock and
read from the asyncio control loop.
"""
from __future__ import annotations

import asyncio
import json
import logging
import math
import re
import threading
import time
import uuid
from collections import deque

import paho.mqtt.client as mqtt

from . import protocol
from .activity import ChargingActivity
from .mqtt_monitor import MqttMonitor
from .protocol import Topics

_LOG = logging.getLogger(__name__)

# Retained configuration topics for any charger, used before we know the serial.
DISCOVERY_TOPIC = "ctek/ng-v2/client/+/configuration"

# The discovered serial is taken straight out of a topic name, and the charger's
# broker accepts anonymous publishes from anywhere on the network. Anyone on the
# LAN can therefore retain a topic containing whatever they like. Constrain it to
# the shape of a real CTEK serial before we adopt it, build topics from it, or
# hand it to the web UI.
SERIAL_RE = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]{3,63}$")


class ChargerState:
    """Latest known state of the charger. Thread-safe."""

    # ~10 minutes of 1 Hz samples: enough to look back to any meter reading,
    # including a value that stays unchanged while the car charges steadily.
    HISTORY = 600

    def __init__(self):
        self._lock = threading.Lock()
        self.state: int | None = None
        self.current: list[float] = [0.0, 0.0, 0.0]
        self.history: deque[tuple[float, list[float]]] = deque(maxlen=self.HISTORY)
        self.ev_uses_phase: list[int] = [1, 1, 1]
        self.max_allowed_current: int | None = None
        self.fuse_rating: int | None = None
        self.min_allowed_current: int | None = None
        self.phase_rotation: str | None = None
        self.energy: int | None = None
        self.power: int | None = None
        self.updated_at: float = 0.0
        # Setpoints on our control topic that we did not send.
        self.foreign = protocol.ForeignCommands()

    def current_at(self, when: float) -> list[float]:
        """
        Never credit a ramp that happened after the estimated meter sample.
        Before history starts, no part of the reading is known to be EV load.
        """
        with self._lock:
            for stamp, draw in reversed(self.history):
                if stamp <= when:
                    return list(draw)
        return [0.0, 0.0, 0.0]

    def minimum_draw(self, start: float, end: float) -> list[float]:
        """Credit only the draw present throughout a meter sample window."""
        with self._lock:
            low = None
            for stamp, draw in reversed(self.history):
                if stamp > end:
                    continue
                values = [a if math.isfinite(a) and a > 0 else 0.0 for a in draw]
                low = values if low is None else [min(a, b) for a, b in zip(low, values)]
                if stamp <= start:
                    return low
        return [0.0, 0.0, 0.0]

    def maximum_draw(self, start: float, end: float) -> list[float]:
        """The most the car drew at any point a meter sample may come from."""
        with self._lock:
            high = None
            for stamp, draw in reversed(self.history):
                if stamp > end:
                    continue
                values = [a if math.isfinite(a) and a > 0 else 0.0 for a in draw]
                high = values if high is None else [max(a, b) for a, b in zip(high, values)]
                if stamp <= start:
                    return high
        return high or [0.0, 0.0, 0.0]

    def snapshot(self) -> dict:
        with self._lock:
            return {
                "state": self.state,
                "current": list(self.current),
                "ev_uses_phase": list(self.ev_uses_phase),
                "max_allowed_current": self.max_allowed_current,
                "foreign_setpoint": self.foreign.last_value,
                "foreign_setpoint_at": self.foreign.last_at,
                "fuse_rating": self.fuse_rating,
                "min_allowed_current": self.min_allowed_current,
                "phase_rotation": self.phase_rotation,
                "energy": self.energy,
                "power": self.power,
                "age": time.time() - self.updated_at if self.updated_at else float("inf"),
            }


class CtekClient:
    # How often to retry a charger that is not answering.
    RECONNECT_INTERVAL = 15.0

    def __init__(
        self,
        host: str,
        port: int = 1883,
        charger_serial: str = "",
        adapter_serial: str = "",
        username: str = "",
        password: str = "",
        dry_run: bool = True,
        meter_interval: float = 10.0,
        name: str = "",
        activity: ChargingActivity | None = None,
        raw_mqtt: bool = False,
        meter_only: bool = False,
    ):
        self.host = host
        self.port = port
        # Each charger runs its own broker, so the address is the natural
        # identity - the serial is not known until we have connected.
        self.id = f"{host}:{port}"
        self.name = name or self.id
        self.activity = activity if activity is not None else ChargingActivity()
        self.meter_interval = meter_interval
        self.charger_serial = charger_serial
        # Impersonating a plausible adapter serial keeps the charger's own logs
        # readable; any stable string appears to work.
        self.adapter_serial = adapter_serial or "40000B00Y0000002"
        self.dry_run = dry_run
        self.meter_only = meter_only
        self.state = ChargerState()
        self.connected = threading.Event()
        self.monitor = MqttMonitor() if raw_mqtt else None
        self._raw_mid: int | None = None
        self._raw_status = "Disconnected"
        self.topics: Topics | None = None
        self._announced = False
        self._last_reconnect = 0.0
        # Set by the control loop each tick while our allowance is based on
        # fresh, valid meter data; lower foreign commands may be countered
        # only until then.
        self.override_lower_until = 0.0
        self._connection_generation = 0
        self._meter_mirror: asyncio.TimerHandle | None = None
        self._sent_value: int | None = None
        self._sent_at = 0.0
        self._clients_seen: str | None = None
        self._foreign_last: int | None = None
        self._last_logged_override: tuple[int, int] | None = None
        self._reasserted_at = -1e9

        cid = f"ctek-ha-sim-{uuid.uuid4().hex[:8]}"
        self._c = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2, client_id=cid,
                              clean_session=True)
        if username:
            self._c.username_pw_set(username, password)
        self._c.on_connect = self._on_connect
        self._c.on_message = self._on_message
        self._c.on_disconnect = self._on_disconnect
        self._c.on_subscribe = self._on_subscribe
        self._c.reconnect_delay_set(min_delay=1, max_delay=30)

    # ---------- lifecycle ----------

    def start(self) -> None:
        _LOG.info("[%s] connecting to charger broker at %s:%s", self.name, self.host, self.port)
        self._c.connect_async(self.host, self.port, keepalive=30)
        self._c.loop_start()

    def stop(self) -> None:
        if self._meter_mirror is not None:
            self._meter_mirror.cancel()
        self._c.loop_stop()
        try:
            self._c.disconnect()
        except Exception:
            pass

    def _on_connect(self, client, userdata, flags, rc, properties=None):
        if rc != 0:
            _LOG.error("[%s] charger refused MQTT connection: %s", self.name, rc)
            return
        was_down = not self.connected.is_set()
        self.connected.set()
        self._announced = False
        if was_down and self.topics is not None:
            _LOG.info("[%s] reconnected", self.name)
        self._raw_mid = None
        if self.monitor is not None:
            result, mid = client.subscribe([("#", 0), ("$SYS/#", 0)])
            if result == mqtt.MQTT_ERR_SUCCESS:
                self._raw_mid = mid
                self._raw_status = "Subscribing"
            else:
                self._raw_status = "Wildcard unavailable; showing control subscriptions"
        self._subscribe_charger()

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties):
        if mid != self._raw_mid:
            return
        self._raw_mid = None
        if not reason_codes or reason_codes[0].is_failure:
            self._raw_status = "Wildcard denied; showing control subscriptions"
            self._subscribe_topics()
        else:
            self._raw_status = ("Live" if len(reason_codes) > 1 and not reason_codes[1].is_failure
                                else "Live (system topics unavailable)")

    def _subscribe_charger(self) -> None:
        if self.charger_serial:
            self._bind(self.charger_serial)
        else:
            _LOG.info("[%s] no serial configured; discovering from retained topics",
                      self.name)
            if self.monitor is None or self._raw_status.startswith("Wildcard"):
                self._c.subscribe(DISCOVERY_TOPIC, qos=0)

    def _on_disconnect(self, client, userdata, flags, rc, properties=None):
        self.connected.clear()
        self._connection_generation += 1
        self._raw_status = "Disconnected; showing last seen data"
        self._announced = False  # re-announce on reconnect
        _LOG.warning("[%s] disconnected from charger broker (%s)", self.name, rc)

    def _bind(self, serial: str) -> None:
        """
        Lock onto a charger serial, and (re)subscribe to its topics.

        The subscribing happens on EVERY connect, not just the first. We
        connect with a clean session, so the broker forgets our subscriptions
        the moment the link drops - and a reconnect that skipped this left the
        charger permanently silent while still looking bound and still holding
        an allocation. Being bound is not the same as being subscribed.
        """
        if not SERIAL_RE.match(serial or ""):
            _LOG.warning("[%s] ignoring implausible charger serial from the broker: %r",
                         self.name, serial)
            return
        if self.topics is not None and self.topics.charger != serial:
            _LOG.warning("[%s] already serving %s, ignoring %s",
                         self.name, self.topics.charger, serial)
            return

        if self.topics is None:
            self.charger_serial = serial
            self.topics = Topics(charger=serial, adapter=self.adapter_serial)
            _LOG.info("[%s] bound to charger %s", self.name, serial)

        if self.monitor is None or self._raw_status.startswith("Wildcard"):
            self._subscribe_topics()
        # A broker reconnect is not a fresh allowance. Restore a known pause
        # before meter/adapter announcements, without replaying a positive offer.
        self._reasserted_at = -1e9
        if self._sent_value == 0 and not self.dry_run:
            self.publish_setpoint(0)
        self.announce()

    def _subscribe_topics(self) -> None:
        if self.topics is None:
            self._c.subscribe(DISCOVERY_TOPIC, qos=0)
            return
        for topic in self.topics.subscriptions():
            self._c.subscribe(topic, qos=0)
        self._c.subscribe("$SYS/broker/clients/connected", qos=0)

    def raw_snapshot(self) -> dict | None:
        if self.monitor is None:
            return None
        return {"status": self._raw_status, **self.monitor.snapshot()}

    def ensure_connected(self) -> None:
        """
        Nudge a dropped connection back up. Blocking - call it off the loop.

        paho retries on its own, but a charger that is simply switched off is
        the expected case here rather than an error, so the retry is made
        explicit and logged at a sane interval instead of being assumed.
        """
        if self.connected.is_set():
            return
        now = time.time()
        if now - self._last_reconnect < self.RECONNECT_INTERVAL:
            return
        self._last_reconnect = now
        try:
            self._c.reconnect()
        except Exception as e:
            _LOG.debug("[%s] still unreachable (%s)", self.name, e)

    # ---------- inbound ----------

    def _on_message(self, client, userdata, msg):
        topic = msg.topic
        if self.monitor is not None:
            self.monitor.record(msg)
        if topic == "$SYS/broker/clients/connected":
            # How many clients the broker has. More than us (and the charger's
            # own, if it counts) means someone else is connected.
            text = msg.payload.decode("utf-8", "replace").strip()
            if text != self._clients_seen:
                self._clients_seen = text
                _LOG.info("[%s] broker reports %s = %s", self.name, topic, text)
            return
        try:
            payload = json.loads(msg.payload.decode("utf-8"))
        except Exception:
            return

        # Discovery: any retained client configuration reveals a charger serial.
        if self.topics is None and mqtt.topic_matches_sub(DISCOVERY_TOPIC, topic):
            parts = topic.split("/")
            if len(parts) >= 4:
                self._bind(parts[3])
                # The wildcard may have delivered retained outlet limits
                # before the station configuration revealed the serial.
                if (self.topics is not None and self.monitor is not None
                        and not self._raw_status.startswith("Wildcard")):
                    self._c.subscribe(self.topics.outlet_config, qos=0)

        t = self.topics
        if t is None:
            return

        st = self.state
        if topic == t.control_current:
            if not msg.retain:
                self._heard_command(payload)
            return
        with st._lock:
            if topic == t.outlet_update:
                parsed = protocol.parse_outlet_update(payload)
                st.state = parsed["state"]
                st.current = parsed["current"]
                st.ev_uses_phase = parsed["ev_uses_phase"]
                st.max_allowed_current = parsed["max_allowed_current"]
                st.updated_at = time.time()
                st.history.append((st.updated_at, list(st.current)))
            elif topic == t.outlet_config:
                parsed = protocol.parse_outlet_config(payload)
                st.fuse_rating = parsed["fuse_rating"]
                st.min_allowed_current = parsed["min_allowed_current"]
                _LOG.info(
                    "[%s] limits: FuseRating=%sA MinAllowedCurrent=%sA",
                    self.name, st.fuse_rating, st.min_allowed_current,
                )
            elif topic == t.station_config:
                st.phase_rotation = payload.get("StationPhaseRotation")
                _LOG.info("[%s] FW=%s phaseRotation=%s",
                          self.name, payload.get("FW"), st.phase_rotation)
            elif topic == t.outlet_info:
                st.energy = payload.get("energy")
                st.power = payload.get("power")

    # ---------- outbound ----------

    def _publish(self, topic: str, payload: bytes, retain: bool = False) -> None:
        if self.meter_only and self.topics and topic == self.topics.control_current:
            return
        if self.dry_run:
            _LOG.info("[DRY-RUN] would publish %s %s%s",
                      topic, payload.decode(), " (retain)" if retain else "")
            return
        self._c.publish(topic, payload, qos=0, retain=retain)

    def announce(self) -> None:
        """
        Reproduce the adapter's announcement sequence: identity, meter type,
        then the cadence we intend to publish meterdata at. Order and content
        follow the real adapter's restart observed in the capture.
        """
        if self.topics is None or self._announced:
            return
        info = protocol.adapter_info_payload(self.adapter_serial)
        meta = protocol.meter_info_payload()
        every = protocol.interval_payload(int(self.meter_interval))
        for topic in self.topics.adapter_info_topics:
            self._publish(topic, info, retain=True)
        for topic in self.topics.meter_info_topics:
            self._publish(topic, meta, retain=True)
        for topic in self.topics.interval_topics:
            self._publish(topic, every)
        self._announced = True
        _LOG.info("[%s] announced as adapter %s (meterdata every %ss)",
                  self.name, self.adapter_serial, int(self.meter_interval))

    def publish_meter_data(
        self,
        current: list[float],
        voltage: list[float],
        power_in: float,
        power_out: float = 0.0,
    ) -> None:
        if self.topics is None:
            return
        payload = protocol.meter_data_payload(current, voltage, power_in, power_out)
        primary, mirror = self.topics.meter_data_topics
        if self._meter_mirror is not None:
            self._meter_mirror.cancel()
        self._publish(primary, payload)
        # Real Nanogrid Air traffic staggers the second copy instead of
        # sending two updates back-to-back. A newer sample supersedes it.
        generation = self._connection_generation
        self._meter_mirror = asyncio.get_running_loop().call_later(
            1.0, self._publish_meter_mirror, mirror, payload, generation, self.dry_run)

    def _publish_meter_mirror(self, topic: str, payload: bytes, generation: int,
                              was_dry_run: bool) -> None:
        self._meter_mirror = None
        if (self.connected.is_set() and self._connection_generation == generation
                and self.dry_run == was_dry_run):
            self._publish(topic, payload)

    def publish_setpoint(self, amps: int) -> None:
        """The one message that actually steers the charger."""
        if self.topics is None or self.meter_only:
            return
        if amps == 0 and self._meter_mirror is not None:
            self._meter_mirror.cancel()
            self._meter_mirror = None
        if amps != self._sent_value or self.dry_run:
            # Heartbeat repeats of the same value are not news.
            self.activity.add(self.name, f"{'Dry run: would send' if self.dry_run else 'Sent'} {amps} A")
        if not self.dry_run:
            with self.state._lock:
                self.state.foreign.sent(time.time(), amps)
            (_LOG.info if amps != self._sent_value else _LOG.debug)(
                "[%s] sent setpoint %sA", self.name, amps)
            self._sent_value, self._sent_at = amps, time.time()
        self._publish(self.topics.control_current, protocol.control_current_payload(amps))

    def _heard_command(self, value) -> None:
        """
        A setpoint on our control topic that we may not have sent.

        In practice the charger's own load balancing, answering each meterdata
        message we publish - expected, and countered when it asks for more
        than we allow (see `protocol.should_reassert` and PROTOCOL.md). Its
        timing relative to our own commands is logged, since that is what
        told it apart from a second controller.
        """
        now = time.time()
        with self.state._lock:
            foreign = self.state.foreign.seen(now, value)
        if not foreign:
            return
        value = int(value)
        changed = value != self._foreign_last
        if changed:
            self.activity.add(self.name, f"Observed foreign setpoint: {value} A")
            self._last_logged_override = None
        self._foreign_last = value
        if self._sent_value is None:
            after = "before we have sent anything"
        else:
            after = f"{now - self._sent_at:.1f}s after our last command ({self._sent_value}A)"
        if self.dry_run:
            _LOG.debug("[%s] foreign setpoint %sA, %s (dry run: expected)",
                      self.name, value, after)
            return

        # Logged at info when it changes, debug when it repeats: it arrives
        # every ten seconds for as long as we feed the charger meter data.
        (_LOG.info if changed else _LOG.debug)(
            "[%s] foreign setpoint %sA on our control topic, %s",
            self.name, value, after)

        if self.meter_only:
            return
        ours = self._sent_value
        if ours is not None and protocol.should_reassert(
                ours, value, now - self._reasserted_at,
                override_lower=now < self.override_lower_until):
            self._reasserted_at = now
            pair = (ours, value)
            if pair != self._last_logged_override:
                self.activity.add(self.name, f"Reasserting {ours} A over foreign {value} A")
                self._last_logged_override = pair
            with self.state._lock:
                self.state.foreign.sent(now, ours)
            self._publish(self.topics.control_current, protocol.control_current_payload(ours))
            _LOG.debug("[%s] re-asserted %sA over foreign %sA", self.name, ours, value)
