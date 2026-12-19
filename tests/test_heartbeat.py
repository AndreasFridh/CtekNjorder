"""
Which setpoints get sent again, and spotting a second controller.

Re-sending 0 A to a paused charger was heard as the car starting and stopping
every heartbeat while charging was not allowed.
"""
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ctek_njord_sim"))

from app.protocol import (  # noqa: E402
    PAUSE_BREACH, PAUSE_RESEND_EVERY, meter_for_hold, resend_needed,
)


def test_a_blocked_charger_is_shown_an_overloaded_house():
    # The charger answers every meterdata with its own setpoint; a real
    # reading made it answer 6/16 A, we re-sent 0, and each 0 restarted its
    # pause. An overloaded reading makes it answer 0 as well.
    out = meter_for_hold([2.0, 3.0, 1.0])
    assert all(c >= 100.0 for c in out)


def test_the_hold_reading_never_understates_the_house():
    assert meter_for_hold([150.0, 0.0, 120.0]) == [150.0, 100.0, 120.0]


def test_an_idle_pause_is_never_repeated():
    # The field report: every repeated 0 was followed by State 3, 4, then 2 -
    # the car starting and stopping on each heartbeat. Idle draw while a car
    # wakes was 0.3-1.1 A, which must not count as charging.
    for drawn in (0.0, 0.5, 1.1):
        assert not resend_needed(0, drawn, since_sent=60.0, heartbeat=True)


def test_activity_distinguishes_pause_echo_from_foreign_override(monkeypatch):
    from app.ctek import CtekClient
    from app.protocol import Topics

    client = CtekClient("localhost", name="Garage", dry_run=False)
    client.topics = Topics("TEST0001", "TEST0002")
    monkeypatch.setattr(client, "_publish", lambda *args: None)
    client.publish_setpoint(0)
    client._heard_command(0)  # our broker echo, not a second request
    client._heard_command(16)
    assert [line.split("Garage: ")[1] for line in client.activity.lines()] == [
        "Requesting 0 A", "Observed foreign setpoint: 16 A",
        "Reasserting 0 A over foreign 16 A",
    ]


def test_repeat_foreign_minimum_is_quiet_but_every_due_override_is_sent(monkeypatch):
    from types import SimpleNamespace
    from app import ctek
    from app.protocol import Topics

    client = ctek.CtekClient("localhost", dry_run=False)
    client.topics = Topics("TEST0001", "TEST0002")
    clock = [100.0]
    sent = []
    monkeypatch.setattr(ctek, "time", SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(client, "_publish", lambda *args: sent.append(args))
    client.publish_setpoint(0)
    for value in (6, "6", 6, 7):
        clock[0] += 10
        client._heard_command(value)
    assert len(sent) == 5
    lines = client.activity.lines()
    assert sum("Observed foreign setpoint: 6 A" in line for line in lines) == 1
    assert sum("Reasserting 0 A over foreign 6 A" in line for line in lines) == 1
    assert any("Observed foreign setpoint: 7 A" in line for line in lines)


def test_client_counters_a_stop_only_inside_the_trusted_window(monkeypatch):
    from types import SimpleNamespace
    from app import ctek
    from app.protocol import Topics

    client = ctek.CtekClient("localhost", dry_run=False)
    client.topics = Topics("TEST0001", "TEST0002")
    clock = [100.0]
    sent = []
    monkeypatch.setattr(ctek, "time", SimpleNamespace(time=lambda: clock[0]))
    monkeypatch.setattr(client, "_publish", lambda topic, payload: sent.append(payload))
    client.publish_setpoint(10)
    clock[0] += 5
    client._heard_command(0)
    assert sent == [b"10"], "no trusted window: a stop must stand"
    client.override_lower_until = clock[0] + 3
    clock[0] += 5
    client._heard_command(6)
    assert sent == [b"10"], "the window expired"
    client.override_lower_until = clock[0] + 3
    client._heard_command(0)
    assert sent == [b"10", b"10"]


def test_reconnect_restores_pause_before_announcing_and_counters_fallback(monkeypatch):
    from app.ctek import CtekClient

    client = CtekClient("localhost", charger_serial="TEST0001", dry_run=False)
    events = []
    monkeypatch.setattr(client._c, "subscribe", lambda *args, **kwargs: None)
    monkeypatch.setattr(client, "_publish", lambda topic, payload: events.append(topic))
    monkeypatch.setattr(client, "announce", lambda: events.append("announce"))
    client._on_connect(client._c, None, None, 0)
    topic = client.topics.control_current
    client.publish_setpoint(0)
    client._heard_command(6)
    events.clear()
    client._on_disconnect(client._c, None, None, 0)
    client._on_connect(client._c, None, None, 0)
    assert events == [topic, "announce"]
    client._heard_command(6)
    assert events == [topic, "announce", topic]


def test_meter_mirror_is_staggered_and_canceled_on_pause(monkeypatch):
    from types import SimpleNamespace
    from app import ctek
    from app.protocol import Topics

    client = ctek.CtekClient("localhost", dry_run=False)
    client.topics = Topics("TEST0001", "TEST0002")
    client.connected.set()
    sent = []
    pending = []

    class Timer:
        canceled = False

        def cancel(self):
            self.canceled = True

    def schedule(delay, callback, *args):
        assert delay == 1.0
        timer = Timer()
        pending.append((timer, lambda: callback(*args)))
        return timer

    loop = SimpleNamespace(call_later=schedule)
    monkeypatch.setattr(ctek, "asyncio", SimpleNamespace(get_running_loop=lambda: loop))
    monkeypatch.setattr(client, "_publish", lambda topic, payload: sent.append(topic))
    primary, mirror = client.topics.meter_data_topics
    client.publish_meter_data([5.4] * 3, [230.0] * 3, 3.7)
    assert sent == [primary]
    pending[-1][1]()
    assert sent == [primary, mirror]

    client.publish_meter_data([5.4] * 3, [230.0] * 3, 3.7)
    client.publish_setpoint(0)
    assert pending[-1][0].canceled
    assert sent[-2:] == [primary, client.topics.control_current]


def test_a_pause_the_car_charges_through_is_sent_again():
    assert resend_needed(0, PAUSE_BREACH, since_sent=PAUSE_RESEND_EVERY,
                         heartbeat=False), "must not wait for the heartbeat"
    assert resend_needed(0, 16.0, since_sent=60.0, heartbeat=False)


def test_a_breached_pause_is_not_sent_every_tick():
    assert not resend_needed(0, 16.0, since_sent=PAUSE_RESEND_EVERY - 1,
                             heartbeat=True)


def test_a_charging_setpoint_is_refreshed_on_the_heartbeat_only():
    # The charger's behaviour on controller silence is unknown, so a current
    # it is using keeps being refreshed exactly as before.
    assert resend_needed(10, 10.0, since_sent=15.0, heartbeat=True)
    assert resend_needed(6, 0.0, since_sent=15.0, heartbeat=True)
    assert not resend_needed(10, 10.0, since_sent=3.0, heartbeat=False)


# ---------- a second controller on the same charger ----------

from app.protocol import ForeignCommands  # noqa: E402


def test_our_own_echo_is_not_foreign():
    f = ForeignCommands()
    f.sent(100.0, 0)
    assert not f.seen(100.2, 0)
    assert f.last_value is None


def test_a_value_we_did_not_send_is_foreign():
    # The field report: we sent 0, and 16 kept arriving from the Nanogrid Air.
    f = ForeignCommands()
    f.sent(100.0, 0)
    assert not f.seen(100.1, 0)
    assert f.seen(102.0, 16)
    assert f.last_value == 16


def test_each_send_accounts_for_only_one_echo():
    # Both controllers saying 0 is harmless, but a second 0 we never sent is
    # still someone else's.
    f = ForeignCommands()
    f.sent(100.0, 0)
    assert not f.seen(100.1, 0)
    assert f.seen(101.0, 0)


def test_an_old_send_does_not_excuse_a_later_value():
    f = ForeignCommands()
    f.sent(100.0, 16)
    assert f.seen(100.0 + ForeignCommands.ECHO_WINDOW + 1, 16)


def test_garbage_on_the_topic_is_ignored():
    f = ForeignCommands()
    assert not f.seen(1.0, {"not": "a setpoint"})


# ---------- the charger's own setpoints, answering our meter data ----------

from app.protocol import REASSERT_EVERY, should_reassert  # noqa: E402


def test_a_higher_foreign_setpoint_is_countered_at_once():
    # Field log: our 0 A pause overridden by 6 A / 16 A every ten seconds.
    assert should_reassert(0, 16, since_last=10.0)
    assert should_reassert(0, "6", since_last=10.0)
    assert should_reassert(7, 16, since_last=10.0)


def test_a_lower_foreign_setpoint_is_left_alone_without_a_trusted_allowance():
    assert not should_reassert(16, 6, since_last=10.0)
    assert not should_reassert(7, 7, since_last=10.0)


def test_the_chargers_own_stop_is_countered_only_with_a_trusted_allowance():
    # Field log 2026-12-19: the charger answered our meterdata with 0 A
    # while we offered 10 A with ample headroom, and the car never charged.
    assert should_reassert(10, 0, since_last=10.0, override_lower=True)
    assert should_reassert(10, 6, since_last=10.0, override_lower=True)
    assert not should_reassert(0, 0, since_last=10.0, override_lower=True)
    assert not should_reassert(10, 0, since_last=REASSERT_EVERY - 0.1, override_lower=True)


def test_countering_is_rate_limited():
    assert not should_reassert(0, 16, since_last=REASSERT_EVERY - 0.1)


def test_nothing_is_countered_before_we_have_said_anything():
    assert not should_reassert(None, 16, since_last=100.0)
    assert not should_reassert(0, {"junk": 1}, since_last=100.0)
