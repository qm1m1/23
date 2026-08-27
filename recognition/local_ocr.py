# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/local_ocr.py
@date: 2026-08-25
@desc: 本地 OCR 文字识别模块（从 ocr/local_ocr.py 迁移，RapidOCR，基于 onnxruntime）
      完全离线，无需网络调用。
      实时路径直接传入内存中的 BGR 图像（numpy 数组），避免落盘 + 二次解码；
      同时支持关闭角度分类器（use_cls=False）以显著提速。
"""

from pathlib import Path

from rapidocr import RapidOCR

PROJECT_ROOT = Path(__file__).resolve().parent.parent
MODEL_DIR = PROJECT_ROOT / "models" / "rapidocr"

# 引擎单例缓存：按 use_cls 区分。
# use_cls=True   → 带角度分类，适合任意旋转角度的图片（上传图片场景）
# use_cls=False  → 跳过角度分类器，实时场景显著提速（画面文字多为水平）
_engines = {}


def _get_engine(use_cls=True):
    key = bool(use_cls)
    if key not in _engines:
        params = {"Global.model_root_dir": str(MODEL_DIR)}
        if not key:
            params["Global.use_cls"] = False
        _engines[key] = RapidOCR(params=params)
    return _engines[key]


def prewarm(use_cls=False):
    """
    预热 OCR 引擎：提前加载模型到内存并跑一次空推理，
    避免实时识别第一帧因加载模型而卡顿、导致框与画面不对齐。
    """
    import numpy as np

    engine = _get_engine(use_cls=use_cls)
    dummy = np.zeros((320, 320, 3), dtype=np.uint8)
    try:
        engine(dummy)
    except Exception:
        pass
    return True


def _to_dict(result):
    """把 RapidOCR 输出转成统一 dict。"""
    if result is None or not result.txts:
        return {"content": "", "texts": []}

    texts = [
        {
            "text": text,
            "score": float(score),
            "boxes": [[float(x), float(y)] for x, y in box],
        }
        for text, score, box in zip(result.txts, result.scores, result.boxes)
    ]
    return {"content": "\n".join(result.txts), "texts": texts}


def recognize_text(image_path):
    """
    识别本地图片文件中的文字（带角度分类，适合任意角度图片）。

    :param image_path: 本地图片路径
    :return: dict，格式：{"content": str, "texts": [{"text","score","boxes"}, ...]}
    """
    engine = _get_engine(use_cls=True)
    return _to_dict(engine(str(image_path)))


def recognize_text_bgr(frame_bgr, use_cls=False):
    """
    识别内存中 BGR 图像（numpy 数组）的文字，避免落盘与二次解码。

    :param frame_bgr: BGR 图像（numpy 数组，HxWx3）
    :param use_cls: 是否启用角度分类器（实时场景默认 False 以提速）
    :return: dict，格式同 recognize_text
    """
    if frame_bgr is None:
        return {"content": "", "texts": []}

    engine = _get_engine(use_cls=use_cls)
    return _to_dict(engine(frame_bgr))
