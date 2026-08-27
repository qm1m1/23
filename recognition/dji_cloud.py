# -*- coding: utf-8 -*-
"""DJI Pilot 2 Cloud API MQTT adapter.

Pilot 2 remains the flight and streaming application.  This module:

* subscribes to aircraft OSD and gateway state topics,
* discovers the remote-controller ``gateway_sn`` and a usable ``video_id``,
* publishes ``live_start_push`` / ``live_stop_push`` service commands so the
  browser can write the local MediaMTX RTMP URL into Pilot 2 in one click.
"""

import json
import logging
import math
import os
import threading
import time
import uuid
from urllib.parse import urlparse

from asgiref.sync import async_to_sync
from channels.layers import get_channel_layer

from common.dji_cloud_config import get_dji_cloud_setting
from recognition.device_presence import device_presence
from recognition.telemetry import telemetry_store

logger = logging.getLogger(__name__)

_start_lock = threading.Lock()
_state_lock = threading.Lock()
_pending_lock = threading.Lock()
_auto_live_lock = threading.Lock()
_diagnostic_lock = threading.Lock()
_mqtt_client = None
_mqtt_connected = threading.Event()
_pending_commands = {}
_pilot_diagnostics = []
_auto_live_state = {
    "enabled": False,
    # Set only once DJI Pilot 2 confirms the push command.  The browser uses
    # this instead of guessing from a button click, then opens the player.
    "playback_ready": False,
    "stream_url": "",
    "attempts": 0,
    "last_error": "",
    "last_result": None,
    "worker_running": False,
    "updated_epoch_ms": 0,
}
_cloud_state = {
    "gateway_sn": "",
    "aircraft_sn": "",
    "video_id": "",
    "live_capacity": [],
    "live_status": [],
    "last_message_epoch_ms": 0,
}


def _sanitize_diagnostic_payload(event, payload):
    secret_keys = {"app_key", "app_license", "password", "token", "api_token", "authorization"}

    def sanitize(value):
        if isinstance(value, dict):
            return {
                key: "***" if str(key).lower() in secret_keys else sanitize(item)
                for key, item in value.items()
            }
        if isinstance(value, list):
            return [sanitize(item) for item in value]
        if isinstance(value, str) and value.strip().startswith(("{", "[")):
            try:
                parsed = json.loads(value)
            except (TypeError, json.JSONDecodeError):
                return value
            return json.dumps(sanitize(parsed), ensure_ascii=False)
        return value

    sanitized = sanitize(payload)
    if event == "platformVerifyLicense" and isinstance(sanitized, dict) and isinstance(sanitized.get("args"), list):
        sanitized = dict(sanitized)
        sanitized["args"] = ["***" for _ in sanitized["args"]]
    return sanitized


def record_pilot_diagnostic(event, payload=None, remote_addr=""):
    event = str(event or "")[:80]
    item = {
        "event": event,
        "payload": _sanitize_diagnostic_payload(
            event,
            payload if isinstance(payload, (dict, list, str, int, float, bool, type(None))) else str(payload),
        ),
        "remote_addr": str(remote_addr or "")[:80],
        "epoch_ms": round(time.time() * 1000),
    }
    with _diagnostic_lock:
        _pilot_diagnostics.append(item)
        del _pilot_diagnostics[:-80]
    logger.info("DJI Pilot H5 diagnostic: %s", item)


def get_pilot_diagnostics():
    with _diagnostic_lock:
        return list(_pilot_diagnostics)


def _number(value):
    try:
        result = float(value)
    except (TypeError, ValueError):
        return None
    return result if math.isfinite(result) else None


def _battery_percent(data):
    battery = data.get("battery")
    if not isinstance(battery, dict):
        return None
    direct = _number(battery.get("capacity_percent"))
    if direct is not None:
        return direct
    values = [
        _number(item.get("capacity_percent"))
        for item in battery.get("batteries", [])
        if isinstance(item, dict)
    ]
    values = [value for value in values if value is not None]
    return min(values) if values else None


def _message_payload(payload):
    if isinstance(payload, dict):
        return payload
    if isinstance(payload, bytes):
        return json.loads(payload.decode("utf-8"))
    return json.loads(payload)


def _message_gateway(message):
    gateway = str(message.get("gateway") or "").strip()
    if not gateway or gateway.lower() in {"sn", "gateway_sn", "dock_sn"}:
        return ""
    return gateway


def _topic_sn(topic, expected_suffix):
    parts = str(topic).strip("/").split("/")
    if len(parts) != 4 or parts[:2] != ["thing", "product"]:
        return ""
    if parts[3] != expected_suffix:
        return ""
    return str(parts[2])


def _update_cloud_state(**fields):
    with _state_lock:
        for key, value in fields.items():
            if value in (None, ""):
                continue
            if isinstance(value, (list, dict)):
                _cloud_state[key] = value
            else:
                _cloud_state[key] = str(value)
        _cloud_state["last_message_epoch_ms"] = round(time.time() * 1000)


def _update_auto_live_state(**fields):
    with _auto_live_lock:
        for key, value in fields.items():
            _auto_live_state[key] = value
        _auto_live_state["updated_epoch_ms"] = round(time.time() * 1000)


def _get_cloud_state(key, default=""):
    with _state_lock:
        value = _cloud_state.get(key, default)
        return value if value else default


def _iter_live_capacity(raw):
    """Flatten ``live_capacity`` into selectable DJI ``video_id`` entries."""
    if not isinstance(raw, dict):
        return []
    entries = []
    for device in raw.get("device_list") or []:
        if not isinstance(device, dict):
            continue
        sn = str(device.get("sn") or "").strip()
        if not sn:
            continue
        for camera in device.get("camera_list") or []:
            if not isinstance(camera, dict):
                continue
            camera_index = str(camera.get("camera_index") or "").strip()
            if not camera_index:
                continue
            for video in camera.get("video_list") or []:
                if not isinstance(video, dict):
                    continue
                video_index = str(video.get("video_index") or "").strip()
                if not video_index:
                    continue
                entries.append({
                    "video_id": f"{sn}/{camera_index}/{video_index}",
                    "sn": sn,
                    "camera_index": camera_index,
                    "video_index": video_index,
                    "video_type": str(video.get("video_type") or "").strip(),
                    "switchable_video_types": video.get("switchable_video_types") or [],
                })
    return entries


def _choose_default_video_id(entries):
    if not entries:
        return ""
    preferred_types = ("normal", "zoom", "wide", "thermal", "ir", "visible")
    for preferred in preferred_types:
        for entry in entries:
            if entry["video_type"].lower() == preferred:
                return entry["video_id"]
    return entries[0]["video_id"]


def normalize_pilot_osd(topic, payload):
    """Convert one ``thing/product/{aircraft_sn}/osd`` message."""
    aircraft_sn = _topic_sn(topic, "osd")
    if not aircraft_sn:
        return None
    message = _message_payload(payload)
    data = message.get("data")
    if not isinstance(data, dict):
        return None

    latitude = _number(data.get("latitude"))
    longitude = _number(data.get("longitude"))
    if latitude is None or longitude is None:
        return None

    speed = _number(data.get("horizontal_speed"))
    if speed is None:
        speed_x = _number(data.get("speed_x"))
        speed_y = _number(data.get("speed_y"))
        if speed_x is not None and speed_y is not None:
            speed = math.hypot(speed_x, speed_y)

    position = data.get("position_state") if isinstance(data.get("position_state"), dict) else {}
    heading = _number(data.get("attitude_head"))
    if heading is not None:
        heading %= 360
    mode = data.get("mode_code")

    return {
        "aircraft_sn": aircraft_sn,
        "gateway_sn": _message_gateway(message),
        "latitude": latitude,
        "longitude": longitude,
        "relative_altitude_m": _number(data.get("height")),
        "altitude_asl_m": _number(data.get("elevation")),
        "speed_mps": speed,
        "heading_deg": heading,
        "satellites": _number(position.get("gps_number") or data.get("gps_number")),
        "battery_percent": _battery_percent(data),
        "flight_mode": "" if mode is None else str(mode),
    }


def ingest_pilot_message(topic, payload):
    normalized = normalize_pilot_osd(topic, payload)
    if not normalized:
        return None
    device_sn = normalized.pop("aircraft_sn")
    gateway_sn = normalized.pop("gateway_sn", "")
    device_id = f"dji-cloud:{device_sn}"

    _update_cloud_state(
        aircraft_sn=device_sn,
        gateway_sn=gateway_sn,
    )

    telemetry = telemetry_store.update(device_id, normalized)
    device_presence.online(device_id, {
        "name": "DJI Pilot 2 飞行器",
        "controller_model": "DJI RC Pro Enterprise",
        "platform": "DJI Cloud API",
        "ip": "MQTT",
        "gateway_sn": gateway_sn,
        "telemetry": telemetry,
    })
    channel_layer = get_channel_layer()
    if channel_layer is not None:
        async_to_sync(channel_layer.group_send)("companion_device_status", {
            "type": "device.presence",
            "devices": device_presence.snapshot(),
        })
    return telemetry


def ingest_pilot_state(topic, payload):
    """Track RC/aircraft state, especially DJI live streaming capability."""
    gateway_sn = _topic_sn(topic, "state")
    if not gateway_sn:
        return None
    message = _message_payload(payload)
    data = message.get("data")
    if not isinstance(data, dict):
        data = {}

    entries = _iter_live_capacity(data.get("live_capacity"))
    live_status = data.get("live_status")
    if not isinstance(live_status, list):
        live_status = []

    _update_cloud_state(
        gateway_sn=_message_gateway(message) or gateway_sn,
        live_capacity=entries,
        live_status=live_status,
        video_id=_choose_default_video_id(entries),
    )
    _ensure_auto_live_worker()
    return {
        "gateway_sn": _message_gateway(message) or gateway_sn,
        "live_capacity": entries,
        "live_status": live_status,
    }


def ingest_pilot_reply(topic, payload):
    """Resolve a pending service command by its DJI ``tid``."""
    if _topic_sn(topic, "services_reply") == "":
        return None
    message = _message_payload(payload)
    tid = str(message.get("tid") or "").strip()
    if not tid:
        return None
    data = message.get("data")
    if not isinstance(data, dict):
        data = {}
    output = data.get("output") if isinstance(data.get("output"), dict) else {}
    result_code = data.get("result")
    if result_code is None:
        result_code = output.get("result")

    with _pending_lock:
        pending = _pending_commands.pop(tid, None)
    if not pending:
        return None
    pending["result"] = {
        "method": str(message.get("method") or ""),
        "code": result_code,
        "data": data,
    }
    pending["event"].set()
    return pending["result"]


def _mqtt_endpoint():
    raw = str(get_dji_cloud_setting("mqtt_host", "DJI_CLOUD_MQTT_HOST", "")).strip()
    if not raw:
        return None
    parsed = urlparse(raw if "://" in raw else f"tcp://{raw}")
    configured_port = get_dji_cloud_setting("mqtt_port", "DJI_CLOUD_MQTT_PORT", 1883)
    try:
        port = int(configured_port)
    except (TypeError, ValueError):
        port = 1883
    return parsed.hostname, parsed.port or port


def _mqtt_client_id():
    prefix = str(get_dji_cloud_setting(
        "mqtt_client_id",
        "DJI_CLOUD_MQTT_CLIENT_ID",
        "uav-insight-server",
    )).strip() or "uav-insight-server"
    return f"{prefix}-{os.getpid()}"


def _resolve_gateway_sn(explicit=""):
    return (
        str(explicit or "").strip()
        or str(get_dji_cloud_setting("gateway_sn", "DJI_CLOUD_GATEWAY_SN", "")).strip()
        or _get_cloud_state("gateway_sn")
    )


def _resolve_video_id(explicit=""):
    explicit = str(explicit or "").strip()
    if explicit:
        return explicit
    env_video_id = str(get_dji_cloud_setting("video_id", "DJI_CLOUD_VIDEO_ID", "")).strip()
    if env_video_id:
        return env_video_id
    discovered = _get_cloud_state("video_id")
    if discovered:
        return discovered
    entries = _get_cloud_state("live_capacity", [])
    if isinstance(entries, list) and entries:
        return _choose_default_video_id(entries)
    return ""


def _wait_connected(timeout):
    if _mqtt_connected.is_set():
        return True
    return _mqtt_connected.wait(timeout)


def _publish_command(method, data, gateway_sn="", timeout=8.0):
    if not start_dji_cloud_mqtt():
        return {"ok": False, "error": "DJI Cloud MQTT 未配置，或 paho-mqtt 未安装"}
    client = _mqtt_client
    if client is None:
        return {"ok": False, "error": "DJI Cloud MQTT 客户端尚未创建"}
    if not _wait_connected(4.0):
        return {"ok": False, "error": "尚未连接到 DJI Cloud MQTT Broker"}

    gateway = _resolve_gateway_sn(gateway_sn)
    if not gateway:
        return {
            "ok": False,
            "error": "无法确定遥控器 gateway_sn；请等待 Pilot 2 上报 OSD/状态，或设置 DJI_CLOUD_GATEWAY_SN",
        }

    tid = str(uuid.uuid4())
    bid = str(uuid.uuid4())
    timestamp = round(time.time() * 1000)
    message = {
        "tid": tid,
        "bid": bid,
        "timestamp": timestamp,
        "method": method,
        "data": data,
    }
    event = threading.Event()
    pending = {"event": event, "result": None}
    with _pending_lock:
        _pending_commands[tid] = pending

    try:
        info = client.publish(
            f"thing/product/{gateway}/services",
            json.dumps(message, ensure_ascii=False),
            qos=1,
        )
        if getattr(info, "rc", 1) != 0:
            return {"ok": False, "error": f"MQTT 发布失败，返回码 {getattr(info, 'rc', 1)}"}
    except Exception as exc:
        with _pending_lock:
            _pending_commands.pop(tid, None)
        logger.exception("Failed to publish DJI Cloud command")
        return {"ok": False, "error": f"MQTT 发布异常：{exc}"}

    if not event.wait(timeout):
        with _pending_lock:
            _pending_commands.pop(tid, None)
        return {
            "ok": False,
            "error": f"等待 Pilot 2 响应超时（{timeout:g} 秒）",
            "gateway_sn": gateway,
            "tid": tid,
        }

    reply = pending["result"] or {}
    code = reply.get("code")
    if code == 0:
        return {
            "ok": True,
            "message": "DJI Pilot 2 已接收指令",
            "gateway_sn": gateway,
            "tid": tid,
            "reply": reply,
        }
    return {
        "ok": False,
        "error": f"DJI Pilot 2 返回错误码 {code}",
        "code": code,
        "gateway_sn": gateway,
        "tid": tid,
        "reply": reply,
    }


def _url_type(stream_url):
    parsed = urlparse(stream_url)
    if parsed.scheme in {"rtmp", "rtmps"}:
        return 1
    if parsed.scheme in {"rtsp", "rtsps"}:
        return 1
    return 0


def _validate_stream_url(stream_url):
    value = str(stream_url or "").strip()
    if not value:
        return "", "推流地址不能为空"
    if "://" not in value:
        value = f"rtmp://{value}"
    parsed = urlparse(value)
    if parsed.scheme not in {"rtmp", "rtmps"}:
        return "", "DJI Pilot 2 当前写入操作仅支持 RTMP/RTMPS 推流地址"
    if not parsed.hostname:
        return "", "推流地址缺少主机名"
    if not parsed.path or parsed.path == "/":
        return "", "推流地址缺少流路径，例如 /live/drone"
    return value, ""


def start_live_push(stream_url, video_id="", video_quality=None, gateway_sn=""):
    """Ask Pilot 2 to push its live video to ``stream_url``."""
    stream_url, error = _validate_stream_url(stream_url)
    if error:
        return {"ok": False, "error": error}

    resolved_video_id = _resolve_video_id(video_id)
    if not resolved_video_id:
        return {
            "ok": False,
            "error": "无法确定 video_id；请等待 Pilot 2 上报直播能力，或设置 DJI_CLOUD_VIDEO_ID",
        }

    if video_quality is None:
        video_quality = get_dji_cloud_setting(
            "video_quality",
            "DJI_CLOUD_DEFAULT_VIDEO_QUALITY",
            2,
        )
    try:
        quality = min(4, max(0, int(video_quality)))
    except (TypeError, ValueError):
        quality = 2

    result = _publish_command(
        "live_start_push",
        {
            "url_type": _url_type(stream_url),
            "url": stream_url,
            "video_id": resolved_video_id,
            "video_quality": quality,
        },
        gateway_sn=gateway_sn,
        timeout=8.0,
    )
    if result.get("ok"):
        result.update({
            "stream_url": stream_url,
            "video_id": resolved_video_id,
            "video_quality": quality,
            "message": "推流地址已写入 DJI Pilot 2",
        })
    return result


def _auto_live_worker():
    try:
        while True:
            with _auto_live_lock:
                enabled = bool(_auto_live_state["enabled"])
                stream_url = str(_auto_live_state["stream_url"] or "")
                attempts = int(_auto_live_state["attempts"] or 0)
            if not enabled or not stream_url:
                return
            if attempts >= 60:
                _update_auto_live_state(
                    enabled=False,
                    playback_ready=False,
                    last_error="自动推流超过最大重试次数，请重新进入 DJI 云平台或检查飞行器直播能力",
                )
                return

            _update_auto_live_state(attempts=attempts + 1)
            result = start_live_push(stream_url)
            if result.get("ok"):
                _update_auto_live_state(
                    enabled=False,
                    playback_ready=True,
                    last_error="",
                    last_result=result,
                )
                return
            _update_auto_live_state(
                last_error=str(result.get("error") or "等待 Pilot 2 直播能力"),
                last_result=result,
            )
            time.sleep(3.0)
    finally:
        _update_auto_live_state(worker_running=False)


def _ensure_auto_live_worker():
    with _auto_live_lock:
        if (
            not _auto_live_state["enabled"]
            or not _auto_live_state["stream_url"]
            or _auto_live_state["worker_running"]
        ):
            return
        _auto_live_state["worker_running"] = True
    threading.Thread(target=_auto_live_worker, name="dji-auto-live-push", daemon=True).start()


def arm_auto_live_push(stream_url):
    """Remember the desired Pilot 2 push URL and retry in the background."""
    stream_url, error = _validate_stream_url(stream_url)
    if error:
        return {"ok": False, "error": error}
    _update_auto_live_state(
        enabled=True,
        playback_ready=False,
        stream_url=stream_url,
        attempts=0,
        last_error="",
        last_result=None,
    )
    _ensure_auto_live_worker()
    return {
        "ok": True,
        "message": "已进入自动推流等待；返回飞行界面后电脑端会继续下发 live_start_push",
        "stream_url": stream_url,
    }


def disarm_auto_live_push():
    _update_auto_live_state(enabled=False, playback_ready=False)


_auto_arm_started = False
_auto_arm_lock = threading.Lock()


def _auto_arm_loop():
    """Arm Pilot 2 push once the hotspot IP and a usable video are known."""
    from connect_hotspot import hotspot_status

    while True:
        try:
            with _auto_live_lock:
                already_armed = bool(
                    _auto_live_state["enabled"] or _auto_live_state["playback_ready"]
                )
            if not already_armed:
                address = str(hotspot_status().get("interface_ip") or "").strip()
                if address and _resolve_gateway_sn() and _resolve_video_id():
                    stream_url = f"rtmp://{address}:1935/live/drone"
                    if arm_auto_live_push(stream_url).get("ok"):
                        logger.info("Auto-armed Pilot 2 live push at %s", stream_url)
                        return
        except Exception:
            logger.exception("Automatic live-push arming check failed")
        time.sleep(5)


def start_auto_live_arm():
    """Start one background watcher for the fully automatic desktop chain."""
    global _auto_arm_started
    if os.environ.get("UAV_DISABLE_AUTO_LIVE_ARM") == "1":
        return
    with _auto_arm_lock:
        if _auto_arm_started:
            return
        _auto_arm_started = True
        threading.Thread(target=_auto_arm_loop, name="uav-auto-live-arm", daemon=True).start()


def stop_live_push(video_id="", gateway_sn=""):
    """Ask Pilot 2 to stop the current live stream."""
    resolved_video_id = _resolve_video_id(video_id)
    if not resolved_video_id:
        # Pilot 2 can clear live_capacity/video_id before the UI sends its
        # final stop. Stopping is idempotent, so this is already-successful.
        return {"ok": True, "already_stopped": True, "message": "推流已经停止"}
    result = _publish_command(
        "live_stop_push",
        {"video_id": resolved_video_id},
        gateway_sn=gateway_sn,
        timeout=8.0,
    )
    if result.get("ok"):
        result.update({"video_id": resolved_video_id, "message": "已停止 DJI Pilot 2 推流"})
    return result


def get_dji_cloud_status():
    """Return a compact snapshot for the delivery UI."""
    with _auto_live_lock:
        auto_live = {
            "enabled": _auto_live_state["enabled"],
            "playback_ready": _auto_live_state["playback_ready"],
            "stream_url": _auto_live_state["stream_url"],
            "attempts": _auto_live_state["attempts"],
            "last_error": _auto_live_state["last_error"],
            "last_result": _auto_live_state["last_result"],
            "worker_running": _auto_live_state["worker_running"],
            "updated_epoch_ms": _auto_live_state["updated_epoch_ms"],
        }
    return {
        "ok": True,
        "mqtt_configured": _mqtt_endpoint() is not None,
        "mqtt_connected": _mqtt_client is not None and _mqtt_connected.is_set(),
        "gateway_sn": _resolve_gateway_sn(),
        "aircraft_sn": _get_cloud_state("aircraft_sn"),
        "video_id": _resolve_video_id(),
        "explicit_gateway_sn": str(get_dji_cloud_setting("gateway_sn", "DJI_CLOUD_GATEWAY_SN", "")).strip(),
        "explicit_video_id": str(get_dji_cloud_setting("video_id", "DJI_CLOUD_VIDEO_ID", "")).strip(),
        "live_capacity": _get_cloud_state("live_capacity", []),
        "live_status": _get_cloud_state("live_status", []),
        "last_message_epoch_ms": _get_cloud_state("last_message_epoch_ms", 0),
        "auto_live": auto_live,
        "pilot_diagnostics": get_pilot_diagnostics(),
    }


def start_dji_cloud_mqtt():
    """Start one optional MQTT client when DJI Cloud configuration is present."""
    global _mqtt_client
    endpoint = _mqtt_endpoint()
    if endpoint is None:
        return False
    with _start_lock:
        if _mqtt_client is not None:
            return True
        try:
            import paho.mqtt.client as mqtt
        except ImportError:
            logger.error("DJI Cloud MQTT is configured but paho-mqtt is not installed")
            return False

        client = mqtt.Client(
            callback_api_version=mqtt.CallbackAPIVersion.VERSION2,
            client_id=_mqtt_client_id(),
            protocol=mqtt.MQTTv5,
        )
        username = str(get_dji_cloud_setting("mqtt_username", "DJI_CLOUD_MQTT_USERNAME", ""))
        if username:
            client.username_pw_set(
                username,
                str(get_dji_cloud_setting("mqtt_password", "DJI_CLOUD_MQTT_PASSWORD", "")),
            )
        tls_value = str(get_dji_cloud_setting("mqtt_tls", "DJI_CLOUD_MQTT_TLS", "")).lower()
        if tls_value in {"1", "true", "yes"}:
            client.tls_set()

        def on_connect(connected_client, _userdata, _flags, reason_code, _properties):
            failed = bool(getattr(reason_code, "is_failure", False))
            if not failed:
                _mqtt_connected.set()
                connected_client.subscribe([
                    ("thing/product/+/osd", 0),
                    ("thing/product/+/state", 0),
                    ("thing/product/+/services_reply", 0),
                ])
                logger.info(
                    "DJI Cloud MQTT connected; subscribed to OSD, state and service replies"
                )
            else:
                _mqtt_connected.clear()
                logger.error("DJI Cloud MQTT connection rejected: %s", reason_code)

        def on_disconnect(_client, _userdata, _flags, reason_code, _properties):
            _mqtt_connected.clear()
            logger.info("DJI Cloud MQTT disconnected: %s", reason_code)

        def on_message(_client, _userdata, message):
            try:
                if message.topic.endswith("/osd"):
                    ingest_pilot_message(message.topic, message.payload)
                elif message.topic.endswith("/state"):
                    ingest_pilot_state(message.topic, message.payload)
                elif message.topic.endswith("/services_reply"):
                    ingest_pilot_reply(message.topic, message.payload)
            except Exception:
                logger.exception("Failed to ingest DJI Pilot 2 MQTT message")

        client.on_connect = on_connect
        client.on_disconnect = on_disconnect
        client.on_message = on_message
        client.connect_async(*endpoint, keepalive=30)
        client.loop_start()
        _mqtt_client = client
        _mqtt_connected.clear()
        return True
