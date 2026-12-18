"""Phase 3 tests: .deb packaging, systemd sd_notify, diagnostics export, wizard, and display runner."""

from __future__ import annotations

import json
import os
import socket
import sys
import tarfile
import tempfile
from pathlib import Path

import pytest

from anpr_core.display_runner import _read_health
from anpr_ctl import export_diagnostics, hash_admin_password, run_first_run_wizard
from deploy.deb.build_deb import build_deb


def test_build_deb_archive_structure(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="require_official=true"):
        build_deb(Path("."), tmp_path, version="1.0.0", arch="amd64")
    deb = build_deb(Path("."), tmp_path, version="1.0.0", arch="amd64", allow_dev_assets=True)
    assert deb.is_file()
    raw = deb.read_bytes()
    assert raw.startswith(b"!<arch>\n")
    assert b"debian-binary" in raw
    assert b"control.tar.gz" in raw
    assert b"data.tar.gz" in raw


def test_export_diagnostics_redacts_and_excludes_plates(tmp_path: Path) -> None:
    bundle = export_diagnostics(Path("config.yaml"), tmp_path / "diag.tar.gz", include_plates=False)
    assert bundle.is_file()
    with tarfile.open(bundle, "r:gz") as tf:
        names = tf.getnames()
        assert "config_redacted.json" in names
        assert "system.json" in names
        assert "events.jsonl" not in names


def test_first_run_wizard_and_password_hash(tmp_path: Path) -> None:
    with pytest.raises(ValueError):
        hash_admin_password("short")

    auth_file = tmp_path / "auth.json"
    rc = run_first_run_wizard(Path("config.yaml"), auth_file, password_override="StrongPass!2026")
    assert rc == 0
    assert auth_file.is_file()
    data = json.loads(auth_file.read_text(encoding="utf-8"))
    assert data["algorithm"] == "pbkdf2_sha256"
    assert "StrongPass" not in json.dumps(data)


def test_display_runner_health_staleness(tmp_path: Path) -> None:
    missing = _read_health(tmp_path / "missing.json")
    assert missing["status"] == "unhealthy"
    assert missing["camera_online"] is False

    hfile = tmp_path / "health.json"
    hfile.write_text(json.dumps({"status": "healthy"}), encoding="utf-8")
    fresh = _read_health(hfile)
    assert fresh["camera_online"] is True


def test_linux_sd_notify_unix_socket(monkeypatch: pytest.MonkeyPatch) -> None:
    from anpr_core.platform.linux import LinuxBackend

    with tempfile.TemporaryDirectory(dir="/tmp") as tmp_dir:
        sock_path = os.path.join(tmp_dir, "n.sock")
        srv = socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM)
        srv.bind(sock_path)
        srv.settimeout(2.0)
        monkeypatch.setenv("NOTIFY_SOCKET", sock_path)
        try:
            backend = LinuxBackend()
            backend.notify_ready()
            backend.notify_watchdog()
            backend.notify_stopping()
            msgs = [srv.recv(128).decode("utf-8") for _ in range(3)]
            assert msgs == ["READY=1", "WATCHDOG=1", "STOPPING=1"]
        finally:
            srv.close()
            sys.modules.pop("anpr_core.platform.linux", None)
