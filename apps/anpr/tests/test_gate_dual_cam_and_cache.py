"""Tests for dual IN/OUT gate cameras, single-call backend cache, and multi-cam live display."""

from __future__ import annotations

import json
import threading
import time
import urllib.request
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path
from typing import Any, cast

import numpy as np
from open_image_models.detection.core.base import BoundingBox, DetectionResult

from anpr_core.artifacts import ArtifactStore
from anpr_core.capture import VideoCaptureLike
from anpr_core.config import AnprConfig
from anpr_core.display_server import DisplayEventBus, DisplayWebServer, format_display_event
from anpr_core.models import AlprEngine, OcrReading
from anpr_core.sinks import SinkDispatcher
from anpr_core.supervisor import MultiCameraSupervisor
from anpr_core.vehicle_lookup import clear_lookup_cache, submit_anpr_event


class _StubEngine:
    model_versions = {"detector": "stub-det", "ocr": "stub-ocr"}
    is_ocr_loaded = True

    def __init__(self, plate_by_hint: dict[str, str] | None = None) -> None:
        self._plate_by_hint = plate_by_hint or {}

    def ensure_ocr_loaded(self) -> float:
        return 0.0

    def unload_ocr(self) -> bool:
        return False

    def detect(self, frame: np.ndarray) -> list[DetectionResult]:
        if int(np.mean(frame[75:105, 80:240])) < 80:
            return []
        box = BoundingBox(60, 60, 260, 120)
        return [DetectionResult(label="License Plate", confidence=0.95, bounding_box=box)]

    def recognize(self, crop_bgr: np.ndarray) -> OcrReading | None:
        channel_mean = float(np.mean(crop_bgr[:, :, 2]))
        plate = "TN38BB2222" if channel_mean > 150 else "TN38AA1111"
        return OcrReading(text=plate, char_confidences=[0.96] * len(plate), avg_confidence=0.96)


class _SyntheticGateCapture(VideoCaptureLike):
    """Deterministic capture yielding empty road frames followed by an approaching vehicle."""

    def __init__(self, source: str) -> None:
        self._source = source
        self._idx = 0
        self._opened = True

    def isOpened(self) -> bool:
        return self._opened

    def set(self, prop_id: int, value: float) -> bool:
        del prop_id, value
        return True

    def get(self, prop_id: int) -> float:
        del prop_id
        return 15.0

    def read(self) -> tuple[bool, np.ndarray | None]:
        if not self._opened:
            return False, None
        self._idx += 1
        time.sleep(0.02)
        frame = np.full((240, 320, 3), 50, dtype=np.uint8)
        if self._idx >= 4:
            ramp = min(1.0, (self._idx - 3) / 4.0)
            shift = min(18, (self._idx - 4) * 3)
            x1, x2 = 55 + shift, 255 + shift
            base_bg = int(50 + ramp * (90 if "entry" in self._source else 105))
            red_fg = int(50 + ramp * (40 if "entry" in self._source else 160))
            frame[60:120, x1:x2, :] = base_bg
            frame[60:120, x1:x2, 2] = red_fg
            frame[75:105, x1 + 20 : x2 - 20, :] = base_bg
            frame[75:105, x1 + 20 : x2 - 20, 2] = red_fg
        return True, frame

    def release(self) -> None:
        self._opened = False


def _start_mock_anpr_server() -> tuple[HTTPServer, list[dict[str, Any]], str]:
    calls: list[dict[str, Any]] = []

    class Handler(BaseHTTPRequestHandler):
        def do_POST(self) -> None:  # noqa: N802
            ln = int(self.headers.get("Content-Length", "0"))
            body = json.loads(self.rfile.read(ln).decode("utf-8"))
            calls.append({"headers": dict(self.headers), "body": body})
            plate = body["raw_plate_text"].upper()
            direction = body.get("direction", "AUTO")
            is_known = plate in {"TN38AA1111", "TN38BB2222"}
            is_yellow = plate == "TN38BB2222"
            if not is_known:
                resp = {
                    "log_id": None,
                    "scanned_at": "2026-12-15T10:00:00Z",
                    "gate_id": body["gate_id"],
                    "lane_type": body.get("lane_type", "FOUR_WHEELER"),
                    "camera_id": body.get("camera_id"),
                    "direction_requested": direction,
                    "source_mode": "EDGE_ANPR_GPU",
                    "plate_number_normalized": plate,
                    "plate_format": "CIVILIAN_HSRP",
                    "ocr_confidence": 0.96,
                    "vehicle_id": None,
                    "owner_identity_id": None,
                    "persisted": False,
                    "is_registered": False,
                    "alert_tier": "RED",
                    "primary_reason": "UNREGISTERED_VEHICLE",
                    "movement_decision": "DENIED_GATE_UNAUTHORIZED",
                    "resulting_presence": None,
                    "sentry_halt_required": True,
                    "compliance_report": {
                        "as_of_date": "2026-12-15",
                        "horizon_date": "2027-01-14",
                        "alert_tier": "RED",
                        "primary_reason": "UNREGISTERED_VEHICLE",
                        "sentry_halt_required": True,
                        "certificate_statuses": [],
                    },
                    "led_banner": {},
                    "vehicle_details": None,
                }
            else:
                tier = "YELLOW" if is_yellow else "GREEN"
                decision = "ACCEPTED_OUT" if direction == "OUT" else "ACCEPTED_IN"
                presence = "OUTSIDE" if direction == "OUT" else "INSIDE"
                resp = {
                    "log_id": "11111111-1111-1111-1111-111111111111",
                    "scanned_at": "2026-12-15T10:00:00Z",
                    "gate_id": body["gate_id"],
                    "lane_type": body.get("lane_type", "FOUR_WHEELER"),
                    "camera_id": body.get("camera_id"),
                    "direction_requested": direction,
                    "source_mode": "EDGE_ANPR_GPU",
                    "plate_number_normalized": plate,
                    "plate_format": "CIVILIAN_HSRP",
                    "ocr_confidence": 0.96,
                    "vehicle_id": "22222222-2222-2222-2222-222222222222",
                    "owner_identity_id": "33333333-3333-3333-3333-333333333333",
                    "persisted": True,
                    "is_registered": True,
                    "alert_tier": tier,
                    "primary_reason": "INSURANCE_EXPIRING_SOON" if is_yellow else "COMPLIANT",
                    "movement_decision": decision,
                    "resulting_presence": presence,
                    "sentry_halt_required": False,
                    "compliance_report": {
                        "as_of_date": "2026-12-15",
                        "horizon_date": "2027-01-14",
                        "alert_tier": tier,
                        "primary_reason": "INSURANCE_EXPIRING_SOON" if is_yellow else "COMPLIANT",
                        "sentry_halt_required": False,
                        "certificate_statuses": [
                            {
                                "doc_kind": "RC",
                                "document_number": "RC-99",
                                "expiry_date": "2029-05-01",
                                "days_remaining": 800,
                                "tier": "GREEN",
                                "is_exempt": False,
                            },
                            {
                                "doc_kind": "INSURANCE",
                                "document_number": "INS-99",
                                "expiry_date": "2026-12-25",
                                "days_remaining": 10 if is_yellow else 200,
                                "tier": "YELLOW" if is_yellow else "GREEN",
                                "is_exempt": False,
                            },
                        ],
                    },
                    "led_banner": {"headline_banner": f"{tier} {decision}"},
                    "vehicle_details": {
                        "vehicle_pass_code": "31001-A.C1",
                        "vehicle_category": "FOUR_WHEELER",
                        "make_model": "Maruti Brezza",
                        "color": "Silver",
                        "station_permit_no": "PMT-2026-99",
                        "permit_valid_from": "2026-01-01",
                        "permit_valid_until": "2027-01-01",
                        "rc_number": "RC-99",
                        "rc_expiry": "2029-05-01",
                        "insurance_policy_no": "INS-99",
                        "insurance_provider": "NIC",
                        "insurance_expiry": "2026-12-25",
                        "status": "ACTIVE",
                        "presence_state": presence,
                        "owner_display_pass_code": "31001-A",
                        "owner_service_or_emp_no": "31001-A",
                        "owner_full_name": "ANANYA RAO",
                        "owner_rank_or_title": "Sqn Ldr",
                        "owner_status": "ACTIVE",
                    },
                }
            encoded = json.dumps(resp).encode("utf-8")
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(encoded)))
            self.end_headers()
            self.wfile.write(encoded)

        def log_message(self, format: str, *args: object) -> None:  # noqa: A002
            return None

    srv = HTTPServer(("127.0.0.1", 0), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    return srv, calls, f"http://127.0.0.1:{srv.server_address[1]}/api/v1/vehicles/edge/anpr-event"


def test_single_backend_call_with_presence_cache_and_yellow_tier() -> None:
    clear_lookup_cache()
    srv, calls, event_url = _start_mock_anpr_server()
    try:
        cfg = AnprConfig.model_validate(
            {
                "vehicle_lookup": {
                    "enabled": True,
                    "mode": "anpr_event",
                    "event_url": event_url,
                    "auth_token": "afse1.test-node-token",
                    "gate_id": "G2_MAIN",
                    "save_only_if_valid": True,
                    "presence_cache_sec": 90.0,
                }
            }
        )

        # First detection on Entry camera hits backend once
        s1, cached1 = submit_anpr_event("TN38BB2222", cfg.vehicle_lookup, camera_id="G2_CAM_ENTRY", direction="IN")
        assert cached1 is False
        assert s1 is not None and s1["found"] is True
        assert s1["alert_tier"] == "YELLOW"
        assert s1["movement_decision"] == "ACCEPTED_IN"
        assert s1["insurance_provider"] == "NIC"
        assert len(calls) == 1
        assert calls[0]["headers"]["Authorization"] == "Bearer afse1.test-node-token"
        assert calls[0]["body"]["direction"] == "IN"
        assert calls[0]["body"]["save_only_if_valid"] is True

        # Repeat detection on same Entry camera inside 90s MUST use local cache (0 extra POSTs)
        s2, cached2 = submit_anpr_event("TN38BB2222", cfg.vehicle_lookup, camera_id="G2_CAM_ENTRY", direction="IN")
        assert cached2 is True
        assert s2 == s1
        assert len(calls) == 1

        # Display formatting preserves YELLOW warning tier (never conflates with GREEN)
        disp = format_display_event({"plate": "TN38BB2222", "vehicle_info": s2, "direction": "IN"}, cfg)
        assert disp["list_status"] == "warning"
        assert "EXPIRING" in disp["label"]

        # Same car arriving on Exit camera triggers immediate OUT transaction
        s3, cached3 = submit_anpr_event("TN38BB2222", cfg.vehicle_lookup, camera_id="G2_CAM_EXIT", direction="OUT")
        assert cached3 is False
        assert s3 is not None and s3["movement_decision"] == "ACCEPTED_OUT"
        assert len(calls) == 2

        # Unknown plate returns invalid details without persisting on server
        s4, cached4 = submit_anpr_event("KA99ZZ0000", cfg.vehicle_lookup, camera_id="G2_CAM_ENTRY", direction="IN")
        assert cached4 is False
        assert s4 is not None and s4["found"] is False and s4["persisted"] is False
    finally:
        srv.shutdown()
        srv.server_close()


def test_multi_camera_supervisor_and_live_display_endpoints(tmp_path: Path) -> None:
    clear_lookup_cache()
    srv, calls, event_url = _start_mock_anpr_server()
    cfg = AnprConfig.model_validate(
        {
            "power_mode": "adaptive",
            "storage": {"output_dir": str(tmp_path / "data"), "save_crops": False, "save_snapshots": False},
            "sinks": {"stdout": {"enabled": False}},
            "voter": {"min_votes": 2, "min_votes_on_track_end": 2, "cooldown_seconds": 90.0},
            "pipeline": {"min_laplacian_var": 0.0, "min_plate_width_px": 40, "min_plate_height_px": 14},
            "adaptive": {
                "idle_fps": 20.0,
                "wake_confirm_frames": 1,
                "min_motion_area_pct": 1.0,
                "probe_on_startup": False,
            },
            "display": {"event_hold_sec": 90.0, "theme": "iaf"},
            "vehicle_lookup": {
                "enabled": True,
                "mode": "anpr_event",
                "event_url": event_url,
                "gate_id": "G2_MAIN",
                "presence_cache_sec": 90.0,
                "display_refresh_interval_sec": 0.5,
            },
            "cameras": [
                {"camera_id": "G2_CAM_ENTRY", "label": "ENTRY (IN)", "direction": "IN", "source": "rtsp://127.0.0.1/entry_sim"},
                {"camera_id": "G2_CAM_EXIT", "label": "EXIT (OUT)", "direction": "OUT", "source": "rtsp://127.0.0.1/exit_sim"},
            ],
        }
    )

    bus = DisplayEventBus()

    def _publish_vehicle(payload: dict[str, Any]) -> None:
        bus.publish("vehicle", payload)

    artifacts = ArtifactStore(cfg.storage, cfg.privacy)
    dispatcher = SinkDispatcher(cfg, artifacts, on_event=_publish_vehicle)
    multi = MultiCameraSupervisor(
        config=cfg,
        engine=cast(AlprEngine, _StubEngine()),
        capture_factory=lambda src, _cam: _SyntheticGateCapture(str(src)),
        dispatcher=dispatcher,
        on_presence_refresh=_publish_vehicle,
    )
    disp_srv = DisplayWebServer(
        cfg,
        bus,
        multi.health_snapshot,
        port=0,
        frame_hub=multi.frame_hub,
        extra_frame_hubs=multi.extra_frame_hubs,
        live_cameras_fn=multi.camera_live_descriptors,
    )

    try:
        multi.start()
        disp_srv.start()

        deadline = time.monotonic() + 8.0
        while len(calls) < 2 and time.monotonic() < deadline:
            time.sleep(0.1)

        assert len(calls) == 2
        dirs_seen = {c["body"]["direction"] for c in calls}
        assert dirs_seen == {"IN", "OUT"}

        opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
        base = f"http://127.0.0.1:{disp_srv.port}"
        with opener.open(f"{base}/api/v1/cameras/live", timeout=3.0) as resp:
            cam_data = json.loads(resp.read().decode("utf-8"))["cameras"]
        assert len(cam_data) == 2
        assert [c["direction"] for c in cam_data] == ["IN", "OUT"]

        with opener.open(f"{base}/cameras/G2_CAM_EXIT/snapshot", timeout=3.0) as resp:
            jpg = resp.read()
        assert jpg[:2] == b"\xff\xd8"

        # Wait briefly to confirm repeated stationary frames NEVER re-post to backend
        time.sleep(0.8)
        assert len(calls) == 2
        evs = bus.recent_events(10)
        assert any(e.get("presence_refresh") for e in evs)
    finally:
        disp_srv.stop()
        multi.shutdown()
        srv.shutdown()
        srv.server_close()
