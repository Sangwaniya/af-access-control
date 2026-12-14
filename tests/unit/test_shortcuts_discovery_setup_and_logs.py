"""Unit and API tests for zero-IP LAN discovery, editable shortcuts, /home setup, and /logs."""

from __future__ import annotations

import asyncio
import importlib.util
import json
import logging
import socket
import time
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit
from uuid import uuid4

import httpx
import pytest
import structlog
from fastapi import FastAPI
from pydantic import ValidationError
from sqlalchemy import create_engine, inspect

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.logging_guard import (
    REDACTED_MARKER,
    clear_buffered_system_logs,
    configure_logging,
    get_buffered_system_logs,
)
from core_server.main import create_app
from core_server.models.operator import SystemOperator
from core_server.models.workstation_node import WorkstationNode
from core_server.security.auth_rbac import WorkstationNodePrincipal
from core_server.security.crypto_vault import CryptoVault
from core_server.services.lan_discovery import (
    LanDiscoveryResponder,
    build_signed_discovery_reply,
    verify_discovery_reply,
)
from edge_agent.config import EdgeSettings
from edge_agent.core_discovery import CoreServerResolver, probe_udp_core_discovery
from edge_agent.edge_store import EdgeStore
from edge_agent.main import create_edge_app
from shared_contracts.enums import SystemRole, WorkstationRole
from shared_contracts.schemas import (
    NavigationShortcutResponse,
    NavigationShortcutUpsertRequest,
    is_local_only_hostname,
    normalize_shortcut_slug,
    validate_local_only_target_url,
)


def _has_alembic() -> bool:
    return importlib.util.find_spec("alembic") is not None


async def _login_operator(
    client: httpx.AsyncClient,
    *,
    service_no: str,
    password: str,
) -> str:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200, resp.text
    token = resp.json()["access_token"]
    assert isinstance(token, str) and token
    return token


@pytest.fixture
async def core_shortcuts_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[FastAPI, InfraManager, httpx.AsyncClient, Path]]:
    """Spin up Core Server with SQLite and seeded operators across station roles."""
    db_path = tmp_path / "shortcuts_core.db"
    fake_ca = tmp_path / "root.crt"
    fake_ca.write_text("-----BEGIN CERTIFICATE-----\nTEST\n-----END CERTIFICATE-----\n")

    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        LOCAL_CA_CERT_PATH=str(fake_ca),
        MDNS_HOSTNAMES=["trident.local", "biometric.local"],
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with infra.session_factory() as session:
        session.add_all(
            [
                SystemOperator(
                    service_no="ADMIN-01",
                    rank="WG CDR",
                    full_name="STATION COMMANDER",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=fast_password_hasher("AdminPass!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="SENTRY-01",
                    rank="CPL",
                    full_name="GATE SENTRY",
                    role=SystemRole.GATE_SENTRY,
                    password_hash=fast_password_hasher("SentryPass!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="FEEDER-01",
                    rank="LAC",
                    full_name="PASS CLERK",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("FeederPass!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="VIEWER-01",
                    rank="SQN LDR",
                    full_name="OPS VIEWER",
                    role=SystemRole.COMMAND_VIEWER,
                    password_hash=fast_password_hasher("ViewerPass!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                WorkstationNode(
                    workstation_code="WKS-G2-MAIN",
                    display_name="Main Gate Workstation",
                    assigned_gate_id="G2_MAIN",
                    workstation_role=WorkstationRole.MAIN_GATE_WORKSTATION,
                    registered_by_service_no="ADMIN-01",
                    is_enabled=True,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(
            transport=transport,
            base_url="http://trident.local",
            follow_redirects=False,
        ) as client:
            yield app, infra, client, fake_ca
    await infra.close()


def test_shortcut_slug_and_local_only_target_validation() -> None:
    """Enforce strict air-gap local-only target guardrails and reserved slug blocking."""
    assert normalize_shortcut_slug("/Biometric/") == "biometric"
    assert normalize_shortcut_slug("gate-2_east") == "gate-2_east"

    for bad_slug in ("", "home", "setup", "docs", "help", "logs", "api", "app", "a", "bad/path"):
        with pytest.raises(ValueError):
            normalize_shortcut_slug(bad_slug)

    assert is_local_only_hostname("localhost")
    assert is_local_only_hostname("127.0.0.1")
    assert is_local_only_hostname("trident.local")
    assert is_local_only_hostname("10.97.81.2")
    assert is_local_only_hostname("192.168.137.10")
    assert not is_local_only_hostname("0.0.0.0")  # noqa: S104
    assert not is_local_only_hostname("8.8.8.8")
    assert not is_local_only_hostname("example.com")

    assert validate_local_only_target_url("/app/command") == "/app/command"
    assert (
        validate_local_only_target_url("https://trident.local/wall/G2_MAIN")
        == "https://trident.local/wall/G2_MAIN"
    )
    assert (
        validate_local_only_target_url("http://192.168.137.10:8000/app/devices")
        == "http://192.168.137.10:8000/app/devices"
    )

    for forbidden in (
        "https://google.com/login",
        "http://8.8.8.8/admin",
        "//evil.example.com/phish",
        "javascript:alert(1)",
        "http://0.0.0.0:8000/",
        "https://trident.local/app?token=412345678901",
    ):
        with pytest.raises(ValueError):
            validate_local_only_target_url(forbidden)

    with pytest.raises(ValidationError):
        NavigationShortcutUpsertRequest(
            slug="home",
            label="Reserved Conflict",
            target_url="/app/command",
        )


@pytest.mark.skipif(not _has_alembic(), reason="alembic package not installed")
def test_alembic_0018_upgrade_downgrade_and_full_head_parity(tmp_path: Path) -> None:
    """Verify full Alembic 0001..0018 upgrade, ORM parity, and reversible 0018 downgrade."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    filenames = sorted(p.name for p in versions_dir.glob("00*.py"))
    assert filenames[-1] == "0018_navigation_shortcuts.py"

    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m{idx:04d}_sc", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0018.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

        insp = inspect(engine)
        tables_at_head = set(insp.get_table_names())
        assert set(Base.metadata.tables.keys()).issubset(tables_at_head)
        cols = {col["name"] for col in insp.get_columns("navigation_shortcuts")}
        assert {"id", "slug", "label", "target_url", "is_active", "is_system_default"}.issubset(
            cols
        )

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].downgrade()
        assert "navigation_shortcuts" not in set(inspect(engine).get_table_names())

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].upgrade()
        assert "navigation_shortcuts" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


async def test_core_shortcuts_discovery_downloads_and_spa_routes(
    core_shortcuts_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Path],
) -> None:
    """Verify seeded /biometric, editable shortcuts CRUD, discovery, CA/APK/scripts, and SPA."""
    app, infra, client, _ = core_shortcuts_env

    # 1. Default /biometric -> /app/command redirect without cache
    redir = await client.get("/biometric")
    assert redir.status_code == 307
    assert redir.headers["location"] == "/app/command"
    assert redir.headers["cache-control"] == "no-store"

    # 2. Public discovery-info & shortcut summary
    disc = await client.get("/api/v1/system/discovery-info")
    assert disc.status_code == 200
    disc_data = disc.json()
    assert disc_data["mdns_hostnames"] == ["trident.local", "biometric.local"]
    assert disc_data["ca_cert_available"] is True
    assert disc_data["breathcapsule_apk_available"] is True
    assert any(item["slug"] == "biometric" for item in disc_data["shortcuts"])

    # 3. Root CA, Companion APK, Windows/Linux shortcut installer scripts
    ca_resp = await client.get("/api/v1/system/ca-cert")
    assert ca_resp.status_code == 200
    assert "BEGIN CERTIFICATE" in ca_resp.text

    apk_resp = await client.get("/api/v1/system/downloads/breathcapsule.apk")
    assert apk_resp.status_code == 200
    assert "afs_breathcapsule.apk" in apk_resp.headers["content-disposition"]

    win_script = await client.get(
        "/api/v1/system/shortcut-installer",
        params={"platform": "windows", "base_url": "https://trident.local"},
    )
    assert win_script.status_code == 200
    assert "$BaseUrl = 'https://trident.local'" in win_script.text
    assert "/biometric" in win_script.text
    assert "/home" in win_script.text

    sh_script = await client.get(
        "/api/v1/system/shortcut-installer",
        params={"platform": "linux", "base_url": "https://biometric.local"},
    )
    assert sh_script.status_code == 200
    assert "BASE_URL='https://biometric.local'" in sh_script.text
    assert "trident-docs.desktop" in sh_script.text

    # 4. SPA routes + moved OpenAPI /api/docs
    for path in ("/home", "/setup", "/docs", "/help", "/logs", "/api/docs"):
        page = await client.get(path)
        assert page.status_code == 200, f"failed path {path}"
        assert "text/html" in page.headers["content-type"]

    # 5. Auth + CRUD for shortcuts and non-admin protection
    admin_token = await _login_operator(
        client,
        service_no="ADMIN-01",
        password="AdminPass!123",  # noqa: S106
    )
    sentry_token = await _login_operator(
        client,
        service_no="SENTRY-01",
        password="SentryPass!123",  # noqa: S106
    )

    admin_hdr = {"Authorization": f"Bearer {admin_token}"}
    sentry_hdr = {"Authorization": f"Bearer {sentry_token}"}

    denied_create = await client.post(
        "/api/v1/shortcuts",
        headers=sentry_hdr,
        json={"slug": "gate2", "label": "Main Gate", "target_url": "/wall/G2_MAIN"},
    )
    assert denied_create.status_code == 403

    # Update /biometric to a LAN IP target and ensure live 307 reflects immediately
    updated_bio = await client.put(
        "/api/v1/shortcuts",
        headers=admin_hdr,
        json={
            "slug": "biometric",
            "label": "Updated Biometric Route",
            "target_url": "https://10.97.81.2/app/devices",
            "description": "Updated to current station IP",
            "is_active": True,
        },
    )
    assert updated_bio.status_code == 200
    redir_updated = await client.get("/biometric")
    assert redir_updated.status_code == 307
    assert redir_updated.headers["location"] == "https://10.97.81.2/app/devices"

    # Create and delete custom shortcut + verify delta snapshot includes shortcuts
    created = await client.post(
        "/api/v1/shortcuts",
        headers=admin_hdr,
        json={"slug": "tarmac", "label": "Tarmac Wall", "target_url": "/wall/G4_TARMAC"},
    )
    assert created.status_code == 200
    tarmac_redir = await client.get("/tarmac")
    assert tarmac_redir.status_code == 307
    assert tarmac_redir.headers["location"] == "/wall/G4_TARMAC"

    async with infra.session_factory() as session:
        from sqlalchemy import select

        node_row = (
            await session.execute(
                select(WorkstationNode).where(WorkstationNode.workstation_code == "WKS-G2-MAIN")
            )
        ).scalar_one()
        snapshot = await app.state.edge_sync_service.build_delta_snapshot(
            session,
            principal=WorkstationNodePrincipal(
                node_id=node_row.id,
                workstation_code="WKS-G2-MAIN",
                assigned_gate_id="G2_MAIN",
                is_hot_standby=False,
            ),
        )
        slugs_in_snapshot = {s.slug for s in snapshot.shortcuts}
        assert {"biometric", "tarmac"}.issubset(slugs_in_snapshot)

    conflict_del = await client.delete("/api/v1/shortcuts/biometric", headers=admin_hdr)
    assert conflict_del.status_code == 409

    del_tarmac = await client.delete("/api/v1/shortcuts/tarmac", headers=admin_hdr)
    assert del_tarmac.status_code == 200
    missing_redir = await client.get("/tarmac")
    assert missing_redir.status_code == 404


async def test_core_and_edge_system_logs_rbac_and_dpdp_scrubbing(
    core_shortcuts_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Path],
    tmp_path: Path,
) -> None:
    """Ensure /logs APIs enforce auth + RBAC and scrub DPDP-23 Aadhaar & credential fields."""
    _, _, client, _ = core_shortcuts_env

    configure_logging(Settings(APP_ENV="test"), service_source="core_server")
    clear_buffered_system_logs()
    structlog.get_logger("test.audit.probe").info(
        "lan_discovery_checked",
        aadhaar="412345678901",
        token="secret-jwt-value",  # noqa: S106
        note="verified 4123 4567 8901 cleanly",
        workstation="WKS-G2-MAIN",
    )
    structlog.get_logger("test.audit.probe").info(
        "policy_updated",
        detail="internal policy cycle",
    )

    entries, total = get_buffered_system_logs(limit=50)
    assert total >= 2
    probe_row = next(e for e in entries if e["event"] == "lan_discovery_checked")
    assert probe_row["fields"]["aadhaar"] == REDACTED_MARKER
    assert probe_row["fields"]["token"] == "[REDACTED]"  # noqa: S105
    assert "4123" not in str(probe_row["fields"]["note"])

    # Unauthenticated -> 401
    unauth = await client.get("/api/v1/audit/system-logs")
    assert unauth.status_code == 401

    # DATA_FEEDER -> 403
    feeder_tok = await _login_operator(
        client,
        service_no="FEEDER-01",
        password="FeederPass!123",  # noqa: S106
    )
    feeder_resp = await client.get(
        "/api/v1/audit/system-logs",
        headers={"Authorization": f"Bearer {feeder_tok}"},
    )
    assert feeder_resp.status_code == 403

    # GATE_SENTRY -> allowed but sensitive vault/key/policy events hidden
    sentry_tok = await _login_operator(
        client,
        service_no="SENTRY-01",
        password="SentryPass!123",  # noqa: S106
    )
    sentry_resp = await client.get(
        "/api/v1/audit/system-logs",
        headers={"Authorization": f"Bearer {sentry_tok}"},
    )
    assert sentry_resp.status_code == 200
    sentry_events = {item["event"] for item in sentry_resp.json()["entries"]}
    assert "lan_discovery_checked" in sentry_events
    assert "policy_updated" not in sentry_events

    # COMMAND_VIEWER & MASTER_ADMIN -> allowed and see full sanitized stream
    admin_tok = await _login_operator(
        client,
        service_no="ADMIN-01",
        password="AdminPass!123",  # noqa: S106
    )
    admin_resp = await client.get(
        "/api/v1/audit/system-logs",
        headers={"Authorization": f"Bearer {admin_tok}"},
    )
    assert admin_resp.status_code == 200
    admin_events = {item["event"] for item in admin_resp.json()["entries"]}
    assert {"lan_discovery_checked", "policy_updated"}.issubset(admin_events)

    # Verify Edge Agent /api/v1/edge/system-logs & /api/v1/edge/setup/profile + Island-Mode shortcut
    edge_db = tmp_path / "edge_logs_setup.db"
    edge_settings = EdgeSettings(
        APP_ENV="test",
        WORKSTATION_CODE="WKS-G2-MAIN",
        ASSIGNED_GATE_ID="G2_MAIN",
        LOCAL_DB_PATH=str(edge_db),
        CADDY_UPSTREAM_FILE_PATH=str(tmp_path / "caddy_upstream.caddy"),
    )
    edge_app = create_edge_app(settings=edge_settings)
    async with edge_app.router.lifespan_context(edge_app):
        await edge_app.state.edge_store.set_cached_shortcuts(
            [
                NavigationShortcutResponse(
                    id=uuid4(),
                    slug="biometric",
                    label="Biometric Command Console",
                    target_url="/app/command",
                    description="Island cached route",
                    is_active=True,
                    is_system_default=True,
                    updated_by_service_no="SYSTEM",
                    created_at=datetime.now(UTC),
                    updated_at=datetime.now(UTC),
                )
            ]
        )
        edge_transport = httpx.ASGITransport(app=edge_app)
        async with httpx.AsyncClient(
            transport=edge_transport,
            base_url="http://127.0.0.1:8080",
            follow_redirects=False,
        ) as edge_client:
            # Edge Island-Mode redirect
            edge_bio = await edge_client.get("/biometric")
            assert edge_bio.status_code == 307
            assert edge_bio.headers["location"] == "/app/command"
            assert edge_bio.headers["cache-control"] == "no-store"

            # Edge setup/profile RBAC & persistence
            feeder_profile = await edge_client.put(
                "/api/v1/edge/setup/profile",
                headers={"Authorization": f"Bearer {feeder_tok}"},
                json={"workstation_code": "WKS-G4-TARMAC", "assigned_gate_id": "G4_TARMAC"},
            )
            assert feeder_profile.status_code == 403

            upd_profile = await edge_client.put(
                "/api/v1/edge/setup/profile",
                headers={"Authorization": f"Bearer {admin_tok}"},
                json={
                    "workstation_code": "WKS-G4-TARMAC",
                    "assigned_gate_id": "G4_TARMAC",
                    "ba_gate_id": "G4_TARMAC",
                    "ba_device_serials": ["HHB5262900099"],
                    "core_server_url": "https://trident.local",
                },
            )
            assert upd_profile.status_code == 200, upd_profile.text
            profile_body = upd_profile.json()
            assert profile_body["workstation_code"] == "WKS-G4-TARMAC"
            assert profile_body["assigned_gate_id"] == "G4_TARMAC"
            assert profile_body["ba_device_serials"] == ["HHB5262900099"]
            assert profile_body["core_server_url"] == "https://trident.local"
            assert "reverse_proxy trident.local" in (tmp_path / "caddy_upstream.caddy").read_text(
                encoding="utf-8"
            )

            # Edge logs RBAC & redacted output
            edge_logs_denied = await edge_client.get(
                "/api/v1/edge/system-logs",
                headers={"Authorization": f"Bearer {feeder_tok}"},
            )
            assert edge_logs_denied.status_code == 403

            edge_logs_ok = await edge_client.get(
                "/api/v1/edge/system-logs",
                headers={"Authorization": f"Bearer {admin_tok}"},
            )
            assert edge_logs_ok.status_code == 200
            assert edge_logs_ok.json()["source"] == "edge_agent"


async def test_udp_lan_discovery_beacon_hmac_and_core_server_resolver(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify HMAC UDP auto-discovery responder and CoreServerResolver health + Caddy sync."""
    with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as probe_sock:
        probe_sock.bind(("127.0.0.1", 0))
        test_udp_port = int(probe_sock.getsockname()[1])

    core_settings = Settings(
        APP_ENV="test",
        STATION_CODE="AFS-SULUR-43WG",
        LAN_DISCOVERY_PORT=test_udp_port,
        MDNS_HOSTNAMES=["trident.local"],
        CORE_HTTP_PORT=8000,
    )
    signed = build_signed_discovery_reply(core_settings, nonce="abc123")
    assert verify_discovery_reply(
        signed,
        auth_token_secret=core_settings.AUTH_TOKEN_SECRET,
        expected_nonce="abc123",
    )
    assert not verify_discovery_reply(
        {**signed, "http_port": 9999},
        auth_token_secret=core_settings.AUTH_TOKEN_SECRET,
        expected_nonce="abc123",
    )
    assert not verify_discovery_reply(
        signed,
        auth_token_secret="wrong-secret-000000000000000000000",  # noqa: S106
        expected_nonce="abc123",
    )

    responder = LanDiscoveryResponder(core_settings)
    await responder.start()
    try:
        bound_port = responder.bound_port
        assert isinstance(bound_port, int) and bound_port > 0

        discovered = await probe_udp_core_discovery(
            discovery_port=bound_port,
            auth_token_secret=core_settings.AUTH_TOKEN_SECRET,
            timeout_sec=0.5,
            probe_targets=("127.0.0.1",),
        )
        assert any("trident.local:8000" in candidate for candidate in discovered)

        # Verify CoreServerResolver selects healthy candidate & persists to EdgeStore + Caddyfile
        edge_db = tmp_path / "resolver.db"
        upstream_file = tmp_path / "caddy_core_upstream.caddy"
        edge_settings = EdgeSettings(
            APP_ENV="test",
            CORE_SERVER_URL="http://127.0.0.1:1",
            AUTH_TOKEN_SECRET=core_settings.AUTH_TOKEN_SECRET,
            LAN_DISCOVERY_PORT=bound_port,
            MDNS_CANDIDATE_HOSTS=["offline-mdns.local"],
            CADDY_UPSTREAM_FILE_PATH=str(upstream_file),
            LOCAL_DB_PATH=str(edge_db),
        )
        vault = CryptoVault(
            active_key_id=edge_settings.ACTIVE_KEY_ID,
            active_key_b64=edge_settings.MASTER_ENCRYPTION_KEY_B64,
            retired_keys_b64=edge_settings.RETIRED_ENCRYPTION_KEYS,
        )
        store = EdgeStore(
            db_path=edge_db,
            workstation_code="WKS-G2-MAIN",
            vault=vault,
        )
        await store.initialize()
        resolver = CoreServerResolver(settings=edge_settings, store=store)

        async def _fake_probe_health(candidate_url: str) -> bool:
            return candidate_url.endswith(":8000") and "trident.local" in candidate_url

        monkeypatch.setattr(resolver, "_probe_health", _fake_probe_health)

        resolved = await resolver.discover_and_update(probe_targets=("127.0.0.1",))
        assert resolved == "http://trident.local:8000"
        assert resolver.active_url == "http://trident.local:8000"
        assert await store.get_local_config("resolved_core_server_url") == resolved
        assert f"reverse_proxy {urlsplit(resolved).netloc}" in upstream_file.read_text(
            encoding="utf-8"
        )

        # Reject public manual URLs
        with pytest.raises(ValueError):
            await resolver.set_manual_url("https://8.8.8.8:8000")

        # Persisted reload works on next restart
        resolver_reloaded = CoreServerResolver(settings=edge_settings, store=store)
        await resolver_reloaded.load_persisted()
        assert resolver_reloaded.active_url == "http://trident.local:8000"
    finally:
        await responder.stop()


async def test_shortcuts_journal_ring_buffer_and_discovery_edge_cases(
    core_shortcuts_env: tuple[FastAPI, InfraManager, httpx.AsyncClient, Path],
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Exercise shortcut errors, installer fallback, journalctl parsing, and Edge/UDP edge cases."""
    from types import SimpleNamespace

    from core_server.api import audit as audit_api
    from core_server.services.lan_discovery import DISCOVERY_REPLY_MAGIC

    _, _, client, fake_ca = core_shortcuts_env
    admin_tok = await _login_operator(
        client,
        service_no="ADMIN-01",
        password="AdminPass!123",  # noqa: S106
    )
    admin_hdr = {"Authorization": f"Bearer {admin_tok}"}

    # 1. Public & operator shortcut listings and DELETE 404 / 422 edge cases
    pub_sc = await client.get("/api/v1/shortcuts/public")
    assert pub_sc.status_code == 200
    assert any(row["slug"] == "biometric" for row in pub_sc.json())

    op_sc = await client.get("/api/v1/shortcuts", headers=admin_hdr)
    assert op_sc.status_code == 200
    assert any(row["slug"] == "biometric" for row in op_sc.json())

    missing_del = await client.delete("/api/v1/shortcuts/no-such-slug", headers=admin_hdr)
    assert missing_del.status_code == 404

    invalid_del = await client.delete("/api/v1/shortcuts/x", headers=admin_hdr)
    assert invalid_del.status_code == 422

    # 2. Missing CA cert -> 404; installer relative base_url -> 422; Host fallback -> 200
    fake_ca.unlink()
    missing_ca = await client.get("/api/v1/system/ca-cert")
    assert missing_ca.status_code == 404

    rel_installer = await client.get(
        "/api/v1/system/shortcut-installer",
        params={"platform": "windows", "base_url": "/app/command"},
    )
    assert rel_installer.status_code == 422

    host_fallback = await client.get(
        "/api/v1/system/shortcut-installer",
        headers={"host": "biometric.local"},
    )
    assert host_fallback.status_code == 200
    assert "biometric.local" in host_fallback.text

    # 3. Ring buffer stdlib capture + filtering + mocked Linux systemd journalctl parser
    configure_logging(Settings(APP_ENV="test"), service_source="core_server")
    clear_buffered_system_logs()
    logging.getLogger("probe.stdlib").warning("thermal_probe_high 412345678901")
    filtered_logs, _ = get_buffered_system_logs(
        level="WARNING",
        source="core_server",
        search="thermal_probe_high",
        limit=10,
    )
    assert len(filtered_logs) == 1
    assert "4123" not in filtered_logs[0]["event"]

    sample_lines = "\n".join(
        [
            "",
            "{bad json",
            json.dumps({"MESSAGE": "  "}),
            json.dumps(
                {
                    "MESSAGE": "caddy_tls_warning 412345678901",
                    "_SYSTEMD_UNIT": "caddy.service",
                    "PRIORITY": "4",
                    "_PID": "4321",
                    "__REALTIME_TIMESTAMP": "2026-12-15T00:10:00+05:30",
                }
            ),
            json.dumps(
                {
                    "MESSAGE": "afs_core_critical_event",
                    "_SYSTEMD_UNIT": "afs-core.service",
                    "PRIORITY": "2",
                }
            ),
        ]
    ).encode("utf-8")

    class _FakeProc:
        returncode = 0

        async def communicate(self) -> tuple[bytes, bytes]:
            return (sample_lines, b"")

    async def _fake_exec(*_args: object, **_kwargs: object) -> _FakeProc:
        return _FakeProc()

    monkeypatch.setattr(audit_api, "os", SimpleNamespace(name="posix"))
    monkeypatch.setattr(asyncio, "create_subprocess_exec", _fake_exec)
    journal_resp = await client.get(
        "/api/v1/audit/system-logs",
        headers=admin_hdr,
        params={"include_journal": "true", "level": "WARNING", "search": "caddy_tls"},
    )
    assert journal_resp.status_code == 200
    j_data = journal_resp.json()
    assert j_data["journal_included"] is True
    assert any("caddy_tls_warning" in item["event"] for item in j_data["entries"])
    assert j_data["total_buffered"] >= 1

    # 4. LAN discovery negative verifications + EdgeStore/Resolver fallbacks + Edge SPA/404
    assert not verify_discovery_reply({"magic": "BAD"})
    assert not verify_discovery_reply(
        {"magic": DISCOVERY_REPLY_MAGIC, "nonce": "n1"},
        expected_nonce="n2",
    )
    assert not verify_discovery_reply(
        {"magic": DISCOVERY_REPLY_MAGIC, "ts_unix": int(time.time()) - 999},
    )
    assert not verify_discovery_reply(
        {"magic": DISCOVERY_REPLY_MAGIC, "ts_unix": int(time.time())},
        auth_token_secret="some-secret",  # noqa: S106
    )

    edge_db = tmp_path / "edge_edge_cases.db"
    edge_cfg = EdgeSettings(
        APP_ENV="test",
        CORE_SERVER_URL="http://127.0.0.1:1",
        LOCAL_DB_PATH=str(edge_db),
        MDNS_CANDIDATE_HOSTS=["offline.local"],
    )
    edge_app = create_edge_app(settings=edge_cfg)
    async with edge_app.router.lifespan_context(edge_app):
        default_cached = await edge_app.state.edge_store.get_cached_shortcuts()
        assert default_cached[0]["slug"] == "biometric"
        assert await edge_app.state.edge_store.resolve_cached_shortcut("unknown") is None

        with pytest.raises(ValueError):
            await edge_app.state.core_resolver.set_manual_url("/app/command")

        async def _always_down(_url: str) -> bool:
            return False

        monkeypatch.setattr(edge_app.state.core_resolver, "_probe_health", _always_down)
        assert (
            await edge_app.state.core_resolver.discover_and_update(probe_targets=("127.0.0.1",))
            is None
        )

        edge_transport = httpx.ASGITransport(app=edge_app)
        async with httpx.AsyncClient(
            transport=edge_transport,
            base_url="http://127.0.0.1:8080",
            follow_redirects=False,
        ) as edge_client:
            prof = await edge_client.get("/api/v1/edge/setup/profile", headers=admin_hdr)
            assert prof.status_code == 200
            assert prof.json()["workstation_code"] == "WKS-G2-MAIN"

            for spa_path in ("/home", "/docs", "/logs"):
                spa = await edge_client.get(spa_path)
                assert spa.status_code == 200

            not_found_sc = await edge_client.get("/missing-shortcut")
            assert not_found_sc.status_code == 404
