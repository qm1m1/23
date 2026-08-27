# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/consumers.py
@date: 2026-08-25
@desc: WebSocket 消费者（真实时推理）
      接收摄像头帧 → RealtimeEngine 处理 → 推送结果
"""

import json
import logging
import asyncio
import os
import subprocess
import time
import uuid
from pathlib import Path
from urllib.parse import parse_qs

from asgiref.sync import async_to_sync
from channels.db import database_sync_to_async
from channels.generic.websocket import AsyncWebsocketConsumer

logger = logging.getLogger(__name__)

# 每个用户一个引擎实例（按 group_name 隔离）
_engines = {}


class CompanionDeviceConsumer(AsyncWebsocketConsumer):
    """Authenticated presence channel for the Android controller application."""

    status_group = "companion_device_status"

    @database_sync_to_async
    def _find_device(self, device_id, token):
        from recognition.models import CompanionDevice
        device = CompanionDevice.objects.filter(device_id=device_id, is_enabled=True).first()
        return device if device and device.accepts_token(token) else None

    @database_sync_to_async
    def _touch_device(self):
        from django.utils import timezone
        from recognition.models import CompanionDevice
        CompanionDevice.objects.filter(pk=self.device.pk).update(
            last_seen=timezone.now(),
            last_ip=self.client_ip,
        )

    async def connect(self):
        params = parse_qs(self.scope.get("query_string", b"").decode("utf-8"))
        device_id = (params.get("device_id") or [""])[0]
        token = (params.get("token") or [""])[0]
        self.device = await self._find_device(device_id, token)
        if not self.device:
            await self.close(code=4401)
            return

        client = self.scope.get("client") or (None, None)
        self.client_ip = client[0]
        self._last_db_touch = 0.0
        await self.accept()
        await self._touch_and_publish()
        await self.send(text_data=json.dumps({
            "type": "connected",
            "device_id": str(self.device.device_id),
            "server_time_epoch_ms": round(time.time() * 1000),
            "message": "遥控器已连接到 UAV Insight",
        }, ensure_ascii=False))

    async def disconnect(self, close_code):
        if not getattr(self, "device", None):
            return
        from recognition.device_presence import device_presence
        device_presence.offline(self.device.device_id)
        await self._publish_presence()

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data or not getattr(self, "device", None):
            return
        try:
            message = json.loads(text_data)
        except json.JSONDecodeError:
            return
        if message.get("type") == "telemetry":
            await self._handle_telemetry(message)
            return
        if message.get("type") != "heartbeat":
            return

        now_ms = round(time.time() * 1000)
        client_time = message.get("client_time_epoch_ms")
        latency_ms = message.get("rtt_ms")
        from recognition.device_presence import device_presence
        device_presence.heartbeat(self.device.device_id, latency_ms)
        await self._touch_and_publish(touch_presence=False)
        await self.send(text_data=json.dumps({
            "type": "heartbeat_ack",
            "client_time_epoch_ms": client_time,
            "server_time_epoch_ms": now_ms,
        }))

    async def _handle_telemetry(self, message):
        from recognition.device_presence import device_presence
        from recognition.telemetry import telemetry_store
        try:
            telemetry = telemetry_store.update(self.device.device_id, message)
        except (TypeError, ValueError) as exc:
            await self.send(text_data=json.dumps({"type": "telemetry_error", "message": str(exc)}))
            return
        device_presence.update(self.device.device_id, telemetry=telemetry)
        await self._publish_presence()
        await self.send(text_data=json.dumps({
            "type": "telemetry_ack",
            "received_epoch_ms": telemetry["received_epoch_ms"],
        }))

    async def _touch_and_publish(self, touch_presence=True):
        from recognition.device_presence import device_presence
        if touch_presence:
            device_presence.online(self.device.device_id, {
                "name": self.device.name,
                "controller_model": self.device.controller_model,
                "platform": self.device.platform,
                "ip": self.client_ip,
            })
        if time.monotonic() - self._last_db_touch >= 15:
            await self._touch_device()
            self._last_db_touch = time.monotonic()
        await self._publish_presence()

    async def _publish_presence(self):
        from recognition.device_presence import device_presence
        await self.channel_layer.group_send(self.status_group, {
            "type": "device.presence",
            "devices": device_presence.snapshot(),
        })


class MqttTunnelConsumer(AsyncWebsocketConsumer):
    """Authenticated binary tunnel from the Android loopback gateway to MQTT."""

    @database_sync_to_async
    def _authorized(self, device_id, token):
        from recognition.models import CompanionDevice
        device = CompanionDevice.objects.filter(device_id=device_id, is_enabled=True).first()
        return bool(device and device.accepts_token(token))

    async def connect(self):
        params = parse_qs(self.scope.get("query_string", b"").decode("utf-8"))
        device_id = (params.get("device_id") or [""])[0]
        token = (params.get("token") or [""])[0]
        if not await self._authorized(device_id, token):
            await self.close(code=4401)
            return

        try:
            self.mqtt_reader, self.mqtt_writer = await asyncio.wait_for(
                asyncio.open_connection("127.0.0.1", 1883),
                timeout=3,
            )
        except (OSError, asyncio.TimeoutError):
            await self.close(code=4503)
            return

        await self.accept()
        self.reader_task = asyncio.create_task(self._relay_from_mqtt())

    async def _relay_from_mqtt(self):
        try:
            while True:
                chunk = await self.mqtt_reader.read(64 * 1024)
                if not chunk:
                    break
                await self.send(bytes_data=chunk)
        except (OSError, asyncio.CancelledError):
            pass
        finally:
            await self.close()

    async def receive(self, text_data=None, bytes_data=None):
        writer = getattr(self, "mqtt_writer", None)
        if writer is None or bytes_data is None:
            return
        try:
            writer.write(bytes_data)
            await writer.drain()
        except (OSError, ConnectionError):
            await self.close(code=4503)

    async def disconnect(self, close_code):
        task = getattr(self, "reader_task", None)
        if task is not None and task is not asyncio.current_task():
            task.cancel()
        writer = getattr(self, "mqtt_writer", None)
        if writer is not None:
            writer.close()
            try:
                await writer.wait_closed()
            except OSError:
                pass


class DeviceStatusConsumer(AsyncWebsocketConsumer):
    """Browser-facing channel which mirrors companion presence in real time."""

    status_group = "companion_device_status"

    async def connect(self):
        user = self.scope.get("user")
        if not user or not user.is_authenticated:
            await self.close(code=4401)
            return
        await self.channel_layer.group_add(self.status_group, self.channel_name)
        await self.accept()
        from recognition.device_presence import device_presence
        await self.send(text_data=json.dumps({
            "type": "device_status",
            "devices": device_presence.snapshot(),
        }, ensure_ascii=False))

    async def disconnect(self, close_code):
        await self.channel_layer.group_discard(self.status_group, self.channel_name)

    async def device_presence(self, event):
        await self.send(text_data=json.dumps({
            "type": "device_status",
            "devices": event["devices"],
        }, ensure_ascii=False))


class RealtimeConsumer(AsyncWebsocketConsumer):
    """
    实时推理 WebSocket 消费者。

    协议：
    - 前端发送（text）：{"type": "frame", "data": "<base64 JPEG>"}
    - 前端发送（text）：{"type": "start", "device": "0", "ocr_interval": 0.5}
    - 前端发送（text）：{"type": "stop"}
    - 后端推送（text）：{"type": "result", "objects": [...], "ocr_content": "", "annotated_b64": "", ...}
    - 后端推送（text）：{"type": "llm", "summary": "..."}
    - 后端推送（text）：{"type": "error", "message": "..."}
    """

    async def connect(self):
        """WebSocket 连接建立。"""
        # 取当前用户名作为分组标识（每个用户独立引擎）
        user = self.scope.get("user")
        self.user = user if (user and user.is_authenticated) else None
        if self.user:
            self.group_name = f"realtime_{self.user.username}"
        else:
            self.group_name = "realtime_anonymous"

        await self.accept()
        self._engine = None
        self._started = False
        self._history_session_key = ""
        self._history_title = ""
        self._history_snapshot = {"objects": [], "ocr_text": ""}

        await self.send(text_data=json.dumps({
            "type": "connected",
            "message": "WebSocket 已连接，请发送 start 命令启动推理",
        }))

    async def disconnect(self, close_code):
        """断开连接，清理引擎。"""
        await self._stop_engine(notify=False)

    async def receive(self, text_data=None, bytes_data=None):
        """接收前端消息。"""
        if not text_data:
            return

        try:
            msg = json.loads(text_data)
        except json.JSONDecodeError:
            await self.send(text_data=json.dumps({"type": "error", "message": "无效的 JSON"}))
            return

        msg_type = msg.get("type", "")

        if msg_type == "start":
            await self._start_engine(msg)
        elif msg_type == "frame":
            await self._handle_frame(msg)
        elif msg_type == "llm_now":
            await self._handle_llm_now(msg)
        elif msg_type == "switch":
            await self._handle_switch(msg)
        elif msg_type == "stop":
            await self._stop_engine()
        else:
            await self.send(text_data=json.dumps({
                "type": "error", "message": f"未知消息类型：{msg_type}"
            }))

    async def _start_engine(self, msg):
        """启动实时推理引擎。"""
        if self._engine is not None:
            await self._stop_engine(notify=False)

        device = str(msg.get("device", "0"))
        ocr_interval = float(msg.get("ocr_interval", 0.5))
        llm_interval = float(msg.get("llm_interval", 15.0))
        conf = float(msg.get("conf", 0.25))

        # YOLO 检测频率：yolo_fps > 0 时限制为每秒最多 yolo_fps 帧，0 表示每帧都检测
        yolo_fps = float(msg.get("yolo_fps", 0))
        yolo_interval = (1.0 / yolo_fps) if yolo_fps > 0 else 0.0

        # 三个功能开关：物体识别 / OCR / LLM（默认全开）
        enable_yolo = bool(msg.get("enable_yolo", True))
        enable_ocr = bool(msg.get("enable_ocr", True))
        enable_llm = bool(msg.get("enable_llm", True))
        enable_tracking = bool(msg.get("enable_tracking", True))
        enable_plate = bool(msg.get("enable_plate", True))
        plate_interval = float(msg.get("plate_interval", 1.0))

        # 关注类别：逗号分隔字符串 → 集合；空则不过滤
        classes_raw = msg.get("classes", "")
        classes = None
        if isinstance(classes_raw, str) and classes_raw.strip():
            classes = [c.strip() for c in classes_raw.split(",") if c.strip()]
        elif isinstance(classes_raw, (list, tuple)):
            classes = [str(c).strip() for c in classes_raw if str(c).strip()]

        logger.info(
            "RealtimeConsumer start: device=%s conf=%.3f yolo_fps=%.2f ocr_interval=%.3f "
            "enable_yolo=%s enable_ocr=%s enable_llm=%s classes=%s",
            device, conf, yolo_fps, ocr_interval, enable_yolo, enable_ocr, enable_llm, classes,
        )
        self._history_session_key = uuid.uuid4().hex
        self._history_title = time.strftime("实时相机 · %m-%d %H:%M")
        self._history_snapshot = {"objects": [], "ocr_text": ""}

        # 导进来（避免循环导入）
        from recognition.realtime_engine import RealtimeEngine

        # 引擎在独立线程运行，回调通过 async_to_sync 桥接回事件循环
        def result_callback(result):
            if result.get("type") == "result":
                if result.get("objects"):
                    self._history_snapshot["objects"] = result["objects"]
                if result.get("ocr_content"):
                    self._history_snapshot["ocr_text"] = result["ocr_content"]
            if self._started:
                try:
                    async_to_sync(self.send)(
                        text_data=json.dumps(result, ensure_ascii=False)
                    )
                except Exception:
                    logger.exception("RealtimeConsumer failed to send result")

        def llm_callback(summary):
            if self._started:
                try:
                    async_to_sync(self.send)(
                        text_data=json.dumps({"type": "llm", "summary": summary}, ensure_ascii=False)
                    )
                except Exception:
                    logger.exception("RealtimeConsumer failed to send LLM result")
                # 记录历史（在引擎线程内执行，同步 DB 操作安全）
                self._save_history(summary, "active")

        # 创建引擎（RealtimeEngine.start 会启动推理线程）
        engine = RealtimeEngine(
            device=device,
            ocr_interval=ocr_interval,
            llm_interval=llm_interval,
            conf=conf,
            classes=classes,
            enable_yolo=enable_yolo,
            enable_ocr=enable_ocr,
            enable_llm=enable_llm,
            yolo_interval=yolo_interval,
            enable_tracking=enable_tracking,
            enable_plate=enable_plate,
            plate_interval=plate_interval,
            on_result=result_callback,
            on_llm=llm_callback,
        )
        self._engine = engine
        self._started = True
        engine.start()

        await self.send(text_data=json.dumps({
            "type": "started",
            "message": f"推理引擎已启动（YOLO={'开' if enable_yolo else '关'}，OCR={'开' if enable_ocr else '关'}，LLM={'开' if enable_llm else '关'}）",
        }))

    def _save_history(self, summary, status="active"):
        """把一次 LLM 总结写入当前用户的历史记录（引擎线程内调用）。"""
        snapshot = self._history_snapshot
        if not self.user or not self._history_session_key:
            return
        if not (snapshot.get("objects") or snapshot.get("ocr_text") or summary):
            return
        try:
            from recognition.models import RecognitionHistory
            RecognitionHistory.upsert_session(
                self.user,
                "camera",
                self._history_session_key,
                objects=snapshot.get("objects"),
                ocr_text=snapshot.get("ocr_text", ""),
                llm_summary=summary,
                title=self._history_title,
                status=status,
            )
        except Exception:
            logger.exception("Failed to save camera history")

    async def _handle_llm_now(self, msg):
        """处理手动触发 LLM 总结请求。"""
        if self._engine is None or not self._started:
            await self.send(text_data=json.dumps({"type": "error", "message": "引擎尚未启动"}))
            return
        self._engine.trigger_llm_now()
        await self.send(text_data=json.dumps({
            "type": "llm_pending",
            "message": "已请求立即总结，稍等…",
        }))

    async def _handle_switch(self, msg):
        """处理动态开关切换（识别过程中实时生效，无需重启引擎）。"""
        if self._engine is None or not self._started:
            await self.send(text_data=json.dumps({"type": "error", "message": "引擎尚未启动"}))
            return

        # 只更新消息里出现过的开关字段
        updates = {}
        if "enable_yolo" in msg:
            updates["enable_yolo"] = bool(msg["enable_yolo"])
        if "enable_ocr" in msg:
            updates["enable_ocr"] = bool(msg["enable_ocr"])
        if "enable_llm" in msg:
            updates["enable_llm"] = bool(msg["enable_llm"])
        if "enable_tracking" in msg:
            updates["enable_tracking"] = bool(msg["enable_tracking"])
        if "enable_plate" in msg:
            updates["enable_plate"] = bool(msg["enable_plate"])

        self._engine.update_switches(**updates)
        logger.info("RealtimeConsumer switch updated: %s", updates)
        await self.send(text_data=json.dumps({
            "type": "switch_ok",
            "message": "开关已更新",
            **updates,
        }, ensure_ascii=False))

    async def _handle_frame(self, msg):
        """处理一帧。"""
        if self._engine is None or not self._started:
            return

        frame_b64 = msg.get("data", "")
        if not frame_b64:
            return

        # 提交到引擎（非阻塞）
        self._engine.submit_frame(frame_b64)

    async def _stop_engine(self, notify=True):
        """停止推理引擎。"""
        await database_sync_to_async(self._save_history)("", "completed")
        self._started = False
        if self._engine is not None:
            self._engine.stop()
            self._engine = None
        _engines.pop(self.group_name, None)
        self._history_session_key = ""
        self._history_title = ""
        self._history_snapshot = {"objects": [], "ocr_text": ""}

        if notify:
            await self.send(text_data=json.dumps({
                "type": "stopped",
                "message": "推理引擎已停止",
            }))


class RtmpConsumer(AsyncWebsocketConsumer):
    """
    RTMP 直播识别消费者（无人机图传）。

    浏览器通过 FLV 播放端点只拉取一路 RTMP，并把当前实际显示帧提交到这里。
    检测结果通过同一 WebSocket 返回，使视频、检测框和延迟统计对应同一帧，
    也避免部分 RTMP 源只允许一路订阅时出现“画面和识别二选一”。

    协议：
    - 前端发送（text）：{"type": "start", "rtmp_url": "...", "device": "0", ...}
    - 前端发送（text）：{"type": "stop"}
    - 前端发送（text）：{"type": "frame", "data": "<base64 jpeg>", ...}
    - 后端推送（text）：{"type": "result", "objects": [...], "ocr_texts": [...]}
    - 后端推送（text）：{"type": "llm", "summary": "..."}
    """

    async def connect(self):
        user = self.scope.get("user")
        self.user = user if (user and user.is_authenticated) else None
        await self.accept()

        self._engine = None
        self._started = False
        self._stop_flag = None
        self._pull_thread = None
        self._stop_reader = None
        self._history_session_key = ""
        self._history_title = ""
        self._history_snapshot = {"objects": [], "ocr_text": ""}
        self._recording_process = None
        self._recording_path = None
        self._recording_relative_path = ""

        await self.send(text_data=json.dumps({
            "type": "connected",
            "message": "RTMP WebSocket 已连接，请发送 start 命令",
        }))

    async def disconnect(self, close_code):
        await self._stop()

    async def receive(self, text_data=None, bytes_data=None):
        if not text_data:
            return
        try:
            msg = json.loads(text_data)
        except json.JSONDecodeError:
            await self.send(text_data=json.dumps({"type": "error", "message": "无效的 JSON"}))
            return

        msg_type = msg.get("type", "")
        if msg_type == "start":
            await self._start(msg)
        elif msg_type == "frame":
            await self._handle_frame(msg)
        elif msg_type == "stop":
            await self._stop()
        elif msg_type == "switch":
            await self._handle_switch(msg)
        elif msg_type == "llm_now":
            if self._engine is not None:
                self._engine.trigger_llm_now()
        elif msg_type == "latency_ping":
            server_receive_epoch_ms = time.time_ns() / 1_000_000.0
            await self.send(text_data=json.dumps({
                "type": "latency_pong",
                "client_send_epoch_ms": msg.get("client_send_epoch_ms"),
                "server_receive_epoch_ms": round(server_receive_epoch_ms, 3),
                "server_send_epoch_ms": round(time.time_ns() / 1_000_000.0, 3),
            }))
        else:
            await self.send(text_data=json.dumps({
                "type": "error", "message": f"未知消息类型：{msg_type}"
            }))

    async def _start(self, msg):
        # 幂等：先停掉旧的拉流/引擎
        await self._stop()

        rtmp_url = str(msg.get("rtmp_url", "")).strip()
        if not rtmp_url:
            await self.send(text_data=json.dumps({"type": "error", "message": "未提供视频流地址"}))
            return

        device = str(msg.get("device", "0"))
        conf = float(msg.get("conf", 0.25))
        llm_interval = float(msg.get("llm_interval", 15.0))
        ocr_interval = float(msg.get("ocr_interval", 0.5))
        yolo_fps = float(msg.get("yolo_fps", 0))
        yolo_interval = (1.0 / yolo_fps) if yolo_fps > 0 else 0.0
        enable_yolo = bool(msg.get("enable_yolo", True))
        enable_ocr = bool(msg.get("enable_ocr", True))
        enable_llm = bool(msg.get("enable_llm", True))
        enable_tracking = bool(msg.get("enable_tracking", True))
        enable_plate = bool(msg.get("enable_plate", True))
        plate_interval = float(msg.get("plate_interval", 1.0))

        classes_raw = msg.get("classes", "")
        classes = None
        if isinstance(classes_raw, str) and classes_raw.strip():
            classes = [c.strip() for c in classes_raw.split(",") if c.strip()]

        logger.info(
            "RtmpConsumer start: device=%s conf=%.3f yolo_fps=%.2f ocr_interval=%.3f "
            "enable_yolo=%s enable_ocr=%s enable_llm=%s classes=%s rtmp_url=%s",
            device, conf, yolo_fps, ocr_interval, enable_yolo, enable_ocr, enable_llm, classes, rtmp_url,
        )
        self._history_session_key = uuid.uuid4().hex
        stream_name = rtmp_url.rstrip("/").rsplit("/", 1)[-1][:60] or "直播流"
        self._history_title = f"无人机直播 · {stream_name}"
        self._history_snapshot = {"objects": [], "ocr_text": ""}
        await database_sync_to_async(self._prepare_recording_history)()
        await asyncio.to_thread(self._start_recording, rtmp_url)

        from recognition.realtime_engine import RealtimeEngine

        # 检测结果回调：把坐标/OCR 通过文本 JSON 推给前端
        def result_callback(result):
            if result.get("type") == "ready":
                result = {
                    "type": "stream_ready",
                    "message": "模型就绪，开始播放并检测同一画面",
                }
            if result.get("type") == "result":
                if result.get("objects"):
                    self._history_snapshot["objects"] = result["objects"]
                if result.get("ocr_content"):
                    self._history_snapshot["ocr_text"] = result["ocr_content"]
            if self._started:
                try:
                    if result.get("timing"):
                        result["timing"]["server_sent_epoch_ms"] = round(
                            time.time_ns() / 1_000_000.0, 3
                        )
                    async_to_sync(self.send)(text_data=json.dumps(result, ensure_ascii=False))
                except Exception:
                    logger.exception("RtmpConsumer failed to send result")

        def llm_callback(summary):
            if self._started:
                try:
                    async_to_sync(self.send)(
                        text_data=json.dumps({"type": "llm", "summary": summary}, ensure_ascii=False)
                    )
                except Exception:
                    logger.exception("RtmpConsumer failed to send LLM result")
                self._save_history(summary, "active")

        engine = RealtimeEngine(
            device=device,
            ocr_interval=ocr_interval,
            llm_interval=llm_interval,
            conf=conf,
            classes=classes,
            enable_yolo=enable_yolo,
            enable_ocr=enable_ocr,
            enable_llm=enable_llm,
            yolo_interval=yolo_interval,
            enable_tracking=enable_tracking,
            enable_plate=enable_plate,
            plate_interval=plate_interval,
            on_result=result_callback,
            on_llm=llm_callback,
        )
        self._engine = engine
        self._started = True
        engine.start()

        await self.send(text_data=json.dumps({
            "type": "started",
            "message": "正在预热模型，完成后自动启动图传",
        }, ensure_ascii=False))

    async def _handle_frame(self, msg):
        """Analyze the exact frame currently visible in the browser player."""
        if self._engine is None or not self._started:
            return
        frame_b64 = msg.get("data", "")
        if not frame_b64:
            return
        self._engine.submit_frame(frame_b64, metadata={
            "frame_id": msg.get("frame_id"),
            "frame_width": msg.get("frame_width"),
            "frame_height": msg.get("frame_height"),
            "media_time_ms": msg.get("media_time_ms"),
            "browser_capture_epoch_ms": msg.get("browser_capture_epoch_ms"),
            "browser_capture_perf_ms": msg.get("browser_capture_perf_ms"),
            "decoded_epoch_ms": time.time_ns() / 1_000_000.0,
            "timestamp_kind": "browser_playback_capture",
        })

    async def _handle_switch(self, msg):
        if self._engine is None:
            return
        updates = {}
        if "enable_yolo" in msg:
            updates["enable_yolo"] = bool(msg["enable_yolo"])
        if "enable_ocr" in msg:
            updates["enable_ocr"] = bool(msg["enable_ocr"])
        if "enable_llm" in msg:
            updates["enable_llm"] = bool(msg["enable_llm"])
        if "enable_tracking" in msg:
            updates["enable_tracking"] = bool(msg["enable_tracking"])
        if "enable_plate" in msg:
            updates["enable_plate"] = bool(msg["enable_plate"])
        self._engine.update_switches(**updates)
        logger.info("RtmpConsumer switch updated: %s", updates)

    async def _stop(self):
        await database_sync_to_async(self._save_history)("", "completed")
        self._started = False

        await asyncio.to_thread(self._finish_recording)
        await database_sync_to_async(self._attach_recording_to_history)()

        if self._stop_flag is not None:
            self._stop_flag.set()
        if self._stop_reader is not None:
            try:
                self._stop_reader()
            except Exception:
                pass
        if self._pull_thread is not None:
            self._pull_thread.join(timeout=3)
            self._pull_thread = None
        if self._engine is not None:
            self._engine.stop()
            self._engine = None

        self._stop_flag = None
        self._stop_reader = None
        self._history_session_key = ""
        self._history_title = ""
        self._history_snapshot = {"objects": [], "ocr_text": ""}

    def _prepare_recording_history(self):
        """Create the session immediately so even a detection-free flight is retained."""
        if not self.user or not self._history_session_key:
            return
        from django.conf import settings
        from django.utils import timezone
        from recognition.models import RecognitionHistory

        created_at = timezone.now()
        relative = Path(str(self.user.pk)) / created_at.strftime("%Y/%m") / f"live_{self._history_session_key}.mp4"
        path = Path(settings.PRIVATE_VIDEO_ROOT) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        self._recording_relative_path = relative.as_posix()
        self._recording_path = path
        RecognitionHistory.upsert_session(
            self.user,
            "rtmp",
            self._history_session_key,
            title=self._history_title,
            status="active",
        )

    def _start_recording(self, rtmp_url):
        """Record a remuxed MP4 alongside browser playback without re-encoding."""
        if self._recording_path is None:
            return
        try:
            from recognition.video_processor import _get_ffmpeg_exe
            creation_flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) if os.name == "nt" else 0
            self._recording_process = subprocess.Popen(
                [
                    _get_ffmpeg_exe(), "-hide_banner", "-loglevel", "error", "-y",
                    "-i", rtmp_url,
                    "-map", "0:v:0?", "-map", "0:a:0?", "-c", "copy",
                    "-movflags", "+frag_keyframe+empty_moov+default_base_moof",
                    str(self._recording_path),
                ],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                creationflags=creation_flags,
            )
        except Exception:
            logger.exception("Failed to start RTMP history recording")
            self._recording_process = None

    def _finish_recording(self):
        process = self._recording_process
        self._recording_process = None
        if process is None:
            return
        try:
            if process.poll() is None and process.stdin:
                process.stdin.write(b"q\n")
                process.stdin.flush()
            process.wait(timeout=8)
        except Exception:
            process.terminate()
            try:
                process.wait(timeout=3)
            except Exception:
                process.kill()

    def _attach_recording_to_history(self):
        if not self.user or not self._history_session_key or self._recording_path is None:
            return
        from recognition.models import RecognitionHistory, video_expiration_for

        path = self._recording_path
        try:
            size = path.stat().st_size
        except OSError:
            size = 0
        record = RecognitionHistory.objects.filter(
            user=self.user, session_key=self._history_session_key
        ).first()
        if record is not None and size > 1024:
            record.video_file = self._recording_relative_path
            record.video_original_name = f"{self._history_title}.mp4"
            record.video_content_type = "video/mp4"
            record.video_size = size
            record.video_expires_at = video_expiration_for(self.user)
            record.status = "completed"
            record.save(update_fields=[
                "video_file", "video_original_name", "video_content_type",
                "video_size", "video_expires_at", "status", "updated_at",
            ])
        else:
            if record is not None:
                record.status = "completed"
                record.save(update_fields=["status", "updated_at"])
            if path.exists():
                path.unlink(missing_ok=True)
        self._recording_path = None
        self._recording_relative_path = ""

    def _save_history(self, summary, status="active"):
        snapshot = self._history_snapshot
        if not self.user or not self._history_session_key:
            return
        if not (snapshot.get("objects") or snapshot.get("ocr_text") or summary):
            return
        try:
            from recognition.models import RecognitionHistory
            RecognitionHistory.upsert_session(
                self.user,
                "rtmp",
                self._history_session_key,
                objects=snapshot.get("objects"),
                ocr_text=snapshot.get("ocr_text", ""),
                llm_summary=summary,
                title=self._history_title,
                status=status,
            )
        except Exception:
            logger.exception("Failed to save RTMP history")
