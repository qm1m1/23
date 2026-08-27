"""In-process presence registry shared by companion WebSocket consumers."""

import threading
import time


class DevicePresenceRegistry:
    def __init__(self):
        self._lock = threading.Lock()
        self._devices = {}

    def online(self, device_id, payload):
        with self._lock:
            self._devices[str(device_id)] = {
                **payload,
                "device_id": str(device_id),
                "online": True,
                "last_seen_epoch_ms": round(time.time() * 1000),
            }

    def heartbeat(self, device_id, latency_ms=None):
        with self._lock:
            device = self._devices.get(str(device_id))
            if not device:
                return
            device["last_seen_epoch_ms"] = round(time.time() * 1000)
            if latency_ms is not None:
                device["latency_ms"] = max(0, round(float(latency_ms)))

    def offline(self, device_id):
        with self._lock:
            device = self._devices.get(str(device_id))
            if device:
                device["online"] = False
                device["last_seen_epoch_ms"] = round(time.time() * 1000)

    def update(self, device_id, **fields):
        with self._lock:
            device = self._devices.get(str(device_id))
            if device:
                device.update(fields)
                device["last_seen_epoch_ms"] = round(time.time() * 1000)

    def snapshot(self):
        now_ms = round(time.time() * 1000)
        with self._lock:
            result = []
            for device in self._devices.values():
                item = dict(device)
                if now_ms - item["last_seen_epoch_ms"] > 10000:
                    item["online"] = False
                result.append(item)
            return sorted(result, key=lambda item: (not item["online"], item["name"]))


device_presence = DevicePresenceRegistry()
