"""Bounded diagnostics for messages received by the charger connection."""
from __future__ import annotations

import base64
from collections import OrderedDict, deque
from datetime import datetime, timezone
from threading import Lock

class MqttMonitor:
    MAX_TOPICS = 256
    MAX_CHANGES = 120
    MAX_PAYLOAD = 4096

    def __init__(self):
        self._lock = Lock()
        self._latest: OrderedDict[str, dict] = OrderedDict()
        self._changes: deque[dict] = deque(maxlen=self.MAX_CHANGES)

    def record(self, msg) -> None:
        data = msg.payload[:self.MAX_PAYLOAD]
        try:
            payload, encoding = data.decode("utf-8"), "UTF-8"
        except UnicodeDecodeError:
            payload, encoding = base64.b64encode(data).decode("ascii"), "base64"
        row = {
            "topic": msg.topic,
            "ts": datetime.now(timezone.utc).isoformat(timespec="milliseconds"),
            "payload": payload,
            "encoding": encoding,
            "bytes": len(msg.payload),
            "truncated": len(msg.payload) > len(data),
            "retained": bool(msg.retain),
            "qos": msg.qos,
        }
        with self._lock:
            previous = self._latest.get(msg.topic)
            if previous is None or any(previous[k] != row[k] for k in
                                       ("payload", "encoding", "bytes")):
                self._changes.append(row)
            self._latest[msg.topic] = row
            self._latest.move_to_end(msg.topic)
            if len(self._latest) > self.MAX_TOPICS:
                self._latest.popitem(last=False)

    def snapshot(self) -> dict:
        with self._lock:
            return {"topics": list(self._latest.values()),
                    "changes": list(self._changes)}
