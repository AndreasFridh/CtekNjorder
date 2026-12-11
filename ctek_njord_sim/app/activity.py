"""A short, process-local charging trace shared by the MQTT and control threads."""
from collections import deque
from datetime import datetime, timezone
from threading import Lock


class ChargingActivity:
    def __init__(self) -> None:
        self._lock = Lock()
        self._lines: deque[str] = deque(maxlen=200)

    def add(self, source: str, message: str) -> None:
        with self._lock:
            now = datetime.now(timezone.utc).isoformat(timespec="milliseconds")
            self._lines.append(f"{now}  {source[:80]}: {message[:240]}")

    def lines(self) -> list[str]:
        with self._lock:
            return list(self._lines)
