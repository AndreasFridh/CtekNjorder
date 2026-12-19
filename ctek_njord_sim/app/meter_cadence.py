"""Estimate the meter reporting cadence for the dashboard."""
from __future__ import annotations

import statistics
from collections import deque

class MeterCadence:
    """
    How often the meter actually reports, measured rather than configured.

    Home Assistant only sends an event when a value changes, so intervals
    between arrivals are an upper bound on the meter's period, never a lower
    one. The median of recent gaps is therefore a fair estimate while anything
    is moving, and a steady house simply keeps the last estimate. Cadence is diagnostic
    only; it does not delay charging decisions.
    """

    DEFAULT = 10.0        # a P1 meter's usual period, until we have measured
    MIN = 1.0
    MAX = 120.0

    def __init__(self, samples: int = 20):
        self._gaps: deque[float] = deque(maxlen=samples)
        self._last: float | None = None

    def observe(self, arrived: float) -> None:
        if self._last is not None:
            gap = arrived - self._last
            # Ignore duplicates and absurd gaps; a reconnection can leave a
            # minutes-long hole that says nothing about the meter's rate.
            if self.MIN <= gap <= self.MAX:
                self._gaps.append(gap)
        self._last = arrived

    @property
    def period(self) -> float:
        if not self._gaps:
            return self.DEFAULT
        return statistics.median(self._gaps)

    @property
    def measured(self) -> bool:
        return len(self._gaps) >= 3

    def as_dict(self) -> dict:
        return {
            "period": round(self.period, 1),
            "measured": self.measured,
            "samples": len(self._gaps),
        }
