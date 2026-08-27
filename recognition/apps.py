# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/apps.py
@date: 2026-08-25
@desc: Django app 配置
      应用启动时清理残留的临时文件，避免磁盘无限增长。
"""

import os
import logging
import threading
import time
from pathlib import Path

from django.apps import AppConfig
from django.conf import settings

# 需要清理的临时文件前缀
_TMP_PREFIXES = ("upload_", "stream_", "_frame_", "_rt_")
# 超过该时长（秒）的残留文件才清理，避免误删正在处理中的文件
_STALE_SECONDS = 3600  # 1 小时
_VIDEO_CLEANUP_INTERVAL = 3600
_video_cleanup_started = False
_video_cleanup_lock = threading.Lock()
logger = logging.getLogger(__name__)


def _cleanup_stale_uploads():
    """
    清理遗留的临时文件。

    正常流程下，图片/视频/帧临时文件都会在 finally 中即时删除；
    但程序若异常退出（断电、崩溃），会留下孤儿文件。这里启动时兜底清理。
    """
    now = time.time()
    upload_dirs = [
        Path(settings.MEDIA_ROOT) / "uploads",
        Path(settings.BASE_DIR) / "data" / "uploads",
    ]

    for d in upload_dirs:
        if not d.exists():
            continue
        for p in d.iterdir():
            try:
                if not p.is_file():
                    continue
                if not p.name.startswith(_TMP_PREFIXES):
                    continue
                if (now - p.stat().st_mtime) > _STALE_SECONDS:
                    p.unlink()
            except OSError:
                # 单个文件清理失败不影响整体启动
                pass


def _start_video_cleanup_worker():
    """Run expiry cleanup hourly while the desktop service is alive."""
    global _video_cleanup_started
    with _video_cleanup_lock:
        if _video_cleanup_started:
            return
        _video_cleanup_started = True

    def worker():
        # Delay the first pass so migrations and test database setup can finish.
        time.sleep(60)
        while True:
            try:
                from django.db import close_old_connections
                from recognition.models import cleanup_expired_videos
                close_old_connections()
                cleanup_expired_videos()
                close_old_connections()
            except Exception:
                logger.exception("历史视频定期清理失败")
            time.sleep(_VIDEO_CLEANUP_INTERVAL)

    threading.Thread(target=worker, name="history-video-cleanup", daemon=True).start()


class RecognitionConfig(AppConfig):
    default_auto_field = "django.db.models.BigAutoField"
    name = "recognition"

    def ready(self):
        _cleanup_stale_uploads()
        # PyInstaller's Django hook imports installed apps while it analyzes
        # modules.  It must not start network threads in that build process.
        if os.environ.get("UAV_PACKAGING") == "1":
            return
        from recognition.discovery import start_discovery_service
        from recognition.dji_cloud import start_auto_live_arm, start_dji_cloud_mqtt
        from recognition.hotspot_watchdog import start_hotspot_watchdog
        start_discovery_service()
        start_dji_cloud_mqtt()
        start_auto_live_arm()
        start_hotspot_watchdog()
        _start_video_cleanup_worker()
