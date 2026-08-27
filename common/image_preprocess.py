# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: common/image_preprocess.py
@date: 2026-08-25
@desc: 图片预处理工具：自动压缩超限图片（从 utils/image_preprocess.py 迁移）
      检测接口对图片大小有限制，超过会报错。本模块在检测前自动判断并压缩。
"""

import tempfile
from pathlib import Path

from PIL import Image

# 检测接口的保守限制（留余量）
MAX_BYTES = 3 * 1024 * 1024  # 3MB
MAX_SIDE = 1600  # 最长边像素


def ensure_image_within_limits(image_path, max_bytes=MAX_BYTES, max_side=MAX_SIDE):
    """
    检查图片是否超限，超限则等比缩放 + 压缩，返回可用图片的路径。

    :param image_path: 本地图片路径
    :param max_bytes: 最大文件字节数，默认 3MB
    :param max_side: 最长边最大像素，默认 1600
    :return: 处理后的图片路径（若未超限则原样返回原路径）
    """
    image_path = Path(image_path)
    if not image_path.exists():
        raise FileNotFoundError(f"本地文件不存在：{image_path}")

    file_size = image_path.stat().st_size
    img = Image.open(image_path)
    longest = max(img.size)

    need_resize = longest > max_side
    need_compress = file_size > max_bytes

    if not need_resize and not need_compress:
        img.close()
        return str(image_path)

    if need_resize:
        ratio = max_side / longest
        new_size = (int(img.size[0] * ratio), int(img.size[1] * ratio))
        img = img.resize(new_size, Image.LANCZOS)

    if img.mode in ("RGBA", "P", "LA"):
        img = img.convert("RGB")

    out_path = Path(tempfile.gettempdir()) / f"uav_preprocessed_{image_path.stem}.jpg"
    img.save(out_path, "JPEG", quality=85)
    img.close()

    return str(out_path)
