# -*- coding: utf-8 -*-
"""Benchmark YOLO model candidates on a local video."""

from __future__ import annotations

import argparse
import statistics
import time
from pathlib import Path

import cv2

from recognition.yolo_detector import detect_objects_bgr, prewarm, resolve_model_path

PROJECT_ROOT = Path(__file__).resolve().parent.parent


def _sample_frames(video_path: Path, max_frames: int, stride: int):
    cap = cv2.VideoCapture(str(video_path))
    if not cap.isOpened():
        raise FileNotFoundError(f"Unable to open video: {video_path}")

    frames = []
    index = 0
    while len(frames) < max_frames:
        ok, frame = cap.read()
        if not ok:
            break
        if index % stride == 0:
            frames.append(frame)
        index += 1
    cap.release()
    return frames


def benchmark_model(model_path: Path, frames, device: str, conf: float, imgsz: int):
    resolved = resolve_model_path(model_path)
    prewarm(device=device, model_path=resolved, conf=conf, imgsz=imgsz)

    times = []
    object_counts = []
    for frame in frames:
        started = time.perf_counter()
        result = detect_objects_bgr(
            frame,
            model_path=resolved,
            conf=conf,
            imgsz=imgsz,
            device=device,
        )
        elapsed = time.perf_counter() - started
        times.append(elapsed)
        object_counts.append(len(result["objects"]))

    avg_ms = statistics.mean(times) * 1000 if times else 0.0
    p95_ms = statistics.quantiles(times, n=20)[18] * 1000 if len(times) >= 20 else avg_ms
    fps = 1000.0 / avg_ms if avg_ms > 0 else 0.0
    return {
        "model": str(resolved),
        "frames": len(frames),
        "avg_ms": avg_ms,
        "p95_ms": p95_ms,
        "fps": fps,
        "avg_objects": statistics.mean(object_counts) if object_counts else 0.0,
    }


def main():
    parser = argparse.ArgumentParser(description="Benchmark local YOLO model candidates.")
    parser.add_argument("--video", default=str(PROJECT_ROOT / "data" / "videos" / "test.mp4"))
    parser.add_argument("--models", nargs="+", default=[
        str(PROJECT_ROOT / "models" / "yolo11s.pt"),
        str(PROJECT_ROOT / "yolov8s.pt"),
    ])
    parser.add_argument("--device", default="auto")
    parser.add_argument("--conf", type=float, default=0.25)
    parser.add_argument("--imgsz", type=int, default=640)
    parser.add_argument("--frames", type=int, default=120)
    parser.add_argument("--stride", type=int, default=1)
    args = parser.parse_args()

    frames = _sample_frames(Path(args.video), max_frames=args.frames, stride=max(1, args.stride))
    if not frames:
        raise RuntimeError(f"No frames sampled from video: {args.video}")

    rows = []
    for model in args.models:
        path = Path(model)
        if not path.exists():
            rows.append({"model": str(path), "error": "missing"})
            continue
        try:
            rows.append(benchmark_model(path, frames, args.device, args.conf, args.imgsz))
        except Exception as exc:
            rows.append({"model": str(path), "error": str(exc)})

    print("model\tframes\tavg_ms\tp95_ms\tfps\tavg_objects\terror")
    for row in rows:
        if "error" in row:
            print(f"{row['model']}\t-\t-\t-\t-\t-\t{row['error']}")
        else:
            print(
                f"{row['model']}\t{row['frames']}\t{row['avg_ms']:.1f}\t"
                f"{row['p95_ms']:.1f}\t{row['fps']:.1f}\t{row['avg_objects']:.2f}\t"
            )


if __name__ == "__main__":
    main()
