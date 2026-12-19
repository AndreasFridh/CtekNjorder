"""
Real-time entity state from Home Assistant over the WebSocket API.

Inside the Supervisor we reach Core through the proxy at ws://supervisor/core
using SUPERVISOR_TOKEN, so the user never has to mint a long-lived token.

We subscribe to state_changed rather than polling: the balancer needs to react
to a rising house load within a second or two, and polling adds latency exactly
when it matters most.
"""
from __future__ import annotations

import asyncio
from datetime import datetime
import logging
import math
import os
import time

import aiohttp

_LOG = logging.getLogger(__name__)

SUPERVISOR_WS = "ws://supervisor/core/websocket"
SUPERVISOR_TOKEN = os.environ.get("SUPERVISOR_TOKEN", "")


def _as_float(value) -> float | None:
    """HA states are strings, and may be 'unknown'/'unavailable'."""
    if value is None:
        return None
    try:
        f = float(value)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


class HassClient:
    """Tracks a set of entities and exposes their latest numeric values."""

    def __init__(self, entity_ids: list[str], url: str = "", token: str = ""):
        self.entity_ids = [e for e in entity_ids if e]
        self.url = url or os.environ.get("CTEK_HASS_WS", SUPERVISOR_WS)
        self.token = token or SUPERVISOR_TOKEN
        self.values: dict[str, float] = {}
        # Raw states too: a charge-enable switch reports "on"/"off", which is
        # not a number and would otherwise be thrown away.
        self.raw: dict[str, str] = {}
        self.updated_at: dict[str, float] = {}
        self.confirmed_at: dict[str, float] = {}
        self.connected = False
        self.disconnected_since: float | None = time.time()
        self.units: dict[str, str] = {}
        self._msg_id = 0

    def value(self, entity_id: str) -> float | None:
        return self.values.get(entity_id)

    def state(self, entity_id: str) -> str | None:
        """The entity's state as Home Assistant reports it, unparsed."""
        return self.raw.get(entity_id)

    def age(self, entity_id: str) -> float:
        """How long since this entity last told us anything. For display."""
        ts = self.updated_at.get(entity_id)
        return float("inf") if ts is None else time.time() - ts

    def feed_age(self, entity_ids: list[str]) -> float:
        """
        How out of date our picture is, for control purposes.

        Not the same question as "how long since the value changed", and
        confusing the two is a bug: Home Assistant does not send a
        state_changed event when a sensor re-reports the value it already had,
        so a house sitting at a steady load produces no events at all. Judging
        freshness by the last event then declares the best-behaved possible
        meter stale, and falls back to the minimum current while the data is
        perfectly good.

        In a push subscription the connection is the freshness signal. While
        the socket is up and every entity holds a usable value, our picture is
        exactly as current as Home Assistant's own - it would have told us if
        anything had changed. What genuinely makes it stale is the socket
        dropping, or an entity going unavailable.
        """
        if not entity_ids:
            return float("inf")
        for eid in entity_ids:
            if eid not in self.values:
                return float("inf")                    # never seen at all
            if _as_float(self.raw.get(eid)) is None:
                return float("inf")                    # reporting nothing usable
        if self.connected:
            return 0.0
        return time.time() - (self.disconnected_since or time.time())

    def newest_age(self, entity_ids: list[str]) -> float:
        """Age of the STALEST of the given entities - that's what gates safety."""
        if not entity_ids:
            return float("inf")
        return max(self.age(e) for e in entity_ids)

    def reading_ts(self, entity_ids: list[str]) -> float | None:
        """
        Oldest report in the set, for estimating the cadence of complete sets.
        Draw alignment uses each phase's own timestamp instead.
        """
        stamps = [self.updated_at[e] for e in entity_ids if e in self.updated_at]
        return min(stamps) if stamps else None

    @staticmethod
    def _report_time(state: dict) -> float | None:
        try:
            stamp = datetime.fromisoformat(state["last_reported"]).timestamp()
        except (KeyError, ValueError, TypeError, OverflowError, OSError):
            return None
        return min(stamp, time.time())

    def confirm_report(self, entity_id: str, state: dict) -> None:
        """Recover a quiet or missed update without overwriting newer events."""
        stamp = self._report_time(state)
        if not self.connected or entity_id not in self.entity_ids or "state" not in state:
            return
        value = state["state"]
        if stamp is not None and stamp > self.updated_at.get(entity_id, 0.0):
            self._record(entity_id, value)
            self.updated_at[entity_id] = stamp
        elif _as_float(value) is not None and _as_float(value) == _as_float(self.raw.get(entity_id)):
            # HA still has the same value, but its measurement time did not move.
            self.confirmed_at[entity_id] = time.time()

    def _record_state(self, eid: str, state: dict) -> None:
        if eid not in self.entity_ids:
            return
        stamp = self._report_time(state)
        self._record(eid, state.get("state"))
        if stamp is not None:
            self.updated_at[eid] = stamp

    def _next_id(self) -> int:
        self._msg_id += 1
        return self._msg_id

    def _record(self, entity_id: str, state) -> None:
        if entity_id not in self.entity_ids:
            return
        if state is not None:
            self.raw[entity_id] = str(state)
        val = _as_float(state)
        if val is None:
            # Keep the last good numeric value but let it age out via
            # stale_timeout, so a briefly 'unavailable' sensor does not cause a
            # control glitch. The raw state above is still updated, because for
            # a switch "off" is the meaningful value, not a missing number.
            self.updated_at[entity_id] = time.time()
            return
        self.values[entity_id] = val
        self.updated_at[entity_id] = time.time()

    async def run(self) -> None:
        """Connect and stay connected, retrying with backoff forever."""
        backoff = 1.0
        while True:
            try:
                await self._session()
                backoff = 1.0
            except asyncio.CancelledError:
                raise
            except Exception as e:
                if self.connected:
                    self.disconnected_since = time.time()
                self.connected = False
                _LOG.warning("Home Assistant connection lost (%s); retry in %.0fs", e, backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 30.0)

    async def _session(self) -> None:
        async with aiohttp.ClientSession() as session:
            async with session.ws_connect(self.url, heartbeat=30) as ws:
                msg = await ws.receive_json()
                if msg.get("type") != "auth_required":
                    raise RuntimeError(f"unexpected greeting: {msg.get('type')}")

                await ws.send_json({"type": "auth", "access_token": self.token})
                msg = await ws.receive_json()
                if msg.get("type") != "auth_ok":
                    raise RuntimeError(f"auth failed: {msg}")
                _LOG.info("Connected to Home Assistant, tracking %d entities",
                          len(self.entity_ids))

                # Snapshot first, so we can act before the first state change.
                states_id = self._next_id()
                await ws.send_json({"id": states_id, "type": "get_states"})

                sub_id = self._next_id()
                await ws.send_json(
                    {"id": sub_id, "type": "subscribe_events", "event_type": "state_changed"}
                )

                self.connected = True
                self.disconnected_since = None
                async for raw in ws:
                    if raw.type != aiohttp.WSMsgType.TEXT:
                        continue
                    msg = raw.json()
                    mtype = msg.get("type")

                    if mtype == "result" and msg.get("id") == states_id:
                        for st in msg.get("result") or []:
                            eid = st.get("entity_id")
                            self._record_state(eid, st)
                            unit = (st.get("attributes") or {}).get("unit_of_measurement")
                            if eid in self.entity_ids and unit:
                                self.units[eid] = str(unit)
                        # Check raw, not values: a charge-enable switch reports
                        # "on", which is present but not a number.
                        missing = [e for e in self.entity_ids if e not in self.raw]
                        if missing:
                            _LOG.warning(
                                "These entities are not present in Home Assistant: %s",
                                ", ".join(missing),
                            )
                    elif mtype == "event":
                        data = (msg.get("event") or {}).get("data") or {}
                        new = data.get("new_state")
                        if new:
                            self._record_state(data.get("entity_id"), new)
        if self.connected:
            self.disconnected_since = time.time()
        self.connected = False
