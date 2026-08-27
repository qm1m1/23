# -*- coding: utf-8 -*-
"""
License plate recognition helpers for tracked road vehicles.

HyperLPR3 is optional. When it is not installed, callers get a structured
debug error and the realtime pipeline keeps running.
"""

from __future__ import annotations

import logging
import os
import re
import time
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

logger = logging.getLogger(__name__)
PROJECT_ROOT = Path(__file__).resolve().parent.parent

VEHICLE_TYPES = {"car", "truck", "bus", "motorcycle"}


def is_vehicle(obj: dict[str, Any]) -> bool:
    return str(obj.get("type", "")).lower() in VEHICLE_TYPES


def _clip_box(boxes, width: int, height: int):
    if not boxes or len(boxes) != 4:
        return None
    x1, y1, x2, y2 = [float(v) for v in boxes]
    x1 = max(0, min(width - 1, int(round(x1))))
    y1 = max(0, min(height - 1, int(round(y1))))
    x2 = max(0, min(width, int(round(x2))))
    y2 = max(0, min(height, int(round(y2))))
    if x2 <= x1 or y2 <= y1:
        return None
    return x1, y1, x2, y2


def _normalize_plate(value: str) -> str:
    return re.sub(r"\s+", "", str(value or "")).upper()


def _candidate_from_unknown(raw: Any) -> dict[str, Any] | None:
    """Best-effort parser for HyperLPR3 return variants."""
    if raw is None:
        return None

    if isinstance(raw, dict):
        text = (
            raw.get("plate_code")
            or raw.get("plate")
            or raw.get("text")
            or raw.get("code")
            or raw.get("license")
            or ""
        )
        score = raw.get("confidence", raw.get("score", raw.get("conf", 0.0)))
        box = raw.get("box") or raw.get("bbox") or raw.get("plate_box")
        return {"text": _normalize_plate(text), "score": float(score or 0.0), "box": box}

    if isinstance(raw, (list, tuple)):
        text = ""
        score = 0.0
        box = None
        for value in raw:
            if isinstance(value, str) and not text:
                text = value
            elif isinstance(value, (int, float)):
                score = max(score, float(value))
            elif isinstance(value, (list, tuple)) and len(value) >= 4 and box is None:
                box = value
        return {"text": _normalize_plate(text), "score": score, "box": box}

    if isinstance(raw, str):
        return {"text": _normalize_plate(raw), "score": 0.0, "box": None}

    return None


class LicensePlateRecognizer:
    def __init__(self):
        self._catcher = None
        self._load_error = ""

    @property
    def available(self) -> bool:
        self._ensure_loaded()
        return self._catcher is not None

    @property
    def load_error(self) -> str:
        self._ensure_loaded()
        return self._load_error

    def _ensure_loaded(self):
        if self._catcher is not None or self._load_error:
            return
        try:
            # HyperLPR3 0.1.x uses HOMEPATH without HOMEDRIVE on Windows,
            # which otherwise resolves to an unwritable ``\Users`` path on
            # whichever drive contains the project. Keep its downloaded models
            # in the project's ignored model-asset directory instead.
            hyperlpr_home = Path(
                os.getenv("UAV_HYPERLPR_HOME", PROJECT_ROOT / "models" / "hyperlpr3")
            ).resolve()
            hyperlpr_home.mkdir(parents=True, exist_ok=True)
            os.environ["HOMEPATH"] = str(hyperlpr_home)

            from hyperlpr3 import LicensePlateCatcher

            self._catcher = LicensePlateCatcher()
        except Exception as exc:
            self._load_error = str(exc)
            logger.info("HyperLPR3 is unavailable: %s", exc)

    def recognize_bgr(self, frame_bgr) -> list[dict[str, Any]]:
        self._ensure_loaded()
        if self._catcher is None:
            return []

        raw_results = self._catcher(frame_bgr)
        if raw_results is None:
            return []
        if isinstance(raw_results, tuple):
            raw_results = list(raw_results)
        if not isinstance(raw_results, list):
            raw_results = [raw_results]

        candidates = []
        for raw in raw_results:
            candidate = _candidate_from_unknown(raw)
            if candidate and candidate["text"]:
                candidates.append(candidate)
        candidates.sort(key=lambda item: item.get("score", 0.0), reverse=True)
        return candidates


@dataclass
class TrackPlateState:
    votes: dict[str, float] = field(default_factory=lambda: defaultdict(float))
    samples: int = 0
    best_plate: str = ""
    best_score: float = 0.0
    updated_at: float = 0.0


class PlateFusionStore:
    def __init__(self, ttl_seconds: float = 30.0):
        self.ttl_seconds = float(ttl_seconds)
        self._states: dict[int, TrackPlateState] = {}

    def update(self, track_id: int, plate: str, score: float, now: float | None = None):
        now = time.time() if now is None else now
        plate = _normalize_plate(plate)
        if not plate:
            return None

        state = self._states.setdefault(int(track_id), TrackPlateState())
        weight = max(0.01, float(score or 0.0))
        state.votes[plate] += weight
        state.samples += 1
        state.updated_at = now
        state.best_plate = max(state.votes.items(), key=lambda item: item[1])[0]
        state.best_score = max(state.best_score, float(score or 0.0))
        return self.get(track_id)

    def get(self, track_id: int):
        state = self._states.get(int(track_id))
        if not state or not state.best_plate:
            return None
        return {
            "track_id": int(track_id),
            "plate": state.best_plate,
            "score": round(state.best_score, 4),
            "samples": state.samples,
        }

    def prune(self, active_track_ids: set[int], now: float | None = None):
        now = time.time() if now is None else now
        for track_id, state in list(self._states.items()):
            expired = (now - state.updated_at) > self.ttl_seconds
            if expired and track_id not in active_track_ids:
                self._states.pop(track_id, None)


def recognize_vehicle_plates(
    frame_bgr,
    objects: list[dict[str, Any]],
    recognizer: LicensePlateRecognizer,
    fusion: PlateFusionStore,
    min_score: float = 0.5,
) -> tuple[list[dict[str, Any]], str]:
    if frame_bgr is None or not objects:
        return [], ""

    if not recognizer.available:
        return [], recognizer.load_error or "HyperLPR3 is not available"

    height, width = frame_bgr.shape[:2]
    results = []
    active_track_ids = {int(o["track_id"]) for o in objects if o.get("track_id") is not None}

    for obj in objects:
        if not is_vehicle(obj) or obj.get("track_id") is None:
            continue

        clipped = _clip_box(obj.get("boxes"), width, height)
        if clipped is None:
            continue
        x1, y1, x2, y2 = clipped
        roi = frame_bgr[y1:y2, x1:x2]
        if roi.size == 0:
            continue

        candidates = recognizer.recognize_bgr(roi)
        if not candidates:
            fused = fusion.get(int(obj["track_id"]))
            if fused:
                results.append(fused)
            continue

        best = candidates[0]
        if float(best.get("score", 0.0)) >= min_score:
            fused = fusion.update(int(obj["track_id"]), best["text"], float(best.get("score", 0.0)))
        else:
            fused = fusion.get(int(obj["track_id"]))
        if fused:
            results.append(fused)

    fusion.prune(active_track_ids)
    return results, ""
