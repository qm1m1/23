# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/realtime_engine.py
@date: 2026-08-25
@desc: 实时推理引擎（真实时 UAV 系统）
      每帧跑 YOLO 检测（尽量快）
      OCR 限速 ≤2fps（每帧最多间隔 0.5s）
      独立线程运行，不阻塞 WebSocket
"""

import base64
import logging
import time
import threading
import queue

import cv2
import numpy as np

from recognition.deepseek_reasoning import reason
from recognition.license_plate_recognizer import (
    LicensePlateRecognizer,
    PlateFusionStore,
    recognize_vehicle_plates,
)
from recognition.local_ocr import recognize_text_bgr as ocr_recognize, prewarm as ocr_prewarm
from recognition.yolo_detector import detect_objects_bgr, prewarm, track_objects_bgr

logger = logging.getLogger(__name__)


class RealtimeEngine:
    """
    实时推理引擎。

    策略：
    - YOLO：每帧都跑（同步，返回最快）
    - OCR：收到帧后，只有距上次 OCR ≥ 0.5s 才跑（≤ 2fps）
    - 结果通过 callback(result_dict) 异步推送给调用者

    参数：
    - device: YOLO 设备，默认 GPU "0"
    - ocr_interval: OCR 最小间隔秒数，默认 0.5（2fps）
    """

    def __init__(
        self,
        device: str = "0",
        ocr_interval: float = 0.5,
        on_result=None,          # callback(result_dict)
        on_llm=None,              # callback(llm_text)
        llm_interval: float = 15.0,
        conf: float = 0.25,
        classes=None,             # 关注类别集合（None/空=不过滤）
        enable_yolo: bool = True,
        enable_ocr: bool = True,
        enable_llm: bool = True,
        yolo_interval: float = 0.0,
        enable_tracking: bool = True,
        enable_plate: bool = True,
        plate_interval: float = 1.0,
        plate_min_score: float = 0.5,
    ):
        self.device = device
        self.ocr_interval = ocr_interval
        self.on_result = on_result or (lambda x: None)
        self.on_llm = on_llm or (lambda x: None)
        self.llm_interval = llm_interval
        self.conf = float(conf)
        self.classes = classes
        self.enable_yolo = enable_yolo
        self.enable_ocr = enable_ocr
        self.enable_llm = enable_llm
        self.enable_tracking = enable_tracking
        self.enable_plate = enable_plate
        # YOLO 最小间隔秒数，0 表示每帧都检测（默认）
        self.yolo_interval = float(yolo_interval)
        self.plate_interval = float(plate_interval)
        self.plate_min_score = float(plate_min_score)

        self._running = False
        self._thread = None
        self._frame_queue = queue.Queue(maxsize=2)  # 只保留最新 2 帧，旧的直接丢，保证框尽量贴合当前画面
        self._llm_now = threading.Event()  # 手动触发 LLM 标志（线程安全）

        # OCR 后台线程：OCR 耗时远大于 YOLO，放在独立线程执行，
        # 避免阻塞 YOLO 每帧检测，让画面保持流畅。
        self._ocr_queue = queue.Queue(maxsize=1)  # 只保留最新一帧待 OCR，旧帧丢弃
        self._ocr_thread = None
        self._ocr_lock = threading.Lock()
        self._latest_ocr = {"content": "", "texts": [], "error": ""}  # 最新 OCR 结果（异步回填）
        self._ocr_completed_count = 0

        self._llm_lock = threading.Lock()  # 保护 _llm_context / _llm_busy
        self._llm_busy = False            # LLM 正在调用中（防止并发触发）

        self._last_yolo_time = 0.0
        self._last_ocr_time = 0.0
        self._last_llm_time = 0.0
        self._last_plate_time = 0.0
        self._last_objects = []   # 上一次 YOLO 检测结果，未到间隔时沿用
        self._last_frame_shape = None
        self._last_yolo_error = ""
        self._latest_license_plates = []
        self._last_plate_error = ""
        self._plate_recognizer = LicensePlateRecognizer()
        self._plate_fusion = PlateFusionStore()
        self._llm_context = []   # 积累 OCR 结果喂给 LLM

        self._frame_count = 0
        self._start_time = time.time()
        # Automatic summaries should wait one full interval after startup.
        self._last_llm_time = self._start_time
        self._ocr_count = 0

    # ----------------------------------------------------------
    # 公开接口
    # ----------------------------------------------------------

    def start(self):
        """启动推理线程与 OCR 后台线程。"""
        if self._running:
            return
        self._running = True
        self._thread = threading.Thread(target=self._run_loop, daemon=True)
        self._thread.start()
        self._ocr_thread = threading.Thread(target=self._ocr_worker_loop, daemon=True)
        self._ocr_thread.start()

    def stop(self):
        """停止推理线程与 OCR 后台线程。"""
        self._running = False
        if self._thread:
            self._thread.join(timeout=3)
            self._thread = None
        if self._ocr_thread:
            self._ocr_thread.join(timeout=3)
            self._ocr_thread = None

    def trigger_llm_now(self):
        """手动触发一次 LLM 总结（不等固定间隔，主循环下一帧立即执行）。"""
        self._llm_now.set()

    def update_switches(
        self,
        enable_yolo=None,
        enable_ocr=None,
        enable_llm=None,
        enable_tracking=None,
        enable_plate=None,
    ):
        """
        动态更新功能开关（识别过程中可实时调用，无需重启引擎）。

        三个开关是普通 bool，赋值在 Python GIL 下是原子的，
        推理线程下一帧读取到的即是最新值。
        YOLO 关掉再开不会重新加载模型（模型单例缓存常驻），所以无卡顿。
        """
        if enable_yolo is not None:
            self.enable_yolo = bool(enable_yolo)
        if enable_ocr is not None:
            self.enable_ocr = bool(enable_ocr)
        if enable_llm is not None:
            self.enable_llm = bool(enable_llm)
        if enable_tracking is not None:
            self.enable_tracking = bool(enable_tracking)
        if enable_plate is not None:
            self.enable_plate = bool(enable_plate)

    def submit_frame(self, frame_b64: str, metadata=None):
        """
        提交一帧（base64 JPEG）给引擎处理。
        非阻塞，帧会进入队列。
        """
        if metadata:
            metadata = dict(metadata)
            metadata["submitted_epoch_ms"] = time.time_ns() / 1_000_000.0
            self._submit_item((frame_b64, metadata))
        else:
            self._submit_item(frame_b64)

    def submit_frame_bgr(self, frame_bgr, metadata=None):
        """
        提交一帧 BGR 图像（numpy 数组）给引擎处理。

        相比 submit_frame（base64），直接吃内存帧，省去 JPEG/base64 编解码
        往返，显著降低检测延迟，让检测框更贴合当前画面。
        """
        if metadata:
            metadata = dict(metadata)
            metadata["submitted_epoch_ms"] = time.time_ns() / 1_000_000.0
            self._submit_item((frame_bgr, metadata))
        else:
            self._submit_item(frame_bgr)

    def _submit_item(self, item):
        try:
            self._frame_queue.put_nowait(item)
        except queue.Full:
            # 队列满了，跳过最老的帧
            try:
                self._frame_queue.get_nowait()
                self._frame_queue.put_nowait(item)
            except queue.Empty:
                pass

    # ----------------------------------------------------------
    # 内部推理循环（独立线程）
    # ----------------------------------------------------------

    def _run_loop(self):
        """推理主循环：在独立线程中运行"""
        # 预热 YOLO 模型：首次加载权重到 GPU 可能耗时数秒，
        # 提前加载并通知前端，避免首帧卡住、前端一直“转圈”。
        if self.enable_yolo:
            try:
                self.on_result({"type": "loading", "message": "正在加载 YOLO 模型…"})
                prewarm(device=self.device)
            except Exception as e:
                logger.exception("YOLO model prewarm failed")
                self.on_result({"type": "error", "message": f"模型加载失败：{e}"})
                self._running = False
                return

        # 预热 OCR 模型：RapidOCR 首次加载 onnx 模型也较慢，提前加载，
        # 保证画面开始播放时检测/OCR 都已就绪，框与画面从一开始就对齐。
        if self.enable_ocr:
            try:
                self.on_result({"type": "loading", "message": "正在加载 OCR 模型…"})
                ocr_prewarm()
            except Exception as e:
                logger.exception("OCR model prewarm failed")
                self.on_result({"type": "error", "message": f"OCR 模型加载失败：{e}"})
                self._running = False
                return

        # 模型全部就绪后，才通知前端“可以开始播放画面”
        self.on_result({"type": "ready", "message": "模型就绪，开始识别"})

        while self._running:
            try:
                item = self._frame_queue.get(timeout=0.1)
            except queue.Empty:
                # 空闲时也检查手动触发 LLM 标志
                self._check_manual_llm()
                continue

            result = self._process_item(item)
            if result is not None:
                self.on_result(result)

            # 每处理完一帧检查是否有手动触发 LLM 请求
            self._check_manual_llm()

    def _check_manual_llm(self):
        """若收到手动触发请求，立即用当前积累的上下文调用一次 LLM。"""
        if not self.enable_llm:
            return
        if self._llm_now.is_set():
            self._llm_now.clear()
            if self._llm_context:
                self._call_llm()

    def _call_llm(self):
        """用当前积累的上下文调用一次 LLM，成功后清空上下文（线程安全）。"""
        with self._llm_lock:
            if self._llm_busy or not self._llm_context:
                return
            self._llm_busy = True
            prompt = (
                "以下是一段监控画面中按时间顺序的关键帧分析结果：\n"
                + "\n".join(self._llm_context)
                + "\n请用简洁的中文描述画面中发生了什么。"
            )
        try:
            from recognition.telemetry import telemetry_store
            llm_result = reason([], prompt, telemetry=telemetry_store.latest())
            with self._llm_lock:
                self._last_llm_time = time.time()
                self._llm_context = []
            self.on_llm(llm_result)
        except Exception:
            logger.warning("LLM summary request failed", exc_info=True)
        finally:
            with self._llm_lock:
                # A failed provider request must still respect llm_interval;
                # otherwise every OCR result immediately retries and starves inference.
                self._last_llm_time = time.time()
                self._llm_busy = False

    def _process_item(self, item) -> dict | None:
        """
        处理单帧：YOLO（每帧）+ OCR（≤2fps，异步后台线程）
        item 可以是 base64 JPEG 字符串，也可以是 BGR numpy 数组。
        返回结果字典，或 None（忽略）
        """
        # 1. 统一得到 BGR 图（优先直接吃内存帧，避免编解码）
        frame_metadata = {}
        if (
            isinstance(item, tuple)
            and len(item) == 2
            and isinstance(item[1], dict)
        ):
            item, frame_metadata = item
        processing_started_epoch_ms = time.time_ns() / 1_000_000.0
        if isinstance(item, str):
            raw_bytes = base64.b64decode(item)
            nparr = np.frombuffer(raw_bytes, np.uint8)
            frame = cv2.imdecode(nparr, cv2.IMREAD_COLOR)
        else:
            frame = item
        if frame is None:
            return None

        timestamp = time.time() - self._start_time
        self._frame_count += 1
        self._last_frame_shape = list(frame.shape) if hasattr(frame, "shape") else None

        # 2. YOLO 检测（限速，开关可关闭，直接吃内存帧）
        objects = []
        trigger_reason = ""
        now = time.time()
        yolo_ran = False
        yolo_started_epoch_ms = None
        yolo_finished_epoch_ms = None
        yolo_error = ""
        ocr_submitted = False
        plate_ran = False
        plate_error = self._last_plate_error

        do_yolo = self.enable_yolo and (
            self.yolo_interval <= 0 or (now - self._last_yolo_time) >= self.yolo_interval
        )
        if do_yolo:
            yolo_ran = True
            self._last_yolo_time = now
            yolo_started_epoch_ms = time.time_ns() / 1_000_000.0
            try:
                if self.enable_tracking:
                    det_result = track_objects_bgr(
                        frame, device=self.device, conf=self.conf, classes=self.classes
                    )
                else:
                    det_result = detect_objects_bgr(
                        frame, device=self.device, conf=self.conf, classes=self.classes
                    )
                objects = det_result["objects"]
                self._last_yolo_error = ""
            except Exception as e:
                yolo_error = str(e)
                self._last_yolo_error = yolo_error
                logger.exception("YOLO inference failed")
                objects = [dict(obj) for obj in self._last_objects]
            finally:
                yolo_finished_epoch_ms = time.time_ns() / 1_000_000.0
        else:
            # 未到 YOLO 间隔，沿用上一次检测结果（框不消失，只是更新变慢）
            objects = [dict(obj) for obj in self._last_objects]
            yolo_error = self._last_yolo_error

        if self.enable_plate and objects and ((now - self._last_plate_time) >= self.plate_interval):
            self._last_plate_time = now
            plate_ran = True
            try:
                license_plates, plate_error = recognize_vehicle_plates(
                    frame,
                    objects,
                    self._plate_recognizer,
                    self._plate_fusion,
                    min_score=self.plate_min_score,
                )
                self._latest_license_plates = license_plates
                self._last_plate_error = plate_error
            except Exception as e:
                plate_error = str(e)
                self._last_plate_error = plate_error
                logger.exception("License plate recognition failed")

        objects = self._attach_plate_results(objects, self._latest_license_plates)
        self._last_objects = objects

        # 3. OCR（限速 ≤2fps，开关可关闭）→ 交给后台线程，不阻塞 YOLO
        if self.enable_ocr and ((now - self._last_ocr_time) >= self.ocr_interval):
            self._last_ocr_time = now
            self._ocr_count += 1
            ocr_submitted = True
            trigger_reason = "OCR周期触发"
            self._submit_ocr(frame, timestamp, objects)

        # 4. 读取最新 OCR 结果（异步回填，可能比画面略有滞后，但不影响流畅度）
        with self._ocr_lock:
            ocr_content = self._latest_ocr["content"]
            ocr_texts = self._latest_ocr["texts"]
            ocr_error = self._latest_ocr.get("error", "")

        # 检测框由前端在 canvas 上直接绘制，后端无需回传标注图，
        # 避免每帧都编码/传输整张 JPEG base64 造成卡顿。

        result_ready_epoch_ms = time.time_ns() / 1_000_000.0
        timing = {}
        if frame_metadata:
            source_epoch_ms = frame_metadata.get("source_estimated_epoch_ms")
            submitted_epoch_ms = frame_metadata.get("submitted_epoch_ms")
            timestamp_kind = frame_metadata.get("timestamp_kind", "unavailable")
            timing = {
                **frame_metadata,
                "processing_started_epoch_ms": round(processing_started_epoch_ms, 3),
                "result_ready_epoch_ms": round(result_ready_epoch_ms, 3),
                "queue_ms": round(
                    max(0.0, processing_started_epoch_ms - submitted_epoch_ms), 3
                ) if submitted_epoch_ms is not None else None,
                "yolo_ms": round(
                    yolo_finished_epoch_ms - yolo_started_epoch_ms, 3
                ) if yolo_started_epoch_ms is not None else 0.0,
                "server_pipeline_ms": round(
                    max(0.0, result_ready_epoch_ms - source_epoch_ms), 3
                ) if source_epoch_ms is not None else None,
                "processing_ms": round(
                    max(0.0, result_ready_epoch_ms - processing_started_epoch_ms), 3
                ),
                "post_decode_ms": round(
                    max(0.0, result_ready_epoch_ms - frame_metadata.get("decoded_epoch_ms")), 3
                ) if frame_metadata.get("decoded_epoch_ms") is not None else None,
                "latency_scope": (
                    "end_to_end" if timestamp_kind == "absolute_epoch_pts" else "post_ingest"
                ),
                "timestamp_kind": timestamp_kind,
            }

        return {
            "type": "result",
            "timestamp": round(timestamp, 3),
            "objects": objects,
            "license_plates": self._latest_license_plates,
            "ocr_content": ocr_content,
            "ocr_texts": ocr_texts,
            "timing": timing,
            "trigger_reason": trigger_reason,
            "fps": round(self._frame_count / max(0.001, time.time() - self._start_time), 1),
            "ocr_fps": round(self._ocr_count / max(0.001, time.time() - self._start_time), 2),
            "debug": {
                "enable_yolo": self.enable_yolo,
                "enable_ocr": self.enable_ocr,
                "enable_llm": self.enable_llm,
                "enable_tracking": self.enable_tracking,
                "enable_plate": self.enable_plate,
                "yolo_ran": yolo_ran,
                "yolo_error": yolo_error,
                "plate_ran": plate_ran,
                "plate_error": plate_error,
                "plate_count": len(self._latest_license_plates),
                "object_count": len(objects),
                "ocr_submitted": ocr_submitted,
                "ocr_completed": self._ocr_completed_count,
                "ocr_error": ocr_error,
                "ocr_text_count": len(ocr_texts),
                "frame_shape": self._last_frame_shape,
            },
        }

    @staticmethod
    def _attach_plate_results(objects, license_plates):
        if not objects or not license_plates:
            return objects
        by_track = {
            int(item["track_id"]): item
            for item in license_plates
            if item.get("track_id") is not None and item.get("plate")
        }
        enriched = []
        for obj in objects:
            copied = dict(obj)
            track_id = copied.get("track_id")
            if track_id is not None and int(track_id) in by_track:
                plate = by_track[int(track_id)]
                copied["plate"] = plate["plate"]
                copied["plate_score"] = plate.get("score", 0.0)
                copied["plate_samples"] = plate.get("samples", 0)
            enriched.append(copied)
        return enriched

    @staticmethod
    def _format_object_summary(objects):
        parts = []
        for obj in objects:
            name = str(obj.get("type", ""))
            if obj.get("track_id") is not None:
                name += f"#{obj['track_id']}"
            if obj.get("plate"):
                name += f"({obj['plate']})"
            if name:
                parts.append(name)
        return "、".join(parts) or "无"

    def _submit_ocr(self, frame_bgr, timestamp, objects):
        """把当前帧投递给 OCR 后台线程（只保留最新一帧，旧帧丢弃）。"""
        ocr_frame, scale = self._resize_for_ocr(frame_bgr)
        try:
            self._ocr_queue.put_nowait((ocr_frame, scale, timestamp, objects))
        except queue.Full:
            try:
                self._ocr_queue.get_nowait()
                self._ocr_queue.put_nowait((ocr_frame, scale, timestamp, objects))
            except queue.Empty:
                pass

    @staticmethod
    def _resize_for_ocr(frame_bgr, max_side=960):
        h, w = frame_bgr.shape[:2]
        side = max(h, w)
        if side <= max_side:
            return frame_bgr.copy(), 1.0
        scale = max_side / side
        resized = cv2.resize(
            frame_bgr,
            (max(1, round(w * scale)), max(1, round(h * scale))),
            interpolation=cv2.INTER_AREA,
        )
        return resized, scale

    @staticmethod
    def _scale_ocr_boxes(ocr_texts, scale):
        if not ocr_texts or scale == 1.0:
            return ocr_texts
        inv = 1.0 / scale
        scaled = []
        for item in ocr_texts:
            copied = dict(item)
            copied["boxes"] = [[float(x) * inv, float(y) * inv] for x, y in item.get("boxes", [])]
            scaled.append(copied)
        return scaled

    def _ocr_worker_loop(self):
        """OCR 后台线程：独立执行 OCR，完成后回填最新结果并积累 LLM 上下文。"""
        while self._running:
            try:
                item = self._ocr_queue.get(timeout=0.1)
            except queue.Empty:
                continue

            frame_bgr, scale, timestamp, objects = item
            try:
                ocr_result = ocr_recognize(frame_bgr)
                ocr_content = ocr_result["content"]
                ocr_texts = self._scale_ocr_boxes(ocr_result["texts"], scale)
                ocr_error = ""
            except Exception as e:
                logger.exception("OCR inference failed")
                ocr_content = ""
                ocr_texts = []
                ocr_error = str(e)

            with self._ocr_lock:
                self._latest_ocr = {"content": ocr_content, "texts": ocr_texts, "error": ocr_error}
                self._ocr_completed_count += 1

            self.on_result({
                "type": "result",
                "timestamp": round(timestamp, 3),
                "objects": objects,
                "license_plates": self._latest_license_plates,
                "ocr_content": ocr_content,
                "ocr_texts": ocr_texts,
                "trigger_reason": "OCR完成",
                "fps": round(self._frame_count / max(0.001, time.time() - self._start_time), 1),
                "ocr_fps": round(self._ocr_completed_count / max(0.001, time.time() - self._start_time), 2),
                "debug": {
                    "enable_yolo": self.enable_yolo,
                    "enable_ocr": self.enable_ocr,
                    "enable_llm": self.enable_llm,
                    "enable_tracking": self.enable_tracking,
                    "enable_plate": self.enable_plate,
                    "yolo_ran": False,
                    "yolo_error": self._last_yolo_error,
                    "plate_ran": False,
                    "plate_error": self._last_plate_error,
                    "plate_count": len(self._latest_license_plates),
                    "object_count": len(objects),
                    "ocr_submitted": False,
                    "ocr_completed": self._ocr_completed_count,
                    "ocr_error": ocr_error,
                    "ocr_text_count": len(ocr_texts),
                    "frame_shape": self._last_frame_shape,
                },
            })

            # 记录到 LLM 上下文（LLM 关闭时也积累，方便重新打开后立即有内容）
            obj_names = self._format_object_summary(objects)
            with self._llm_lock:
                self._llm_context.append(
                    f"[{timestamp:.1f}s] 物体：{obj_names}，文字：{ocr_content or '无'}"
                )
                # 上下文只保留最近 50 条，避免 LLM 长时间关闭时内存无限增长
                if len(self._llm_context) > 50:
                    self._llm_context = self._llm_context[-50:]

            # 检查 LLM 自动触发（达到间隔则总结）
            if self.enable_llm and (time.time() - self._last_llm_time) >= self.llm_interval:
                self._call_llm()
