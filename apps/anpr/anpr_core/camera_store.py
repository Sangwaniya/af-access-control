"""SQLite camera registry, write-only encrypted secret store, audit log, and JSON import/export."""

from __future__ import annotations

import hashlib
import hmac
import json
import secrets
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from anpr_core.config import AnprConfig
from anpr_core.platform import get_platform_backend
from anpr_core.sources import CameraSourceSpec, redact_url, validate_stream_url


class SecretStore:
    """Write-only encrypted credential store with key kept outside the data folder."""

    def __init__(self, key_path: Path, secrets_file: Path) -> None:
        self._key_path = key_path
        self._secrets_file = secrets_file
        self._lock = threading.Lock()
        self._key = self._load_or_create_key()

    def _load_or_create_key(self) -> bytes:
        self._key_path.parent.mkdir(parents=True, exist_ok=True)
        if self._key_path.is_file():
            raw = self._key_path.read_text(encoding="utf-8").strip()
            return bytes.fromhex(raw)
        key = secrets.token_bytes(32)
        self._key_path.write_text(key.hex(), encoding="utf-8")
        get_platform_backend().secure_file(self._key_path)
        return key

    @staticmethod
    def encrypt_with_key(plaintext: str, key: bytes) -> str:
        """Encrypt a secret string using authenticated SHA-256 CTR + HMAC."""
        nonce = secrets.token_bytes(16)
        pt = plaintext.encode("utf-8")
        ks = b""
        counter = 0
        while len(ks) < len(pt):
            ks += hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
            counter += 1
        ct = bytes(a ^ b for a, b in zip(pt, ks[: len(pt)], strict=True))
        mac = hmac.new(key, nonce + ct, hashlib.sha256).hexdigest()
        return f"ENCv1:{nonce.hex()}:{ct.hex()}:{mac}"

    @staticmethod
    def decrypt_with_key(token: str, key: bytes) -> str:
        """Decrypt and authenticate an ENCv1 token."""
        parts = token.split(":")
        if len(parts) != 4 or parts[0] != "ENCv1":
            raise ValueError("Invalid secret token format")
        nonce = bytes.fromhex(parts[1])
        ct = bytes.fromhex(parts[2])
        expected_mac = hmac.new(key, nonce + ct, hashlib.sha256).hexdigest()
        if not hmac.compare_digest(expected_mac, parts[3]):
            raise ValueError("Secret authentication failed")
        ks = b""
        counter = 0
        while len(ks) < len(ct):
            ks += hashlib.sha256(key + nonce + counter.to_bytes(4, "big")).digest()
            counter += 1
        pt = bytes(a ^ b for a, b in zip(ct, ks[: len(ct)], strict=True))
        return pt.decode("utf-8")

    def _read_map(self) -> dict[str, str]:
        if not self._secrets_file.is_file():
            return {}
        try:
            data = json.loads(self._secrets_file.read_text(encoding="utf-8"))
            return dict(data) if isinstance(data, dict) else {}
        except (OSError, json.JSONDecodeError):
            return {}

    def _write_map(self, data: dict[str, str]) -> None:
        self._secrets_file.parent.mkdir(parents=True, exist_ok=True)
        self._secrets_file.write_text(json.dumps(data, indent=2), encoding="utf-8")
        get_platform_backend().secure_file(self._secrets_file)

    def put_secret(self, secret_ref: str, plaintext: str) -> None:
        """Encrypt and persist a camera credential under secret_ref."""
        with self._lock:
            data = self._read_map()
            data[secret_ref] = self.encrypt_with_key(plaintext, self._key)
            self._write_map(data)

    def get_secret(self, secret_ref: str) -> str:
        """Decrypt a credential for internal capture use only (never returned by API)."""
        if not secret_ref:
            return ""
        with self._lock:
            tok = self._read_map().get(secret_ref, "")
        if not tok:
            return ""
        return self.decrypt_with_key(tok, self._key)

    def delete_secret(self, secret_ref: str) -> None:
        """Remove a stored credential."""
        if not secret_ref:
            return
        with self._lock:
            data = self._read_map()
            if secret_ref in data:
                del data[secret_ref]
                self._write_map(data)


class CameraStore:
    """SQLite WAL registry for cameras, legacy single-source migration, and audit logging."""

    def __init__(self, db_path: Path, secret_store: SecretStore) -> None:
        self._db_path = db_path
        self._secrets = secret_store
        self._lock = threading.Lock()
        self._db_path.parent.mkdir(parents=True, exist_ok=True)
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self._db_path), timeout=5.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL;")
        return conn

    def _init_schema(self) -> None:
        with self._lock, self._connect() as conn:
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS cameras (
                    id TEXT PRIMARY KEY,
                    name TEXT NOT NULL,
                    type TEXT NOT NULL,
                    host TEXT NOT NULL DEFAULT '',
                    port INTEGER NOT NULL DEFAULT 554,
                    path_template TEXT NOT NULL DEFAULT '',
                    username TEXT NOT NULL DEFAULT '',
                    secret_ref TEXT NOT NULL DEFAULT '',
                    transport TEXT NOT NULL DEFAULT 'tcp',
                    main_url TEXT NOT NULL,
                    sub_url TEXT NOT NULL DEFAULT '',
                    enabled INTEGER NOT NULL DEFAULT 1,
                    settings_json TEXT NOT NULL DEFAULT '{}',
                    created_utc TEXT NOT NULL,
                    updated_utc TEXT NOT NULL
                )
                """
            )
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS camera_audit (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    ts_utc TEXT NOT NULL,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    camera_id TEXT NOT NULL,
                    detail_json TEXT NOT NULL
                )
                """
            )

    @staticmethod
    def _now_utc() -> str:
        return datetime.now(timezone.utc).isoformat()

    def _audit(
        self, conn: sqlite3.Connection, actor: str, action: str, camera_id: str, detail: dict[str, Any]
    ) -> None:
        safe = dict(detail)
        for k in ("password", "secret", "secret_ref"):
            safe.pop(k, None)
        for uk in ("main_url", "sub_url", "url"):
            if uk in safe and isinstance(safe[uk], str):
                safe[uk] = redact_url(safe[uk])
        conn.execute(
            "INSERT INTO camera_audit (ts_utc, actor, action, camera_id, detail_json) VALUES (?, ?, ?, ?, ?)",
            (self._now_utc(), actor, action, camera_id, json.dumps(safe)),
        )

    def list_audit(self, limit: int = 50) -> list[dict[str, Any]]:
        """Return recent redacted camera audit entries."""
        with self._lock, self._connect() as conn:
            rows = conn.execute(
                "SELECT ts_utc, actor, action, camera_id, detail_json FROM camera_audit ORDER BY id DESC LIMIT ?",
                (limit,),
            ).fetchall()
        return [
            {
                "ts_utc": r["ts_utc"],
                "actor": r["actor"],
                "action": r["action"],
                "camera_id": r["camera_id"],
                "detail": json.loads(r["detail_json"]),
            }
            for r in rows
        ]

    def migrate_legacy_camera(self, cfg: AnprConfig) -> None:
        """Migrate single-source config.camera into camera #1 if registry is empty."""
        with self._lock, self._connect() as conn:
            count = int(conn.execute("SELECT COUNT(*) FROM cameras").fetchone()[0])
            if count > 0:
                return
            src = str(cfg.camera.source)
            src_type = "file" if Path(src).suffix else ("usb" if src.isdigit() else "rtsp")
            now = self._now_utc()
            settings = {
                "fps_cap": cfg.pipeline.target_fps,
                "inference_width": 1280,
                "inference_height": 720,
                "lane": "LANE-1",
                "direction": "entry",
                "gate_name": "MAIN GATE",
                "display_routing": "default",
                "allow_private_ranges": True,
            }
            conn.execute(
                """
                INSERT INTO cameras
                (id, name, type, host, port, path_template, username, secret_ref, transport,
                 main_url, sub_url, enabled, settings_json, created_utc, updated_utc)
                VALUES (?, ?, ?, '', 554, '', '', '', ?, ?, ?, 1, ?, ?, ?)
                """,
                (
                    cfg.camera.camera_id,
                    cfg.camera.camera_id,
                    src_type,
                    cfg.camera.rtsp_transport,
                    src,
                    cfg.camera.substream_source or "",
                    json.dumps(settings),
                    now,
                    now,
                ),
            )
            self._audit(
                conn,
                "system",
                "migrate_legacy",
                cfg.camera.camera_id,
                {"main_url": src, "type": src_type},
            )

    @staticmethod
    def _row_to_public(row: sqlite3.Row) -> dict[str, Any]:
        settings = json.loads(row["settings_json"] or "{}")
        return {
            "id": row["id"],
            "name": row["name"],
            "type": row["type"],
            "host": row["host"],
            "port": row["port"],
            "path_template": row["path_template"],
            "username": row["username"],
            "has_password": bool(row["secret_ref"]),
            "transport": row["transport"],
            "main_url": redact_url(row["main_url"]),
            "sub_url": redact_url(row["sub_url"]),
            "enabled": bool(row["enabled"]),
            "settings": settings,
            "created_utc": row["created_utc"],
            "updated_utc": row["updated_utc"],
        }

    def list_cameras(self) -> list[dict[str, Any]]:
        """List all cameras with secrets excluded and URLs redacted."""
        with self._lock, self._connect() as conn:
            rows = conn.execute("SELECT * FROM cameras ORDER BY created_utc ASC").fetchall()
        return [self._row_to_public(r) for r in rows]

    def get_camera(self, camera_id: str) -> dict[str, Any] | None:
        """Fetch one public camera record by ID."""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM cameras WHERE id = ?", (camera_id,)).fetchone()
        return self._row_to_public(row) if row else None

    def get_source_spec(self, camera_id: str) -> CameraSourceSpec | None:
        """Build internal CameraSourceSpec with decrypted password for capture workers only."""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT * FROM cameras WHERE id = ?", (camera_id,)).fetchone()
        if not row:
            return None
        settings = json.loads(row["settings_json"] or "{}")
        pwd = self._secrets.get_secret(row["secret_ref"])
        return CameraSourceSpec(
            id=row["id"],
            name=row["name"],
            source_type=row["type"],
            main_url=row["main_url"],
            sub_url=row["sub_url"],
            transport=row["transport"],
            expected_codec=settings.get("expected_codec", "auto"),
            fps_cap=float(settings.get("fps_cap", 15.0)),
            inference_width=int(settings.get("inference_width", 1280)),
            inference_height=int(settings.get("inference_height", 720)),
            hw_decode=settings.get("hw_decode", "auto"),
            username=row["username"],
            password=pwd,
            enabled=bool(row["enabled"]),
            allow_private_ranges=bool(settings.get("allow_private_ranges", False)),
            allow_generic_ffmpeg=bool(settings.get("allow_generic_ffmpeg", False)),
        )

    def upsert_camera(self, payload: dict[str, Any], *, actor: str = "admin") -> dict[str, Any]:
        """Validate, store/update camera, encrypt any supplied password, and write audit log."""
        cam_id = str(payload.get("id") or f"cam-{secrets.token_hex(4)}")
        cam_type = str(payload.get("type", "rtsp"))
        main_url = str(payload.get("main_url", "")).strip()
        sub_url = str(payload.get("sub_url", "")).strip()
        settings = dict(payload.get("settings") or {})
        allow_priv = bool(settings.get("allow_private_ranges", False))
        allow_gen = bool(settings.get("allow_generic_ffmpeg", False))

        if cam_type not in ("usb", "file"):
            ok, reason = validate_stream_url(
                main_url, allow_generic_ffmpeg=allow_gen, allow_loopback_or_link_local=allow_priv
            )
            if not ok:
                raise ValueError(reason)
            if sub_url:
                ok_sub, reason_sub = validate_stream_url(
                    sub_url, allow_generic_ffmpeg=allow_gen, allow_loopback_or_link_local=allow_priv
                )
                if not ok_sub:
                    raise ValueError(f"Sub-stream URL invalid: {reason_sub}")

        parsed = urlparse(main_url)
        host = str(payload.get("host") or parsed.hostname or "")
        port = int(payload.get("port") or parsed.port or 554)
        username = str(payload.get("username") or parsed.username or "")
        password = str(payload.get("password") or parsed.password or "")
        clean_main = redact_url(main_url) if parsed.password else main_url
        if parsed.password:
            # Strip plaintext password from URL before storing in SQLite
            host_port = f"{parsed.hostname}:{parsed.port}" if parsed.port else (parsed.hostname or "")
            clean_main = parsed._replace(netloc=host_port).geturl()

        now = self._now_utc()
        with self._lock, self._connect() as conn:
            existing = conn.execute(
                "SELECT secret_ref, created_utc FROM cameras WHERE id = ?", (cam_id,)
            ).fetchone()
            secret_ref = existing["secret_ref"] if existing else f"cam_secret_{cam_id}"
            created_utc = existing["created_utc"] if existing else now
            if password:
                self._secrets.put_secret(secret_ref, password)
            elif not existing:
                secret_ref = ""

            conn.execute(
                """
                INSERT INTO cameras
                (id, name, type, host, port, path_template, username, secret_ref, transport,
                 main_url, sub_url, enabled, settings_json, created_utc, updated_utc)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                ON CONFLICT(id) DO UPDATE SET
                  name=excluded.name, type=excluded.type, host=excluded.host, port=excluded.port,
                  path_template=excluded.path_template, username=excluded.username,
                  secret_ref=CASE WHEN excluded.secret_ref != '' THEN excluded.secret_ref
                    ELSE cameras.secret_ref END,
                  transport=excluded.transport, main_url=excluded.main_url, sub_url=excluded.sub_url,
                  enabled=excluded.enabled, settings_json=excluded.settings_json, updated_utc=excluded.updated_utc
                """,
                (
                    cam_id,
                    str(payload.get("name") or cam_id),
                    cam_type,
                    host,
                    port,
                    str(payload.get("path_template", "")),
                    username,
                    secret_ref,
                    str(payload.get("transport", "tcp")),
                    clean_main,
                    sub_url,
                    1 if payload.get("enabled", True) else 0,
                    json.dumps(settings),
                    created_utc,
                    now,
                ),
            )
            self._audit(
                conn,
                actor,
                "update" if existing else "create",
                cam_id,
                {"name": payload.get("name") or cam_id, "type": cam_type, "main_url": clean_main},
            )
        rec = self.get_camera(cam_id)
        assert rec is not None
        return rec

    def delete_camera(self, camera_id: str, *, actor: str = "admin") -> bool:
        """Delete a camera and its encrypted secret, recording an audit entry."""
        with self._lock, self._connect() as conn:
            row = conn.execute("SELECT secret_ref FROM cameras WHERE id = ?", (camera_id,)).fetchone()
            if not row:
                return False
            conn.execute("DELETE FROM cameras WHERE id = ?", (camera_id,))
            self._secrets.delete_secret(row["secret_ref"])
            self._audit(conn, actor, "delete", camera_id, {})
        return True

    def export_cameras(self, *, include_secrets: bool = False, export_passphrase: str = "") -> dict[str, Any]:
        """Export cameras as JSON; secrets excluded unless explicitly encrypted with a passphrase."""
        cams = self.list_cameras()
        if include_secrets:
            if len(export_passphrase) < 8:
                raise ValueError("Encrypted export requires an export_passphrase of at least 8 characters")
            salt = secrets.token_bytes(16)
            key = hashlib.pbkdf2_hmac("sha256", export_passphrase.encode("utf-8"), salt, 100_000, dklen=32)
            for c in cams:
                spec = self.get_source_spec(c["id"])
                if spec and spec.password:
                    c["encrypted_password"] = SecretStore.encrypt_with_key(spec.password, key)
            return {"version": 1, "encrypted": True, "salt": salt.hex(), "cameras": cams}
        return {"version": 1, "encrypted": False, "cameras": cams}

    def import_cameras(self, data: dict[str, Any], *, actor: str = "admin") -> int:
        """Import cameras from JSON export."""
        count = 0
        for item in data.get("cameras", []):
            if isinstance(item, dict) and item.get("main_url"):
                self.upsert_camera(item, actor=actor)
                count += 1
        return count
