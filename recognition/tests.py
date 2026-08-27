import time
import asyncio
import json
import tempfile
from datetime import timedelta
from pathlib import Path
from unittest.mock import patch

import numpy as np
from django.contrib.auth import get_user_model
from django.test import SimpleTestCase, TestCase, TransactionTestCase, override_settings
from django.utils import timezone

from recognition.license_plate_recognizer import (
    LicensePlateRecognizer,
    PlateFusionStore,
    recognize_vehicle_plates,
)
from recognition.realtime_engine import RealtimeEngine
from recognition.models import CompanionDevice, RecognitionHistory
from recognition.video_processor import RtmpTimestampMapper, _ffmpeg_stream_input_args, _parse_showinfo_pts
from recognition.views import _async_sse_iter
from recognition.views import _format_local_datetime
from recognition.deepseek_reasoning import build_prompt
from recognition.consumers import RtmpConsumer
from recognition.telemetry import TelemetryStore, format_telemetry, telemetry_store
from recognition.dji_cloud import (
    arm_auto_live_push,
    disarm_auto_live_push,
    get_dji_cloud_status,
    ingest_pilot_state,
    normalize_pilot_osd,
    stop_live_push,
)
from connect_hotspot import windows_wifi_network


class FakePlateRecognizer(LicensePlateRecognizer):
    available = True
    load_error = ""

    def __init__(self, results):
        self.results = results

    def recognize_bgr(self, frame_bgr):
        return self.results


class LicensePlateFusionTests(SimpleTestCase):
    def test_plate_votes_are_fused_by_track_id(self):
        store = PlateFusionStore()

        store.update(7, "粤B12345", 0.82)
        store.update(7, "粤B12345", 0.78)
        store.update(7, "粤B1234S", 0.9)

        fused = store.get(7)
        self.assertEqual(fused["plate"], "粤B12345")
        self.assertEqual(fused["samples"], 3)

    def test_vehicle_roi_plate_binds_to_track(self):
        frame = np.zeros((120, 200, 3), dtype=np.uint8)
        objects = [
            {"type": "car", "score": 0.9, "boxes": [10, 20, 80, 90], "track_id": 3},
            {"type": "person", "score": 0.8, "boxes": [90, 20, 120, 90], "track_id": 4},
        ]
        recognizer = FakePlateRecognizer([{"text": "粤A88888", "score": 0.91}])
        store = PlateFusionStore()

        plates, error = recognize_vehicle_plates(frame, objects, recognizer, store)
        enriched = RealtimeEngine._attach_plate_results(objects, plates)

        self.assertEqual(error, "")
        self.assertEqual(plates[0]["track_id"], 3)
        self.assertEqual(enriched[0]["plate"], "粤A88888")
        self.assertNotIn("plate", enriched[1])


class RtmpTimestampTests(SimpleTestCase):
    def test_rtsp_input_uses_tcp_transport(self):
        args = _ffmpeg_stream_input_args("rtsp://192.168.43.1:8554/live/1")
        self.assertIn("-rtsp_transport", args)
        self.assertEqual(args[-2:], ["-i", "rtsp://192.168.43.1:8554/live/1"])

    def test_rtmp_input_does_not_add_rtsp_transport(self):
        args = _ffmpeg_stream_input_args("rtmp://192.168.43.10:1935/live/stream")
        self.assertNotIn("-rtsp_transport", args)

    def test_showinfo_pts_is_parsed(self):
        line = "[Parsed_showinfo_0] n: 12 pts: 3600 pts_time:0.04 duration: 3600"
        self.assertEqual(_parse_showinfo_pts(line), 0.04)

    def test_relative_pts_is_anchored_to_server_clock(self):
        mapper = RtmpTimestampMapper()
        self.assertEqual(mapper.map(10.0, 100000.0), 100000.0)
        self.assertEqual(mapper.map(10.04, 100060.0), 100040.0)
        self.assertEqual(mapper.timestamp_kind, "ingest_anchored_relative_pts")

    def test_absolute_epoch_pts_is_not_reanchored(self):
        mapper = RtmpTimestampMapper()
        self.assertEqual(mapper.map(1700000000.25, 42.0), 1700000000250.0)
        self.assertEqual(mapper.timestamp_kind, "absolute_epoch_pts")

    def test_timestamp_reset_creates_a_new_anchor(self):
        mapper = RtmpTimestampMapper()
        mapper.map(10.0, 100000.0)
        mapper.map(11.0, 101000.0)
        self.assertEqual(mapper.map(0.0, 105000.0), 105000.0)

    def test_realtime_engine_preserves_frame_timing(self):
        now_ms = time.time_ns() / 1_000_000.0
        engine = RealtimeEngine(
            enable_yolo=False,
            enable_ocr=False,
            enable_llm=False,
            enable_plate=False,
        )
        frame = np.zeros((32, 32, 3), dtype=np.uint8)
        result = engine._process_item((frame, {
            "frame_id": 7,
            "stream_pts_ms": 400.0,
            "source_estimated_epoch_ms": now_ms - 20.0,
            "decoded_epoch_ms": now_ms - 15.0,
            "submitted_epoch_ms": now_ms - 10.0,
        }))

        self.assertEqual(result["timing"]["frame_id"], 7)
        self.assertEqual(result["timing"]["stream_pts_ms"], 400.0)
        self.assertEqual(result["timing"]["timestamp_kind"], "unavailable")
        self.assertEqual(result["timing"]["latency_scope"], "post_ingest")
        self.assertGreaterEqual(result["timing"]["queue_ms"], 0.0)
        self.assertGreaterEqual(result["timing"]["server_pipeline_ms"], 0.0)

    def test_async_sse_adapter_finishes_without_stop_iteration_error(self):
        async def collect():
            return [item async for item in _async_sse_iter(iter(["a", "b"]))]

        self.assertEqual(asyncio.run(collect()), ["a", "b"])

    def test_failed_llm_call_still_advances_retry_clock(self):
        engine = RealtimeEngine(enable_yolo=False, enable_ocr=False, enable_llm=True)
        engine._llm_context = ["测试上下文"]
        before = time.time()
        with patch("recognition.realtime_engine.reason", side_effect=RuntimeError("quota")):
            engine._call_llm()
        self.assertGreaterEqual(engine._last_llm_time, before)
        self.assertFalse(engine._llm_busy)


class WindowsHotspotRouteTests(SimpleTestCase):
    @patch("connect_hotspot.os.name", "nt")
    @patch("connect_hotspot.subprocess.run")
    def test_saved_hotspot_profile_selects_its_own_interface(self, run):
        run.return_value.stdout = json.dumps([
            {"Name": "Office", "InterfaceAlias": "Ethernet", "IPv4Address": "10.0.0.8", "Gateway": "10.0.0.1"},
            {"Name": "DJI RC Pro Enterprise", "InterfaceAlias": "WLAN", "IPv4Address": "192.168.43.20", "Gateway": "192.168.43.1"},
        ])

        network = windows_wifi_network("DJI RC Pro Enterprise")

        self.assertEqual(network["IPv4Address"], "192.168.43.20")
        self.assertEqual(network["Gateway"], "192.168.43.1")


class RecognitionHistoryTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("history-user", password="test-pass-123")
        self.media_dir = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(PRIVATE_VIDEO_ROOT=self.media_dir.name)
        self.settings_override.enable()
        self.addCleanup(self.settings_override.disable)
        self.addCleanup(self.media_dir.cleanup)

    def attach_video(self, record, content=b"0123456789", expires_at=None):
        relative = Path(str(record.user_id)) / f"{record.session_key or record.pk}.mp4"
        path = Path(self.media_dir.name) / relative
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(content)
        record.video_file = relative.as_posix()
        record.video_original_name = "flight.mp4"
        record.video_content_type = "video/mp4"
        record.video_size = len(content)
        record.video_expires_at = expires_at
        record.save(update_fields=[
            "video_file", "video_original_name", "video_content_type", "video_size", "video_expires_at",
        ])
        return path

    def test_session_updates_one_record_and_merges_results(self):
        RecognitionHistory.upsert_session(
            self.user, "camera", "session-1",
            objects=[{"type": "car", "score": 0.9}], ocr_text="入口", status="active",
        )
        record = RecognitionHistory.upsert_session(
            self.user, "camera", "session-1",
            objects=[{"type": "person", "score": 0.8}], llm_summary="存在车辆和行人", status="completed",
        )

        self.assertEqual(RecognitionHistory.objects.count(), 1)
        self.assertEqual(record.status, "completed")
        self.assertEqual(record.event_count, 2)
        self.assertIn("car", record.objects_json)
        self.assertIn("person", record.objects_json)
        self.assertEqual(record.ocr_text, "入口")

    def test_history_api_filters_and_prevents_cross_user_delete(self):
        other = get_user_model().objects.create_user("other-user", password="test-pass-123")
        own = RecognitionHistory.add(self.user, "image", title="道路巡检", objects=[{"type": "car"}])
        foreign = RecognitionHistory.add(other, "rtmp", title="其他用户直播")
        self.client.force_login(self.user)

        response = self.client.get("/recognition/api/history/", {"source": "image", "q": "道路"})
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["total"], 1)
        self.assertEqual(response.json()["records"][0]["id"], own.id)

        response = self.client.delete(f"/recognition/api/history/{foreign.id}/")
        self.assertEqual(response.status_code, 404)
        self.assertTrue(RecognitionHistory.objects.filter(id=foreign.id).exists())

    def test_history_datetime_is_rendered_in_project_timezone(self):
        record = RecognitionHistory.add(self.user, "image", title="时区检查")
        rendered = _format_local_datetime(record.created_at)
        self.assertEqual(rendered, timezone.localtime(record.created_at).strftime("%Y-%m-%d %H:%M:%S"))

    def test_private_history_video_supports_ranges_and_blocks_other_users(self):
        own = RecognitionHistory.add(self.user, "video", session_key="own-video", title="巡检视频")
        self.attach_video(own)
        other = get_user_model().objects.create_user("video-other", password="test-pass-123")
        foreign = RecognitionHistory.add(other, "video", session_key="foreign-video", title="其他视频")
        self.attach_video(foreign, b"secret")
        self.client.force_login(self.user)

        response = self.client.get(
            f"/recognition/api/history/{own.id}/video/",
            HTTP_RANGE="bytes=2-5",
        )
        self.assertEqual(response.status_code, 206)
        self.assertEqual(b"".join(response.streaming_content), b"2345")
        self.assertEqual(response["Content-Range"], "bytes 2-5/10")
        self.assertEqual(
            self.client.get(f"/recognition/api/history/{foreign.id}/video/").status_code,
            404,
        )

    def test_retention_update_removes_expired_file_but_keeps_summary(self):
        record = RecognitionHistory.add(
            self.user, "video", session_key="old-video", title="旧视频", llm_summary="道路正常",
        )
        old_created_at = timezone.now() - timedelta(days=10)
        RecognitionHistory.objects.filter(pk=record.pk).update(created_at=old_created_at)
        record.refresh_from_db()
        path = self.attach_video(record)
        self.client.force_login(self.user)

        response = self.client.post(
            "/recognition/api/history/retention/",
            data=json.dumps({"retention_days": 7}),
            content_type="application/json",
        )

        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json()["removed"], 1)
        record.refresh_from_db()
        self.assertEqual(record.video_file, "")
        self.assertEqual(record.llm_summary, "道路正常")
        self.assertFalse(path.exists())

    def test_deleting_history_also_deletes_video_file(self):
        record = RecognitionHistory.add(self.user, "video", session_key="delete-video")
        path = self.attach_video(record)
        self.client.force_login(self.user)

        response = self.client.delete(f"/recognition/api/history/{record.id}/")

        self.assertEqual(response.status_code, 200)
        self.assertFalse(path.exists())


class CompanionDeviceTests(TestCase):
    @patch("common.server_identity.pairing_code_matches", return_value=True)
    def test_lan_device_can_pair_and_token_is_not_stored_in_plaintext(self, _pairing_code_matches):
        response = self.client.post(
            "/recognition/api/device/pair/",
            data={"name": "DJI RC Pro", "controller_model": "rm510", "platform": "android"},
            content_type="application/json",
            REMOTE_ADDR="192.168.43.1",
        )

        self.assertEqual(response.status_code, 201)
        payload = response.json()
        device = CompanionDevice.objects.get(device_id=payload["device_id"])
        self.assertTrue(device.accepts_token(payload["token"]))
        self.assertNotEqual(device.token_hash, payload["token"])
        self.assertTrue(payload["server_id"])

    def test_lan_device_pairing_rejects_wrong_workstation_code(self):
        response = self.client.post(
            "/recognition/api/device/pair/",
            data={"name": "DJI RC Pro", "pairing_code": "WRONG-00"},
            content_type="application/json",
            REMOTE_ADDR="192.168.43.1",
        )
        self.assertEqual(response.status_code, 403)

    def test_public_network_pairing_is_rejected(self):
        response = self.client.post(
            "/recognition/api/device/pair/",
            data={"name": "unknown"},
            content_type="application/json",
            REMOTE_ADDR="8.8.8.8",
        )
        self.assertEqual(response.status_code, 403)

    def test_device_status_requires_browser_login(self):
        response = self.client.get("/recognition/api/device/status/")
        self.assertEqual(response.status_code, 302)


class RtmpHistoryRecordingTests(TestCase):
    def setUp(self):
        self.video_dir = tempfile.TemporaryDirectory()
        self.settings_override = override_settings(PRIVATE_VIDEO_ROOT=self.video_dir.name)
        self.settings_override.enable()
        self.user = get_user_model().objects.create_user("rtmp-recorder", password="test-pass-123")

    def tearDown(self):
        self.settings_override.disable()
        self.video_dir.cleanup()

    def test_finished_recording_is_attached_to_the_live_history_session(self):
        consumer = RtmpConsumer()
        consumer.user = self.user
        consumer._history_session_key = "flight-session"
        consumer._history_title = "无人机直播 · drone"
        consumer._history_snapshot = {"objects": [], "ocr_text": ""}
        consumer._prepare_recording_history()
        consumer._recording_path.write_bytes(b"video" * 512)

        consumer._attach_recording_to_history()

        record = RecognitionHistory.objects.get(user=self.user, session_key="flight-session")
        self.assertEqual(record.status, "completed")
        self.assertEqual(record.video_content_type, "video/mp4")
        self.assertGreater(record.video_size, 1024)
        self.assertTrue(record.video_path().is_file())


class StreamConnectionMvpTests(TestCase):
    def setUp(self):
        self.user = get_user_model().objects.create_user("stream-user", password="test-pass-123")
        self.client.force_login(self.user)

    def test_stopping_after_pilot_clears_video_id_is_idempotent(self):
        result = stop_live_push(video_id="", gateway_sn="")
        self.assertTrue(result["ok"])
        self.assertTrue(result["already_stopped"])

    def test_workbench_hides_manual_address_until_automatic_failure(self):
        response = self.client.get("/recognition/")
        self.assertContains(response, "一键连接图传")
        self.assertContains(response, 'id="rtmpManualPanel"')
        self.assertContains(response, 'stream-manual-panel hidden')
        self.assertNotContains(response, 'placeholder="输入 RTMP 直播地址"')

    def test_pilot_h5_injects_valid_json_config_and_disables_cache(self):
        response = self.client.get(
            "/recognition/dji_cloud/pilot/",
            REMOTE_ADDR="192.168.43.61",
            HTTP_HOST="192.168.43.79:8000",
        )

        content = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers["Cache-Control"], "no-cache, no-store, must-revalidate")
        self.assertIn("const PILOT_CONFIG = {", content)
        self.assertIn('"api_host": "http://192.168.43.79:8000/"', content)
        self.assertIn('"mqtt_host": "tcp://192.168.43.79:1883"', content)
        self.assertIn('"pilot_push_url": "rtmp://192.168.43.79:1935/live/drone"', content)
        self.assertIn("detectBridge", content)
        self.assertIn("platformLoadComponent\", [\"api\"", content)
        self.assertIn("liveshareSetConfig", content)
        self.assertIn("liveshareStartLive", content)
        self.assertIn('videoPublishType: "video-demand-aux-manual"', content)
        self.assertIn('"workspace_id": "11111111-1111-4111-8111-111111111111"', content)
        self.assertIn("pilot-diagnostic", content)
        self.assertIn("window.onBackClick = function ()", content)
        self.assertIn("return false;", content)

    def test_android_gateway_mode_uses_fixed_loopback_mqtt_address(self):
        response = self.client.get(
            "/recognition/dji_cloud/pilot/?local_gateway=1",
            REMOTE_ADDR="192.168.43.61",
            HTTP_HOST="192.168.43.79:8000",
        )

        content = response.content.decode("utf-8")
        self.assertEqual(response.status_code, 200)
        self.assertIn('"mqtt_host": "tcp://127.0.0.1:1883"', content)
        self.assertIn('"pilot_push_url": "rtmp://192.168.43.79:1935/live/drone"', content)
        self.assertNotIn("JSON.parse({", content)

    def test_network_bootstrap_returns_one_canonical_mvp_address(self):
        response = self.client.get(
            "/recognition/api/device/network/",
            REMOTE_ADDR="192.168.43.1",
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertEqual(payload["connection_mode"], "rtmp_ingest")
        self.assertEqual(payload["stream_url"], payload["pilot_push_url"])
        self.assertTrue(payload["stream_url"].endswith("/live/drone"))
        self.assertIn("rtsp", payload["supported_schemes"])

    @patch("recognition.views.start_live_push")
    def test_browser_can_ask_pilot_to_start_default_live_push(self, start_live_push):
        start_live_push.return_value = {
            "ok": True,
            "message": "推流地址已写入 DJI Pilot 2",
            "stream_url": "rtmp://192.168.43.20:1935/live/drone",
        }

        response = self.client.post(
            "/recognition/api/dji-cloud/live/",
            data={},
            content_type="application/json",
            REMOTE_ADDR="192.168.43.1",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        args, kwargs = start_live_push.call_args
        self.assertTrue(args[0].startswith("rtmp://"))
        self.assertTrue(args[0].endswith(":1935/live/drone"))
        self.assertEqual(kwargs["video_id"], "")
        self.assertEqual(kwargs["gateway_sn"], "")

    @patch("recognition.views.start_live_push")
    def test_local_pilot_h5_can_arm_background_live_push(self, start_live_push):
        self.client.logout()
        start_live_push.return_value = {
            "ok": True,
            "message": "推流地址已写入 DJI Pilot 2",
            "stream_url": "rtmp://192.168.43.79:1935/live/drone",
        }

        response = self.client.post(
            "/recognition/api/dji-cloud/live/",
            data={"action": "arm", "stream_url": "rtmp://192.168.43.79:1935/live/drone"},
            content_type="application/json",
            REMOTE_ADDR="192.168.43.61",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        start_live_push.assert_not_called()
        self.assertTrue(get_dji_cloud_status()["auto_live"]["enabled"])
        disarm_auto_live_push()

    @patch("recognition.views.stop_live_push")
    def test_live_stop_accepts_form_encoded_request(self, stop_live_push):
        stop_live_push.return_value = {"ok": True, "message": "已停止 DJI Pilot 2 推流"}

        response = self.client.post(
            "/recognition/api/dji-cloud/live/",
            data={"action": "stop"},
            REMOTE_ADDR="192.168.43.1",
        )

        self.assertEqual(response.status_code, 200)
        self.assertTrue(response.json()["ok"])
        stop_live_push.assert_called_once_with(video_id="", gateway_sn="")


class CompanionDeviceWebSocketTests(TransactionTestCase):
    def test_paired_device_can_connect_and_heartbeat(self):
        device, token = CompanionDevice.create_with_token(name="RC Pro", controller_model="rm510")

        async def exercise_socket():
            from channels.testing import WebsocketCommunicator
            from UAV_Semantic_Detection.asgi import application

            path = f"/ws/device/companion/?device_id={device.device_id}&token={token}"
            communicator = WebsocketCommunicator(application, path)
            connected, _ = await communicator.connect()
            self.assertTrue(connected)
            welcome = await communicator.receive_json_from()
            self.assertEqual(welcome["type"], "connected")
            await communicator.send_json_to({"type": "heartbeat", "client_time_epoch_ms": round(time.time() * 1000)})
            heartbeat = await communicator.receive_json_from()
            self.assertEqual(heartbeat["type"], "heartbeat_ack")
            await communicator.send_json_to({
                "type": "telemetry",
                "latitude": 22.543096,
                "longitude": 114.057865,
                "relative_altitude_m": 83.4,
                "speed_mps": 6.2,
                "heading_deg": 125,
            })
            telemetry_ack = await communicator.receive_json_from()
            self.assertEqual(telemetry_ack["type"], "telemetry_ack")
            self.assertEqual(telemetry_store.latest()["relative_altitude_m"], 83.4)
            await communicator.disconnect()

        asyncio.run(exercise_socket())


class AircraftTelemetryTests(SimpleTestCase):
    def test_pilot_cloud_osd_is_normalized(self):
        telemetry = normalize_pilot_osd("thing/product/1581F5FHD123/osd", {
            "data": {
                "latitude": 22.543096,
                "longitude": 114.057865,
                "height": 83.4,
                "elevation": 127.2,
                "speed_x": 3,
                "speed_y": 4,
                "attitude_head": -15,
                "position_state": {"gps_number": 18},
                "battery": {"batteries": [{"capacity_percent": 71}, {"capacity_percent": 69}]},
                "mode_code": 3,
            }
        })
        self.assertEqual(telemetry["aircraft_sn"], "1581F5FHD123")
        self.assertEqual(telemetry["speed_mps"], 5)
        self.assertEqual(telemetry["heading_deg"], 345)
        self.assertEqual(telemetry["battery_percent"], 69)

    def test_telemetry_is_validated_and_formatted_for_reasoning(self):
        store = TelemetryStore()
        value = store.update("device-1", {
            "latitude": 22.543096,
            "longitude": 114.057865,
            "relative_altitude_m": 83.4,
            "speed_mps": 6.2,
            "heading_deg": 125,
            "satellites": 18,
        })
        text = format_telemetry(value)
        prompt = build_prompt([{"type": "car"}], "道路", telemetry=value)

        self.assertIn("22.543096, 114.057865", text)
        self.assertIn("相对起飞点高度 83.4m", prompt)
        self.assertIn("航向 125°", prompt)

    def test_invalid_coordinates_are_rejected(self):
        with self.assertRaises(ValueError):
            TelemetryStore().update("device-1", {"latitude": 91, "longitude": 114})
