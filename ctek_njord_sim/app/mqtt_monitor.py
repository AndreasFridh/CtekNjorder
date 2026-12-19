"""Bounded, read-only diagnostics on a separate broker connection."""
from __future__ import annotations

import base64
import uuid
from collections import OrderedDict, deque
from datetime import datetime, timezone
from threading import Lock

import paho.mqtt.client as mqtt


class MqttMonitor:
    MAX_TOPICS = 256
    MAX_CHANGES = 120
    MAX_PAYLOAD = 4096

    def __init__(self, host: str, port: int, username: str, password: str):
        self.host, self.port = host, port
        self._lock = Lock()
        self._status = "Connecting"
        self._latest: OrderedDict[str, dict] = OrderedDict()
        self._changes: deque[dict] = deque(maxlen=self.MAX_CHANGES)
        self._client = mqtt.Client(mqtt.CallbackAPIVersion.VERSION2,
                                   client_id=f"ctek-monitor-{uuid.uuid4().hex[:8]}")
        if username:
            self._client.username_pw_set(username, password)
        self._client.on_connect = self._on_connect
        self._client.on_subscribe = self._on_subscribe
        self._client.on_disconnect = self._on_disconnect
        self._client.on_message = self._on_message
        self._client.reconnect_delay_set(min_delay=1, max_delay=30)

    def start(self) -> None:
        self._client.connect_async(self.host, self.port, keepalive=30)
        self._client.loop_start()

    def stop(self) -> None:
        self._client.disconnect()
        self._client.loop_stop()

    def _set_status(self, status: str) -> None:
        with self._lock:
            self._status = status

    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code != 0:
            self._set_status(f"Broker refused connection: {reason_code}")
            return
        self._set_status("Subscribing")
        # MQTT wildcards outside $SYS do not include $SYS topics.
        result, _ = client.subscribe([("#", 0), ("$SYS/#", 0)])
        if result != mqtt.MQTT_ERR_SUCCESS:
            self._set_status("Could not subscribe")

    def _on_subscribe(self, client, userdata, mid, reason_codes, properties):
        rejected = sum(code.is_failure for code in reason_codes)
        self._set_status({0: "Live", 1: "Live (one subscription denied)",
                          2: "Broker denied both subscriptions"}.get(rejected, "Subscription denied"))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self._set_status("Disconnected; showing last seen data")

    def _on_message(self, client, userdata, msg):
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
            return {"status": self._status, "topics": list(self._latest.values()),
                    "changes": list(self._changes)}
