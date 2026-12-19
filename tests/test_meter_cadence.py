"""Observed meter cadence for the dashboard."""
import os
import sys

import pytest

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "ctek_njord_sim"))

from app.meter_cadence import MeterCadence  # noqa: E402


def test_the_reporting_period_is_measured():
    c = MeterCadence()
    for i in range(10):
        c.observe(i * 10.0)
    assert c.period == pytest.approx(10.0)
    assert c.measured


def test_an_unmeasured_meter_assumes_a_typical_p1():
    c = MeterCadence()
    assert c.period == c.DEFAULT
    assert not c.measured


def test_a_reconnection_gap_is_not_mistaken_for_the_meter_rate():
    """Minutes of silence after a dropout says nothing about how fast it reports."""
    c = MeterCadence()
    for i in range(6):
        c.observe(i * 10.0)
    c.observe(600.0)                    # ten minutes later
    assert c.period == pytest.approx(10.0)
