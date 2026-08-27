# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: common/visualization.py
@date: 2026-08-25
@desc: 可视化工具：在图片上绘制检测框和文字框（从 utils/visualization.py 迁移）
      检测框用绿色，OCR 文字框用蓝色。
"""

import base64
import io

from PIL import Image, ImageDraw, ImageFont


def _get_font(size=20):
    """获取字体，优先用系统中文字体，避免中文乱码。"""
    font_paths = [
        "C:/Windows/Fonts/msyh.ttc",
        "C:/Windows/Fonts/simhei.ttf",
        "C:/Windows/Fonts/simsun.ttc",
    ]
    for fp in font_paths:
        try:
            return ImageFont.truetype(fp, size)
        except OSError:
            continue
    return ImageFont.load_default()


def draw_annotations(image_path, detections, ocr_texts):
    """
    在图片上绘制检测框和 OCR 文字框，返回带标注的图片对象。

    :param image_path: 本地图片路径
    :param detections: 检测结果列表，元素含 type / score / boxes（x1,y1,x2,y2）
    :param ocr_texts: OCR 文字列表，元素含 text / score / boxes（四点坐标）
    :return: PIL.Image 对象（RGB）
    """
    img = Image.open(image_path)
    if img.mode != "RGB":
        img = img.convert("RGB")

    draw = ImageDraw.Draw(img)
    font = _get_font()

    # 检测框（绿色）
    for det in detections:
        x1, y1, x2, y2 = det["boxes"]
        draw.rectangle([x1, y1, x2, y2], outline=(0, 255, 0), width=3)
        label = f"{det['type']} {det['score']:.2f}"
        draw.text((x1, max(0, y1 - 24)), label, fill=(0, 255, 0), font=font)

    # OCR 文字框（蓝色）
    for item in ocr_texts:
        pts = item["boxes"]
        if len(pts) < 4:
            continue
        xy = [tuple(p) for p in pts]
        draw.polygon(xy, outline=(0, 100, 255))
        x, y = pts[0]
        draw.text((x, max(0, y - 20)), item["text"][:20], fill=(0, 100, 255), font=font)

    return img


def image_to_base64(img):
    """将 PIL.Image 转成 base64 字符串（JPEG）。"""
    buf = io.BytesIO()
    img.save(buf, format="JPEG", quality=90)
    return base64.b64encode(buf.getvalue()).decode("utf-8")
