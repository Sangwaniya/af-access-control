"""Step 2 tests: SQLite camera store, write-only secrets, redaction, migration, and export."""

from __future__ import annotations

import json
from pathlib import Path

import pytest

from anpr_core.camera_store import CameraStore, SecretStore
from anpr_core.config import load_config


def test_camera_store_secrets_never_leak(tmp_path: Path) -> None:
    key_path = tmp_path / "keys" / ".cam.key"
    secrets_file = tmp_path / "keys" / "secrets.json"
    db_path = tmp_path / "data" / "anpr.db"

    store = CameraStore(db_path, SecretStore(key_path, secrets_file))
    rec = store.upsert_camera(
        {
            "id": "gate-1",
            "name": "Main Gate",
            "type": "rtsp",
            "main_url": "rtsp://admin:Sup3rS3cret!@192.168.1.50:554/Streaming/Channels/101",
            "sub_url": "rtsp://192.168.1.50:554/Streaming/Channels/102",
        },
        actor="admin1",
    )

    assert rec["has_password"] is True
    assert "Sup3rS3cret!" not in json.dumps(rec)
    assert "Sup3rS3cret!" not in json.dumps(store.list_audit())
    assert "Sup3rS3cret!" not in secrets_file.read_text(encoding="utf-8")

    # Export without secrets never contains password
    exp = store.export_cameras(include_secrets=False)
    assert "Sup3rS3cret!" not in json.dumps(exp)

    # Encrypted export requires passphrase and encrypts password
    with pytest.raises(ValueError, match="passphrase"):
        store.export_cameras(include_secrets=True, export_passphrase="short")
    enc_exp = store.export_cameras(include_secrets=True, export_passphrase="strong-export-pass")
    assert enc_exp["encrypted"] is True
    assert "Sup3rS3cret!" not in json.dumps(enc_exp)
    assert enc_exp["cameras"][0]["encrypted_password"].startswith("ENCv1:")


def test_legacy_migration_and_ssrf_rejection(tmp_path: Path) -> None:
    cfg = load_config(Path("config.yaml"))
    store = CameraStore(
        tmp_path / "data" / "anpr.db",
        SecretStore(tmp_path / "keys" / ".cam.key", tmp_path / "keys" / "secrets.json"),
    )
    store.migrate_legacy_camera(cfg)
    cams = store.list_cameras()
    assert len(cams) == 1
    assert cams[0]["id"] == cfg.camera.camera_id

    with pytest.raises(ValueError, match="Forbidden URL scheme"):
        store.upsert_camera({"id": "bad", "type": "rtsp", "main_url": "file:///etc/passwd"})
    with pytest.raises(ValueError, match="Blocked loopback"):
        store.upsert_camera({"id": "ssrf", "type": "http_mjpeg", "main_url": "http://169.254.169.254/latest"})
