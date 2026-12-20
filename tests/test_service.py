"""
The Service: reporting the meter to the charger, and the dashboard snapshot.

The add-on never commands a current - the charger balances its own load
against the meter we report. `snapshot()` runs on every web UI poll,
concurrently with the meter loop, so it must be a pure read.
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
                                         json={"values": {"main_fuse": 20}})
            assert response.status == 200
            assert (await response.json())["persisted"] is True
            assert svc.opts.main_fuse == 20
            assert saved == [{"main_fuse": 20}]

            # Removed options are not settable any more.
            response = await client.post("/api/settings", headers=headers,
                                         json={"values": {"meter_only_beta": True,
                                                          "max_charge_current": 6}})
            assert response.status == 200
            assert saved[-1] == {}

    asyncio.run(exercise())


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


def test_confirmed_quiet_phase_is_usable_not_stale(tmp_path, monkeypatch):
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


def test_a_snapshot_before_the_first_report_does_not_fail(tmp_path, monkeypatch):
    snap = service(tmp_path, monkeypatch).snapshot()
    assert snap["meter"]["sent"] is None
    assert snap["chargers"][0]["setpoint"] is None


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



# ---------- reporting the meter ----------

def _wired(tmp_path, monkeypatch):
    """A service with one bound charger and a live three-phase meter."""
    from app.protocol import Topics

    svc = service(tmp_path, monkeypatch)
    client = svc.clients[0]
    client.dry_run = False
    client.connected.set()
    client.topics = Topics("TEST0001", "TEST0002")
    svc.opts.current_entities = ["a", "b", "c"]
    svc.hass.connected = True
    for eid, amps in zip("abc", [19.9, 8.2, 4.1]):
        svc.hass.values[eid] = amps
        svc.hass.raw[eid] = str(amps)
        svc.hass.updated_at[eid] = 100.0
    return svc, client


def test_the_real_meter_reading_is_reported_and_no_setpoint_ever(tmp_path, monkeypatch):
    # Field, 2026-12-20: every attempt to steer the charger fought its own
    # balancing and stopped the car. Fed the real meter it charged steadily,
    # including its own draw - so that is exactly what is reported.
    svc, client = _wired(tmp_path, monkeypatch)
    client.state.current = [11.3, 11.3, 11.2]
    client.state.updated_at = __import__("time").time()
    reported, written = [], []
    monkeypatch.setattr(client, "publish_meter_data", lambda *args: reported.append(args))
    monkeypatch.setattr(client._c, "publish", lambda *args, **kwargs: written.append(args))

    svc.meter_step(10, 100)
    svc.meter_step(11, 101)              # the meter interval still applies
    assert reported == [([19.9, 8.2, 4.1], [230.0] * 3,
                         sum(c * 230.0 for c in (19.9, 8.2, 4.1)) / 1000.0, 0.0)]

    client._publish(client.topics.control_current, b"16")
    assert not written, "the control topic is never written"


def test_measured_voltage_and_power_are_used_when_configured(tmp_path, monkeypatch):
    svc, client = _wired(tmp_path, monkeypatch)
    svc.opts.voltage_entities = ["x", "y", "z"]
    svc.opts.power_in_entity, svc.opts.power_out_entity = "p", "q"
    for eid, value in zip("xyzpq", [229.4, 230.1, 231.2, 5100, 0.25]):
        svc.hass.values[eid] = value
        svc.hass.raw[eid] = str(value)
        svc.hass.updated_at[eid] = 100.0
    svc.hass.units = {"p": "W", "q": "kW"}
    reported = []
    monkeypatch.setattr(client, "publish_meter_data", lambda *args: reported.append(args))
    svc.meter_step(10, 100)
    assert reported == [([19.9, 8.2, 4.1], [229.4, 230.1, 231.2], 5.1, 0.25)]


def test_a_stale_meter_is_not_reported(tmp_path, monkeypatch):
    # Better the charger falls back to its own safe behaviour than balances
    # against a number that is no longer true.
    svc, client = _wired(tmp_path, monkeypatch)
    reported = []
    monkeypatch.setattr(client, "publish_meter_data", lambda *args: reported.append(args))
    svc.meter_step(10, 100 + svc.opts.stale_timeout + 1)
    assert reported == []
    assert "L1" in svc.meter_problem
    assert any("Not reporting" in line for line in svc.activity.lines())

    svc.opts.power_in_entity = "p"         # configured but never seen
    svc.meter_step(20, 100)
    assert reported == [] and "power" in svc.meter_problem


def test_the_chargers_own_limit_is_shown_not_countered(tmp_path, monkeypatch):
    svc, client = _wired(tmp_path, monkeypatch)
    sent = []
    monkeypatch.setattr(client._c, "publish", lambda *args, **kwargs: sent.append(args))
    client._heard_setpoint(11, retained=False)
    client._heard_setpoint(11, retained=False)
    client._heard_setpoint(0, retained=False)
    assert sent == []
    lines = [line.split("Garage: ")[1] for line in client.activity.lines()]
    assert lines == ["Charger limit: 11 A", "Charger limit: 0 A (was 11 A)"]
    snap = svc.snapshot()
    assert snap["chargers"][0]["setpoint"] == 0
    assert snap["charger_limit"] == 0

    # The charger only answers our meter data. Once reporting stops its last
    # answer is no longer a decision, and must not be shown as one.
    client.state.setpoint_at -= svc.opts.stale_timeout + 1
    snap = svc.snapshot()
    assert snap["chargers"][0]["setpoint"] is None
    assert snap["charger_limit"] is None


def test_nothing_counts_as_reported_in_dry_run(tmp_path, monkeypatch):
    svc, client = _wired(tmp_path, monkeypatch)
    client.dry_run = True
    monkeypatch.setattr(client, "publish_meter_data", lambda *args: None)
    svc.meter_step(10, 100)
    assert svc.snapshot()["meter"]["sent"] is None
    client.dry_run = False
    svc.meter_step(30, 100)
    assert svc.snapshot()["meter"]["sent"] == [19.9, 8.2, 4.1]


def test_snapshot_splits_the_meter_into_house_and_car(tmp_path, monkeypatch):
    import time
    svc, client = _wired(tmp_path, monkeypatch)
    client.state.current = [11.3, 11.3, 11.2]
    client.state.phase_rotation = "STR"   # charger phase 1 is meter L2
    client.state.updated_at = time.time()
    svc.last_house = [19.9, 8.2, 4.1]
    meter = svc.snapshot()["meter"]
    assert meter["cars"] == [11.2, 11.3, 11.3]
    assert [round(v, 1) for v in meter["house"]] == [8.7, 0.0, 0.0]


def test_meter_mirror_is_staggered(monkeypatch):
    from types import SimpleNamespace
    from app import ctek
    from app.protocol import Topics

    client = ctek.CtekClient("localhost", dry_run=False)
    client.topics = Topics("TEST0001", "TEST0002")
    client.connected.set()
    sent, pending = [], []

    def schedule(delay, callback, *args):
        assert delay == 1.0
        pending.append(lambda: callback(*args))
        return SimpleNamespace(cancel=lambda: None)

    loop = SimpleNamespace(call_later=schedule)
    monkeypatch.setattr(ctek, "asyncio", SimpleNamespace(get_running_loop=lambda: loop))
    monkeypatch.setattr(client, "_publish", lambda topic, payload: sent.append(topic))
    primary, mirror = client.topics.meter_data_topics
    client.publish_meter_data([5.4] * 3, [230.0] * 3, 3.7)
    assert sent == [primary]
    pending[-1]()
    assert sent == [primary, mirror]

def test_charge_enable_off_reports_the_main_fuse_so_the_charger_pauses(tmp_path, monkeypatch):
    svc, client = _wired(tmp_path, monkeypatch)
    svc.opts.main_fuse = 16
    svc.opts.charge_enable_entity = "input_boolean.cheap"
    svc.hass.raw["input_boolean.cheap"] = "off"
    reported, written = [], []
    monkeypatch.setattr(client, "publish_meter_data", lambda *args: reported.append(args[0]))
    monkeypatch.setattr(client._c, "publish", lambda *args, **kwargs: written.append(args))

    svc.meter_step(10, 100)
    # A real reading above the fuse is never lowered.
    assert reported == [[19.9, 16.0, 16.0]]
    assert svc.snapshot()["charging_permitted"] is False
    assert written == [], "still no setpoint: the charger pauses itself"

    # Turning it on reports the real meter at once, not at the next interval.
    svc.hass.raw["input_boolean.cheap"] = "on"
    svc.meter_step(11, 101)
    assert reported[-1] == [19.9, 8.2, 4.1]


def test_charge_enable_holds_the_charger_even_without_a_meter(tmp_path, monkeypatch):
    # The full-house reading can only make the charger back off, so it is
    # sent even when the real meter is stale.
    svc, client = _wired(tmp_path, monkeypatch)
    svc.opts.main_fuse = 20
    svc.opts.charge_enable_entity = "switch.charge"
    svc.hass.raw["switch.charge"] = "off"
    reported = []
    monkeypatch.setattr(client, "publish_meter_data", lambda *args: reported.append(args[0]))
    svc.meter_step(10, 100 + svc.opts.stale_timeout + 1)
    assert reported == [[20.0, 20.0, 20.0]]


def test_an_unavailable_gate_allows_charging(tmp_path, monkeypatch):
    svc, client = _wired(tmp_path, monkeypatch)
    svc.opts.charge_enable_entity = "input_boolean.cheap"
    svc.hass.raw["input_boolean.cheap"] = "unavailable"
    reported = []
    monkeypatch.setattr(client, "publish_meter_data", lambda *args: reported.append(args[0]))
    svc.meter_step(10, 100)
    assert reported == [[19.9, 8.2, 4.1]]