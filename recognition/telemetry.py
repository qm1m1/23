"""Validated, short-lived aircraft telemetry shared with inference workers."""

import math
import threading
import time


def _number(payload, name, minimum=None, maximum=None, required=False):
    value = payload.get(name)
    if value in (None, ""):
        if required:
            raise ValueError(f"{name} is required")
        return None
    value = float(value)
    if not math.isfinite(value):
        raise ValueError(f"{name} must be finite")
    if minimum is not None and value < minimum:
        raise ValueError(f"{name} is below minimum")
    if maximum is not None and value > maximum:
        raise ValueError(f"{name} is above maximum")
    return value


class TelemetryStore:
    def __init__(self):
        self._lock = threading.Lock()
        self._by_device = {}

    def update(self, device_id, payload):
        telemetry = {
            "latitude": _number(payload, "latitude", -90, 90, required=True),
            "longitude": _number(payload, "longitude", -180, 180, required=True),
            "relative_altitude_m": _number(payload, "relative_altitude_m", -1000, 20000),
            "altitude_asl_m": _number(payload, "altitude_asl_m", -1000, 20000),
            "speed_mps": _number(payload, "speed_mps", 0, 200),
            "heading_deg": _number(payload, "heading_deg", 0, 360),
            "satellites": _number(payload, "satellites", 0, 100),
            "battery_percent": _number(payload, "battery_percent", 0, 100),
            "flight_mode": str(payload.get("flight_mode") or "")[:80],
            "device_id": str(device_id),
            "received_epoch_ms": round(time.time() * 1000),
        }
        with self._lock:
            self._by_device[str(device_id)] = telemetry
        return dict(telemetry)

    def latest(self, max_age_seconds=15):
        cutoff = round((time.time() - max_age_seconds) * 1000)
        with self._lock:
            candidates = [item for item in self._by_device.values() if item["received_epoch_ms"] >= cutoff]
            if not candidates:
                return None
            return dict(max(candidates, key=lambda item: item["received_epoch_ms"]))


def format_telemetry(telemetry):
    if not telemetry:
        return ""
    parts = [f"经纬度 {telemetry['latitude']:.6f}, {telemetry['longitude']:.6f}"]
    labels = (
        ("relative_altitude_m", "相对起飞点高度", "m", 1),
        ("altitude_asl_m", "海拔", "m", 1),
        ("speed_mps", "地速", "m/s", 1),
        ("heading_deg", "航向", "°", 0),
        ("satellites", "卫星数", "", 0),
        ("battery_percent", "电量", "%", 0),
    )
    for key, label, unit, precision in labels:
        value = telemetry.get(key)
        if value is not None:
            parts.append(f"{label} {value:.{precision}f}{unit}")
    if telemetry.get("flight_mode"):
        parts.append(f"飞行模式 {telemetry['flight_mode']}")
    return "，".join(parts)


telemetry_store = TelemetryStore()
