"""Step 3 tests: Camera REST API RBAC, rate limits, CRUD, SSRF checks, and OpenAPI."""

from __future__ import annotations

import json
from http import HTTPStatus
from pathlib import Path

from anpr_core.camera_api import CameraApiRouter
from anpr_core.camera_store import CameraStore, SecretStore


def _make_router(tmp_path: Path, rate_limit: int = 10) -> CameraApiRouter:
    store = CameraStore(
        tmp_path / "data" / "anpr.db",
        SecretStore(tmp_path / "keys" / ".cam.key", tmp_path / "keys" / "secrets.json"),
    )
    return CameraApiRouter(store, test_rate_limit=rate_limit)


def test_camera_api_rbac_and_crud(tmp_path: Path) -> None:
    router = _make_router(tmp_path)

    # Operator cannot mutate or test
    code, _ = router.handle(
        "POST",
        "/cameras",
        {"id": "c1", "type": "rtsp", "main_url": "rtsp://192.168.1.50:554/stream"},
        {"X-ANPR-Role": "operator"},
    )
    assert code == HTTPStatus.FORBIDDEN

    code, _ = router.handle("POST", "/cameras/test", {}, {"X-ANPR-Role": "operator"})
    assert code == HTTPStatus.FORBIDDEN

    # Admin creates camera with special-char password
    code, body = router.handle(
        "POST",
        "/cameras",
        {
            "id": "gate-cam",
            "name": "Gate Cam",
            "type": "rtsp",
            "main_url": "rtsp://admin:MyP@ss:123@192.168.1.50:554/Streaming/Channels/101",
        },
        {"X-ANPR-Role": "admin"},
    )
    assert code == HTTPStatus.CREATED
    assert "MyP@ss:123" not in json.dumps(body)

    # Operator can read list and status
    code, list_body = router.handle("GET", "/cameras", None, {"X-ANPR-Role": "operator"})
    assert code == HTTPStatus.OK
    assert len(list_body["cameras"]) == 1
    assert "MyP@ss:123" not in json.dumps(list_body)

    code, st_body = router.handle("GET", "/cameras/gate-cam/status", None, {"X-ANPR-Role": "operator"})
    assert code == HTTPStatus.OK
    assert st_body["camera_id"] == "gate-cam"

    # Update & delete
    code, up_body = router.handle(
        "PUT",
        "/cameras/gate-cam",
        {"name": "Gate Cam Updated", "type": "rtsp", "main_url": "rtsp://192.168.1.50:554/Streaming/Channels/101"},
        {"X-ANPR-Role": "admin"},
    )
    assert code == HTTPStatus.OK
    assert up_body["camera"]["name"] == "Gate Cam Updated"

    code, _ = router.handle("DELETE", "/cameras/gate-cam", None, {"X-ANPR-Role": "admin"})
    assert code == HTTPStatus.OK


def test_camera_api_rate_limit_and_cidr_guard(tmp_path: Path) -> None:
    router = _make_router(tmp_path, rate_limit=2)
    r1 = router.handle("POST", "/cameras/discover", {"cidr": "192.168.1.0/24"}, {"X-ANPR-Role": "admin"})
    assert r1[0] == 200
    assert router.handle("POST", "/cameras/discover", {"cidr": "10.0.0.0/8"}, {"X-ANPR-Role": "admin"})[0] == 400
    # 3rd call hits rate limit (calls 1 and 2 consumed the window)
    r3 = router.handle(
        "POST",
        "/cameras/test",
        {"type": "file", "main_url": "missing.mp4"},
        {"X-ANPR-Role": "admin"},
    )
    assert r3[0] == 429
    assert Path("docs/openapi_cameras.yaml").is_file()
