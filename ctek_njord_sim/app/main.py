"""
CtekNjorder
Copyright (C) 2026 Andreas Fridh

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version. See the LICENSE file, or <https://www.gnu.org/licenses/>.

Entry point: wires Home Assistant, the chargers and the web UI together.

The charger balances its own load. Like the Nanogrid Air, this add-on is only
its meter: it forwards the house's per-phase current every few seconds and
never sends a current setpoint. Field tests settled this - every attempt to
steer the charger fought its built-in balancing, and the car stopped and
errored out. Fed the real meter reading, the charger charged steadily.

Everything else here is for the user: what the house and the car draw, what
the charger decided, sessions and cost.
"""
from __future__ import annotations

import asyncio
import logging
import math
import re
import signal
import sys
import time
import unicodedata

from .activity import ChargingActivity
from .config import Options
from .costs import CostTracker, charging_allowed, price_per_kwh
from .ctek import CtekClient
from .hass import HassClient
from .netmon import LinkMonitor
from .history import History
from .optionspec import LIVE_KEYS
from .protocol import PHASE_ROTATIONS
from .meter_cadence import MeterCadence
from .sessions import SessionLog
from .web import WebUI
from . import supervisor

_LOG = logging.getLogger("ctek")

# Charger `State` values as observed in the field (see PROTOCOL.md).
STATE_LABELS = {
    0: "no car", 2: "charging", 3: "plugged in, waiting",
    4: "paused by car", 8: "plugged in after long pause",
}

DEFAULT_VOLTAGE = 230.0
TICK = 1.0
# Amps a car must draw to count as charging rather than idling while awake.
DRAWING = 0.5

# Entities posted over REST are forgotten when Home Assistant restarts, so the
# state is re-posted on this interval even when nothing has changed.
HA_REFRESH = 60.0
# How often to ask Home Assistant to confirm a quiet meter value.
METER_CONFIRM_EVERY = 10.0


def setup_logging(level: str) -> None:
    logging.basicConfig(
        level=getattr(logging, level.upper(), logging.INFO),
        format="%(asctime)s %(levelname)-7s %(name)s: %(message)s",
        datefmt="%H:%M:%S",
        stream=sys.stdout,
    )


class Service:
    def __init__(self, opts: Options):
        self.opts = opts
        self.started_at = time.time()
        self.version: str | None = None
        self.hass = HassClient(
            opts.current_entities
            + opts.voltage_entities
            + [e for e in (opts.power_in_entity, opts.power_out_entity,
                           opts.charge_enable_entity, opts.price_entity) if e]
        )

        self.activity = ChargingActivity()
        self.clients: list[CtekClient] = [
            CtekClient(
                host=c["host"],
                port=c["port"],
                charger_serial=c.get("serial", ""),
                adapter_serial=opts.adapter_serial,
                username=opts.charger_username,
                password=opts.charger_password,
                dry_run=opts.dry_run,
                meter_interval=opts.meter_interval,
                name=c["name"],
                activity=self.activity,
                raw_mqtt=opts.raw_mqtt,
            )
            for c in opts.active_chargers()
        ]

        self.session_log = SessionLog()
        self.costs = CostTracker(on_complete=self._record_session)
        self.links = LinkMonitor()
        self.meter_cadence = MeterCadence()
        self.web = WebUI(self)
        self.history = History()

        self.last_house: list[float] | None = None
        self.last_sent: list[float] | None = None
        self.last_sent_at: float | None = None
        self.last_error: str | None = None
        self.meter_problem: str | None = None
        self._last_meter_report: float | None = None
        self._last_meter = -1e9
        self._last_status = 0.0
        self._reported: dict[str, tuple] = {}
        self.permitted = True

    def _record_session(self, cid: str, session) -> None:
        """Hand a finished session to the log, named as the user named it."""
        name = next((c.name for c in self.clients if c.id == cid), cid)
        self.session_log.add(session.as_record(cid, name, self.opts.currency))

    # ---------- measurement plumbing ----------

    def house_current(self) -> list[float] | None:
        vals = [self.hass.value(e) for e in self.opts.current_entities]
        if len(vals) != 3 or any(v is None for v in vals):
            return None
        return vals  # type: ignore[return-value]

    def house_voltage(self) -> list[float]:
        if len(self.opts.voltage_entities) == 3:
            vals = [self.hass.value(e) for e in self.opts.voltage_entities]
            if all(v is not None for v in vals):
                return vals  # type: ignore[return-value]
        return [DEFAULT_VOLTAGE] * 3

    def _power_kw(self, eid: str) -> float | None:
        """A power sensor's value in kW, whatever unit it reports."""
        value = self.hass.value(eid)
        unit = (self.hass.units.get(eid) or "kW").lower()
        if value is None or unit not in ("w", "kw"):
            return None
        return value / 1000.0 if unit == "w" else value

    def house_power(self, current: list[float], voltage: list[float]) -> tuple[float, float]:
        """Returns (import_kW, export_kW), measured if available, else derived."""
        p_in = self._power_kw(self.opts.power_in_entity) if self.opts.power_in_entity else None
        p_out = self._power_kw(self.opts.power_out_entity) if self.opts.power_out_entity else None
        if p_in is None:
            p_in = sum(c * v for c, v in zip(current, voltage)) / 1000.0
        return p_in, (p_out or 0.0)

    def price(self) -> float | None:
        """Current price per kWh, normalised for the entity's unit."""
        if not self.opts.price_entity:
            return None
        return price_per_kwh(self.hass.value(self.opts.price_entity),
                             self.hass.units.get(self.opts.price_entity))

    def charging_permitted(self) -> bool:
        if not self.opts.charge_enable_entity:
            return True
        return charging_allowed(self.hass.state(self.opts.charge_enable_entity))

    def held_reading(self, current: list[float] | None) -> list[float]:
        """
        The reading reported while charging is not allowed: a full house.

        Every phase at the main fuse leaves the charger's own balancing no
        spare current, so it pauses the car. Overstating load can only reduce
        charging, so this is the safe direction - and the real reading
        resumes the moment charging is allowed again.
        """
        fuse = float(self.opts.main_fuse)
        return [max(c, fuse) for c in current] if current else [fuse] * 3

    @staticmethod
    def _to_meter_phases(current: list[float], rotation: str | None) -> list[float]:
        """
        Express one charger's per-phase draw in meter phases.

        Each charger reports its own StationPhaseRotation and they need not
        agree, so this has to happen per charger, before anything is summed.
        """
        rot = PHASE_ROTATIONS.get(rotation or "RST", (0, 1, 2))
        out = [0.0, 0.0, 0.0]
        for station_phase, meter_phase in enumerate(rot):
            if station_phase < len(current):
                out[meter_phase] += current[station_phase]
        return out

    def _reading_problem(self, current: list[float] | None, wall: float) -> str | None:
        if not self.hass.connected:
            return "Home Assistant disconnected"
        if current is None or len(current) != 3 or not all(map(math.isfinite, current)):
            return "missing or invalid meter readings"
        if self.hass.feed_age(self.opts.current_entities) > 0:
            return "meter data unavailable"
        for p, eid in enumerate(self.opts.current_entities):
            last_seen = max(self.hass.updated_at.get(eid, 0.0),
                            self.hass.confirmed_at.get(eid, 0.0))
            if wall - last_seen > self.opts.stale_timeout:
                return f"L{p + 1} has not reported for over {self.opts.stale_timeout} s"
        return None

    def car_draw(self) -> list[float]:
        """Every charger's live draw, in meter phases."""
        total = [0.0, 0.0, 0.0]
        for client in self.clients:
            st = client.state.snapshot()
            if not client.connected.is_set() or st["age"] > self.opts.stale_timeout:
                continue
            mapped = self._to_meter_phases(st["current"], st["phase_rotation"])
            total = [a + b for a, b in zip(total, mapped)]
        return total

    def house_only(self, current: list[float] | None,
                   cars: list[float]) -> list[float] | None:
        """
        The rest of the house: meter minus every car.

        For display only. The meter lags the charger by several seconds, so
        while a car ramps this briefly reads low or high; it is never used to
        decide anything.
        """
        if current is None:
            return None
        return [max(0.0, m - c) for m, c in zip(current, cars)]

    def _track_sessions(self, wall: float) -> None:
        price = self.price()
        for client in self.clients:
            st = client.state.snapshot()
            fresh = client.connected.is_set() and st["age"] <= self.opts.stale_timeout
            # State 0 is the charger's "no car"; anything else it reports
            # means a car is connected. Unknown while offline or stale.
            plugged = None if not fresh or st["state"] is None else st["state"] != 0
            self.costs.update(
                wall, client.id, max(st["current"], default=0.0) if fresh else 0.0,
                st["energy"] if fresh else None, price, plugged=plugged,
            )
    # ---------- the job: report the meter ----------

    def meter_step(self, now: float, wall: float) -> None:
        """
        Forward the meter to every connected charger, at the meter interval.

        A stale or broken reading is not forwarded at all: the charger then
        falls back to its own safe behaviour rather than balancing against a
        number that is no longer true.
        """
        current = self.house_current()
        self.last_house = current
        self._track_sessions(wall)
        house_ts = self.hass.reading_ts(self.opts.current_entities)
        if house_ts is not None and (self._last_meter_report is None
                                     or house_ts > self._last_meter_report):
            self.meter_cadence.observe(house_ts)
            self._last_meter_report = house_ts

        problem = self._reading_problem(current, wall)
        extras = [e for e in [*self.opts.voltage_entities, self.opts.power_in_entity,
                              self.opts.power_out_entity] if e]
        if problem is None and extras and (self.hass.feed_age(extras) > 0 or any(
                wall - max(self.hass.updated_at.get(e, 0.0), self.hass.confirmed_at.get(e, 0.0))
                > self.opts.stale_timeout for e in extras)):
            problem = "voltage or power readings are missing or stale"
        if problem != self.meter_problem:
            if problem:
                self.activity.add("Meter", f"Not reporting to the charger: {problem}")
                _LOG.warning("meter: %s - not reporting to the charger", problem)
            elif self.meter_problem:
                self.activity.add("Meter", "Readings back; reporting again")
                _LOG.info("meter: readings back")
            self.meter_problem = problem

        permitted = self.charging_permitted()
        if permitted != self.permitted:
            self.permitted = permitted
            if permitted:
                self.activity.add("Charge enable", "On: reporting the real meter again")
            else:
                self.activity.add("Charge enable", f"Off: reporting every phase at "
                                  f"{self.opts.main_fuse} A so the charger pauses")
            _LOG.info("charge enable %s", "on" if permitted else "off")
            # Act at once rather than at the next meter interval.
            self._last_meter = -1e9

        cars = self.car_draw()
        self.history.add(
            wall,
            [round(c, 1) for c in current] if current else None,
            [round(a, 1) for a in cars],
            self._charger_limit(),
            blocked=not permitted,
        )
        self._log_charger_changes()

        # A full-house reading can only make the charger back off, so it is
        # reported even when the real meter is unavailable.
        if (problem and permitted) or now - self._last_meter < self.opts.meter_interval:
            return
        voltage = self.house_voltage()
        if permitted:
            p_in, p_out = self.house_power(current, voltage)
        else:
            current = self.held_reading(current)
            p_in, p_out = sum(c * v for c, v in zip(current, voltage)) / 1000.0, 0.0
        sent = False
        for client in self.clients:
            if client.connected.is_set() and client.topics is not None:
                client.publish_meter_data(current, voltage, p_in, p_out)
                sent = sent or not client.dry_run
        self._last_meter = now
        # Only what actually reached a charger: the UI's "reported" line is
        # how the user tells whether the charger is getting the meter.
        if sent:
            self.last_sent = [round(c, 1) for c in current]
            self.last_sent_at = wall

        if wall - self._last_status >= 60:
            self._last_status = wall
            _LOG.info("meter=%s A | cars=%s A | charger limit=%s",
                      self.last_sent, [round(c, 1) for c in cars],
                      self._charger_limit())

    def _charger_limit(self) -> int | None:
        """What the chargers' own balancing allows in total, if known."""
        limits = [s for s in (self._limit_of(c) for c in self.clients) if s is not None]
        return sum(limits) if limits else None

    def _limit_of(self, client: CtekClient) -> int | None:
        """
        The charger's current limit, or None once it is no longer current.

        The charger only answers our meter data. When reporting stops - a
        stale meter, dry run - its last answer would otherwise stand as if it
        were still deciding.
        """
        if not client.connected.is_set() or client.topics is None:
            return None
        st = client.state.snapshot()
        at = st["setpoint_at"]
        if at is None or time.time() - at > max(2 * self.opts.meter_interval,
                                                 self.opts.stale_timeout):
            return None
        return st["setpoint"]

    def _log_charger_changes(self) -> None:
        """One activity line per change in a charger's state or charging."""
        for client in self.clients:
            if client.topics is None:
                continue
            st = client.state.snapshot()
            drawn = max(st["current"]) if st["current"] else 0.0
            seen = (st["state"], drawn > DRAWING)
            if seen != self._reported.get(client.id):
                self._reported[client.id] = seen
                label = STATE_LABELS.get(st["state"], "state")
                self.activity.add(client.name, f"{label} ({st['state']}), "
                                  f"drawing {drawn:.1f} A")
                _LOG.info("[%s] State=%s, car drawing %.1fA",
                          client.name, st["state"], drawn)

    async def meter_loop(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            try:
                self.meter_step(asyncio.get_running_loop().time(), time.time())
            except Exception:                       # noqa: BLE001
                # Reporting must outlive any one bad reading.
                _LOG.exception("meter step failed")

    # ---------- state for the web UI ----------

    def snapshot(self) -> dict:
        price = self.price()
        chargers = []
        session_total = 0.0
        hourly_total = 0.0
        for client in self.clients:
            st = client.state.snapshot()
            bound = client.topics is not None and client.connected.is_set()
            drawn = max(st["current"]) if st["current"] else 0.0

            active = self.costs.session_for(client.id)
            last = self.costs.last_completed(client.id)
            shown = active or last
            session_info = None
            if shown is not None:
                session_info = {
                    "active": active is not None,
                    "energy_kwh": round(shown.energy_wh / 1000.0, 3),
                    "cost": round(shown.cost, 3),
                    "minutes": round(shown.duration / 60.0),
                }
            if active is not None:
                session_total += active.cost
            hourly = self.costs.cost_per_hour(st["power"], price) if active else None
            if hourly:
                hourly_total += hourly

            chargers.append({
                "id": client.id,
                "name": client.name,
                "host": client.host,
                "serial": client.charger_serial,
                "connected": client.connected.is_set(),
                "bound": bound,
                "ever_seen": client.topics is not None,
                "state": st["state"],
                "state_label": STATE_LABELS.get(st["state"]),
                "current": [round(c, 1) for c in st["current"]],
                "drawn": round(drawn, 1),
                "charging": bound and drawn > DRAWING,
                # The charger's own decision, from its control topic, while
                # it is still current.
                "setpoint": self._limit_of(client),
                "setpoint_age": (max(0, round(time.time() - st["setpoint_at"]))
                                 if st["setpoint_at"] is not None else None),
                "max_allowed_current": st["max_allowed_current"],
                "fuse_rating": st["fuse_rating"],
                "min_allowed_current": st["min_allowed_current"],
                "energy": st["energy"],
                "power": st["power"],
                "session": session_info,
                "cost_per_hour": (round(hourly, 4) if hourly is not None else None),
                "link": {**self.links.stats(client.id),
                         "series": self.links.series(client.id, 40)},
                "age": None if st["age"] == float("inf") else round(st["age"], 1),
            })

        current = self.last_house
        cars = self.car_draw()
        return {
            "now": time.time(),
            "uptime": time.time() - self.started_at,
            "version": self.version,
            "dry_run": self.opts.dry_run,
            "price": round(price, 4) if price is not None else None,
            "currency": self.opts.currency,
            "cost_now": {
                "sessions": round(session_total, 3),
                "per_hour": round(hourly_total, 3),
            },
            "connected": {
                "chargers_total": len(self.clients),
                "chargers_bound": sum(1 for c in self.clients if c.topics is not None),
                "hass": self.hass.connected,
            },
            "chargers": chargers,
            "meter": {
                **self.meter_cadence.as_dict(),
                "current": current,
                "voltage": self.house_voltage(),
                "cars": [round(c, 1) for c in cars],
                "house": self.house_only(current, cars),
                "sent": self.last_sent,
                "sent_age": (round(time.time() - self.last_sent_at, 1)
                             if self.last_sent_at else None),
                "problem": self.meter_problem,
                "entities": self.opts.current_entities,
                "interval": self.opts.meter_interval,
            },
            "main_fuse": self.opts.main_fuse,
            "charging_permitted": self.permitted,
            "gate_entity": self.opts.charge_enable_entity or None,
            "charger_limit": self._charger_limit(),
            "error": self.last_error,
        }


    def history_series(self, minutes: int = 30) -> dict:
        series = self.history.series(minutes)
        series["main_fuse"] = self.opts.main_fuse
        return series

    # ---------- live reconfiguration ----------

    def apply_live_settings(self, changes: dict) -> list[str]:
        """
        Push the settings that do not need a restart into the running objects.

        Returns the keys that actually took effect now; the caller reports the
        rest as needing a restart.
        """
        applied = []
        for key, value in changes.items():
            setattr(self.opts, key, value)
            if key not in LIVE_KEYS:
                continue
            applied.append(key)

            if key == "dry_run":
                for client in self.clients:
                    client.dry_run = value
                _LOG.warning(
                    "Dry run %s via the web UI",
                    "ENABLED" if value else "DISABLED - now reporting to the chargers")
            elif key == "log_level":
                logging.getLogger().setLevel(
                    getattr(logging, str(value).upper(), logging.INFO))
        return applied

    # ---------- outputs to Home Assistant ----------
    @staticmethod
    def _slug(name: str) -> str:
        """An entity-id fragment from a charger's name: 'Garage' -> 'garage'."""
        ascii_name = (unicodedata.normalize("NFKD", name)
                      .encode("ascii", "ignore").decode())
        return re.sub(r"[^a-z0-9]+", "_", ascii_name.lower()).strip("_")

    def ha_entities(self) -> dict[str, tuple[str, dict]]:
        """
        Everything this add-on shows in Home Assistant, as entity -> (state, attrs).

        Power and energy come straight from the charger's own `info` message.
        The energy counter is lifetime and only ever rises, which is what the
        Energy dashboard wants (`total_increasing`); a charger reboot that
        resets it is handled by Home Assistant as a new cycle.
        """
        out = {}
        for client in self.clients:
            slug = self._slug(client.name) or client.id
            st = client.state.snapshot()
            online = client.topics is not None and client.connected.is_set()
            power, energy = st["power"], st["energy"]
            out[f"sensor.ctek_njorder_{slug}_power"] = (
                str(int(power)) if online and power is not None else "unavailable", {
                    "friendly_name": f"{client.name} charging power",
                    "unit_of_measurement": "W",
                    "device_class": "power",
                    "state_class": "measurement",
                    "icon": "mdi:ev-station",
                })
            out[f"sensor.ctek_njorder_{slug}_energy"] = (
                f"{energy / 1000.0:.3f}" if online and energy is not None
                else "unavailable", {
                    "friendly_name": f"{client.name} energy",
                    "unit_of_measurement": "kWh",
                    "device_class": "energy",
                    "state_class": "total_increasing",
                    "icon": "mdi:lightning-bolt",
                })
        return out

    async def meter_report_loop(self) -> None:
        """Confirm quiet readings, so a steady house is not taken for a dead meter."""
        while True:
            await asyncio.sleep(METER_CONFIRM_EVERY)
            if self.hass.connected:
                entities = [*self.opts.current_entities, *self.opts.voltage_entities,
                            self.opts.power_in_entity, self.opts.power_out_entity]
                await asyncio.gather(*(self._refresh_meter_phase(eid) for eid in entities if eid))

    async def _refresh_meter_phase(self, eid: str) -> None:
        try:
            self.hass.confirm_report(eid, await supervisor.get_state(eid))
        except Exception as exc:  # A failed refresh must not stop reporting.
            _LOG.debug("could not confirm meter report for %s: %s", eid, exc)

    async def ha_output_loop(self) -> None:
        """Keep the add-on's own entities in Home Assistant up to date."""
        last: dict[str, str] = {}
        posted_at: dict[str, float] = {}
        retry_at = 0.0
        while True:
            await asyncio.sleep(TICK)
            now = time.monotonic()
            if now < retry_at:
                continue
            for eid, (state, attrs) in self.ha_entities().items():
                if state == last.get(eid) and now - posted_at.get(eid, -1e9) < HA_REFRESH:
                    continue
                try:
                    await supervisor.set_state(eid, state, attrs)
                except Exception as exc:                 # noqa: BLE001
                    # Retried later; the output is informational and must
                    # never get in the way of reporting.
                    _LOG.debug("could not publish %s: %s", eid, exc)
                    retry_at = now + 30.0
                    break
                last[eid], posted_at[eid] = state, now

    # ---------- lifecycle ----------

    async def link_loop(self) -> None:
        """Measure the path to each charger, off the event loop."""
        while True:
            await asyncio.sleep(self.opts.ping_interval)
            await asyncio.gather(
                *(asyncio.to_thread(self.links.measure, c.id, c.host, c.port)
                  for c in self.clients),
                return_exceptions=True,
            )

    async def reconnect_loop(self) -> None:
        """Keep trying anything that is not answering."""
        while True:
            await asyncio.sleep(5)
            down = [c for c in self.clients if not c.connected.is_set()]
            if down:
                # reconnect() blocks on the TCP attempt, and an unreachable
                # host blocks for the OS timeout - so never on the event loop.
                await asyncio.gather(
                    *(asyncio.to_thread(c.ensure_connected) for c in down),
                    return_exceptions=True,
                )

    async def run(self) -> None:
        if supervisor.available():
            # Best effort: the UI just shows "unknown" if the Supervisor is not
            # there, which is the case on the offline rig.
            try:
                self.version = await supervisor.get_version()
                _LOG.info("CtekNjorder %s", self.version)
            except Exception as exc:                     # noqa: BLE001
                _LOG.debug("could not read the add-on version: %s", exc)
        for client in self.clients:
            client.start()
        await self.web.start()
        tasks = [
            asyncio.create_task(self.hass.run()),
            asyncio.create_task(self.meter_loop()),
            asyncio.create_task(self.reconnect_loop()),
            asyncio.create_task(self.link_loop()),
        ]
        if supervisor.available():
            tasks.append(asyncio.create_task(self.ha_output_loop()))
            tasks.append(asyncio.create_task(self.meter_report_loop()))
        try:
            await asyncio.gather(*tasks)
        finally:
            for t in tasks:
                t.cancel()
            await self.web.stop()
            for client in self.clients:
                client.stop()
            self.history.close()


async def amain() -> int:
    opts = Options.load()
    setup_logging(opts.log_level)

    _LOG.info("meter every %ss, dry_run=%s", opts.meter_interval, opts.dry_run)
    for c in opts.active_chargers():
        _LOG.info("  charger: %s at %s:%s", c["name"], c["host"], c["port"])
    if opts.dry_run:
        _LOG.warning("DRY RUN: nothing is sent to the chargers.")

    service = Service(opts)

    # Configuration problems are reported in the UI rather than being fatal, so
    # they can be fixed there instead of by editing YAML and restarting blind.
    problems = opts.validate()
    if problems:
        service.last_error = " ".join(problems)
        for p in problems:
            _LOG.error("Configuration error: %s", p)
        _LOG.error("Open the add-on's Web UI to fix this. Nothing is reported "
                   "to the charger until it is resolved.")

    stop = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGTERM, signal.SIGINT):
        try:
            loop.add_signal_handler(sig, stop.set)
        except NotImplementedError:
            pass  # Windows

    runner = asyncio.create_task(service.run())
    await asyncio.wait([runner, asyncio.create_task(stop.wait())],
                       return_when=asyncio.FIRST_COMPLETED)
    runner.cancel()
    for client in service.clients:
        client.stop()
    service.history.close()
    _LOG.info("Stopped.")
    return 0


def main() -> None:
    try:
        sys.exit(asyncio.run(amain()))
    except KeyboardInterrupt:
        sys.exit(0)


if __name__ == "__main__":
    main()
