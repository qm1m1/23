# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/video_processor.py
@date: 2026-08-25
@desc: 视频流式识别模块（实时 UAV 系统）
      YOLO 每帧跑，检测结果实时推送；
      OCR 只在关键帧触发，结果实时推送；
      LLM 积累到一定量或视频结束时一次性推理。
      结果通过生成器（Generator）返回，供 SSE 流式推送。
"""

"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/video_processor.py
@date: 2026-08-25
@desc: 视频流式识别模块（实时 UAV 系统）
      YOLO 每帧跑，检测结果实时推送；
      OCR 只在关键帧触发，结果实时推送；
      LLM 积累到一定量或视频结束时一次性推理。
      结果通过生成器（Generator）返回，供 SSE 流式推送。
"""

import os
import re
import subprocess
import time
import uuid
from pathlib import Path

import cv2
import numpy as np

from common.visualization import draw_annotations, image_to_base64
from recognition.deepseek_reasoning import reason
from recognition.local_ocr import recognize_text_bgr as ocr_recognize_bgr
from recognition.yolo_detector import detect_objects_bgr, prewarm


_SHOWINFO_PTS_RE = re.compile(r"\bpts_time:(-?(?:\d+(?:\.\d*)?|\.\d+))")


def _creationflags():
    """Keep bundled FFmpeg subprocesses from opening console windows."""
    return subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0


class RtmpTimestampMapper:
    """Resolve absolute encoder PTS or anchor ordinary relative RTMP PTS."""

    ABSOLUTE_EPOCH_THRESHOLD = 946684800.0  # 2000-01-01 UTC

    def __init__(self):
        self._anchor_pts = None
        self._anchor_epoch_ms = None
        self._last_pts = None
        self.timestamp_kind = "unavailable"

    def map(self, pts_seconds, observed_epoch_ms):
        if pts_seconds is None:
            return None

        pts_seconds = float(pts_seconds)
        observed_epoch_ms = float(observed_epoch_ms)
        if pts_seconds >= self.ABSOLUTE_EPOCH_THRESHOLD:
            self._last_pts = pts_seconds
            self.timestamp_kind = "absolute_epoch_pts"
            return pts_seconds * 1000.0

        self.timestamp_kind = "ingest_anchored_relative_pts"
        if (
            self._anchor_pts is None
            or (self._last_pts is not None and pts_seconds < self._last_pts - 0.5)
        ):
            # RTMP timestamps are relative. Anchor the first observed PTS to the
            # server clock and reset the anchor if the publisher restarts.
            self._anchor_pts = pts_seconds
            self._anchor_epoch_ms = observed_epoch_ms

        self._last_pts = pts_seconds
        return self._anchor_epoch_ms + (pts_seconds - self._anchor_pts) * 1000.0


def _parse_showinfo_pts(line):
    match = _SHOWINFO_PTS_RE.search(line)
    return float(match.group(1)) if match else None


class VideoFrameSampler:
    """
    视频智能抽帧器（流式版）。
    """

    def __init__(
        self,
        scene_change_threshold: float = 0.4,
        motion_threshold: float = 0.15,
        llm_interval_seconds: float = 15.0,
    ):
        self.scene_change_threshold = scene_change_threshold
        self.motion_threshold = motion_threshold
        # LLM 间隔（默认 15 秒，可在前端调节，下限 5 秒）
        self.llm_interval_seconds = max(5.0, float(llm_interval_seconds))

        self.prev_hist = None
        self.prev_objects = []
        self.prev_frame = None
        self.last_trigger_reason = "（初始）"

        self.llm_context_frames = []
        self.last_llm_call_time = time.time()
        self._ocr_times = []

    def _compute_histogram(self, frame):
        hists = []
        for i in range(3):
            hist = cv2.calcHist([frame], [i], None, [32], [0, 256])
            hist = hist.flatten() / (hist.sum() + 1e-9)
            hists.extend(hist)
        return np.array(hists)

    def _hist_diff(self, h1, h2):
        return float(np.abs(h1 - h2).mean())

    def _motion_score(self, curr, prev):
        if not curr or not prev:
            return 0.0
        curr_areas = [np.prod(o["boxes"][2:4]) for o in curr]
        prev_areas = [np.prod(o["boxes"][2:4]) for o in prev]
        scores = []
        for ca in curr_areas:
            if prev_areas:
                closest = min(prev_areas, key=lambda a: abs(a - ca))
                ratio = max(ca, closest) / (min(ca, closest) + 1e-9)
                scores.append(min(ratio - 1.0, 2.0) / 2.0)
        return float(np.mean(scores)) if scores else 0.0

    def _new_types(self, curr, prev):
        return bool({o["type"] for o in curr} - {o["type"] for o in prev})

    def should_ocr(self, frame, objects, fps, frame_idx):
        """判断当前帧是否触发 OCR。"""
        current_hist = self._compute_histogram(frame)

        # 场景突变
        if self.prev_hist is not None:
            hd = self._hist_diff(current_hist, self.prev_hist)
            if hd > self.scene_change_threshold:
                self.last_trigger_reason = f"场景突变(diff={hd:.2f})"
                self.prev_hist = current_hist
                self.prev_objects = objects
                return True

        # 定时触发（每隔半秒强制检测一次关键帧）
        force_interval = max(3.0, self.llm_interval_seconds * 0.5)
        elapsed = time.time() - self.last_llm_call_time
        if elapsed > force_interval and frame_idx % max(1, int(fps * 0.5)) == 0:
            self.last_trigger_reason = f"定时触发(间隔{elapsed:.0f}s)"
            self.prev_hist = current_hist
            self.prev_objects = objects
            return True

        # 运动剧烈或新物体
        motion = self._motion_score(objects, self.prev_objects)
        new_types = self._new_types(objects, self.prev_objects)
        if motion > self.motion_threshold:
            self.last_trigger_reason = f"运动剧烈(score={motion:.2f})"
        elif new_types:
            self.last_trigger_reason = "新物体类型出现"

        if motion > self.motion_threshold or new_types:
            self.prev_hist = current_hist
            self.prev_objects = objects
            return True

        self.prev_hist = current_hist
        self.prev_objects = objects
        return False

    def should_call_llm(self):
        """检查是否该喂 LLM。"""
        elapsed = time.time() - self.last_llm_call_time
        return elapsed >= self.llm_interval_seconds and len(self.llm_context_frames) > 0

    def add_frame_context(self, timestamp, objects, ocr_text):
        self.llm_context_frames.append({
            "timestamp": timestamp,
            "objects": objects,
            "ocr": ocr_text,
        })

    def build_llm_prompt(self):
        lines = []
        for ctx in self.llm_context_frames:
            ts = ctx["timestamp"]
            objs = "、".join(o["type"] for o in ctx["objects"]) or "无"
            text = ctx["ocr"].strip() or "无"
            lines.append(f"[{ts:.1f}s] 物体：{objs}，文字：{text}")
        return (
            "以下是一段监控视频中按时间顺序的关键帧分析结果：\n"
            + "\n".join(lines)
            + "\n请根据这些帧的内容，用简洁的中文描述画面中发生了什么，包括出现的物体、场景变化和关键事件。"
        )

    def call_llm(self, prompt=None):
        from recognition.telemetry import telemetry_store
        result = reason([], prompt or self.build_llm_prompt(), telemetry=telemetry_store.latest())
        self.last_llm_call_time = time.time()
        self.llm_context_frames = []
        return result

    def estimate_ocr(self, t):
        self._ocr_times.append(t)
        if len(self._ocr_times) > 20:
            self._ocr_times.pop(0)

    def avg_ocr_time(self):
        return float(np.mean(self._ocr_times)) if self._ocr_times else 0.0


def stream_video(
    video_path: str,
    scene_change_threshold: float = 0.4,
    motion_threshold: float = 0.15,
    llm_interval_seconds: float = 15.0,
    device: str = "0",
    conf: float = 0.25,
    classes=None,
):
    """
    流式处理本地视频文件。
    """
    video_path = Path(video_path)
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        yield {"type": "error", "message": f"无法打开视频：{video_path}"}
        return

    fps = cap.get(cv2.CAP_PROP_FPS)
    total_frames = int(cap.get(cv2.CAP_PROP_FRAME_COUNT))
    width = int(cap.get(cv2.CAP_PROP_FRAME_WIDTH))
    height = int(cap.get(cv2.CAP_PROP_FRAME_HEIGHT))

    llm_interval = max(5.0, float(llm_interval_seconds))

    sampler = VideoFrameSampler(
        scene_change_threshold=scene_change_threshold,
        motion_threshold=motion_threshold,
        llm_interval_seconds=llm_interval,
    )

    yield {
        "type": "stats",
        "fps": round(fps, 1),
        "total_frames": total_frames,
        "width": width,
        "height": height,
        "llm_interval": round(llm_interval, 1),
    }

    yield {"type": "loading", "message": "正在加载 YOLO 模型…"}
    try:
        prewarm(device=device)
    except Exception as e:
        yield {"type": "error", "message": f"模型加载失败：{e}"}
        cap.release()
        return
    yield {"type": "ready", "message": "模型就绪，开始播放"}

    frame_idx = 0
    start_time = time.time()
    key_frames_count = 0

    while True:
        ret, frame = cap.read()
        if not ret:
            break

        timestamp = frame_idx / fps if fps > 0 else frame_idx
        frame_idx += 1

        objects = []
        try:
            # 直接吃内存帧，省去每帧落盘 + 读盘两次 I/O
            det_result = detect_objects_bgr(frame, device=device, conf=conf, classes=classes)
            objects = det_result["objects"]
        except Exception:
            pass

        yield {
            "type": "frame",
            "frame_idx": frame_idx,
            "timestamp": round(timestamp, 2),
            "objects": objects,
        }

        ocr_text = ""
        annotated_b64 = ""
        trigger_reason = ""

        if sampler.should_ocr(frame, objects, fps, frame_idx):
            trigger_reason = sampler.last_trigger_reason
            key_frames_count += 1

            t_ocr = time.time()
            try:
                # OCR 也直接吃内存帧（跳过角度分类，实时提速）；仅标注图需落盘一次
                ocr_result = ocr_recognize_bgr(frame, use_cls=False)
                ocr_text = ocr_result["content"]
                ocr_texts = ocr_result["texts"]
                sampler.estimate_ocr(time.time() - t_ocr)

                tmp_path = Path("data") / "uploads" / f"_frame_{uuid.uuid4().hex[:8]}.jpg"
                tmp_path.parent.mkdir(parents=True, exist_ok=True)
                cv2.imwrite(str(tmp_path), frame)
                annotated_img = draw_annotations(str(tmp_path), objects, ocr_texts)
                annotated_b64 = image_to_base64(annotated_img)
                tmp_path.unlink(missing_ok=True)
            except Exception:
                pass

            yield {
                "type": "keyframe",
                "frame_idx": frame_idx,
                "timestamp": round(timestamp, 2),
                "objects": objects,
                "ocr_content": ocr_text,
                "annotated_b64": annotated_b64,
                "trigger_reason": trigger_reason,
            }
            sampler.add_frame_context(timestamp, objects, ocr_text)

        if sampler.should_call_llm():
            try:
                llm_result = sampler.call_llm()
                yield {
                    "type": "llm",
                    "timestamp": round(timestamp, 2),
                    "summary": llm_result,
                }
            except Exception as e:
                yield {"type": "llm", "timestamp": round(timestamp, 2), "summary": f"[LLM失败：{e}]"}

        if frame_idx % 30 == 0:
            elapsed = time.time() - start_time
            speed = frame_idx / elapsed if elapsed > 0 else 0
            yield {
                "type": "progress",
                "frame_idx": frame_idx,
                "total_frames": total_frames,
                "pct": round(frame_idx * 100 / total_frames, 1),
                "speed": round(speed, 1),
                "key_frames": key_frames_count,
            }

    cap.release()

    if sampler.llm_context_frames:
        try:
            llm_result = sampler.call_llm()
            yield {
                "type": "llm",
                "timestamp": round(frame_idx / fps, 1) if fps > 0 else frame_idx,
                "summary": llm_result,
            }
        except Exception as e:
            yield {"type": "llm", "summary": f"[LLM失败：{e}]"}

    total_time = time.time() - start_time
    yield {
        "type": "done",
        "total_frames": frame_idx,
        "total_duration": round(frame_idx / fps, 1) if fps > 0 else 0,
        "key_frames_count": key_frames_count,
        "processing_time": round(total_time, 1),
        "avg_speed": round(frame_idx / total_time, 1) if total_time > 0 else 0,
        "avg_ocr_time": round(sampler.avg_ocr_time(), 3),
        "llm_interval": round(llm_interval, 1),
    }


def _get_ffmpeg_exe():
    """获取 ffmpeg 可执行文件路径，优先用 imageio_ffmpeg 自带的二进制。"""
    try:
        import imageio_ffmpeg
        return imageio_ffmpeg.get_ffmpeg_exe()
    except Exception:
        return "ffmpeg"  # 回退到系统 PATH 中的 ffmpeg


def _ffmpeg_stream_input_args(stream_url):
    """Return low-latency FFmpeg input options for supported LAN streams."""
    args = [
        "-probesize", "100000",
        "-analyzeduration", "500000",
    ]
    if str(stream_url).lower().startswith(("rtsp://", "rtsps://")):
        # TCP avoids opening a dynamic range of UDP/RTP ports and is much less
        # sensitive to Wi-Fi packet loss on the controller hotspot.
        args.extend(["-rtsp_transport", "tcp"])
    args.extend(["-i", stream_url])
    return args


def stream_flv(rtmp_url):
    """
    把 RTMP 直播流实时转封装为 HTTP-FLV（视频 H.264/AAC 原样透传，不重编码）。

    相比逐帧转 JPEG 再推图，这里用 ``-c copy`` 只做容器封装（RTMP → FLV），
    CPU 开销几乎为 0，浏览器端配合 flv.js 走显卡硬解，能达到与 PotPlayer 同级的
    流畅度。返回 bytes 生成器，供 StreamingHttpResponse 流式转发。
    """
    proc = None
    ffmpeg = _get_ffmpeg_exe()
    cmd = [
        ffmpeg, "-hide_banner", "-loglevel", "error",
        # 快速探测，避免大疆流 DTS 乱序导致卡在探测阶段
        *_ffmpeg_stream_input_args(rtmp_url),
        "-c", "copy",       # 视频/音频原样透传，不重编码
        "-f", "flv",        # 封装为 FLV 输出到 stdout
        "-flvflags", "no_duration_filesize",  # 直播流无总时长/文件大小，避免 flv.js 等待元数据
        "-",
    ]
    try:
        proc = subprocess.Popen(
            cmd,
            stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL,
            bufsize=0,
            creationflags=_creationflags(),
        )
        while True:
            chunk = proc.stdout.read(4096)
            if not chunk:
                break
            yield chunk
    except GeneratorExit:
        pass
    finally:
        if proc is not None:
            try:
                proc.terminate()
            except Exception:
                pass


def _ffmpeg_rtmp_reader(rtmp_url, include_timestamps=False):
    """
    用 ffmpeg 子进程拉取 RTMP 直播流，容错解码后输出 MJPEG 帧，转 BGR 推入队列。

    相比 cv2.VideoCapture，ffmpeg 子进程能跳过流里的坏包（如大疆流的
    "Invalid data"），持续解码输出，不会读到 1 帧就提前 EOF。
    返回 (stop_func, frame_queue, reader_thread)，调用 stop_func 可安全停止。
    """
    import queue
    import threading

    frame_queue = queue.Queue(maxsize=5)
    pts_queue = queue.Queue(maxsize=256)
    proc_holder = {}  # 存放 ffmpeg 子进程引用，供 stop 时 terminate

    def _reader():
        proc = None
        stderr_thread = None
        try:
            ffmpeg = _get_ffmpeg_exe()
            cmd = [
                ffmpeg, "-hide_banner", "-loglevel", "info" if include_timestamps else "error",
                # 大疆流 DTS 时间戳非递增（大量重复/回退），会导致 ffmpeg 卡在
                # avformat_find_stream_info() 探测阶段（默认要读 5 秒/5MB）。
                # 这里把探测量调小，强制快速结束探测，1 秒内即可出首帧。
                *_ffmpeg_stream_input_args(rtmp_url),
                "-an",                             # 丢弃音频
                "-flush_packets", "1",             # 每帧立即 flush 到 stdout 管道，否则管道全缓冲导致读不到帧
            ]
            if include_timestamps:
                # showinfo emits one pts_time value per decoded frame. The PTS
                # is relative to the RTMP stream and is anchored below.
                cmd.extend(["-vf", "showinfo"])
            cmd.extend([
                "-f", "image2pipe",                # 图片流输出到管道
                "-vcodec", "mjpeg",                # MJPEG 编码
                "-q:v", "5",                       # 质量
                "-",
            ])
            proc = subprocess.Popen(
                cmd,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE if include_timestamps else subprocess.DEVNULL,
                bufsize=0,
                creationflags=_creationflags(),
            )
            proc_holder["proc"] = proc

            if include_timestamps:
                def _read_pts():
                    for raw_line in iter(proc.stderr.readline, b""):
                        pts = _parse_showinfo_pts(raw_line.decode("utf-8", errors="replace"))
                        if pts is not None:
                            pts_queue.put(pts)

                stderr_thread = threading.Thread(target=_read_pts, daemon=True)
                stderr_thread.start()

            buf = b""
            timestamp_mapper = RtmpTimestampMapper()
            frame_id = 0
            while True:
                chunk = proc.stdout.read(4096)
                if not chunk:
                    break  # ffmpeg 退出或管道关闭
                buf += chunk
                # 解析完整 JPEG 帧（SOI 0xFFD8 → EOI 0xFFD9）
                while True:
                    soi = buf.find(b"\xff\xd8")
                    if soi == -1:
                        break
                    eoi = buf.find(b"\xff\xd9", soi)
                    if eoi == -1:
                        break
                    jpeg = buf[soi:eoi + 2]
                    buf = buf[eoi + 2:]
                    img = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
                    if img is None:
                        continue
                    frame_id += 1
                    output = img
                    if include_timestamps:
                        try:
                            pts_seconds = pts_queue.get(timeout=0.2)
                        except queue.Empty:
                            pts_seconds = None
                        decoded_epoch_ms = time.time_ns() / 1_000_000.0
                        output = {
                            "frame": img,
                            "frame_width": int(img.shape[1]),
                            "frame_height": int(img.shape[0]),
                            "frame_id": frame_id,
                            "stream_pts_ms": (
                                round(pts_seconds * 1000.0, 3)
                                if pts_seconds is not None else None
                            ),
                            "source_estimated_epoch_ms": timestamp_mapper.map(
                                pts_seconds, decoded_epoch_ms
                            ),
                            "timestamp_kind": timestamp_mapper.timestamp_kind,
                            "decoded_epoch_ms": decoded_epoch_ms,
                        }
                    if frame_queue.full():
                        try:
                            frame_queue.get_nowait()
                        except queue.Empty:
                            pass
                    frame_queue.put(output)
        except Exception as e:
            print(f"[Error] RTMP 拉流异常: {e}")
        finally:
            if proc is not None:
                try:
                    proc.terminate()
                except Exception:
                    pass
            if stderr_thread is not None:
                stderr_thread.join(timeout=1)

    def stop():
        """停止拉流：先终止 ffmpeg 子进程，关闭管道以解除 read 阻塞。"""
        p = proc_holder.get("proc")
        if p is not None:
            try:
                p.terminate()
            except Exception:
                pass

    reader_thread = threading.Thread(target=_reader, daemon=True)
    reader_thread.start()
    return stop, frame_queue, reader_thread


def _resize_frame(frame_bgr, max_width=960):
    """把 BGR 帧等比缩放到指定最大宽度（用于统一显示与检测坐标系）。"""
    h, w = frame_bgr.shape[:2]
    if w > max_width:
        scale = max_width / float(w)
        return cv2.resize(frame_bgr, (max_width, int(h * scale)), interpolation=cv2.INTER_AREA)
    return frame_bgr


def _frame_to_b64(frame_bgr, quality=80):
    """把 BGR 帧编码为 JPEG base64 字符串。"""
    import base64

    ok, buf = cv2.imencode(".jpg", frame_bgr, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        return ""
    return base64.b64encode(buf.tobytes()).decode("utf-8")


def stream_rtmp(
    rtmp_url: str,
    device: str = "0",
    conf: float = 0.25,
    classes=None,
    scene_change_threshold: float = 0.4,
    motion_threshold: float = 0.15,
    llm_interval_seconds: float = 15.0,
    detect_interval: float = 0.2,
):
    """
    拉取 RTMP 直播流，流畅推送原始画面，并在后台按检测频率做 YOLO/OCR/LLM。

    推流与检测解耦：主循环把每一帧原始画面都推给前端（流畅播放），
    检测在后台线程按 detect_interval 频率执行，结果（框坐标/OCR/LLM）随帧下发，
    由前端叠加绘制，避免被 YOLO/OCR 的耗时拖成 2~3 帧/秒。
    """
    import queue
    import threading
    import time as _time
    import uuid

    llm_interval = max(5.0, float(llm_interval_seconds))

    yield {"type": "loading", "message": "正在加载 YOLO 模型…"}
    try:
        prewarm(device=device)
    except Exception as e:
        yield {"type": "error", "message": f"模型加载失败：{e}"}
        return

    # 启动后台拉流线程
    stop_reader, frame_queue, reader_thread = _ffmpeg_rtmp_reader(rtmp_url)

    fps = 25.0
    sampler = VideoFrameSampler(
        scene_change_threshold=scene_change_threshold,
        motion_threshold=motion_threshold,
        llm_interval_seconds=llm_interval,
    )

    yield {
        "type": "stats",
        "fps": round(fps, 1),
        "width": 960,
        "height": 0,
        "llm_interval": round(llm_interval, 1),
    }
    yield {"type": "ready", "message": "模型就绪，开始拉取无人机画面"}

    # ---- 后台检测线程的共享状态 ----
    result_lock = threading.Lock()
    latest = {"objects": [], "ocr_texts": [], "ocr_content": ""}
    event_queue = queue.Queue()  # 检测线程回传的非 frame 事件（如 llm）
    detect_input = queue.Queue(maxsize=1)  # 只保留最新一帧待检测，避免堆积
    stop_flag = threading.Event()
    start_time = _time.time()
    detect_count = 0

    def detection_worker():
        nonlocal detect_count
        while not stop_flag.is_set():
            try:
                img = detect_input.get(timeout=1.0)
            except queue.Empty:
                continue

            detect_count += 1
            timestamp = _time.time() - start_time

            objects = []
            try:
                # 直接吃内存帧，省去落盘 + 读盘 I/O
                det_result = detect_objects_bgr(img, device=device, conf=conf, classes=classes)
                objects = det_result["objects"]
            except Exception:
                pass

            ocr_content = ""
            ocr_texts = []
            if sampler.should_ocr(img, objects, fps, detect_count):
                try:
                    ocr_result = ocr_recognize_bgr(img, use_cls=False)
                    ocr_content = ocr_result["content"]
                    ocr_texts = ocr_result["texts"]
                except Exception:
                    pass
                sampler.add_frame_context(timestamp, objects, ocr_content)

            with result_lock:
                latest["objects"] = objects
                latest["ocr_texts"] = ocr_texts
                latest["ocr_content"] = ocr_content

            if sampler.should_call_llm():
                try:
                    summary = sampler.call_llm()
                    event_queue.put({"type": "llm", "timestamp": round(timestamp, 2), "summary": summary})
                except Exception as e:
                    event_queue.put({"type": "llm", "timestamp": round(timestamp, 2), "summary": f"[LLM失败：{e}]"})

    detect_thread = threading.Thread(target=detection_worker, daemon=True)
    detect_thread.start()

    frame_idx = 0
    last_detect_push = _time.time()  # 检测帧的限速
    last_frame_time = _time.time()   # 上次成功收到帧的时间，用于断流判断
    # 拉流已用 -probesize/-analyzeduration 快速探测，正常 1 秒内出首帧。
    first_frame_deadline = _time.time() + 15.0

    try:
        while True:
            # 1) 先把检测线程回传的事件（llm）转发出去
            while True:
                try:
                    yield event_queue.get_nowait()
                except queue.Empty:
                    break

            # 2) 从队列等下一帧，最多等 1 秒
            try:
                frame = frame_queue.get(timeout=1.0)
            except queue.Empty:
                if frame_idx == 0:
                    if _time.time() > first_frame_deadline:
                        yield {"type": "error", "message": "15 秒内未收到视频流，请检查推流地址、网络与推流端状态"}
                        break
                    continue
                if _time.time() - last_frame_time >= 60.0:
                    yield {"type": "error", "message": "视频流长时间无响应，可能已断开"}
                    break
                continue

            last_frame_time = _time.time()
            frame_idx += 1

            # 3) 缩放到显示宽度，编码后流畅推送（不等待检测）
            display = _resize_frame(frame, 960)
            raw_b64 = _frame_to_b64(display)
            dh, dw = display.shape[:2]

            # 4) 按检测频率把当前帧交给后台检测线程（只保留最新一帧）
            now = _time.time()
            if now - last_detect_push >= detect_interval:
                last_detect_push = now
                if detect_input.full():
                    try:
                        detect_input.get_nowait()
                    except queue.Empty:
                        pass
                detect_input.put(display.copy())

            # 5) 读取最新检测结果，随帧一起下发（坐标与显示帧同尺寸）
            with result_lock:
                objects = list(latest["objects"])
                ocr_texts = list(latest["ocr_texts"])
                ocr_content = latest["ocr_content"]

            yield {
                "type": "frame",
                "frame_idx": frame_idx,
                "timestamp": round(_time.time() - start_time, 2),
                "raw_b64": raw_b64,
                "width": dw,
                "height": dh,
                "objects": objects,
                "ocr_texts": ocr_texts,
                "ocr_content": ocr_content,
            }
    finally:
        stop_flag.set()
        stop_reader()
        reader_thread.join(timeout=3)
        detect_thread.join(timeout=3)
