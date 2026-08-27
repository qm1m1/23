# -*- coding: utf-8 -*-
"""Local DJI Cloud API settings.

Environment variables still take precedence over this file.  The file is
intended for the delivered Windows machine so an operator does not have to
edit system environment variables by hand.
"""

import json
import os
import sys
from pathlib import Path


def _runtime_root():
    """Return the writable delivery directory in both source and frozen runs."""
    if getattr(sys, "frozen", False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent.parent


PROJECT_ROOT = _runtime_root()
CONFIG_FILE = PROJECT_ROOT / "dji_cloud_config.json"

DEFAULTS = {
    "mqtt_host": "",
    "mqtt_port": 1883,
    "mqtt_client_id": "uav-insight-server",
    "mqtt_username": "",
    "mqtt_password": "",
    "mqtt_tls": False,
    "gateway_sn": "",
    "video_id": "",
    "video_quality": 2,
    "app_id": "",
    "app_key": "",
    "app_license": "",
    "api_token": "uav-insight-local",
    "workspace_id": "11111111-1111-4111-8111-111111111111",
    "platform_name": "UAV Insight",
    "platform_desc": "Local UAV semantic detection service",
}


def _load_config():
    if not CONFIG_FILE.exists():
        return {}
    try:
        with open(CONFIG_FILE, "r", encoding="utf-8-sig") as handle:
            return json.load(handle)
    except (json.JSONDecodeError, OSError):
        return {}


def _save_config(data):
    CONFIG_FILE.parent.mkdir(parents=True, exist_ok=True)
    temp_file = CONFIG_FILE.with_suffix(f".{os.getpid()}.tmp")
    with open(temp_file, "w", encoding="utf-8") as handle:
        json.dump(data, handle, ensure_ascii=False, indent=2)
        handle.flush()
        os.fsync(handle.fileno())
    os.replace(temp_file, CONFIG_FILE)


def get_dji_cloud_setting(key, env_name=None, default=None):
    if default is None:
        default = DEFAULTS.get(key, "")
    if env_name:
        env_value = os.getenv(env_name)
        if env_value not in (None, ""):
            return env_value.strip()
    value = _load_config().get(key, default)
    if value is None:
        return default
    return value


def update_dji_cloud_config(values):
    data = _load_config()
    for key, value in values.items():
        if value is None:
            data.pop(key, None)
        else:
            data[key] = value
    _save_config(data)


def ensure_local_broker_config():
    """Create the default local-broker file on first run.

    The computer's own MQTT client connects to 127.0.0.1.  Pilot 2 uses the
    machine's LAN address for the same broker, which is shown by the Windows
    initialization and configuration scripts.
    """
    data = _load_config()
    if data.get("mqtt_host"):
        return data

    data.setdefault("mqtt_port", DEFAULTS["mqtt_port"])
    data.setdefault("mqtt_client_id", DEFAULTS["mqtt_client_id"])
    data.setdefault("mqtt_username", DEFAULTS["mqtt_username"])
    data.setdefault("mqtt_password", DEFAULTS["mqtt_password"])
    data.setdefault("mqtt_tls", DEFAULTS["mqtt_tls"])
    data.setdefault("gateway_sn", DEFAULTS["gateway_sn"])
    data.setdefault("video_id", DEFAULTS["video_id"])
    data.setdefault("video_quality", DEFAULTS["video_quality"])
    data.setdefault("app_id", DEFAULTS["app_id"])
    data.setdefault("app_key", DEFAULTS["app_key"])
    data.setdefault("app_license", DEFAULTS["app_license"])
    data.setdefault("api_token", DEFAULTS["api_token"])
    data.setdefault("workspace_id", DEFAULTS["workspace_id"])
    data.setdefault("platform_name", DEFAULTS["platform_name"])
    data.setdefault("platform_desc", DEFAULTS["platform_desc"])
    data["mqtt_host"] = "127.0.0.1"
    _save_config(data)
    return data


def get_dji_cloud_config_summary():
    password = str(get_dji_cloud_setting("mqtt_password", "DJI_CLOUD_MQTT_PASSWORD", ""))
    host = str(get_dji_cloud_setting("mqtt_host", "DJI_CLOUD_MQTT_HOST", ""))
    return {
        "ok": True,
        "mqtt_host": host,
        "mqtt_port": get_dji_cloud_setting("mqtt_port", "DJI_CLOUD_MQTT_PORT", 1883),
        "mqtt_username": str(get_dji_cloud_setting("mqtt_username", "DJI_CLOUD_MQTT_USERNAME", "")),
        "mqtt_password_set": bool(password),
        "mqtt_password_masked": "****" if password else "",
        "mqtt_tls": get_dji_cloud_setting("mqtt_tls", "DJI_CLOUD_MQTT_TLS", False),
        "gateway_sn": str(get_dji_cloud_setting("gateway_sn", "DJI_CLOUD_GATEWAY_SN", "")),
        "video_id": str(get_dji_cloud_setting("video_id", "DJI_CLOUD_VIDEO_ID", "")),
        "video_quality": get_dji_cloud_setting("video_quality", "DJI_CLOUD_DEFAULT_VIDEO_QUALITY", 2),
        "app_id_configured": bool(str(get_dji_cloud_setting("app_id", "DJI_CLOUD_APP_ID", ""))),
        "app_key_configured": bool(str(get_dji_cloud_setting("app_key", "DJI_CLOUD_APP_KEY", ""))),
        "app_license_configured": bool(str(get_dji_cloud_setting("app_license", "DJI_CLOUD_APP_LICENSE", ""))),
    }
