"""
CtekNjorder
Copyright (C) 2026 Andreas Fridh

This program is free software: you can redistribute it and/or modify it under
the terms of the GNU Affero General Public License as published by the Free
Software Foundation, either version 3 of the License, or (at your option) any
later version. See the LICENSE file, or <https://www.gnu.org/licenses/>.

Entry point: wires Home Assistant, the balancer, the chargers and the web UI
together.

Each charger hosts its own MQTT broker, so several chargers means several
connections. The meter is singular though, and sees all of them at once, so the
house baseline is the meter reading minus *every* car - and whatever that
leaves has to be divided rather than handed to one charger.

Two decisions, deliberately kept apart:

    balancer    how much current may EV charging take in total right now
    allocator   how that total is split between the chargers

Control loop runs at 1 Hz. Setpoints are republished on a heartbeat so no
charger times out, and immediately whenever a decision changes, so a sudden
household load is shed without waiting for the next heartbeat.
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
from .allocator import (
    ChargerDemand, DemandTracker, allocate,
)
from .balancer import (
    Decision, car_draw_for_baseline,
)
from .config import Options
from .costs import (
    CostTracker, charging_allowed, gate_explicitly_on, price_per_kwh,
)
from .ctek import CtekClient
from .hass import HassClient
from .netmon import LinkMonitor
from .history import History
from .optionspec import LIVE_KEYS
from .protocol import PHASE_ROTATIONS, meter_for_hold, resend_needed
from .meter_cadence import MeterCadence
from .sessions import SessionLog
from .web import WebUI
from . import supervisor

_LOG = logging.getLogger("ctek")

# Most an offer may rise per meter report. Each step is checked against the
# next reading before the following one, which bounds what a delayed meter can
# hide to one step.
RAMP_STEP = 2

# Charger `State` values as observed in the field (see PROTOCOL.md).
STATE_LABELS = {
    0: "no car", 2: "charging/waking", 3: "plugged in, waiting",
    4: "paused by car", 8: "plugged in after long pause",
}

DEFAULT_VOLTAGE = 230.0
TICK = 1.0

# Published back to Home Assistant, so automations and dashboards can see when
# the cheap-power gate is what has a car charging.
LOW_PRICE_ENTITY = "binary_sensor.ctek_njorder_charging_low_price"
# Entities posted over REST are forgotten when Home Assistant restarts, so the
# state is re-posted on this interval even when nothing has changed.
HA_REFRESH = 60.0

MIN_METER_LAG = 10.0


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
        self.meter_only = opts.meter_only_beta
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
                meter_only=self.meter_only,
            )
            for c in opts.active_chargers()
        ]

        self.demand = DemandTracker()
        self.session_log = SessionLog()
        self.costs = CostTracker(on_complete=self._record_session)
        self.links = LinkMonitor()
        self.meter_cadence = MeterCadence()
        self._last_meter_report: float | None = None
        # House load from the last report no car ramp could have touched.
        self._settled_other: list[float] | None = None
        # Wall time each charger's offer last changed; an increase waits for a
        # complete meter report after it.
        self._offer_changed_wall: dict[str, float] = {}
        self._aggregate_ceiling = 0
        self._minimum = 6
        self.web = WebUI(self)
        self.history = History()

        self.allocation: dict[str, int] = {c.id: 0 for c in self.clients}
        self.last_demands: dict = {}
        self._alloc_changed_at: dict[str, float] = {}
        self.alloc_reason = "starting up"
        self.permitted = True
        self.cars_drawing = False
        self.last_decision = None
        self.last_house: list[float] | None = None
        self.last_baseline: list[float] | None = None
        self.last_step_at: float | None = None
        self.last_error: str | None = None
        self._last_control = 0.0
        self._published: dict[str, int] = {}
        self._sent_at: dict[str, float] = {}
        self._reported: dict[str, tuple] = {}
        # When each charger's car started drawing clearly above its setpoint,
        # and when that was last warned about.
        self._overdraw_since: dict[str, float] = {}
        self._overdraw_warned: dict[str, float] = {}
        self.overdraw: dict[str, float] = {}
        self._last_meter = 0.0
        self._last_status = 0.0

    def _record_session(self, cid: str, session) -> None:
        """Hand a finished session to the log, named as the user named it."""
        name = next((c.name for c in self.clients if c.id == cid), cid)
        self.session_log.add(session.as_record(cid, name, self.opts.currency))

    # ---------- measurement plumbing ----------

    def house_current(self) -> list[float] | None:
        vals = [self.hass.value(e) for e in self.opts.current_entities]
        if not vals or any(v is None for v in vals):
            return None
        return vals  # type: ignore[return-value]

    def house_voltage(self) -> list[float]:
        if len(self.opts.voltage_entities) == 3:
            vals = [self.hass.value(e) for e in self.opts.voltage_entities]
            if all(v is not None for v in vals):
                return vals  # type: ignore[return-value]
        return [DEFAULT_VOLTAGE] * 3

    def house_power(self, current: list[float], voltage: list[float]) -> tuple[float, float]:
        """Returns (import_kW, export_kW), measured if available, else derived."""
        p_in = self.hass.value(self.opts.power_in_entity) if self.opts.power_in_entity else None
        p_out = self.hass.value(self.opts.power_out_entity) if self.opts.power_out_entity else None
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
                return f"L{p + 1} meter value has not been confirmed by Home Assistant"
        return None

    def _meter_samples(self) -> list[float]:
        """Estimated acquisition times, independent of the reporting cadence."""
        lag = max(MIN_METER_LAG, self.opts.meter_lag)
        return [self.hass.updated_at.get(e, 0.0) - lag for e in self.opts.current_entities]

    def _meter_draw(self, client: CtekClient, state: dict, samples: list[float],
                    wall: float, *, lookback: float = 0.0) -> list[float]:
        draw = []
        for phase, stamp in enumerate(samples):
            eid = self.opts.current_entities[phase]
            if wall - self.hass.updated_at.get(eid, 0.0) > self.opts.stale_timeout:
                # A quiet value (confirmed unchanged) still contains the car as
                # it was at the sample. Credit only the draw the car held
                # throughout since then: steady charging keeps the meter value
                # unchanged, and crediting nothing paused every steady charge
                # 30 s in. Without history back to the sample, credit nothing.
                raw = client.state.minimum_draw(stamp, wall)
                amps = self._to_meter_phases(raw, state["phase_rotation"])[phase]
                draw.append(max(0.0, amps) if math.isfinite(amps) else 0.0)
                continue
            if lookback < 0:
                # Anything the car drew between the earliest possible sample
                # time and the report may already be in the reading.
                raw = client.state.maximum_draw(stamp + lookback,
                                                self.hass.updated_at.get(eid, 0.0))
            elif lookback:
                raw = client.state.minimum_draw(stamp - lookback, stamp)
            else:
                raw = client.state.current_at(stamp)
            mapped = self._to_meter_phases(raw, state["phase_rotation"])
            amps = mapped[phase]
            draw.append(max(0.0, amps) if math.isfinite(amps) else 0.0)
        return car_draw_for_baseline(draw, state["age"], self.opts.stale_timeout)

    @staticmethod
    def _visible_ramp(current: list[float], possible: list[float],
                      previous_other: list[float] | None) -> list[float]:
        """
        Car draw the meter shows before the lag estimate expects it.

        A reading may arrive sooner after a ramp than the assumed lag. A real
        ramp lifts every loaded phase together; a house load rises on one. So
        credit only the rise all loaded phases share, never more than the car
        could have drawn. One loaded phase cannot tell the two apart.
        """
        if previous_other is None:
            return [0.0] * 3
        loaded = [p for p in range(3) if possible[p] > 0.5]
        if len(loaded) < 2:
            return [0.0] * 3
        common = min(max(0.0, current[p] - previous_other[p]) for p in loaded)
        return [min(possible[p], common) if p in loaded else 0.0 for p in range(3)]

    @staticmethod
    def _phases_of(state: dict) -> tuple[int, ...]:
        """
        The meter phases one charger's allowance occupies: always all three.

        The CTEK setpoint is a single per-phase value applied symmetrically,
        so 6 A allowed is 6 A on L1, L2 and L3. `EvUsesPhase` only says what
        the car happens to take; reserving all three is the conservative
        reading and keeps the budget on the busiest phase.
        """
        return (0, 1, 2)

    def _ceiling_for(self, state: dict) -> int:
        """One charger's hard limit: its own rating, and the user's cap."""
        rating = state.get("fuse_rating") or self.opts.max_charge_current
        return int(min(self.opts.max_charge_current, rating))

    def _track_sessions(self, wall: float, states: dict[str, dict]) -> None:
        price = self.price()
        for client in self.clients:
            cid = client.id
            st = states.get(cid)
            if st is None:
                continue
            fresh = st["age"] <= self.opts.stale_timeout
            self.costs.update(
                wall, cid, max(st["current"], default=0.0) if fresh else 0.0,
                st["energy"] if fresh else None, price,
            )

    # ---------- control ----------

    def _meter_only_step(self, now: float, wall: float) -> None:
        opts = self.opts
        if len(self.clients) != 1:
            self.last_error = "Meter only (beta) requires exactly one enabled charger"
            return
        client = self.clients[0]
        current = self.house_current()
        self.last_house = current
        self._track_sessions(wall, {client.id: client.state.snapshot()}
                             if client.connected.is_set() else {})
        self.alloc_reason = "Meter only (beta): Njord controls charging"
        # Voltage and power are optional: without them the charger gets 230 V
        # and power derived from current, as in normal mode. Current is what
        # its balancing acts on; anything configured must be fresh.
        if opts.voltage_entities and len(opts.voltage_entities) != 3:
            self.last_error = "Meter only (beta): configure all three voltage sensors or none"
            return
        extras = [e for e in [*opts.voltage_entities, opts.power_in_entity,
                              opts.power_out_entity] if e]
        problem = self._reading_problem(current, wall)
        if problem is None and extras and (self.hass.feed_age(extras) > 0 or any(
            wall - max(self.hass.updated_at.get(e, 0), self.hass.confirmed_at.get(e, 0))
            > opts.stale_timeout for e in extras
        )):
            problem = "Voltage or power meter readings are missing or stale"
        self.last_error = problem
        if problem or not client.connected.is_set() or client.topics is None:
            return
        if self.last_step_at is not None and now - self._last_meter < opts.meter_interval:
            return
        def power_kw(eid: str) -> float | None:
            value = self.hass.value(eid)
            unit = self.hass.units.get(eid, "").lower()
            if value is None or unit not in {"w", "kw"}:
                return None
            return value / 1000 if unit == "w" else value
        voltage = ([self.hass.value(e) for e in opts.voltage_entities]
                   if opts.voltage_entities else [DEFAULT_VOLTAGE] * 3)
        if current is None or any(v is None or not math.isfinite(v) for v in voltage):
            self.last_error = "Missing or invalid phase readings"
            return
        p_in = (power_kw(opts.power_in_entity) if opts.power_in_entity
                else sum(c * v for c, v in zip(current, voltage)) / 1000.0)
        p_out = power_kw(opts.power_out_entity) if opts.power_out_entity else 0.0
        if p_in is None or p_out is None:
            self.last_error = "Power sensors must report W or kW"
            return
        client.publish_meter_data(current, voltage, p_in, p_out)
        self.last_step_at = wall
        self._last_meter = now

    async def meter_only_loop(self) -> None:
        while True:
            await asyncio.sleep(TICK)
            self._meter_only_step(asyncio.get_running_loop().time(), time.time())

    async def control_loop(self) -> None:
        opts = self.opts
        while True:
            await asyncio.sleep(TICK)
            now = asyncio.get_running_loop().time()
            wall = time.time()

            # Only chargers we can actually talk to take part. A charger that
            # is switched off, unplugged or simply not owned must not hold an
            # allocation - that current belongs to the cars that are here.
            # Being bound is not enough; the link has to be up right now.
            bound = [
                c for c in self.clients
                if c.topics is not None and c.connected.is_set()
            ]
            states = {c.id: c.state.snapshot() for c in bound}
            self._track_sessions(wall, states)
            if not bound:
                continue

            current = self.house_current()
            self.last_house = current
            problem = self._reading_problem(current, wall)
            house_ts = self.hass.reading_ts(opts.current_entities)
            if house_ts is not None and (self._last_meter_report is None or
                                         house_ts > self._last_meter_report):
                self.meter_cadence.observe(house_ts)
                self._last_meter_report = house_ts

            limit = opts.main_fuse - opts.safety_margin
            total_car = [0.0] * 3
            certain_car = [0.0] * 3
            possible_car = [0.0] * 3
            self.last_baseline = None
            room = [0.0] * 3
            if current and problem is None:
                samples = self._meter_samples()
                for client in bound:
                    draw = self._meter_draw(client, states[client.id], samples, wall)
                    total_car = [a + b for a, b in zip(total_car, draw)]
                    certain = self._meter_draw(client, states[client.id], samples, wall,
                                               lookback=self.meter_cadence.period)
                    certain_car = [a + b for a, b in zip(certain_car, certain)]
                    possible = self._meter_draw(client, states[client.id], samples, wall,
                                                lookback=-self.meter_cadence.period)
                    possible_car = [a + b for a, b in zip(possible_car, possible)]
                self.last_baseline = [max(0.0, m - ev) for m, ev in zip(current, total_car)]
                if all(abs(a - b) < 0.5 for a, b in zip(possible_car, total_car)):
                    # No car ramp anywhere near this sample: a trustworthy reference.
                    self._settled_other = list(self.last_baseline)
                room = [max(0.0, limit - load) for load in self.last_baseline]
                self.last_step_at = wall
                _LOG.debug("balance: meter=%s ev=%s other=%s room=%s",
                           current, total_car, self.last_baseline, room)

            demands = []
            for order, client in enumerate(bound):
                st = states[client.id]
                drawn = max(st["current"]) if st["current"] else 0.0
                setpoint = self.allocation.get(client.id, 0)
                self.demand.update(wall, client.id, setpoint, drawn)
                ceiling = self._ceiling_for(st)
                demands.append(ChargerDemand(
                    id=client.id,
                    order=order,
                    phases=self._phases_of(st),
                    min_current=st["min_allowed_current"] or 6,
                    max_current=ceiling,
                    cap=(float(ceiling) if len(bound) == 1 else
                         self.demand.cap_for(wall, client.id, setpoint, drawn,
                                             ceiling, st["min_allowed_current"] or 6)),
                    wants=self.demand.wants_current(wall, client.id, st["state"], drawn),
                    charging=drawn > self.demand.DRAWING_THRESHOLD,
                ))

            self.last_demands = {d.id: d for d in demands}
            if current and problem is None:
                # A changing EV draw can make an older meter value look too low.
                # Keep an existing budget if it fits the aligned estimate, but
                # don't expand it using EV amps that may not be in the reading.
                offered = [sum(self.allocation.get(d.id, 0) for d in demands if p in d.phases)
                           for p in range(3)]
                certain_room = [max(0.0, limit - max(0.0, m - ev))
                                for m, ev in zip(current, certain_car)]
                room = [min(nominal, previous if meter > limit else max(previous, conservative))
                        for meter, nominal, previous, conservative
                        in zip(current, room, offered, certain_room)]
                # The meter may already show a ramp the lag estimate places
                # later; counting that ramp as house load stopped every car
                # just as it reached its offer. Such credit may keep or lower
                # an existing offer, never raise it. Over the limit it turns a
                # pause into a step down to what the house really leaves.
                credit = self._visible_ramp(current, possible_car, self._settled_other)
                held_room = [max(0.0, limit - max(0.0, m - max(ev, c)))
                             for m, ev, c in zip(current, total_car, credit)]
                room = [max(r, min(previous, held))
                        for r, previous, held in zip(room, offered, held_room)]
                self.last_baseline = [max(0.0, m - max(ev, c))
                                      for m, ev, c in zip(current, total_car, credit)]
            permitted = self.charging_permitted()
            allocation = allocate(room, demands, strategy=opts.allocation_strategy,
                                  total_cap=None if permitted else 0.0)
            if permitted and problem is None:
                # Ramp one step per complete meter report: an increase waits
                # until every phase has reported since the offer last changed,
                # then starts at the minimum or adds at most RAMP_STEP.
                # Reductions are taken in full at once.
                reported = min(max(self.hass.updated_at.get(e, 0.0),
                                   self.hass.confirmed_at.get(e, 0.0))
                               for e in opts.current_entities)
                for demand in demands:
                    cid = demand.id
                    previous = self.allocation.get(cid, 0)
                    target = allocation.per_charger.get(cid, 0)
                    if target <= previous:
                        continue
                    if reported <= self._offer_changed_wall.get(cid, 0.0):
                        allocation.per_charger[cid] = previous
                        allocation.reason = (f"holding {previous} A until the next "
                                             f"meter report")
                        continue
                    step = (demand.min_current if previous < demand.min_current
                            else min(target, previous + RAMP_STEP))
                    if step < target:
                        allocation.per_charger[cid] = step
                        allocation.reason = (f"ramping: {step} A now, up to {target} A "
                                             f"in {RAMP_STEP} A steps per meter report")
            self._aggregate_ceiling = sum(d.max_current for d in demands)
            self._minimum = min(d.min_current for d in demands)
            if not permitted:
                allocation.reason = "charging not allowed due to high price"
            elif problem:
                allocation.reason = f"Paused: {problem}"
            if permitted != self.permitted:
                self.activity.add("Charge-enable gate", "Charging permitted" if permitted else "Blocked: 0 A")
            self.permitted = permitted
            names = {c.id: c.name for c in bound}
            for cid, offer in allocation.per_charger.items():
                previous = self.allocation.get(cid, 0)
                if offer != previous:
                    self._alloc_changed_at[cid] = now
                    self._offer_changed_wall[cid] = wall
                    self.activity.add(names.get(cid, cid), self._explain(
                        previous, offer, allocation.reason, current, room,
                        states.get(cid)))
            self.allocation = allocation.per_charger
            self.alloc_reason = allocation.reason
            self.last_decision = Decision(sum(self.allocation.values()), allocation.reason,
                                          room, self.last_baseline or [])
            # "Charging" for the Home Assistant output means we are giving
            # current to a car that asks for it - not the instantaneous draw,
            # which flickers across the threshold while a car starts up and
            # made the entity flap on and off.
            self.cars_drawing = any(
                self.allocation.get(d.id, 0) > 0 and d.wants for d in demands)

            # Per charger: a change is sent at once. An unchanged current is
            # refreshed on the heartbeat; an unchanged pause only if the car
            # is seen charging through it (see `resend_needed`).
            heartbeat = (now - self._last_control) >= opts.control_interval
            # A charger that dropped off may have lost what we last told it.
            for client in self.clients:
                if client not in bound:
                    self._published.pop(client.id, None)
                    client.override_lower_until = 0.0
            meter_sent_on_resume = set()
            # Free old allocations before handing that budget to another charger.
            for client in sorted(bound, key=lambda c: self.allocation[c.id] > self._published.get(c.id, 0)):
                sp = self.allocation[client.id]
                st = states[client.id]
                drawn = max(st["current"]) if st["current"] else 0.0
                since = now - self._sent_at.get(client.id, -1e9)
                changed_here = sp != self._published.get(client.id)
                if not changed_here and not resend_needed(sp, drawn, since, heartbeat):
                    continue
                if not changed_here and sp == 0:
                    self.activity.add(client.name, f"Drawing {drawn:.1f} A during pause; requesting 0 A again")
                    _LOG.warning("[%s] car drawing %.1fA through a 0A pause - "
                                 "sending 0 again", client.name, drawn)
                if sp > 0 and self._published.get(client.id, 0) == 0 and current:
                    # Replace the artificial overload before asking the EVSE to resume.
                    voltage = self.house_voltage()
                    shown = self._meter_for_charger(current)
                    client.publish_meter_data(shown, voltage, *self.house_power(shown, voltage))
                    meter_sent_on_resume.add(client.id)
                client.publish_setpoint(sp)
                self._published[client.id] = sp
                self._sent_at[client.id] = now
            if heartbeat:
                self._last_control = now
            # Counter the charger's own lower commands only while our positive
            # allowance comes from valid meter data and the charge-enable
            # gate. Short expiry: if the loop stalls, lower commands win.
            for client in bound:
                trusted = (permitted and problem is None and current is not None
                           and self.allocation[client.id] > 0)
                client.override_lower_until = wall + 3.0 if trusted else 0.0
            self._log_charger_changes(bound, states)
            self._check_overdraw(now, wall, bound, states)

            # Every charger runs its own broker, so meter data goes to each.
            if current and (now - self._last_meter) >= opts.meter_interval:
                voltage = self.house_voltage()
                p_in, p_out = self.house_power(current, voltage)
                for client in bound:
                    if client.id in meter_sent_on_resume:
                        continue
                    if self.allocation[client.id] == 0:
                        # Keep the charger's own balancer from undoing a pause.
                        held = meter_for_hold(current)
                        held_power = sum(c * v for c, v in zip(held, voltage)) / 1000.0
                        client.publish_meter_data(held, voltage, held_power, p_out)
                    else:
                        shown = self._meter_for_charger(current)
                        client.publish_meter_data(
                            shown, voltage, *self.house_power(shown, voltage))
                self._last_meter = now

            live_draw = [0.0] * 3
            for st in states.values():
                if st["age"] <= opts.stale_timeout:
                    mapped = self._to_meter_phases(st["current"], st["phase_rotation"])
                    for p in range(3):
                        live_draw[p] += mapped[p]
            self.history.add(
                wall,
                [round(c, 1) for c in current] if current else None,
                [round(a, 1) for a in live_draw],
                sum(self.allocation.values()),
                blocked=not permitted,
            )

            if (now - self._last_status) >= 60:
                self._last_status = now
                per = ", ".join(
                    f"{c.name}={self.allocation.get(c.id, 0)}A"
                    f"(drawing {max(states[c.id]['current'] or [0]):.0f})"
                    for c in bound
                )
                _LOG.info(
                    "house=%s A | cars=%s A | total allowed=%sA | %s | %s",
                    [round(c, 1) for c in current] if current else "n/a",
                    [round(c, 1) for c in total_car],
                    sum(self.allocation.values()), per, self.alloc_reason,
                )

    def _meter_for_charger(self, current: list[float]) -> list[float]:
        """
        The reading to show a charger we are letting charge: house load only.

        The charger's built-in balancer answers each reading with fuse minus
        the busiest phase, and does not subtract its own car. Field, 0.34.2:
        L2 read 19.9 A with the car drawing 11 A of it, the charger answered
        0 A, obeyed it within a second - before our counter arrived - and the
        car stopped and later errored out. Shown the house load alone it
        answers our own figure, and a real overload still shows in it.
        """
        if self.last_baseline is None or len(self.last_baseline) != 3:
            return current
        return [round(b, 1) for b in self.last_baseline]

    def _explain(self, previous: int, offer: int, reason: str,
                 current: list[float] | None, room: list[float],
                 state: dict | None) -> str:
        """One readable line: what changed, and the numbers it was decided on."""
        arrow = "▲" if offer > previous else "▼"
        car = max(state["current"]) if state and state["current"] else 0.0
        parts = [f"{arrow} {previous} → {offer} A ({reason})"]
        if current:
            parts.append("meter " + "/".join(f"{c:.1f}" for c in current))
        if self.last_baseline:
            parts.append("house " + "/".join(f"{b:.1f}" for b in self.last_baseline))
        if room:
            parts.append(f"room {min(room):.1f}")
        parts.append(f"car {car:.1f}")
        return " · ".join(parts)

    def _log_charger_changes(self, bound, states) -> None:
        """
        Log every change in what a charger reports about itself.

        Only `State` 2 is understood, and nothing but this shows how the real
        charger and car react to what we command - a pause, a restart, a car
        waking up. One line per change, so it stays readable at info level.
        """
        for client in bound:
            st = states[client.id]
            drawn = max(st["current"]) if st["current"] else 0.0
            seen = (st["state"], st["max_allowed_current"],
                    drawn > self.demand.DRAWING_THRESHOLD)
            if seen != self._reported.get(client.id):
                self._reported[client.id] = seen
                self.activity.add(client.name, f"Charger: {STATE_LABELS.get(st['state'], 'state')} "
                                  f"({st['state']}), drawing {drawn:.1f} A, "
                                  f"offered {self.allocation.get(client.id, 0)} A")
                _LOG.info(
                    "[%s] charger reports State=%s MaxAllowedCurrent=%s, "
                    "car drawing %.1fA (we command %sA)",
                    client.name, st["state"], st["max_allowed_current"], drawn,
                    self.allocation.get(client.id, 0))

    OVERDRAW_MARGIN = 2.0      # amps above the setpoint that are not jitter
    OVERDRAW_FOR = 2.0         # seconds it must last
    # A car may take up to 5 s to follow a reduction (IEC 61851), so nothing is
    # judged until the setpoint has been unchanged for longer than that.
    OVERDRAW_SETTLE = 6.0
    OVERDRAW_LOG_EVERY = 60.0

    def _check_overdraw(self, now, wall, bound, states) -> None:
        """
        Notice a car drawing clearly more than we allow it.

        Everything here assumes the charger holds the setpoint it is given. A
        field chart showed a car allowed 7 A spiking to 13-16 A every half
        minute, with the meter following it up towards the fuse. That is the
        charger overriding us, and nothing downstream can correct for it, so
        it is surfaced rather than silently absorbed.
        """
        for client in bound:
            st = states[client.id]
            drawn = max(st["current"]) if st["current"] else 0.0
            sp = self.allocation.get(client.id, 0)
            settled = now - self._alloc_changed_at.get(client.id, -1e9) >= self.OVERDRAW_SETTLE
            if sp > 0 and settled and drawn > sp + self.OVERDRAW_MARGIN:
                since = self._overdraw_since.setdefault(client.id, wall)
                if wall - since >= self.OVERDRAW_FOR:
                    self.overdraw[client.id] = wall
                    if wall - self._overdraw_warned.get(client.id, -1e9) >= self.OVERDRAW_LOG_EVERY:
                        self._overdraw_warned[client.id] = wall
                        _LOG.warning(
                            "[%s] car drawing %.1fA with %sA allowed - the charger "
                            "is not holding our setpoint (charger reports "
                            "State=%s MaxAllowedCurrent=%s)", client.name, drawn,
                            sp, st["state"], st["max_allowed_current"])
            else:
                self._overdraw_since.pop(client.id, None)

    # ---------- state for the web UI ----------

    def snapshot(self) -> dict:
        d = self.last_decision
        price = self.price()
        chargers = []
        session_total = 0.0
        hourly_total = 0.0
        for client in self.clients:
            st = client.state.snapshot()
            drawn = max(st["current"]) if st["current"] else 0.0

            ceiling = self._ceiling_for(st)
            # What the house could spare, not what is currently on offer. The
            # allowance is deliberately held near what the cars actually draw,
            # so reporting it here answered "how much are we offering" when the
            # card is asking "how much could I charge at".
            spare = None
            if self.last_baseline is not None and self.hass.connected:
                limit = self.opts.main_fuse - self.opts.safety_margin
                phase_load = max(self.last_baseline[p] for p in self._phases_of(st))
                spare = int(min(limit - phase_load, ceiling))
                if spare < (st["min_allowed_current"] or 6):
                    spare = 0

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
                "bound": client.topics is not None and client.connected.is_set(),
                "ever_seen": client.topics is not None,
                "state": st["state"],
                "current": st["current"],
                "drawn": round(drawn, 1),
                "allocated": self.allocation.get(client.id, 0),
                "max_allowed_current": st["max_allowed_current"],
                "foreign_setpoint": st["foreign_setpoint"],
                "foreign_setpoint_age": (max(0, round(time.time() - st["foreign_setpoint_at"]))
                                         if st["foreign_setpoint_at"] is not None else None),
                "fuse_rating": st["fuse_rating"],
                "min_allowed_current": st["min_allowed_current"],
                "energy": st["energy"],
                "power": st["power"],
                # Read, never re-judged: judging records State, and doing it
                # from here could swallow the change that means a car arrived.
                "wants": self.demand.last_wants(client.id),
                # What the car looks able to use. Below its ceiling means we
                # have concluded it is limited and handed the surplus on.
                "cap": (round(self.last_demands[client.id].cap, 1)
                        if client.id in self.last_demands else None),
                "session": session_info,
                "cost_per_hour": (round(hourly, 4) if hourly is not None else None),
                "link": {**self.links.stats(client.id),
                         "series": self.links.series(client.id, 40)},
                # What this charger could be given right now, so a card can say
                # "ready, N A available" instead of implying something is wrong.
                "available": spare,
                "believed_empty": self.demand.believed_empty(client.id),
                "age": None if st["age"] == float("inf") else round(st["age"], 1),
            })

        return {
            "now": time.time(),
            "uptime": time.time() - self.started_at,
            "version": self.version,
            "dry_run": self.opts.dry_run,
            "meter_only_beta": self.meter_only,
            "strategy": self.opts.allocation_strategy,
            "charging_permitted": self.permitted,
            "gate_entity": self.opts.charge_enable_entity,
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
                "allowed": [round(a, 1) for a in d.headroom] if d else [],
                "last_step_age": (round(time.time() - self.last_step_at, 1)
                                  if self.last_step_at else None),
            },
            "house": {
                "current": self.last_house,
                "voltage": self.house_voltage(),
                # Time since the reading last CHANGED, which is informative but
                # is not what staleness is judged on - see HassClient.feed_age.
                "age": self._finite(self.hass.newest_age(self.opts.current_entities)),
                "stale": self._reading_problem(self.last_house, time.time()) is not None,
                "entities": self.opts.current_entities,
            },
            "decision": {
                "setpoint": d.setpoint if d else None,
                "reason": d.reason if d else "starting up",
                "headroom": d.headroom if d else [],
                "baseline": d.baseline if d else [],
                # Every CTEK setpoint applies to all three phases.
                "car_allowed": [sum(self.allocation.values())] * 3,
                "allocation": self.alloc_reason,
            },
            "limits": {
                "main_fuse": self.opts.main_fuse,
                "safety_margin": self.opts.safety_margin,
                "max_charge_current": self.opts.max_charge_current,
                "ceiling": self._aggregate_ceiling,
                "min_allowed_current": self._minimum,
            },
            "error": self.last_error,
        }

    @staticmethod
    def _finite(value: float):
        return None if value == float("inf") else round(value, 1)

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
                    "ENABLED" if value else "DISABLED - now controlling the chargers")
            elif key == "log_level":
                logging.getLogger().setLevel(
                    getattr(logging, str(value).upper(), logging.INFO))
            # max_charge_current, allocation_strategy and phase_rotation are
            # read from opts on the next tick, so the setattr above suffices.
        return applied

    # ---------- outputs to Home Assistant ----------

    def low_price_charging(self) -> bool:
        """
        Is a car charging, with the charge-enable gate explicitly on?

        Explicitly: a gate that is unavailable still permits charging, but
        that charging is not happening because power is cheap.
        """
        if self.meter_only or not self.opts.charge_enable_entity:
            return False
        gate = self.hass.state(self.opts.charge_enable_entity)
        return self.cars_drawing and gate_explicitly_on(gate)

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
        low = self.low_price_charging()
        out = {
            LOW_PRICE_ENTITY: ("on" if low else "off", {
                "friendly_name": "Charging Active Due to Low Price",
                "icon": "mdi:ev-station" if low else "mdi:ev-plug-type2",
                "gate_entity": self.opts.charge_enable_entity or None,
                "gate_state": (self.hass.state(self.opts.charge_enable_entity)
                               if self.opts.charge_enable_entity else None),
                "car_charging": self.cars_drawing,
            }),
        }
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
        """Refresh quiet phases without blocking overload detection on REST."""
        while True:
            await asyncio.sleep(MIN_METER_LAG)
            if self.hass.connected:
                entities = list(self.opts.current_entities)
                if self.meter_only:
                    entities += self.opts.voltage_entities + [self.opts.power_in_entity,
                                                              self.opts.power_out_entity]
                await asyncio.gather(*(self._refresh_meter_phase(eid) for eid in entities if eid))

    async def _refresh_meter_phase(self, eid: str) -> None:
        try:
            self.hass.confirm_report(eid, await supervisor.get_state(eid))
        except Exception as exc:  # A failed refresh must not stop the control loop.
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
                    # never get in the way of control.
                    _LOG.debug("could not publish %s: %s", eid, exc)
                    retry_at = now + 30.0
                    break
                if eid == LOW_PRICE_ENTITY and state != last.get(eid):
                    _LOG.info("%s -> %s", eid, state)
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
            if self.meter_only and len(self.clients) != 1:
                continue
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
        if not self.meter_only or len(self.clients) == 1:
            for client in self.clients:
                client.start()
        await self.web.start()
        tasks = [
            asyncio.create_task(self.hass.run()),
            asyncio.create_task(self.meter_only_loop() if self.meter_only else self.control_loop()),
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

    _LOG.info(
        "main_fuse=%sA max_charge=%sA/charger margin=%.1fA "
        "strategy=%s dry_run=%s",
        opts.main_fuse, opts.max_charge_current, opts.safety_margin,
        opts.allocation_strategy, opts.dry_run,
    )
    for c in opts.active_chargers():
        _LOG.info("  charger: %s at %s:%s", c["name"], c["host"], c["port"])
    if opts.dry_run:
        _LOG.warning("DRY RUN: decisions are logged but nothing is sent to the chargers.")

    service = Service(opts)

    # Configuration problems are reported in the UI rather than being fatal, so
    # they can be fixed there instead of by editing YAML and restarting blind.
    problems = opts.validate()
    if problems:
        service.last_error = " ".join(problems)
        for p in problems:
            _LOG.error("Configuration error: %s", p)
        _LOG.error("Open the add-on's Web UI to fix this. Balancing stays "
                   "inactive until it is resolved.")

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
