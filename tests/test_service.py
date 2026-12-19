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
        assert svc._meter_draw(client, state, svc._meter_samples()) == [3, 4, 0]
    svc.opts.meter_lag = 20
    assert svc._meter_draw(client, state, svc._meter_samples()) == [0, 1, 0]


def test_minimum_offer_with_delayed_meter_and_restart_hold(tmp_path, monkeypatch):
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
    sent = []
    client.publish_setpoint = sent.append
    mirrored = []
    client.publish_meter_data = lambda current, *_: mirrored.append((sent[-1], current))
    clock = [1000.0]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    client.state.updated_at = time.time()
    observed = []

    class Done(Exception):
        pass

    async def tick(_):
        if sent:
            observed.append((svc.allocation[client.id], svc.alloc_reason))
        t = int(clock[0] - 1000)
        if t > 150:
            raise Done
        clock[0] += 1
        draw = svc.allocation[client.id]
        client.state.current = [draw] * 3
        client.state.history.append((clock[0], client.state.current))
        delayed = client.state.current_at(clock[0] - 10)[0]
        for eid, load in zip(svc.opts.current_entities, [7.4, 10.1 if t == 25 else 9.5, 7.9]):
            svc.hass.values[eid] = load + delayed
            svc.hass.raw[eid] = str(load + delayed)
            if eid != "b" or not 80 <= t < 120:
                svc.hass.updated_at[eid] = clock[0]

    loop = SimpleNamespace(time=lambda: clock[0])
    monkeypatch.setattr(main, "asyncio", SimpleNamespace(sleep=tick, get_running_loop=lambda: loop))
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    assert all(a == 6 for a, _ in observed[:25])
    assert all(a == 0 for a, _ in observed[25:115])
    assert 'restart hold' in observed[100][1]
    assert all(a == 0 and 'meter feedback' in reason for a, reason in observed[115:120])
    assert all(a == 6 for a, _ in observed[120:])
    assert set(sent) == {0, 6}
    assert any(offer == 0 for offer, _ in mirrored)
    assert any(offer == 6 for offer, _ in mirrored)
    assert all((min(current) >= 100) == (offer == 0) for offer, current in mirrored)


def test_minimum_does_not_wait_for_the_next_paced_regulator_step(tmp_path, monkeypatch):
    import asyncio
    from types import SimpleNamespace
    from app import main

    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.connected = True
    svc.hass.entity_ids = svc.opts.current_entities
    client = svc.clients[0]
    client.connected.set()
    client.topics = object()
    sent = []
    client.publish_setpoint = sent.append
    client.publish_meter_data = lambda *args: None
    clock = [1000.0]
    monkeypatch.setattr(main, "time", SimpleNamespace(time=lambda: clock[0]))
    # A step just ran with too much house load. Recent quiet-phase gaps pace
    # the next correction, but must not delay recognizing the legal minimum.
    svc.regulator.aligned_step(clock[0], [12.0] * 3, 16, [0.0] * 3, 16, 6)
    svc.regulator.note_reading(880.0)
    svc.regulator.note_reading(1000.0)

    class Done(Exception):
        pass

    async def tick(_):
        clock[0] += 1
        if clock[0] > 1045:
            raise Done
        if clock[0] % 10 == 1:
            newest = 9.5 if clock[0] > 1001 else 11.0
            for eid in svc.opts.current_entities:
                svc.hass.values[eid] = newest
                svc.hass.raw[eid] = str(newest)
                svc.hass.updated_at[eid] = clock[0]
        if clock[0] <= 1041:
            assert 6 not in sent

    loop = SimpleNamespace(time=lambda: clock[0])
    monkeypatch.setattr(main, "asyncio", SimpleNamespace(sleep=tick, get_running_loop=lambda: loop))
    try:
        asyncio.run(svc.control_loop())
    except Done:
        pass
    assert sent[-1] == 6


def test_card_headroom_uses_latest_load_not_old_regulator_spare(tmp_path, monkeypatch):
    svc = service(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.safety_margin = 0
    svc.hass.connected = True
    svc.regulator.spare = [10] * 3
    svc.last_baseline = [0.7, 10.6, 0.2]
    assert svc.snapshot()["chargers"][0]["available"] == 0
    svc.last_baseline[1] = 9.5
    assert svc.snapshot()["chargers"][0]["available"] == 6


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
