# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/views.py
@date: 2026-08-25
@desc: 识别模块视图（从 app.py 迁移）
"""

import os
import ipaddress
import json
import mimetypes
import re
import socket
import time
import uuid
from pathlib import Path
from urllib.parse import urlparse

from django.conf import settings
from django.http import JsonResponse
from django.shortcuts import redirect, render
from django.utils import timezone
from django.views.decorators.csrf import csrf_exempt
from django.views.decorators.http import require_http_methods

from django.contrib.auth.decorators import login_required

from asgiref.sync import sync_to_async

from common.api_config import (
    clear_deepseek_api_key,
    get_deepseek_api_key,
    get_deepseek_base_url,
    get_config_summary,
    get_deepseek_model,
    get_deepseek_max_retries,
    get_deepseek_organization,
    get_deepseek_timeout_seconds,
    PROVIDER_PRESETS,
    set_deepseek_api_key,
    set_deepseek_base_url,
    set_deepseek_max_input_tokens,
    set_deepseek_max_tokens,
    set_deepseek_model,
    set_deepseek_temperature,
    set_deepseek_timeout_seconds,
    update_api_config,
)
from common.dji_cloud_config import get_dji_cloud_setting
from common.image_preprocess import ensure_image_within_limits
from common.visualization import draw_annotations, image_to_base64
from recognition.deepseek_reasoning import reason
from recognition.dji_cloud import (
    arm_auto_live_push,
    disarm_auto_live_push,
    get_dji_cloud_status,
    record_pilot_diagnostic,
    start_live_push,
    stop_live_push,
)
from recognition.local_ocr import recognize_text as local_ocr
from recognition.yolo_detector import detect_objects


# 上传图片临时目录
UPLOAD_DIR = Path(settings.MEDIA_ROOT) / "uploads"
UPLOAD_DIR.mkdir(parents=True, exist_ok=True)


def _is_local_network_request(request):
    address = request.META.get("REMOTE_ADDR", "")
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_private or ip.is_loopback or ip.is_link_local


def _is_loopback_request(request):
    address = request.META.get("REMOTE_ADDR", "")
    try:
        ip = ipaddress.ip_address(address)
    except ValueError:
        return False
    return ip.is_loopback


def _companion_device_from_request(request):
    """Authenticate a paired Android companion using device_id + bearer token."""
    authorization = request.headers.get("Authorization", "")
    token = authorization[7:].strip() if authorization.lower().startswith("bearer ") else ""
    device_id = request.headers.get("X-Device-Id", "").strip()
    if not token:
        token = request.GET.get("token", "").strip()
    if not device_id:
        device_id = request.GET.get("device_id", "").strip()
    if not token or not device_id:
        return None
    try:
        uuid.UUID(device_id)
    except ValueError:
        return None

    from recognition.models import CompanionDevice
    device = CompanionDevice.objects.filter(device_id=device_id, is_enabled=True).first()
    return device if device and device.accepts_token(token) else None


def _request_is_authorized(request, allow_local=False):
    if bool(request.user.is_authenticated) or _companion_device_from_request(request) is not None:
        return True
    return bool(allow_local and _is_local_network_request(request))


@require_http_methods(["GET"])
def device_discovery_view(request):
    """Small unauthenticated capability document used before pairing."""
    if not _is_local_network_request(request):
        return JsonResponse({"error": "设备配对仅允许从局域网访问"}, status=403)
    from common.server_identity import get_server_identity
    identity = get_server_identity()
    return JsonResponse({
        "service": "uav-insight",
        "protocol_version": 1,
        "name": identity["server_name"],
        "server_id": identity["server_id"],
        "pairing": True,
        "websocket_path": "/ws/device/companion/",
    })


@csrf_exempt
@require_http_methods(["POST"])
def device_pair_view(request):
    """Pair one LAN companion and return its bearer credential once."""
    if not _is_local_network_request(request):
        return JsonResponse({"error": "设备配对仅允许从局域网访问"}, status=403)
    try:
        body = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "请求内容不是有效的 JSON"}, status=400)

    from common.server_identity import get_server_identity, pairing_code_matches
    identity = get_server_identity()
    expected_server_id = str(body.get("expected_server_id") or "").strip()
    if expected_server_id and expected_server_id != identity["server_id"]:
        return JsonResponse({"error": "工作站身份已变化，请重新搜索后再配对"}, status=409)
    if not pairing_code_matches(body.get("pairing_code")):
        return JsonResponse({"error": "工作站绑定码不正确，请核对电脑页面显示的八位绑定码"}, status=403)

    name = str(body.get("name") or "大疆遥控器").strip()[:80]
    controller_model = str(body.get("controller_model") or "").strip()[:120]
    platform = str(body.get("platform") or "android").strip()[:40]
    if not name:
        return JsonResponse({"error": "设备名称不能为空"}, status=400)

    from recognition.models import CompanionDevice
    device, token = CompanionDevice.create_with_token(
        name=name,
        controller_model=controller_model,
        platform=platform,
        last_ip=request.META.get("REMOTE_ADDR") or None,
    )
    return JsonResponse({
        "ok": True,
        "server_id": identity["server_id"],
        "device_id": str(device.device_id),
        "token": token,
        "websocket_path": "/ws/device/companion/",
        "message": "配对成功",
    }, status=201)


@login_required
@require_http_methods(["GET"])
def device_status_view(request):
    from recognition.device_presence import device_presence
    return JsonResponse({"devices": device_presence.snapshot()})


@require_http_methods(["GET"])
def dji_cloud_status_view(request):
    """Return the current DJI Cloud MQTT connection and live-stream state."""
    if not _request_is_authorized(request, allow_local=True):
        return JsonResponse({"error": "未授权"}, status=401)
    return JsonResponse(get_dji_cloud_status())


@csrf_exempt
@require_http_methods(["POST"])
def dji_cloud_pilot_diagnostic_view(request):
    """Collect DJI Pilot 2 H5 JSBridge diagnostics from the LAN controller."""
    if not _request_is_authorized(request, allow_local=True):
        return JsonResponse({"error": "未授权"}, status=401)
    try:
        body = json.loads(request.body) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = request.POST.dict()
    if not isinstance(body, dict):
        body = {}
    record_pilot_diagnostic(
        body.get("event") or "unknown",
        body.get("payload"),
        request.META.get("REMOTE_ADDR") or "",
    )
    return JsonResponse({"ok": True})


@csrf_exempt
@require_http_methods(["POST"])
def dji_cloud_live_view(request):
    """Write an RTMP URL into Pilot 2, or stop its current live stream."""
    if not _request_is_authorized(request, allow_local=True):
        return JsonResponse({"error": "未授权"}, status=401)
    try:
        body = json.loads(request.body) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        body = request.POST.dict()
    if not body and request.POST:
        body = request.POST.dict()

    action = str(body.get("action") or "start").strip().lower()
    gateway_sn = str(body.get("gateway_sn") or "").strip()
    video_id = str(body.get("video_id") or "").strip()

    if action == "stop":
        disarm_auto_live_push()
        result = stop_live_push(video_id=video_id, gateway_sn=gateway_sn)
        return JsonResponse(result, status=200 if result.get("ok") else 409)

    stream_url = (
        str(body.get("stream_url") or "")
        .strip()
        or str(body.get("pilot_push_url") or "").strip()
        or str(body.get("rtmp_url") or "").strip()
    )
    if not stream_url:
        stream_url = _server_lan_network(request)["rtmp_url"]
    if not stream_url:
        return JsonResponse({"error": "未提供推流地址，且服务器无法确定局域网地址"}, status=400)
    if action in {"arm", "auto", "prepare"}:
        result = arm_auto_live_push(stream_url)
        return JsonResponse(result, status=200 if result.get("ok") else 409)

    raw_video_quality = body.get("video_quality")
    try:
        video_quality = None if raw_video_quality in (None, "") else int(raw_video_quality)
    except (TypeError, ValueError):
        video_quality = None
    result = start_live_push(
        stream_url,
        video_id=video_id,
        video_quality=video_quality,
        gateway_sn=gateway_sn,
    )
    return JsonResponse(result, status=200 if result.get("ok") else 409)


@require_http_methods(["GET"])
def dji_cloud_pilot_h5_view(request):
    """Serve the H5 page that DJI Pilot 2 loads from its Open Platform URL."""
    if not _is_local_network_request(request):
        return JsonResponse({"error": "DJI Pilot 2 页面仅允许从局域网访问"}, status=403)

    app_id = str(get_dji_cloud_setting("app_id", "DJI_CLOUD_APP_ID", "")).strip()
    app_key = str(get_dji_cloud_setting("app_key", "DJI_CLOUD_APP_KEY", "")).strip()
    app_license = str(get_dji_cloud_setting("app_license", "DJI_CLOUD_APP_LICENSE", "")).strip()
    configured = bool(app_id and app_key and app_license)

    mqtt_host = ""
    mqtt_username = str(get_dji_cloud_setting("mqtt_username", "DJI_CLOUD_MQTT_USERNAME", ""))
    mqtt_password = str(get_dji_cloud_setting("mqtt_password", "DJI_CLOUD_MQTT_PASSWORD", ""))
    configured_broker = str(get_dji_cloud_setting("mqtt_host", "DJI_CLOUD_MQTT_HOST", "")).strip()
    try:
        mqtt_port = int(get_dji_cloud_setting("mqtt_port", "DJI_CLOUD_MQTT_PORT", 1883))
    except (TypeError, ValueError):
        mqtt_port = 1883

    primary_ip = ""
    if configured_broker and configured_broker not in {"127.0.0.1", "localhost"}:
        parsed = urlparse(configured_broker if "://" in configured_broker else f"tcp://{configured_broker}")
        host = parsed.hostname or configured_broker
        mqtt_host = f"tcp://{host}:{parsed.port or mqtt_port}"
        primary_ip = host
    else:
        # Pilot 2 reaches this H5 page through the same computer address that
        # should be used for MQTT. Prefer the request Host so the page opens
        # quickly and does not block on Windows adapter probing.
        primary_ip = request.get_host().split(":", 1)[0].strip("[]")
        if primary_ip in {"", "localhost"}:
            network = _server_lan_network(request)
            primary_ip = str(network.get("primary_ip") or "")
        if primary_ip:
            mqtt_host = f"tcp://{primary_ip}:{mqtt_port}"

    # The Android companion exposes a loopback MQTT port and carries its bytes
    # to this computer through an authenticated WebSocket tunnel.  Pilot 2 can
    # therefore keep one fixed broker address even when the workstation IP
    # changes or the Windows Mosquitto service only listens on loopback.
    if request.GET.get("local_gateway") == "1":
        mqtt_host = "tcp://127.0.0.1:1883"

    workspace_id = str(get_dji_cloud_setting(
        "workspace_id",
        "DJI_CLOUD_WORKSPACE_ID",
        "11111111-1111-4111-8111-111111111111",
    )).strip() or "11111111-1111-4111-8111-111111111111"
    platform_name = str(get_dji_cloud_setting("platform_name", "DJI_CLOUD_PLATFORM_NAME", "UAV Insight"))
    platform_desc = str(get_dji_cloud_setting(
        "platform_desc",
        "DJI_CLOUD_PLATFORM_DESC",
        "Local UAV semantic detection service",
    ))
    api_host = f"{request.scheme}://{request.get_host().rstrip('/')}/"
    api_token = str(get_dji_cloud_setting("api_token", "DJI_CLOUD_API_TOKEN", "uav-insight-local"))
    pilot_config = {
        "app_id": app_id,
        "app_key": app_key,
        "app_license": app_license,
        "api_host": api_host,
        "api_token": api_token,
        "mqtt_host": mqtt_host,
        "mqtt_username": mqtt_username,
        "mqtt_password": mqtt_password,
        "workspace_id": workspace_id,
        "platform_name": platform_name,
        "platform_desc": platform_desc,
        "pilot_push_url": f"rtmp://{primary_ip}:1935/live/drone" if primary_ip else "",
    }
    response = render(request, "recognition/dji_cloud_pilot.html", {
        "configured": configured,
        "pilot_config_json": json.dumps(pilot_config, ensure_ascii=False),
    })
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response["Pragma"] = "no-cache"
    response["Expires"] = "0"
    return response


@login_required
@require_http_methods(["GET", "POST"])
def hotspot_connection_view(request):
    from connect_hotspot import connect_hotspot, hotspot_status
    if request.method == "GET":
        return JsonResponse(hotspot_status())
    try:
        body = json.loads(request.body or b"{}")
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "请求内容不是有效的 JSON"}, status=400)
    result = connect_hotspot(body.get("ssid"), body.get("password"))
    return JsonResponse(result, status=200 if result.get("ok") else 409)


def _server_lan_network(request):
    """Return the server address on the same LAN as the connected controller."""
    addresses = set()

    def route_ip(target):
        try:
            probe = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
            probe.connect((target, 9))
            address = probe.getsockname()[0]
            probe.close()
            return address
        except OSError:
            return ""

    # A route to the connected companion is the only reliable way to avoid
    # selecting Docker/VPN/Ethernet adapters instead of the controller hotspot.
    primary_ip = ""
    from recognition.device_presence import device_presence
    for device in device_presence.snapshot():
        candidate = str(device.get("ip") or "")
        try:
            parsed = ipaddress.ip_address(candidate)
        except ValueError:
            continue
        if device.get("online") and not parsed.is_loopback and not parsed.is_link_local:
            primary_ip = route_ip(candidate)
            if primary_ip:
                break

    # The controller companion might not be online yet (for example because
    # its first discovery packet was blocked).  On Windows, prefer the active
    # saved hotspot profile instead of accidentally publishing a VPN/Ethernet
    # address to DJI Pilot 2.
    if not primary_ip and os.name == "nt":
        try:
            from connect_hotspot import hotspot_status
            hotspot = hotspot_status()
            candidate = str(hotspot.get("interface_ip") or "")
            parsed = ipaddress.ip_address(candidate)
            if not parsed.is_loopback and not parsed.is_link_local:
                primary_ip = candidate
        except (OSError, ValueError):
            pass

    if not primary_ip:
        peer = str(request.META.get("REMOTE_ADDR") or "")
        try:
            peer_ip = ipaddress.ip_address(peer)
        except ValueError:
            peer_ip = None
        if peer_ip and not peer_ip.is_loopback and not peer_ip.is_link_local:
            primary_ip = route_ip(peer)

    if not primary_ip:
        primary_ip = route_ip("1.1.1.1")
    if primary_ip:
        addresses.add(primary_ip)

    try:
        for item in socket.getaddrinfo(socket.gethostname(), None, socket.AF_INET):
            addresses.add(item[4][0])
    except OSError:
        pass
    usable = sorted(
        (ip for ip in addresses if not ip.startswith("127.") and not ip.startswith("169.254.")),
        key=lambda ip: (ip != primary_ip, ipaddress.ip_address(ip)),
    )
    if not primary_ip and usable:
        primary_ip = usable[0]
    port = int(os.environ.get("UAV_HTTP_PORT", "8000"))
    # Keep the generated pull URL identical to the DJI Pilot 2 push URL.
    # A different RTMP path can connect successfully while carrying no media.
    rtmp_url = f"rtmp://{primary_ip}:1935/live/drone" if primary_ip else ""
    return {
        "ips": usable,
        "primary_ip": primary_ip,
        "port": port,
        # MVP uses one canonical address for both sides: Pilot 2 publishes to
        # this URL and the local workbench subscribes to the same MediaMTX path.
        # Keeping the two semantic names makes the API ready for the later
        # RTSP-pull mode, where they no longer have to be identical.
        "rtmp_url": rtmp_url,
        "stream_url": rtmp_url,
        "pilot_push_url": rtmp_url,
        "connection_mode": "rtmp_ingest",
        "supported_schemes": ["rtmp", "rtmps", "rtsp", "rtsps"],
    }


@login_required
@require_http_methods(["GET"])
def server_network_view(request):
    """Return the server address on the same LAN as the connected controller."""
    return JsonResponse(_server_lan_network(request))


def _format_local_datetime(value):
    return timezone.localtime(value).strftime("%Y-%m-%d %H:%M:%S")


def _private_video_response(request, record):
    """Stream one owned history video with byte-range support for seeking."""
    from django.http import FileResponse, HttpResponse, StreamingHttpResponse
    from django.utils.http import content_disposition_header

    path = record.video_path()
    if path is None or not path.is_file():
        return JsonResponse({"error": "视频文件不存在或已按保留策略删除"}, status=404)

    size = path.stat().st_size
    content_type = record.video_content_type or mimetypes.guess_type(record.video_original_name or path.name)[0] or "application/octet-stream"
    range_header = request.headers.get("Range", "").strip()
    start, end = 0, max(size - 1, 0)

    if range_header:
        match = re.fullmatch(r"bytes=(\d*)-(\d*)", range_header)
        if not match or size == 0:
            response = HttpResponse(status=416)
            response["Content-Range"] = f"bytes */{size}"
            return response
        first, last = match.groups()
        if not first:
            suffix_length = int(last or 0)
            if suffix_length <= 0:
                response = HttpResponse(status=416)
                response["Content-Range"] = f"bytes */{size}"
                return response
            start = max(size - suffix_length, 0)
        else:
            start = int(first)
            end = min(int(last), size - 1) if last else size - 1
        if start >= size or end < start:
            response = HttpResponse(status=416)
            response["Content-Range"] = f"bytes */{size}"
            return response

        length = end - start + 1

        def ranged_content():
            with path.open("rb") as stream:
                stream.seek(start)
                remaining = length
                while remaining:
                    chunk = stream.read(min(64 * 1024, remaining))
                    if not chunk:
                        break
                    remaining -= len(chunk)
                    yield chunk

        response = StreamingHttpResponse(ranged_content(), status=206, content_type=content_type)
        response["Content-Range"] = f"bytes {start}-{end}/{size}"
        response["Content-Length"] = str(length)
    else:
        response = FileResponse(path.open("rb"), content_type=content_type)
        response["Content-Length"] = str(size)

    response["Accept-Ranges"] = "bytes"
    response["Content-Disposition"] = content_disposition_header(False, record.video_original_name or path.name)
    response["Cache-Control"] = "private, no-store"
    response["X-Content-Type-Options"] = "nosniff"
    return response


async def _async_sse_iter(sync_gen):
    """把同步 SSE 生成器包装成异步生成器，逐个在线程池中取，实现真正的流式推送。

    Django 的 StreamingHttpResponse.__aiter__ 对同步生成器会走
    ``sync_to_async(list)(...)`` 一次性完整消费整个生成器，导致 ASGI(Daphne)
    下 SSE 被整体缓冲、前端长时间卡在「正在连接视频流…」。这里改为逐个 next()，
    每产出一个事件就立即 yield，实现实时流式。
    """
    it = iter(sync_gen)
    sentinel = object()

    def next_or_sentinel():
        try:
            return next(it)
        except StopIteration:
            return sentinel

    while True:
        item = await sync_to_async(next_or_sentinel, thread_sensitive=False)()
        if item is sentinel:
            break
        yield item


@login_required
@require_http_methods(["GET"])
def home(request):
    """主页：返回识别界面。"""
    from common.server_identity import get_server_identity
    from django.shortcuts import render
    return render(request, "recognition/home.html", {"server_identity": get_server_identity()})


@require_http_methods(["GET"])
def kiosk_login_view(request):
    """Sign in the local desktop window without asking for credentials.

    This is the only user-facing route opened by the packaged EXE.  It is
    restricted to loopback so a remote controller cannot bypass pairing.
    """
    if not _is_loopback_request(request):
        return JsonResponse({"error": "本机快捷入口仅允许本地访问"}, status=403)

    from django.contrib.auth import login
    from django.contrib.auth.models import User

    user, _ = User.objects.get_or_create(
        username="uav-operator",
        defaults={"is_staff": False, "is_superuser": False, "is_active": True},
    )
    if not user.is_active:
        user.is_active = True
        user.save(update_fields=["is_active"])
    if not user.has_usable_password():
        user.set_unusable_password()
        user.save(update_fields=["password"])
    login(request, user)
    return redirect("recognition:home")


@login_required
@require_http_methods(["GET", "POST"])
def config_view(request):
    """
    GET: 返回当前 API 配置（密钥脱敏）
    POST: 保存 API 配置（DeepSeek Key / 服务地址 / 模型）
    """
    if request.method == "GET":
        return JsonResponse(get_config_summary())

    import json
    try:
        data = json.loads(request.body) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "请求内容不是有效的 JSON"}, status=400)

    api_key = data.get("deepseek_api_key", "").strip()
    base_url = data.get("deepseek_base_url", "").strip()
    model = data.get("deepseek_model", "").strip()
    max_tokens = data.get("deepseek_max_tokens")
    max_input_tokens = data.get("deepseek_max_input_tokens")
    timeout_seconds = data.get("deepseek_timeout_seconds")
    temperature = data.get("deepseek_temperature")
    top_p = data.get("deepseek_top_p")
    max_retries = data.get("deepseek_max_retries")
    provider = data.get("provider", "deepseek").strip()
    connection_name = data.get("connection_name", "默认语义服务").strip()
    organization = data.get("deepseek_organization", "").strip()

    allowed_providers = {item["id"] for item in PROVIDER_PRESETS}
    if provider not in allowed_providers:
        return JsonResponse({"error": "不支持的服务商类型"}, status=400)
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc or parsed.username or parsed.password:
        return JsonResponse({"error": "服务地址必须是无内嵌凭据的 HTTP 或 HTTPS URL"}, status=400)
    if not model or len(model) > 200:
        return JsonResponse({"error": "模型 ID 不能为空且不能超过 200 个字符"}, status=400)
    if not connection_name or len(connection_name) > 80:
        return JsonResponse({"error": "连接名称不能为空且不能超过 80 个字符"}, status=400)
    if len(organization) > 200:
        return JsonResponse({"error": "Organization ID 过长"}, status=400)

    if any(value in (None, "") for value in (
        max_tokens, max_input_tokens, timeout_seconds, temperature, top_p, max_retries
    )):
        return JsonResponse({"error": "生成参数不完整"}, status=400)

    try:
        if max_tokens not in (None, "") and not 1 <= int(max_tokens) <= 32768:
            raise ValueError("输出 Token 上限必须在 1 到 32768 之间")
        if max_input_tokens not in (None, "") and not 0 <= int(max_input_tokens) <= 1000000:
            raise ValueError("输入 Token 上限必须在 0 到 1000000 之间")
        if timeout_seconds not in (None, "") and not 1 <= float(timeout_seconds) <= 120:
            raise ValueError("请求超时必须在 1 到 120 秒之间")
        if temperature not in (None, "") and not 0 <= float(temperature) <= 2:
            raise ValueError("温度必须在 0 到 2 之间")
        if top_p not in (None, "") and not 0 <= float(top_p) <= 1:
            raise ValueError("Top P 必须在 0 到 1 之间")
        if max_retries not in (None, "") and not 0 <= int(max_retries) <= 5:
            raise ValueError("重试次数必须在 0 到 5 之间")
    except (TypeError, ValueError) as exc:
        return JsonResponse({"error": str(exc)}, status=400)

    updates = {
        "api_provider": provider,
        "api_connection_name": connection_name,
        "deepseek_base_url": base_url.rstrip("/"),
        "deepseek_model": model,
        "deepseek_max_tokens": int(max_tokens),
        "deepseek_max_input_tokens": int(max_input_tokens),
        "deepseek_timeout_seconds": float(timeout_seconds),
        "deepseek_temperature": float(temperature),
        "deepseek_top_p": float(top_p),
        "deepseek_max_retries": int(max_retries),
        "deepseek_organization": organization,
    }
    if api_key:
        updates["deepseek_api_key"] = api_key
    if data.get("clear_api_key"):
        updates["deepseek_api_key"] = None
    update_api_config(updates)

    return JsonResponse({"ok": True, **get_config_summary()})


@login_required
@require_http_methods(["POST"])
def config_test_view(request):
    """Validate saved or unsaved draft connection settings."""
    import json
    from openai import OpenAI

    try:
        data = json.loads(request.body) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "请求内容不是有效的 JSON"}, status=400)
    api_key = data.get("deepseek_api_key", "").strip() or get_deepseek_api_key()
    if not api_key:
        return JsonResponse({"error": "请先配置 API Key"}, status=400)

    base_url = data.get("deepseek_base_url", "").strip() or get_deepseek_base_url()
    model = data.get("deepseek_model", "").strip() or get_deepseek_model()
    timeout = float(data.get("deepseek_timeout_seconds") or get_deepseek_timeout_seconds())
    retries = int(data.get("deepseek_max_retries") or get_deepseek_max_retries())
    organization = data.get("deepseek_organization", "").strip() or get_deepseek_organization()

    started = time.perf_counter()
    try:
        client_options = dict(
            api_key=api_key,
            base_url=base_url,
            timeout=timeout,
            max_retries=retries,
        )
        if organization:
            client_options["organization"] = organization
        client = OpenAI(**client_options)
        response = client.chat.completions.create(
            model=model,
            messages=[{"role": "user", "content": "仅回复 OK"}],
            temperature=0,
            max_tokens=4,
        )
        latency_ms = round((time.perf_counter() - started) * 1000)
        return JsonResponse({
            "ok": True,
            "latency_ms": latency_ms,
            "model": getattr(response, "model", "") or model,
            "base_url": base_url,
        })
    except Exception as exc:
        return JsonResponse({
            "error": "连接测试失败",
            "detail": str(exc)[:300],
        }, status=502)


@login_required
@require_http_methods(["POST"])
def config_models_view(request):
    """List models from a saved or draft OpenAI-compatible connection."""
    import json
    from openai import OpenAI

    try:
        data = json.loads(request.body) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "请求内容不是有效的 JSON"}, status=400)
    api_key = data.get("deepseek_api_key", "").strip() or get_deepseek_api_key()
    if not api_key:
        return JsonResponse({"error": "请先输入 API Key"}, status=400)
    base_url = data.get("deepseek_base_url", "").strip() or get_deepseek_base_url()
    organization = data.get("deepseek_organization", "").strip() or get_deepseek_organization()
    try:
        options = dict(api_key=api_key, base_url=base_url, timeout=10, max_retries=0)
        if organization:
            options["organization"] = organization
        models = OpenAI(**options).models.list()
        model_ids = sorted({item.id for item in models.data if getattr(item, "id", None)})[:300]
        return JsonResponse({"ok": True, "models": model_ids, "total": len(model_ids)})
    except Exception as exc:
        return JsonResponse({"error": "模型列表获取失败", "detail": str(exc)[:300]}, status=502)


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def recognize_view(request):
    """
    接收上传图片，跑检测 + OCR + LLM，返回标注图和结果。
    """
    if "image" not in request.FILES:
        return JsonResponse({"error": "未收到图片"}, status=400)

    file = request.FILES["image"]
    if not file.name:
        return JsonResponse({"error": "文件名为空"}, status=400)

    suffix = Path(file.name).suffix or ".jpg"
    image_id = uuid.uuid4().hex[:12]
    save_path = UPLOAD_DIR / f"upload_{image_id}{suffix}"
    with open(save_path, "wb") as f:
        for chunk in file.chunks():
            f.write(chunk)

    processed_path = None
    try:
        # 1. 预处理（超限自动压缩，可能生成新的临时文件）
        processed = ensure_image_within_limits(save_path)
        processed_path = Path(processed)

        # 2. 物体检测（本地 YOLO，GPU）
        det_result = detect_objects(processed, device="0")
        objects = det_result["objects"]

        # 3. OCR（本地 RapidOCR）
        ocr_result = local_ocr(processed)
        content = ocr_result["content"]
        ocr_texts = ocr_result["texts"]

        # 4. LLM 语义推理（Claude）
        from recognition.telemetry import telemetry_store
        conclusion = reason(objects, content, telemetry=telemetry_store.latest())

        # 5. 画标注图
        annotated = draw_annotations(processed, objects, ocr_texts)
        annotated_b64 = image_to_base64(annotated)

        # 6. 记录识别历史（按用户隔离，动态裁剪）
        from recognition.models import RecognitionHistory
        RecognitionHistory.add(
            request.user,
            "image",
            objects=objects,
            ocr_text=content,
            llm_summary=conclusion,
            session_key=image_id,
            title=file.name[:200],
        )

        return JsonResponse(
            {
                "annotated_image": annotated_b64,
                "objects": objects,
                "ocr_content": content,
                "ocr_texts": ocr_texts,
                "conclusion": conclusion,
            }
        )
    except Exception as error:
        return JsonResponse({"error": str(error)}, status=500)
    finally:
        # 清理上传原图（用完即删，不留缓存）
        save_path.unlink(missing_ok=True)
        # 预处理若生成了独立临时文件（原图超限压缩时），一并清理
        if processed_path is not None and processed_path != save_path:
            processed_path.unlink(missing_ok=True)


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def video_stream_view(request):
    """
    SSE 流式视频识别接口。
    上传视频 → 保存 → 以 Server-Sent Events 逐帧推送处理结果。
    前端用 EventSource 接收流。
    """
    if "video" not in request.FILES:
        return JsonResponse({"error": "未收到视频"}, status=400)

    file = request.FILES["video"]
    if not file.name:
        return JsonResponse({"error": "文件名为空"}, status=400)

    suffix = Path(file.name).suffix.lower()
    if not re.fullmatch(r"\.[a-z0-9]{1,8}", suffix):
        suffix = ".mp4"
    video_id = uuid.uuid4().hex[:12]
    created_at = timezone.now()
    relative_path = Path(str(request.user.pk)) / created_at.strftime("%Y/%m") / f"{video_id}{suffix}"
    save_path = Path(settings.PRIVATE_VIDEO_ROOT) / relative_path
    save_path.parent.mkdir(parents=True, exist_ok=True)
    with open(save_path, "wb") as f:
        for chunk in file.chunks():
            f.write(chunk)

    from recognition.models import RecognitionHistory, video_expiration_for
    history_record = RecognitionHistory.upsert_session(
        request.user,
        "video",
        video_id,
        title=file.name[:200],
        status="active",
    )
    history_record.video_file = relative_path.as_posix()
    history_record.video_original_name = file.name[:255]
    claimed_type = file.content_type or ""
    guessed_type = mimetypes.guess_type(file.name)[0] or ""
    history_record.video_content_type = (
        claimed_type if claimed_type.startswith("video/") else guessed_type if guessed_type.startswith("video/") else "application/octet-stream"
    )[:100]
    try:
        history_record.video_size = save_path.stat().st_size
        history_record.video_expires_at = video_expiration_for(request.user, from_time=created_at)
        history_record.save(update_fields=[
            "video_file", "video_original_name", "video_content_type", "video_size", "video_expires_at",
        ])
    except Exception:
        save_path.unlink(missing_ok=True)
        raise

    scene_threshold = float(request.POST.get("scene_threshold", 0.4))
    motion_threshold = float(request.POST.get("motion_threshold", 0.15))
    device = request.POST.get("device", "0")
    llm_interval = float(request.POST.get("llm_interval", 15.0))
    conf = float(request.POST.get("conf", 0.25))
    classes_raw = request.POST.get("classes", "")
    classes = [c.strip() for c in classes_raw.split(",") if c.strip()] or None

    from django.http import StreamingHttpResponse
    from recognition.video_processor import stream_video

    source_title = file.name[:200]

    def event_stream():
        """生成 SSE 格式的流。"""
        history_objects = []
        history_ocr = ""
        history_summary = ""
        try:
            for event in stream_video(
                video_path=str(save_path),
                scene_change_threshold=scene_threshold,
                motion_threshold=motion_threshold,
                llm_interval_seconds=llm_interval,
                device=device,
                conf=conf,
                classes=classes,
            ):
                import json
                if event.get("objects"):
                    history_objects = event["objects"]
                if event.get("ocr_content"):
                    history_ocr = event["ocr_content"]
                if event.get("type") == "llm" and event.get("summary"):
                    history_summary = event["summary"]
                    RecognitionHistory.upsert_session(
                        request.user,
                        "video",
                        video_id,
                        objects=history_objects,
                        ocr_text=history_ocr,
                        llm_summary=history_summary,
                        title=source_title,
                        status="active",
                    )
                if event.get("type") == "done":
                    RecognitionHistory.upsert_session(
                        request.user,
                        "video",
                        video_id,
                        objects=history_objects,
                        ocr_text=history_ocr,
                        llm_summary=history_summary,
                        title=source_title,
                        status="completed",
                    )
                data = json.dumps(event, ensure_ascii=False)
                yield f"data: {data}\n\n"
        except Exception:
            RecognitionHistory.upsert_session(
                request.user,
                "video",
                video_id,
                objects=history_objects,
                ocr_text=history_ocr,
                llm_summary=history_summary,
                title=source_title,
                status="error",
            )
            raise

    response = StreamingHttpResponse(
        _async_sse_iter(event_stream()),
        content_type="text/event-stream",
    )
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response["X-Accel-Buffering"] = "no"  # 禁用 Nginx 缓冲
    return response


@login_required
@csrf_exempt
@require_http_methods(["POST"])
def rtmp_stream_view(request):
    """
    RTMP/RTSP 直播流实时识别接口（无人机图传）。

    接收 RTMP 地址（如 Nginx 推流后的 rtmp://10.218.52.79:1935/live/drone），
    后端直接拉流 → 逐帧 YOLO 检测 + OCR + LLM → 以 SSE 实时推送标注画面。

    前端用 fetch + ReadableStream 读取（与视频流接口一致），
    因为 EventSource 只支持 GET，而 RTMP 地址走请求体更安全。
    """
    import json

    # 兼容 JSON body 与 form 两种提交方式
    try:
        data = json.loads(request.body) if request.body else {}
    except (json.JSONDecodeError, UnicodeDecodeError):
        data = {}

    def _get(key, default=""):
        return data.get(key, request.POST.get(key, default))

    rtmp_url = str(_get("rtmp_url", "")).strip()
    if not rtmp_url:
        return JsonResponse({"error": "未提供视频流地址"}, status=400)

    device = str(_get("device", "0"))
    conf = float(_get("conf", 0.25))
    llm_interval = float(_get("llm_interval", 15.0))
    detect_interval = float(_get("detect_interval", 0.2))
    classes_raw = str(_get("classes", ""))
    classes = [c.strip() for c in classes_raw.split(",") if c.strip()] or None

    from django.http import StreamingHttpResponse
    from recognition.video_processor import stream_rtmp

    def event_stream():
        """生成 SSE 格式的流。"""
        try:
            for event in stream_rtmp(
                rtmp_url=rtmp_url,
                device=device,
                conf=conf,
                classes=classes,
                llm_interval_seconds=llm_interval,
                detect_interval=detect_interval,
            ):
                # LLM 阶段总结产生时，记录到当前用户的历史（来源标记为 realtime）
                if event.get("type") == "llm" and event.get("summary"):
                    from recognition.models import RecognitionHistory
                    RecognitionHistory.add(request.user, "realtime", llm_summary=event.get("summary"))
                yield f"data: {json.dumps(event, ensure_ascii=False)}\n\n"
        except GeneratorExit:
            # 前端断开连接时正常退出，释放摄像头句柄（由 stream_rtmp 的 finally 兜底）
            pass

    response = StreamingHttpResponse(
        _async_sse_iter(event_stream()),
        content_type="text/event-stream",
    )
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response["X-Accel-Buffering"] = "no"  # 禁用 Nginx 缓冲
    return response


@login_required
@require_http_methods(["GET"])
def rtmp_flv_view(request):
    """
    RTMP/RTSP → HTTP-FLV 转封装接口（供前端 flv.js 播放）。

    RTMP 地址通过 query 参数 ``url`` 传入（已 urlencode）。后端用 ffmpeg ``-c copy``
    把 RTMP 原样转成 FLV 流式输出，浏览器 <video> + flv.js 走硬解，达到流畅播放。

    画面走本接口，检测走 WebSocket（RtmpConsumer），两者解耦。
    """
    from urllib.parse import unquote

    from django.http import StreamingHttpResponse
    from recognition.video_processor import stream_flv

    rtmp_url = unquote(request.GET.get("url", ""))
    if not rtmp_url:
        return JsonResponse({"error": "未提供视频流地址"}, status=400)

    response = StreamingHttpResponse(
        _async_sse_iter(stream_flv(rtmp_url)),
        content_type="video/x-flv",
    )
    response["Cache-Control"] = "no-cache, no-store, must-revalidate"
    response["X-Accel-Buffering"] = "no"
    response["Access-Control-Allow-Origin"] = "*"
    return response


@login_required
@require_http_methods(["GET"])
def history_view(request):
    """Return searchable, paginated session-level recognition history."""
    import json
    from django.db.models import Count, Q
    from recognition.models import RecognitionHistory, VideoRetentionPolicy, cleanup_expired_videos

    cleanup_expired_videos(user=request.user)

    try:
        limit = min(max(int(request.GET.get("limit", 30)), 1), 100)
        offset = max(int(request.GET.get("offset", 0)), 0)
    except ValueError:
        return JsonResponse({"error": "分页参数无效"}, status=400)

    source = request.GET.get("source", "").strip()
    query = request.GET.get("q", "").strip()[:100]
    records = RecognitionHistory.objects.filter(user=request.user)
    if source:
        records = records.filter(source_type=source)
    if query:
        records = records.filter(
            Q(title__icontains=query)
            | Q(ocr_text__icontains=query)
            | Q(llm_summary__icontains=query)
            | Q(objects_json__icontains=query)
        )

    all_user_records = RecognitionHistory.objects.filter(user=request.user)
    source_counts = {
        row["source_type"]: row["count"]
        for row in all_user_records.values("source_type").annotate(count=Count("id"))
    }
    total = records.count()
    records = records.order_by("-updated_at", "-created_at")[offset:offset + limit]

    items = []
    for r in records:
        try:
            objects = json.loads(r.objects_json or "[]")
        except (TypeError, json.JSONDecodeError):
            objects = []
        preview = (r.llm_summary or r.ocr_text or "、".join(objects)).strip()
        items.append({
            "id": r.id,
            "source_type": r.source_type,
            "source_label": r.get_source_type_display(),
            "session_key": r.session_key,
            "title": r.title or f"{r.get_source_type_display()}识别",
            "status": r.status,
            "status_label": r.get_status_display(),
            "objects": objects,
            "ocr_text": r.ocr_text,
            "llm_summary": r.llm_summary,
            "preview": preview[:180],
            "event_count": r.event_count,
            "has_video": bool(r.video_file and r.video_path() and r.video_path().is_file()),
            "video_url": f"/recognition/api/history/{r.id}/video/" if r.video_file else "",
            "video_size": r.video_size,
            "video_original_name": r.video_original_name,
            "video_expires_at": _format_local_datetime(r.video_expires_at) if r.video_expires_at else "",
            "created_at": _format_local_datetime(r.created_at),
            "updated_at": _format_local_datetime(r.updated_at),
        })

    return JsonResponse({
        "records": items,
        "total": total,
        "offset": offset,
        "limit": limit,
        "source_counts": source_counts,
        "retention_days": VideoRetentionPolicy.days_for(request.user),
    })


@login_required
@require_http_methods(["GET", "HEAD"])
def history_video_view(request, record_id):
    """Play or seek within one private video owned by the current user."""
    from recognition.models import RecognitionHistory, cleanup_expired_videos

    cleanup_expired_videos(user=request.user)
    record = RecognitionHistory.objects.filter(user=request.user, id=record_id).first()
    if record is None:
        return JsonResponse({"error": "记录不存在"}, status=404)
    return _private_video_response(request, record)


@login_required
@require_http_methods(["GET", "POST"])
def history_retention_view(request):
    """Read or update the current user's saved-video retention period."""
    from recognition.models import VideoRetentionPolicy, apply_video_retention

    if request.method == "GET":
        return JsonResponse({"retention_days": VideoRetentionPolicy.days_for(request.user)})

    try:
        payload = json.loads(request.body) if request.content_type == "application/json" and request.body else request.POST
        days = int(payload.get("retention_days", VideoRetentionPolicy.DEFAULT_DAYS))
    except (TypeError, ValueError, json.JSONDecodeError, UnicodeDecodeError):
        return JsonResponse({"error": "保留天数无效"}, status=400)
    if days not in {0, 1, 3, 7, 14, 30, 60, 90, 180, 365}:
        return JsonResponse({"error": "请选择有效的保留周期"}, status=400)

    removed = apply_video_retention(request.user, days)
    return JsonResponse({"ok": True, "retention_days": days, "removed": removed})


@login_required
@require_http_methods(["DELETE"])
def history_detail_view(request, record_id):
    """Delete one history session owned by the current user."""
    from recognition.models import RecognitionHistory

    deleted, _ = RecognitionHistory.objects.filter(
        user=request.user, id=record_id
    ).delete()
    if not deleted:
        return JsonResponse({"error": "记录不存在"}, status=404)
    return JsonResponse({"ok": True})


@login_required
@require_http_methods(["GET"])
def history_export_view(request):
    """
    导出当前用户的历史记录。支持 CSV / JSON 两种格式。
    ?format=csv 或 ?format=json（默认 csv）。
    """
    import csv
    import io as _io
    import json as _json
    from django.db.models import Q
    from recognition.models import RecognitionHistory

    fmt = request.GET.get("format", "csv").lower()
    source = request.GET.get("source", "").strip()
    query = request.GET.get("q", "").strip()[:100]
    records = RecognitionHistory.objects.filter(user=request.user)
    if source:
        records = records.filter(source_type=source)
    if query:
        records = records.filter(
            Q(title__icontains=query)
            | Q(ocr_text__icontains=query)
            | Q(llm_summary__icontains=query)
            | Q(objects_json__icontains=query)
        )
    records = records.order_by("-updated_at", "-created_at")

    if fmt == "json":
        items = []
        for r in records:
            try:
                objects = _json.loads(r.objects_json or "[]")
            except (TypeError, _json.JSONDecodeError):
                objects = []
            items.append({
                "title": r.title,
                "source_type": r.get_source_type_display(),
                "status": r.get_status_display(),
                "objects": objects,
                "ocr_text": r.ocr_text,
                "llm_summary": r.llm_summary,
                "event_count": r.event_count,
                "created_at": _format_local_datetime(r.created_at),
                "updated_at": _format_local_datetime(r.updated_at),
            })
        content = _json.dumps(items, ensure_ascii=False, indent=2)
        from django.http import HttpResponse
        resp = HttpResponse(content, content_type="application/json; charset=utf-8")
        resp["Content-Disposition"] = 'attachment; filename="recognition_history.json"'
        return resp

    # CSV
    buf = _io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(["会话名称", "来源", "状态", "开始时间", "更新时间", "事件数", "检测物体", "OCR 文字", "语义总结"])
    for r in records:
        writer.writerow([
            r.title,
            r.get_source_type_display(),
            r.get_status_display(),
            _format_local_datetime(r.created_at),
            _format_local_datetime(r.updated_at),
            r.event_count,
            r.objects_json,
            r.ocr_text,
            r.llm_summary,
        ])

    from django.http import HttpResponse
    resp = HttpResponse(buf.getvalue(), content_type="text/csv; charset=utf-8")
    resp["Content-Disposition"] = 'attachment; filename="recognition_history.csv"'
    return resp


@login_required
@require_http_methods(["POST"])
def history_clear_view(request):
    """Clear all history or only one source for the current user."""
    from recognition.models import RecognitionHistory
    source = request.POST.get("source", "").strip()
    records = RecognitionHistory.objects.filter(user=request.user)
    if source:
        records = records.filter(source_type=source)
    deleted, _ = records.delete()
    return JsonResponse({"ok": True, "deleted": deleted})
