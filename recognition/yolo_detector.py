# -*- coding: utf-8 -*-
"""Local YOLO detection and ByteTrack helpers."""

import logging
import os
from pathlib import Path

import cv2
import numpy as np
import torch
import yaml
from ultralytics import YOLO

PROJECT_ROOT = Path(__file__).resolve().parent.parent
logger = logging.getLogger(__name__)

DEFAULT_MODEL = PROJECT_ROOT / "models" / "yolo11s.pt"
FALLBACK_MODELS = [
    PROJECT_ROOT / "models" / "yolo11s.pt",
    PROJECT_ROOT / "yolo11s.pt",
    PROJECT_ROOT / "yolov8s.pt",
    PROJECT_ROOT / "models" / "yolov8s.pt",
    PROJECT_ROOT / "yolov8x.pt",
]

_model_cache = {}


def _project_path(path):
    if path is None:
        return None
    resolved = Path(path)
    if not resolved.is_absolute():
        resolved = PROJECT_ROOT / resolved
    return resolved


def _configured_model_path():
    env_path = os.getenv("UAV_YOLO_MODEL", "").strip()
    if env_path:
        return _project_path(env_path)

    config_path = PROJECT_ROOT / "config.yaml"
    if not config_path.exists():
        return None
    try:
        config = yaml.safe_load(config_path.read_text(encoding="utf-8")) or {}
    except Exception as exc:
        logger.warning("Failed to read config.yaml for YOLO model path: %s", exc)
        return None

    model_path = (config.get("model") or {}).get("path")
    return _project_path(model_path) if model_path else None


def resolve_model_path(model_path=None):
    explicit = _project_path(model_path)
    if explicit is not None:
        if explicit.exists():
            return explicit
        raise FileNotFoundError(f"YOLO model file does not exist: {explicit}")

    configured = _configured_model_path()
    candidates = []
    if configured is not None:
        candidates.append(configured)
    candidates.extend(FALLBACK_MODELS)

    seen = set()
    for candidate in candidates:
        key = str(candidate)
        if key in seen:
            continue
        seen.add(key)
        if candidate.exists():
            if configured is not None and candidate != configured:
                logger.warning(
                    "Configured YOLO model %s was not found; falling back to %s",
                    configured,
                    candidate,
                )
            return candidate

    expected = ", ".join(str(path) for path in candidates)
    raise FileNotFoundError(f"No YOLO model file found. Checked: {expected}")


def _resolve_device(device):
    requested = str(device or "cpu").strip().lower()
    if requested in ("auto", "cuda", "gpu"):
        if torch.cuda.is_available() and torch.cuda.device_count() > 0:
            return "0"
        return "cpu"

    if requested.isdigit() or requested.startswith("cuda:"):
        if torch.cuda.is_available() and torch.cuda.device_count() > 0:
            return str(device)
        logger.warning("CUDA device %r requested but CUDA is unavailable; falling back to CPU", device)
        return "cpu"

    return str(device or "cpu")


def _get_model(model_path, device):
    model_path = resolve_model_path(model_path)
    resolved_device = _resolve_device(device)
    key = (str(model_path), resolved_device)
    if key not in _model_cache:
        _model_cache[key] = YOLO(str(model_path))
    return _model_cache[key]


def _is_gpu(device):
    return _resolve_device(device).strip().lower() not in ("", "cpu")


def prewarm(device="cpu", model_path=None, conf=0.25, imgsz=640):
    resolved_device = _resolve_device(device)
    model = _get_model(model_path, resolved_device)
    dummy = np.zeros((64, 64, 3), dtype=np.uint8)
    kwargs = {
        "source": dummy,
        "conf": conf,
        "imgsz": imgsz,
        "device": resolved_device,
        "verbose": False,
    }
    if _is_gpu(resolved_device):
        kwargs["half"] = True
    model.predict(**kwargs)
    return True


def _parse_objects(results, classes):
    filter_set = {c.strip().lower() for c in classes} if classes else None

    objects = []
    for result in results:
        names = result.names
        for box in result.boxes:
            cls_id = int(box.cls[0])
            obj_type = names[cls_id]
            if filter_set and obj_type.lower() not in filter_set:
                continue
            objects.append(
                {
                    "score": float(box.conf[0]),
                    "type": obj_type,
                    "boxes": [round(v, 2) for v in box.xyxy[0].tolist()],
                }
            )
    return objects


def _parse_tracked_objects(results, classes):
    filter_set = {c.strip().lower() for c in classes} if classes else None

    objects = []
    for result in results:
        names = result.names
        ids = getattr(result.boxes, "id", None)
        for index, box in enumerate(result.boxes):
            cls_id = int(box.cls[0])
            obj_type = names[cls_id]
            if filter_set and obj_type.lower() not in filter_set:
                continue

            item = {
                "score": float(box.conf[0]),
                "type": obj_type,
                "boxes": [round(v, 2) for v in box.xyxy[0].tolist()],
            }
            if ids is not None:
                item["track_id"] = int(ids[index].item())
            objects.append(item)
    return objects


def detect_objects_bgr(frame_bgr, model_path=None, conf=0.25, imgsz=640, device="cpu", classes=None):
    resolved_device = _resolve_device(device)
    model = _get_model(model_path, resolved_device)
    kwargs = {
        "conf": conf,
        "imgsz": imgsz,
        "device": resolved_device,
        "verbose": False,
    }
    if _is_gpu(resolved_device):
        kwargs["half"] = True
    results = model(frame_bgr, **kwargs)
    return {"objects": _parse_objects(results, classes)}


def track_objects_bgr(
    frame_bgr,
    model_path=None,
    conf=0.25,
    imgsz=640,
    device="cpu",
    classes=None,
    tracker="bytetrack.yaml",
    persist=True,
):
    resolved_device = _resolve_device(device)
    model = _get_model(model_path, resolved_device)
    kwargs = {
        "conf": conf,
        "imgsz": imgsz,
        "device": resolved_device,
        "verbose": False,
        "tracker": tracker,
        "persist": persist,
    }
    if _is_gpu(resolved_device):
        kwargs["half"] = True
    results = model.track(frame_bgr, **kwargs)
    return {"objects": _parse_tracked_objects(results, classes)}


def detect_objects(image_path, model_path=None, conf=0.25, imgsz=640, device="cpu", classes=None):
    frame = cv2.imread(str(image_path), cv2.IMREAD_COLOR)
    if frame is None:
        raise FileNotFoundError(f"Unable to read image: {image_path}")
    return detect_objects_bgr(
        frame,
        model_path=model_path,
        conf=conf,
        imgsz=imgsz,
        device=device,
        classes=classes,
    )
