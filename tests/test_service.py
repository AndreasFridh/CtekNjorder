"""
The Service's delayed control loop and dashboard snapshot.

`snapshot()` runs on every web UI poll, concurrently with the control loop, so
it must be a pure read: anything it mutates races the loop that actually
controls the chargers.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ctek_njord_sim"))

from app.config import Options  # noqa: E402
from app.main import Service  # noqa: E402


def service(tmp_path, monkeypatch):
    monkeypatch.setenv("CTEK_DATA", str(tmp_path))
    opts = Options()
    opts.chargers = [{"name": "Garage", "host": "127.0.0.1", "port": 1883,
                      "serial": "", "enabled": True}]
    return Service(opts)


def test_settings_post_works_without_legacy_fallback_option(tmp_path, monkeypatch):
    import asyncio
    from aiohttp.test_utils import TestClient, TestServer
    from app import supervisor

    svc = service(tmp_path, monkeypatch)
    monkeypatch.setattr(supervisor, "available", lambda: True)
    saved = []

    async def persist(changes):
        saved.append(changes)

    monkeypatch.setattr(supervisor, "set_options", persist)

    async def exercise():
        from app.web import CSRF_HEADER

        async with TestClient(TestServer(svc.web.build())) as client:
            headers = {CSRF_HEADER: "1"}
            response = await client.post("/api/settings", headers=headers,
                                         json={"values": {"safety_margin": 2}})
            assert response.status == 200
            assert (await response.json())["persisted"] is True
            assert svc.opts.safety_margin == 2
            assert saved == [{"safety_margin": 2.0}]

            response = await client.post("/api/settings", headers=headers,
                                         json={"values": {"main_fuse": 10}})
            assert response.status == 400
            assert "cannot exceed the main fuse" in (await response.json())["error"]
            assert len(saved) == 1

    asyncio.run(exercise())


def test_snapshot_exposes_foreign_stop_separately_from_offer(tmp_path, monkeypatch):
    from app.protocol import Topics

    svc = service(tmp_path, monkeypatch)
    client = svc.clients[0]
    client.topics = Topics("TEST0001", "TEST0002")
    client.connected.set()
    svc.allocation[client.id] = 10
    client._heard_command(0)
    row = svc.snapshot()["chargers"][0]
    assert row["allocated"] == 10
    assert row["foreign_setpoint"] == 0
    assert row["foreign_setpoint_age"] is not None


def test_raw_mqtt_endpoint_is_opt_in_and_restricted(tmp_path, monkeypatch):
    import asyncio
    import json
    from types import SimpleNamespace
    from app.mqtt_monitor import MqttMonitor
    from app.web import WebUI

    svc = service(tmp_path, monkeypatch)
    svc.opts.restrict_api = False
    local = SimpleNamespace(remote="127.0.0.1", query={})
    assert json.loads(asyncio.run(WebUI(svc).raw_mqtt(local)).text)["enabled"] is False
    cid = svc.clients[0].id
    svc.clients[0].monitor = MqttMonitor()
    response = asyncio.run(WebUI(svc).raw_mqtt(local))
    assert response.headers["Cache-Control"] == "no-store"
    assert json.loads(response.text)["selected"] == cid
    remote = SimpleNamespace(remote="192.0.2.1", query={})
    assert asyncio.run(WebUI(svc).raw_mqtt(remote)).status == 403


def test_raw_mqtt_keeps_unknown_topics_and_payload_changes(monkeypatch):
    from types import SimpleNamespace
    from app.ctek import CtekClient

    client = CtekClient("127.0.0.1", port=1, raw_mqtt=True)
    broker = client._c
    subscriptions = []

    def subscribe(filters, qos=0):
        subscriptions.append(filters)
        return 0, len(subscriptions)

    monkeypatch.setattr(broker, "subscribe", subscribe)
    client._on_connect(broker, None, None, 0)
    assert subscriptions == [[("#", 0), ("$SYS/#", 0)]]
    monkeypatch.setattr(client.monitor, "MAX_PAYLOAD", 8)
    monkeypatch.setattr(client.monitor, "MAX_TOPICS", 2)

    def received(topic, payload, retained=False):
        client._on_message(broker, None, SimpleNamespace(
            topic=topic, payload=payload, retain=retained, qos=0))

    received("undocumented/status", b"plugged", True)
    received("undocumented/status", b"plugged")
    received("undocumented/status", b"unplug")
    received("$SYS/other", b"test")
    received("binary", b"\xff" * 12)
    snap = client.raw_snapshot()
    assert client.topics is None, "diagnostics must not bind arbitrary topics"
    assert [r["topic"] for r in snap["topics"]] == ["$SYS/other", "binary"]
    assert [r["payload"] for r in snap["changes"][:2]] == ["plugged", "unplug"]
    assert snap["changes"][0]["retained"] is True
    assert snap["topics"][-1]["encoding"] == "base64"
    assert snap["topics"][-1]["truncated"] is True

    received("ctek/ng-v2/client/TEST0001/configuration", b"{}", True)
    assert client.topics.charger == "TEST0001"
    assert subscriptions[-1] == client.topics.outlet_config
    received(client.topics.outlet_config, b'{"FuseRating":16,"MinAllowedCurrent":6}', True)
    assert client.state.snapshot()["min_allowed_current"] == 6
    client._on_disconnect(broker, None, None, 0)
    assert "Disconnected" in client.raw_snapshot()["status"]
    client._on_connect(broker, None, None, 0)
    assert subscriptions[-1] == [("#", 0), ("$SYS/#", 0)]


def test_raw_mqtt_on_control_client_falls_back_if_wildcard_is_denied(monkeypatch):
    from types import SimpleNamespace
    from app.ctek import CtekClient, DISCOVERY_TOPIC

    client = CtekClient("127.0.0.1", port=1, raw_mqtt=True)
    broker = client._c
    subscriptions = []
    monkeypatch.setattr(broker, "subscribe", lambda topic, qos=0: (
        subscriptions.append(topic) or 0, len(subscriptions)))
    client._on_connect(broker, None, None, 0)
    client._on_subscribe(broker, None, 1, [SimpleNamespace(is_failure=True)], None)
    assert subscriptions[-1] == DISCOVERY_TOPIC
    assert "denied" in client.raw_snapshot()["status"]


def test_meter_draw_uses_each_rotated_phase_before_the_lag_cutoff(tmp_path, monkeypatch):
    svc = service(tmp_path, monkeypatch)
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.updated_at.update(a=110, b=120, c=90)
    client = svc.clients[0]
    client.state.history.extend([(100, [1, 2, 3]), (101, [4, 5, 6]), (111, [7, 8, 9])])
    state = {"phase_rotation": "STR", "age": 0}
    for lag in (0, 5, 10):
        svc.opts.meter_lag = lag
        assert svc._meter_draw(client, state, svc._meter_samples(), 120) == [3, 4, 0]
    svc.opts.meter_lag = 20
    assert svc._meter_draw(client, state, svc._meter_samples(), 120) == [0, 1, 0]


def test_confirmed_quiet_phase_is_usable_without_crediting_old_ev_draw(tmp_path, monkeypatch):
    svc = service(tmp_path, monkeypatch)
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.entity_ids = svc.opts.current_entities
    svc.hass.connected = True
    svc.hass.values.update(a=9.0, b=2.0, c=3.0)
    svc.hass.raw.update(a="9.0", b="2.0", c="3.0")
    svc.hass.updated_at.update(a=100, b=200, c=200)
    current = svc.house_current()
    assert svc._reading_problem(current, 200).startswith("L1")
    from types import SimpleNamespace
    from app import hass

    monkeypatch.setattr(hass, "time", SimpleNamespace(time=lambda: 200.0))
    svc.hass.confirm_report("a", {"state": "9"})
    assert svc._reading_problem(current, 200) is None
    assert svc._reading_problem(current, 231).startswith("L1")
    assert svc.hass.updated_at["a"] == 100
    client = svc.clients[0]
    state = {"phase_rotation": "RST", "age": 0}
    # No charger history reaching back to the sample: nothing is credited.
    client.state.history.append((95, [6, 0, 0]))
    assert svc._meter_draw(client, state, svc._meter_samples(), 200) == [0, 0, 0]
    # Field, 0.34.1: a car charging steadily kept L1-L3 unchanged for 60 s, so
    # its 9.2 A was counted as house load and the charge was paused at 0 A.
    # Credit what it held throughout since the sample - the lowest draw.
    client.state.history.clear()
    client.state.history.extend([(80, [9.2, 0, 0]), (120, [9.1, 0, 0]), (190, [9.3, 0, 0])])
    assert svc._meter_draw(client, state, svc._meter_samples(), 200) == [9.1, 0, 0]


def test_direct_control_with_delayed_feedback_and_no_restart_hold(tmp_path, monkeypatch):
    import asyncio
    import time
    from types import SimpleNamespace
    from app import main

    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.connected = True
    svc.opts.meter_interval = 1
    client = svc.clients[0]
    client.connected.set()
    client.topics = object()
    client.state.fuse_rating = 10
    sent, publications = [], []
    clock = [1000.0]

    def publish_setpoint(offer):
        sent.append(offer)
        publications.append((clock[0], "offer", offer))

    client.publish_setpoint = publish_setpoint
    client.publish_meter_data = lambda current, *_: publications.append((clock[0], "meter", min(current)))
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    observed = []

    class Done(Exception):
        pass

    async def tick(_):
        if sent:
            observed.append((svc.allocation[client.id], svc.alloc_reason))
        t = int(clock[0] - 1000)
        if t == 72:
            raise Done
        clock[0] += 1
        # The car follows commands immediately; the meter sees it 10 s later.
        client.state.current = [svc.allocation[client.id]] * 3
        client.state.updated_at = time.time()
        client.state.history.append((clock[0], client.state.current))
        delayed = client.state.current_at(clock[0] - 10)[0]
        # After the resume the readings briefly show extra room. Do not
        # increase the first offer while the car is still starting.
        other = 10.1 if t == 25 else (2.0 if t < 2 or 27 <= t < 30 else 9.0)
        for eid, load in zip(svc.opts.current_entities, [1.0, other, 1.0]):
            if eid == "b" and 31 <= t < 70:
                continue
            svc.hass.values[eid] = load + delayed
            svc.hass.raw[eid] = str(load + delayed)
            svc.hass.updated_at[eid] = clock[0]

    loop = SimpleNamespace(time=lambda: clock[0])
    monkeypatch.setattr(main, "asyncio", SimpleNamespace(sleep=tick, get_running_loop=lambda: loop))
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    # Start at the minimum and rise 2 A per meter report; cuts are immediate.
    expected = [6, 8] + [7] * 23 + [0] + [6, 8, 10, 10] + [7] * 31 + [0] * 9 + [6, 7]
    assert [offer for offer, _ in observed] == expected
    assert 'L2 meter value has not been confirmed' in observed[61][1]
    assert [event[1:] for event in publications if event[0] == 1026] == [
        ("offer", 0), ("meter", 100.0),
    ]
    for stamp in (1027, 1071):
        events = [event[1:] for event in publications if event[0] == stamp]
        assert [kind for kind, _ in events] == ["meter", "offer"]
        assert events[0][1] < 100
        assert events[1][1] == 6


def test_delayed_low_reading_does_not_credit_a_recent_ev_ramp(tmp_path, monkeypatch):
    import asyncio
    import time
    from types import SimpleNamespace
    from app import main

    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.connected = True
    client = svc.clients[0]
    client.connected.set()
    client.topics = object()
    client.state.updated_at = time.time()
    cid = client.id
    svc.allocation[cid] = svc._published[cid] = 7
    svc._last_control = 999.0
    sent = []
    client.publish_setpoint = sent.append
    client.publish_meter_data = lambda *_: None
    clock = [1000.0]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    client.state.history.extend([(980.0, [0.0] * 3), (990.0, [7.0] * 3)])

    class Done(Exception):
        pass

    async def tick(_):
        if clock[0] == 1002:
            raise Done
        # First report is really from before the ramp. Then real house load rises.
        value = 9.0 if clock[0] == 1000 else 17.1
        for eid in svc.opts.current_entities:
            svc.hass.values[eid] = value
            svc.hass.raw[eid] = str(value)
            svc.hass.updated_at[eid] = clock[0]
        clock[0] += 1

    loop = SimpleNamespace(time=lambda: clock[0])
    monkeypatch.setattr(main, "asyncio", SimpleNamespace(sleep=tick, get_running_loop=lambda: loop))
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    assert sent == [0], "do not raise against the delayed low report; pause on the overload"


def test_ramp_seen_early_by_the_meter_does_not_stop_the_car(tmp_path, monkeypatch):
    # Field, 0.31.0: the car ramped to its 8-11 A offer and the next report
    # (less than the assumed 10 s lag after the ramp) already contained it.
    # Counted as house load, it left < 6 A and every charge stopped at once.
    import asyncio
    import time
    from types import SimpleNamespace
    from app import main

    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.connected = True
    client = svc.clients[0]
    client.connected.set()
    client.topics = object()
    client.state.updated_at = time.time()
    client.state.current = [9.0] * 3
    cid = client.id
    svc.allocation[cid] = svc._published[cid] = 9
    svc._last_control = 999.0
    sent = []
    client.publish_setpoint = sent.append
    client.publish_meter_data = lambda *_: None
    clock = [1000.0]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    client.state.history.extend([(985.0, [0.5] * 3), (994.0, [9.0] * 3)])
    svc._settled_other = [1.0, 6.0, 1.0]
    reading = [10.0, 15.0, 10.0]

    class Done(Exception):
        pass

    async def tick(_):
        if clock[0] == 1002:
            raise Done
        for eid, load in zip(svc.opts.current_entities, reading):
            svc.hass.values[eid] = load
            svc.hass.raw[eid] = str(load)
            svc.hass.updated_at[eid] = clock[0]
        clock[0] += 1

    loop = SimpleNamespace(time=lambda: clock[0])
    monkeypatch.setattr(main, "asyncio", SimpleNamespace(sleep=tick, get_running_loop=lambda: loop))
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    assert 0 not in sent and svc.allocation[cid] == 9

    # A reading over the fuse that includes the car steps down to what the
    # house really leaves, rather than stopping the car.
    reading[:] = [10.0, 17.0, 10.0]
    clock[0] = 1000.0
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    assert sent == [8], "17 A on L2 minus the car's 9 A leaves 8 A, not a pause"
    svc.allocation[cid] = svc._published[cid] = 9
    svc._settled_other = [1.0, 6.0, 1.0]
    sent.clear()
    reading[:] = [10.0, 15.0, 10.0]

    # A house load rising on one phase is not mistaken for the car.
    reading[1] = 22.0
    clock[0] = 1000.0
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    assert sent[-1] == 0


def test_offer_changes_only_when_a_new_meter_report_arrives(tmp_path, monkeypatch):
    import asyncio
    import time
    from types import SimpleNamespace
    from app import main

    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.connected = True
    client = svc.clients[0]
    client.connected.set()
    client.topics = object()
    client.state.updated_at = time.time()
    cid = client.id
    svc.allocation[cid] = svc._published[cid] = 6
    svc._last_control = 999.0
    offers = []
    client.publish_setpoint = lambda amps: None
    client.publish_meter_data = lambda *_: None
    clock = [1000.0]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))

    class Done(Exception):
        pass

    async def tick(_):
        offers.append(svc.allocation[cid])
        if clock[0] == 1012:
            raise Done
        if clock[0] in (1000, 1010):    # one meter report every 10 s
            for eid in svc.opts.current_entities:
                svc.hass.values[eid] = 5.0
                svc.hass.raw[eid] = "5.0"
                svc.hass.updated_at[eid] = clock[0]
        clock[0] += 1

    loop = SimpleNamespace(time=lambda: clock[0])
    monkeypatch.setattr(main, "asyncio", SimpleNamespace(sleep=tick, get_running_loop=lambda: loop))
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    assert offers[1:11] == [8] * 10, "one 2 A step, then nothing until the next report"
    assert offers[-1] == 10


def test_charger_is_shown_house_load_without_its_own_car(tmp_path, monkeypatch):
    # Field, 0.34.2: meter L2 19.9 A while the car drew 11.3 A. Fed the raw
    # reading, the charger's own balancer answered 0 A and stopped the car.
    import asyncio
    import time
    from types import SimpleNamespace
    from app import main

    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.opts.meter_interval = 1
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.connected = True
    client = svc.clients[0]
    client.connected.set()
    client.topics = object()
    client.state.updated_at = time.time()
    client.state.current = [11.3] * 3
    client.state.history.extend([(900.0, [11.3] * 3), (990.0, [11.3] * 3)])
    cid = client.id
    svc.allocation[cid] = svc._published[cid] = 8
    svc._last_control = 999.0
    meters = []
    client.publish_setpoint = lambda amps: None
    client.publish_meter_data = lambda current, *_: meters.append(current)
    clock = [1000.0]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))

    class Done(Exception):
        pass

    async def tick(_):
        if clock[0] == 1001:
            raise Done
        for eid, value in zip(svc.opts.current_entities, [11.7, 19.9, 12.9]):
            svc.hass.values[eid] = value
            svc.hass.raw[eid] = str(value)
            svc.hass.updated_at[eid] = clock[0]
        clock[0] += 1

    loop = SimpleNamespace(time=lambda: clock[0])
    monkeypatch.setattr(main, "asyncio", SimpleNamespace(sleep=tick, get_running_loop=lambda: loop))
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    assert svc.allocation[cid] == 7
    assert meters == [[0.4, 8.6, 1.6]], "house load, so the charger cannot answer 0 A"


def test_card_headroom_uses_latest_load(tmp_path, monkeypatch):
    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.hass.connected = True
    svc.last_baseline = [0.7, 10.6, 0.2]
    assert svc.snapshot()["chargers"][0]["available"] == 0
    svc.last_baseline[1] = 9.5
    assert svc.snapshot()["chargers"][0]["available"] == 6


def test_allowance_reserves_all_three_phases_even_for_a_one_phase_car(tmp_path, monkeypatch):
    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.hass.connected = True
    svc.clients[0].state.ev_uses_phase = [1, 0, 0]
    svc.last_baseline = [0.7, 10.6, 0.2]
    assert svc.snapshot()["chargers"][0]["available"] == 0


def test_a_snapshot_before_the_first_control_step_does_not_fail(tmp_path, monkeypatch):
    # /api/state used to raise until the regulator had stepped once, which it
    # cannot do before a charger is bound and the meter has reported.
    snap = service(tmp_path, monkeypatch).snapshot()
    assert snap["meter"]["last_step_age"] is None


def test_the_snapshot_does_not_judge_demand(tmp_path, monkeypatch):
    svc = service(tmp_path, monkeypatch)
    calls = []
    svc.demand.wants_current = lambda *a, **k: calls.append(a) or True
    svc.snapshot()
    assert calls == [], "judging demand from the UI can swallow a car arriving"


def _st(drawn):
    return {"current": [drawn] * 3, "state": 2, "max_allowed_current": 16}


def test_a_car_drawing_through_its_setpoint_is_flagged(tmp_path, monkeypatch):
    # Field chart: allowed 7 A, car spiking to 13-16 A.
    from types import SimpleNamespace
    svc = service(tmp_path, monkeypatch)
    c = SimpleNamespace(id="a", name="Garage")
    svc.allocation = {"a": 7}
    svc._alloc_changed_at = {"a": 0.0}
    svc._check_overdraw(100.0, 100.0, [c], {"a": _st(15.0)})
    assert "a" not in svc.overdraw, "a moment is not an override"
    svc._check_overdraw(103.0, 103.0, [c], {"a": _st(15.0)})
    assert svc.overdraw["a"] == 103.0


def test_a_car_still_following_a_cut_is_not_overdraw(tmp_path, monkeypatch):
    # Cut from 16 to 7 A: the car has up to 5 s to follow.
    from types import SimpleNamespace
    svc = service(tmp_path, monkeypatch)
    c = SimpleNamespace(id="a", name="Garage")
    svc.allocation = {"a": 7}
    svc._alloc_changed_at = {"a": 100.0}
    for t in (100.0, 102.0, 104.5):
        svc._check_overdraw(t, t, [c], {"a": _st(15.0)})
    assert "a" not in svc.overdraw


def test_jitter_and_ramp_downs_are_not_overdraw(tmp_path, monkeypatch):
    from types import SimpleNamespace
    svc = service(tmp_path, monkeypatch)
    c = SimpleNamespace(id="a", name="Garage")
    svc.allocation = {"a": 7}
    svc._alloc_changed_at = {"a": 0.0}
    for t, drawn in ((100.0, 8.5), (102.0, 15.0), (103.0, 7.2), (104.0, 15.0)):
        svc._check_overdraw(t, t, [c], {"a": _st(drawn)})
    assert "a" not in svc.overdraw


# ---------- entities published to Home Assistant ----------

def test_power_and_energy_are_published_per_charger(tmp_path, monkeypatch):
    svc = service(tmp_path, monkeypatch)
    client = svc.clients[0]
    client.topics = object()               # bound
    client.connected.set()
    client.state.power, client.state.energy = 7360, 7_824_262
    ents = svc.ha_entities()

    power, pattrs = ents["sensor.ctek_njorder_garage_power"]
    assert power == "7360" and pattrs["unit_of_measurement"] == "W"
    assert pattrs["device_class"] == "power"

    energy, eattrs = ents["sensor.ctek_njorder_garage_energy"]
    assert energy == "7824.262" and eattrs["unit_of_measurement"] == "kWh"
    # What the Energy dashboard needs to accept it.
    assert eattrs["device_class"] == "energy"
    assert eattrs["state_class"] == "total_increasing"


def test_an_offline_charger_reports_unavailable_not_a_stale_value(tmp_path, monkeypatch):
    svc = service(tmp_path, monkeypatch)
    svc.clients[0].state.power, svc.clients[0].state.energy = 7360, 1000
    ents = svc.ha_entities()
    assert ents["sensor.ctek_njorder_garage_power"][0] == "unavailable"
    assert ents["sensor.ctek_njorder_garage_energy"][0] == "unavailable"


def test_entity_ids_come_from_the_charger_name():
    from app.main import Service
    assert Service._slug("Garage") == "garage"
    assert Service._slug("Gården Väst #2") == "garden_vast_2"

def test_meter_only_forwards_measurements_without_control(tmp_path, monkeypatch):
    from app.protocol import Topics

    svc = service(tmp_path, monkeypatch)
    svc.meter_only = True
    client = svc.clients[0]
    client.meter_only = True
    client.dry_run = False
    client.connected.set()
    client.topics = Topics("TEST0001", "TEST0002")
    svc.opts.current_entities = ["a", "b", "c"]
    svc.opts.voltage_entities = ["x", "y", "z"]
    svc.opts.power_in_entity, svc.opts.power_out_entity = "p", "q"
    svc.hass.connected = True
    svc.hass.values = dict(zip("abcxyzpq", [19.9, 8.2, 4.1, 229.4, 230.1, 231.2, 5100, 0.25]))
    svc.hass.units = {"p": "W", "q": "kW"}
    svc.hass.updated_at = dict.fromkeys("abcxyzpq", 100.0)
    svc.hass.raw = {k: str(v) for k, v in svc.hass.values.items()}
    forwarded = []
    written = []
    monkeypatch.setattr(client, "publish_meter_data", lambda *args: forwarded.append(args))
    monkeypatch.setattr(client._c, "publish", lambda *args, **kwargs: written.append(args))

    svc._meter_only_step(10, 100)
    svc._meter_only_step(11, 101)  # Normal reporting cadence still applies.
    assert forwarded == [([19.9, 8.2, 4.1], [229.4, 230.1, 231.2], 5.1, 0.25)]

    client.publish_setpoint(0)
    client._sent_value = 10
    client.override_lower_until = float("inf")
    client._heard_command(0)
    client._publish(client.topics.control_current, b"16")
    assert not written

    svc.hass.updated_at["p"] = 20
    svc._meter_only_step(20, 110)
    assert len(forwarded) == 1
    assert "stale" in svc.last_error

    svc.clients.append(client)
    svc._meter_only_step(30, 111)
    assert len(forwarded) == 1
    assert "exactly one" in svc.last_error
    svc.clients.pop()

    # Field, 0.36.0: with no voltage or power sensors nothing was ever sent,
    # and the charger fell back to 6 A. Current alone is enough.
    svc.opts.voltage_entities = []
    svc.opts.power_in_entity = svc.opts.power_out_entity = ""
    svc._meter_only_step(40, 112)
    assert svc.last_error is None
    assert forwarded[-1] == ([19.9, 8.2, 4.1], [230.0] * 3,
                             sum(c * 230.0 for c in (19.9, 8.2, 4.1)) / 1000.0, 0.0)
