# -*- coding: utf-8 -*-
"""
@project: UAV_Semantic_Detection_System
@Author: qmm
@file: recognition/routing.py
@date: 2026-08-25
@desc: WebSocket 路由
"""

from django.urls import path

from . import consumers

websocket_urlpatterns = [
    path("ws/recognition/realtime/", consumers.RealtimeConsumer.as_asgi()),
    path("ws/recognition/rtmp/", consumers.RtmpConsumer.as_asgi()),
    path("ws/device/companion/", consumers.CompanionDeviceConsumer.as_asgi()),
    path("ws/device/mqtt-tunnel/", consumers.MqttTunnelConsumer.as_asgi()),
    path("ws/device/status/", consumers.DeviceStatusConsumer.as_asgi()),
]
