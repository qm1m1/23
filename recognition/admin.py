# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/admin.py
@date: 2026-08-25
@desc: Django admin 注册
"""

from django.contrib import admin

from recognition.models import CompanionDevice, RecognitionHistory, VideoRetentionPolicy


@admin.register(RecognitionHistory)
class RecognitionHistoryAdmin(admin.ModelAdmin):
    list_display = ("title", "user", "source_type", "status", "video_size", "video_expires_at", "event_count", "updated_at")
    list_filter = ("source_type", "status")
    search_fields = ("title", "user__username", "ocr_text", "llm_summary")
    ordering = ("-updated_at",)


@admin.register(CompanionDevice)
class CompanionDeviceAdmin(admin.ModelAdmin):
    list_display = ("name", "controller_model", "platform", "last_ip", "last_seen", "is_enabled")
    list_filter = ("platform", "is_enabled")
    search_fields = ("name", "controller_model", "last_ip")
    readonly_fields = ("device_id", "token_hash", "created_at", "last_seen")


@admin.register(VideoRetentionPolicy)
class VideoRetentionPolicyAdmin(admin.ModelAdmin):
    list_display = ("user", "retention_days", "updated_at")
    search_fields = ("user__username",)
