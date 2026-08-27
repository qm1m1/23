# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/urls.py
@date: 2026-08-25
@desc: 识别模块 URL 路由
"""

from django.urls import path

from . import views

app_name = "recognition"

urlpatterns = [
    path("", views.home, name="home"),
    path("kiosk/", views.kiosk_login_view, name="kiosk_login"),
    path("api/device/discovery/", views.device_discovery_view, name="device_discovery"),
    path("api/device/pair/", views.device_pair_view, name="device_pair"),
    path("api/device/status/", views.device_status_view, name="device_status"),
    path("api/device/hotspot/", views.hotspot_connection_view, name="hotspot_connection"),
    path("api/device/network/", views.server_network_view, name="server_network"),
    path("api/dji-cloud/status/", views.dji_cloud_status_view, name="dji_cloud_status"),
    path("api/dji-cloud/pilot-diagnostic/", views.dji_cloud_pilot_diagnostic_view, name="dji_cloud_pilot_diagnostic"),
    path("api/dji-cloud/live/", views.dji_cloud_live_view, name="dji_cloud_live"),
    path("dji-cloud/pilot/", views.dji_cloud_pilot_h5_view, name="dji_cloud_pilot_h5"),
    path("dji_cloud/pilot/", views.dji_cloud_pilot_h5_view, name="dji_cloud_pilot_h5_legacy"),
    path("api/config/", views.config_view, name="config"),
    path("api/config/test/", views.config_test_view, name="config_test"),
    path("api/config/models/", views.config_models_view, name="config_models"),
    path("api/recognize/", views.recognize_view, name="recognize"),
    path("api/video/stream/", views.video_stream_view, name="video_stream"),
    path("api/rtmp/stream/", views.rtmp_stream_view, name="rtmp_stream"),
    path("api/rtmp/flv/", views.rtmp_flv_view, name="rtmp_flv"),
    path("api/history/", views.history_view, name="history"),
    path("api/history/<int:record_id>/", views.history_detail_view, name="history_detail"),
    path("api/history/<int:record_id>/video/", views.history_video_view, name="history_video"),
    path("api/history/retention/", views.history_retention_view, name="history_retention"),
    path("api/history/export/", views.history_export_view, name="history_export"),
    path("api/history/clear/", views.history_clear_view, name="history_clear"),
]
