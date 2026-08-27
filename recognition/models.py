# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/models.py
@date: 2026-08-25
@desc: 识别模块数据模型
      RecognitionHistory：识别历史记录。
      设计要点：
      - 图片历史只存文字结果，上传视频则保存在受保护的私有目录中；
      - 按用户隔离（ForeignKey → User），每个用户只能看到自己的历史；
      - One record per recognition session, updated as results arrive.
"""

import hashlib
import secrets
import uuid
from datetime import timedelta
from pathlib import Path

from django.conf import settings
from django.db import models
from django.utils import timezone


class CompanionDevice(models.Model):
    """A paired Android controller or companion display."""

    device_id = models.UUIDField(default=uuid.uuid4, unique=True, editable=False)
    name = models.CharField(max_length=80)
    controller_model = models.CharField(max_length=120, blank=True, default="")
    platform = models.CharField(max_length=40, default="android")
    token_hash = models.CharField(max_length=64, editable=False)
    last_ip = models.GenericIPAddressField(null=True, blank=True)
    last_seen = models.DateTimeField(null=True, blank=True)
    is_enabled = models.BooleanField(default=True)
    paired_by = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        null=True,
        blank=True,
        on_delete=models.SET_NULL,
        related_name="companion_devices",
    )
    created_at = models.DateTimeField(auto_now_add=True)

    class Meta:
        ordering = ["-last_seen", "-created_at"]

    @staticmethod
    def hash_token(token):
        return hashlib.sha256(token.encode("utf-8")).hexdigest()

    @classmethod
    def create_with_token(cls, **fields):
        token = secrets.token_urlsafe(32)
        device = cls.objects.create(token_hash=cls.hash_token(token), **fields)
        return device, token

    def accepts_token(self, token):
        return bool(token) and secrets.compare_digest(self.token_hash, self.hash_token(token))

    def __str__(self):
        return self.name


class RecognitionHistory(models.Model):
    """识别历史记录（按用户隔离，动态裁剪，只存文本）。"""

    SOURCE_CHOICES = [
        ("image", "图片"),
        ("video", "视频"),
        ("camera", "实时相机"),
        ("rtmp", "无人机直播"),
        ("realtime", "实时（旧版）"),
    ]
    STATUS_CHOICES = [
        ("active", "进行中"),
        ("completed", "已完成"),
        ("error", "异常"),
    ]

    user = models.ForeignKey(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="recognition_histories",
        verbose_name="所属用户",
    )
    source_type = models.CharField(max_length=20, choices=SOURCE_CHOICES, verbose_name="来源类型")
    session_key = models.CharField(max_length=64, blank=True, default="", db_index=True, verbose_name="会话标识")
    title = models.CharField(max_length=200, blank=True, default="", verbose_name="会话名称")
    status = models.CharField(max_length=20, choices=STATUS_CHOICES, default="completed", verbose_name="状态")
    objects_json = models.TextField(blank=True, default="[]", verbose_name="检测物体（JSON）")
    ocr_text = models.TextField(blank=True, default="", verbose_name="OCR 文字")
    llm_summary = models.TextField(blank=True, default="", verbose_name="语义总结")
    event_count = models.PositiveIntegerField(default=1, verbose_name="结果事件数")
    video_file = models.CharField(max_length=500, blank=True, default="", verbose_name="历史视频文件")
    video_original_name = models.CharField(max_length=255, blank=True, default="", verbose_name="视频原始名称")
    video_content_type = models.CharField(max_length=100, blank=True, default="", verbose_name="视频类型")
    video_size = models.PositiveBigIntegerField(default=0, verbose_name="视频大小")
    video_expires_at = models.DateTimeField(null=True, blank=True, db_index=True, verbose_name="视频过期时间")
    created_at = models.DateTimeField(auto_now_add=True, verbose_name="记录时间")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        ordering = ["-created_at"]
        verbose_name = "识别历史"
        verbose_name_plural = "识别历史"
        constraints = [
            models.UniqueConstraint(
                fields=["user", "session_key"],
                condition=~models.Q(session_key=""),
                name="unique_user_history_session",
            ),
        ]

    def __str__(self):
        return f"{self.user}@{self.source_type} {self.created_at:%Y-%m-%d %H:%M:%S}"

    def video_path(self):
        """Return the validated absolute path of this record's private video."""
        if not self.video_file:
            return None
        root = Path(settings.PRIVATE_VIDEO_ROOT).resolve()
        candidate = (root / self.video_file).resolve()
        try:
            candidate.relative_to(root)
        except ValueError:
            return None
        return candidate

    @classmethod
    def add(
        cls,
        user,
        source_type,
        objects=None,
        ocr_text="",
        llm_summary="",
        keep=200,
        session_key="",
        title="",
        status="completed",
    ):
        """
        新增一条历史记录，并动态删除该用户超出 keep 条的最旧记录。

        :param user: Django User 实例
        :param source_type: "image" / "video" / "camera" / "rtmp"
        :param objects: 检测物体列表，元素含 type 字段（或 dict）
        :param ocr_text: OCR 识别文字
        :param llm_summary: LLM 语义总结
        :param keep: 每个用户最多保留的会话数，默认 200
        """
        import json

        obj_types = []
        if objects:
            obj_types = list(dict.fromkeys(o.get("type", o) for o in objects if (o.get("type") if isinstance(o, dict) else o)))

        record = cls.objects.create(
            user=user,
            source_type=source_type,
            session_key=session_key,
            title=title,
            status=status,
            objects_json=json.dumps(obj_types, ensure_ascii=False),
            ocr_text=ocr_text or "",
            llm_summary=llm_summary or "",
        )

        cls._trim(user, keep)
        return record

    @classmethod
    def upsert_session(
        cls,
        user,
        source_type,
        session_key,
        objects=None,
        ocr_text="",
        llm_summary="",
        title="",
        status="active",
        keep=200,
    ):
        """Create or update one durable history row for a recognition session."""
        import json

        record = cls.objects.filter(user=user, session_key=session_key).first()
        if record is None:
            return cls.add(
                user,
                source_type,
                objects=objects,
                ocr_text=ocr_text,
                llm_summary=llm_summary,
                keep=keep,
                session_key=session_key,
                title=title,
                status=status,
            )

        try:
            previous_objects = json.loads(record.objects_json or "[]")
        except (TypeError, json.JSONDecodeError):
            previous_objects = []
        incoming_objects = [
            o.get("type", o) if isinstance(o, dict) else o
            for o in (objects or [])
        ]
        merged_objects = list(dict.fromkeys(
            str(item) for item in [*previous_objects, *incoming_objects] if item
        ))

        def merge_text(previous, incoming, limit):
            incoming = (incoming or "").strip()
            previous = (previous or "").strip()
            if not incoming or incoming in previous:
                return previous
            return f"{previous}\n\n{incoming}".strip()[-limit:]

        record.source_type = source_type
        record.title = title or record.title
        record.status = status
        record.objects_json = json.dumps(merged_objects, ensure_ascii=False)
        record.ocr_text = merge_text(record.ocr_text, ocr_text, 8000)
        record.llm_summary = merge_text(record.llm_summary, llm_summary, 12000)
        record.event_count += 1
        record.save(update_fields=[
            "source_type", "title", "status", "objects_json", "ocr_text",
            "llm_summary", "event_count", "updated_at",
        ])
        cls._trim(user, keep)
        return record

    @classmethod
    def _trim(cls, user, keep):
        """只保留该用户最近的 keep 条，删除更旧的历史。"""
        ids_to_delete = list(
            cls.objects.filter(user=user)
            .order_by("-created_at")
            .values_list("id", flat=True)[keep:]
        )
        if ids_to_delete:
            cls.objects.filter(id__in=ids_to_delete).delete()


class VideoRetentionPolicy(models.Model):
    """Per-user retention period for saved uploaded videos."""

    DEFAULT_DAYS = 30
    user = models.OneToOneField(
        settings.AUTH_USER_MODEL,
        on_delete=models.CASCADE,
        related_name="video_retention_policy",
        verbose_name="所属用户",
    )
    retention_days = models.PositiveIntegerField(default=DEFAULT_DAYS, verbose_name="视频保留天数")
    updated_at = models.DateTimeField(auto_now=True, verbose_name="更新时间")

    class Meta:
        verbose_name = "视频保留策略"
        verbose_name_plural = "视频保留策略"

    def __str__(self):
        return f"{self.user}: {self.retention_days or '永久'}"

    @classmethod
    def days_for(cls, user):
        policy, _ = cls.objects.get_or_create(user=user)
        return policy.retention_days


def video_expiration_for(user, *, from_time=None):
    """Calculate an expiry using the user's current policy; 0 means forever."""
    days = VideoRetentionPolicy.days_for(user)
    if days == 0:
        return None
    return (from_time or timezone.now()) + timedelta(days=days)


def cleanup_expired_videos(*, user=None, now=None):
    """Remove expired video files while preserving their recognition summaries."""
    query = RecognitionHistory.objects.exclude(video_file="").filter(
        video_expires_at__isnull=False,
        video_expires_at__lte=now or timezone.now(),
    )
    if user is not None:
        query = query.filter(user=user)

    removed = 0
    for record in query.iterator():
        path = record.video_path()
        try:
            if path is not None:
                path.unlink(missing_ok=True)
        except OSError:
            continue
        RecognitionHistory.objects.filter(pk=record.pk).update(
            video_file="",
            video_size=0,
            video_content_type="",
            video_expires_at=None,
        )
        removed += 1
    return removed


def apply_video_retention(user, days):
    """Update a policy and recalculate expiry for all of the user's saved videos."""
    VideoRetentionPolicy.objects.update_or_create(user=user, defaults={"retention_days": days})
    records = RecognitionHistory.objects.filter(user=user).exclude(video_file="")
    if days == 0:
        records.update(video_expires_at=None)
    else:
        for record in records.only("pk", "created_at"):
            RecognitionHistory.objects.filter(pk=record.pk).update(
                video_expires_at=record.created_at + timedelta(days=days)
            )
    return cleanup_expired_videos(user=user)


def _delete_history_video(sender, instance, **kwargs):
    path = instance.video_path()
    if path is None:
        return
    try:
        path.unlink(missing_ok=True)
    except OSError:
        pass


models.signals.post_delete.connect(
    _delete_history_video,
    sender=RecognitionHistory,
    dispatch_uid="recognition.delete_history_video",
)
