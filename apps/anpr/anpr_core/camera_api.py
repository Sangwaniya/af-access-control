"""REST API router, role/rate-limit enforcement, and OpenAPI helper for Camera Management."""

from __future__ import annotations

import ipaddress
import threading
import time
from collections import deque
from collections.abc import Callable
from dataclasses import asdict
from http import HTTPStatus
from pathlib import Path
from typing import Any

import yaml

from anpr_core.camera_store import CameraStore
from anpr_core.sources import CameraSourceSpec, test_camera_connection


class SlidingWindowRateLimiter:
    """Thread-safe sliding-window rate limiter for /cameras/test and /cameras/discover."""

    def __init__(self, max_calls: int = 10, window_sec: float = 60.0) -> None:
        self._max_calls = max_calls
        self._window_sec = window_sec
        self._calls: deque[float] = deque()
        self._lock = threading.Lock()

    def allow(self) -> bool:
        """Return True if request is within quota, else False."""
        now = time.monotonic()
        with self._lock:
            while self._calls and now - self._calls[0] > self._window_sec:
                self._calls.popleft()
            if len(self._calls) >= self._max_calls:
                return False
            self._calls.append(now)
            return True


def load_brand_presets(presets_path: Path = Path("anpr_core/camera_presets.yaml")) -> list[dict[str, Any]]:
    """Load editable camera brand RTSP URL templates."""
    if not presets_path.is_file():
        return []
    raw = yaml.safe_load(presets_path.read_text(encoding="utf-8")) or {}
    presets = raw.get("presets", []) if isinstance(raw, dict) else []
    return list(presets) if isinstance(presets, list) else []


class CameraApiRouter:
    """Handles /cameras* REST endpoints with admin RBAC, validation, and rate limiting."""

    def __init__(
        self,
        store: CameraStore,
        *,
        on_change: Callable[[str, str], None] | None = None,
        status_provider: Callable[[str], dict[str, Any]] | None = None,
        discover_fn: Callable[[str | None], list[dict[str, Any]]] | None = None,
        test_rate_limit: int = 15,
    ) -> None:
        self.store = store
        self._on_change = on_change
        self._status_provider = status_provider
        self._discover_fn = discover_fn
        self._limiter = SlidingWindowRateLimiter(max_calls=test_rate_limit, window_sec=60.0)

    @staticmethod
    def is_admin(headers: dict[str, str]) -> bool:
        """Check caller role (admin required for mutations, test, discovery, export)."""
        role = headers.get("x-anpr-role", "admin").strip().lower()
        return role == "admin"

    def handle(
        self,
        method: str,
        path: str,
        body: dict[str, Any] | None,
        headers: dict[str, str],
    ) -> tuple[int, dict[str, Any]]:
        """Dispatch a /cameras* JSON request and return (status_code, payload)."""
        clean_headers = {k.lower(): v for k, v in headers.items()}
        actor = clean_headers.get("x-anpr-user", "admin")
        is_adm = self.is_admin(clean_headers)

        if method == "GET" and path == "/cameras":
            return HTTPStatus.OK, {"cameras": self.store.list_cameras()}

        if method == "GET" and path == "/cameras/presets":
            return HTTPStatus.OK, {
                "notice": "Starter templates — check your camera's manual.",
                "presets": load_brand_presets(),
            }

        if method == "GET" and path == "/cameras/audit":
            return HTTPStatus.OK, {"audit": self.store.list_audit()}

        if method == "GET" and path == "/cameras/export":
            if not is_adm:
                return HTTPStatus.FORBIDDEN, {"error": "Admin role required"}
            return HTTPStatus.OK, self.store.export_cameras(include_secrets=False)

        if method == "POST" and path == "/cameras/import":
            if not is_adm:
                return HTTPStatus.FORBIDDEN, {"error": "Admin role required"}
            try:
                cnt = self.store.import_cameras(body or {}, actor=actor)
                if self._on_change:
                    self._on_change("import", "*")
                return HTTPStatus.OK, {"imported": cnt}
            except ValueError as exc:
                return HTTPStatus.BAD_REQUEST, {"error": str(exc)}

        if method == "POST" and path == "/cameras/test":
            if not is_adm:
                return HTTPStatus.FORBIDDEN, {"error": "Admin role required"}
            if not self._limiter.allow():
                return HTTPStatus.TOO_MANY_REQUESTS, {"error": "Rate limit exceeded for /cameras/test"}
            req = body or {}
            spec = CameraSourceSpec(
                id=str(req.get("id", "test")),
                name=str(req.get("name", "Test Camera")),
                source_type=req.get("type", "rtsp"),
                main_url=str(req.get("main_url", "")),
                sub_url=str(req.get("sub_url", "")),
                transport=req.get("transport", "tcp"),
                expected_codec=req.get("expected_codec", "auto"),
                username=str(req.get("username", "")),
                password=str(req.get("password", "")),
                allow_private_ranges=bool((req.get("settings") or {}).get("allow_private_ranges", False)),
                allow_generic_ffmpeg=bool((req.get("settings") or {}).get("allow_generic_ffmpeg", False)),
            )
            res = test_camera_connection(spec)
            return HTTPStatus.OK, {
                "ok": res.ok,
                "status": res.status.value,
                "steps": [asdict(s) for s in res.steps],
                "metrics": res.metrics,
                "advisor_warnings": res.advisor_warnings,
                "plain_rtsp_warning": res.plain_rtsp_warning,
            }

        if method == "POST" and path == "/cameras/discover":
            if not is_adm:
                return HTTPStatus.FORBIDDEN, {"error": "Admin role required"}
            if not self._limiter.allow():
                return HTTPStatus.TOO_MANY_REQUESTS, {"error": "Rate limit exceeded for /cameras/discover"}
            cidr = str((body or {}).get("cidr", "")).strip() or None
            if cidr:
                try:
                    net = ipaddress.ip_network(cidr, strict=False)
                    if net.prefixlen < 22:
                        return HTTPStatus.BAD_REQUEST, {"error": "CIDR range too wide (minimum /22)"}
                except ValueError as exc:
                    return HTTPStatus.BAD_REQUEST, {"error": f"Invalid CIDR: {exc}"}
            devices = self._discover_fn(cidr) if self._discover_fn else []
            return HTTPStatus.OK, {
                "notice": "Only authorized cameras may be connected.",
                "devices": devices,
            }

        if method == "POST" and path == "/cameras":
            if not is_adm:
                return HTTPStatus.FORBIDDEN, {"error": "Admin role required"}
            try:
                rec = self.store.upsert_camera(body or {}, actor=actor)
                if self._on_change:
                    self._on_change("upsert", rec["id"])
                return HTTPStatus.CREATED, {"camera": rec}
            except ValueError as exc:
                return HTTPStatus.BAD_REQUEST, {"error": str(exc)}

        if path.startswith("/cameras/"):
            parts = path.strip("/").split("/")
            cam_id = parts[1]
            if len(parts) == 2:
                if method == "GET":
                    rec_or_none = self.store.get_camera(cam_id)
                    if not rec_or_none:
                        return HTTPStatus.NOT_FOUND, {"error": "Camera not found"}
                    return HTTPStatus.OK, {"camera": rec_or_none}
                if method == "PUT":
                    if not is_adm:
                        return HTTPStatus.FORBIDDEN, {"error": "Admin role required"}
                    merged = dict(body or {})
                    merged["id"] = cam_id
                    try:
                        rec = self.store.upsert_camera(merged, actor=actor)
                        if self._on_change:
                            self._on_change("upsert", cam_id)
                        return HTTPStatus.OK, {"camera": rec}
                    except ValueError as exc:
                        return HTTPStatus.BAD_REQUEST, {"error": str(exc)}
                if method == "DELETE":
                    if not is_adm:
                        return HTTPStatus.FORBIDDEN, {"error": "Admin role required"}
                    deleted = self.store.delete_camera(cam_id, actor=actor)
                    if not deleted:
                        return HTTPStatus.NOT_FOUND, {"error": "Camera not found"}
                    if self._on_change:
                        self._on_change("delete", cam_id)
                    return HTTPStatus.OK, {"deleted": cam_id}
            elif len(parts) == 3 and parts[2] == "status" and method == "GET":
                if self.store.get_camera(cam_id) is None:
                    return HTTPStatus.NOT_FOUND, {"error": "Camera not found"}
                st = (
                    self._status_provider(cam_id)
                    if self._status_provider
                    else {"camera_id": cam_id, "status": "OFFLINE"}
                )
                return HTTPStatus.OK, st

        return HTTPStatus.NOT_FOUND, {"error": "Unknown camera endpoint"}
