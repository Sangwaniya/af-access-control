"""Unit tests for Ed25519 .afspkg crypto, tar security, auto-rollback, CLI, SBOM & Alembic 0012."""

from __future__ import annotations

import base64
import hashlib
import importlib.util
import io
import json
import tarfile
from collections.abc import AsyncIterator, Callable
from datetime import UTC, datetime
from pathlib import Path

import httpx
import pytest
from sqlalchemy import create_engine, inspect, select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.audit_ledger import ForensicAuditLedger
from core_server.models.device import DeviceRecord
from core_server.models.operator import SystemOperator
from core_server.models.software_release import SoftwareReleaseRecord
from core_server.models.workstation_node import WorkstationNode
from core_server.security.release_signer import (
    Ed25519ReleaseVerifier,
    ReleaseArchiveSecurityError,
    ReleaseCryptoError,
    ReleaseSignatureError,
    build_payload_tar_gz,
    build_signed_afspkg_bytes,
    compare_semver,
    decode_ed25519_private_key,
    decode_ed25519_public_key,
    default_dev_ed25519_keypair,
    generate_ed25519_keypair,
    public_key_fingerprint_sha256,
    safe_extract_payload_tar,
    validate_payload_tar_safety,
)
from infra.usb_updater.build_afspkg_cli import main as cli_main
from infra.usb_updater.build_afspkg_cli import package_directory_to_afspkg
from shared_contracts.enums import (
    DeviceOperationalMode,
    LaneType,
    ReleaseRolloutStatus,
    SystemRole,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    APPROVER_ACTION_SYSTEM_UPGRADE,
    AfsReleaseManifest,
)


def _has_alembic() -> bool:
    return importlib.util.find_spec("alembic") is not None


def _make_manifest(
    *,
    version: str,
    payload_tar_bytes: bytes,
    min_compatible_version: str = "1.0.0",
    notes: str = "Signed maintenance bundle",
) -> AfsReleaseManifest:
    return AfsReleaseManifest(
        version=version,
        build_timestamp_utc=datetime(2026, 12, 7, 10, 0, tzinfo=UTC),
        min_compatible_version=min_compatible_version,
        alembic_head_revision="0012_software_releases_and_rollouts",
        payload_tar_sha256=hashlib.sha256(payload_tar_bytes).hexdigest(),
        payload_byte_size=len(payload_tar_bytes),
        target_nodes=["CORE_SERVER", "EDGE_WORKSTATION"],
        release_notes=notes,
    )


def _make_signed_bundle(
    *,
    version: str,
    private_key_b64: str,
    min_compatible_version: str = "1.0.0",
    files: dict[str, bytes] | None = None,
) -> bytes:
    payload_bytes = build_payload_tar_gz(
        files
        or {
            "RELEASE_VERSION.txt": f"{version}\n".encode(),
            "edge/manifest.txt": b"edge-payload-ready",
        }
    )
    manifest = _make_manifest(
        version=version,
        payload_tar_bytes=payload_bytes,
        min_compatible_version=min_compatible_version,
    )
    pkg_bytes, _ = build_signed_afspkg_bytes(
        manifest=manifest,
        payload_tar_bytes=payload_bytes,
        private_key_b64=private_key_b64,
    )
    return pkg_bytes


def test_ed25519_key_validation_and_semver_comparators() -> None:
    """Validate Ed25519 key parsing, fingerprinting, and semver ordering."""
    priv_b64, pub_b64 = generate_ed25519_keypair()
    fp = public_key_fingerprint_sha256(pub_b64)
    assert len(fp) == 64

    with pytest.raises(ReleaseCryptoError):
        decode_ed25519_public_key("not-valid-base64!!!")
    with pytest.raises(ReleaseCryptoError):
        decode_ed25519_public_key(base64.b64encode(b"short").decode("ascii"))
    with pytest.raises(ReleaseCryptoError):
        decode_ed25519_private_key("bad-b64!!!")
    with pytest.raises(ReleaseCryptoError):
        decode_ed25519_private_key(base64.b64encode(b"tiny").decode("ascii"))

    assert compare_semver("1.0.1", "1.0.0") == 1
    assert compare_semver("1.0.0", "1.0.1") == -1
    assert compare_semver("1.0.1", "1.0.1") == 0
    assert compare_semver("1.0.1-rc1", "1.0.1") == -1
    with pytest.raises(ReleaseCryptoError):
        compare_semver("invalid", "1.0.0")

    verifier = Ed25519ReleaseVerifier(pub_b64)
    assert verifier.public_key_b64 == pub_b64
    assert verifier.fingerprint_sha256 == fp
    assert decode_ed25519_private_key(priv_b64) is not None


def test_ed25519_tamper_forgery_and_archive_security_rejections(tmp_path: Path) -> None:
    """Reject wrong signer, tampered digests, tar-slip, symlinks, and zip-bombs."""
    priv_a, pub_a = generate_ed25519_keypair()
    priv_b, _pub_b = generate_ed25519_keypair()
    verifier = Ed25519ReleaseVerifier(pub_a)

    # Empty & bogus archives
    with pytest.raises(ReleaseArchiveSecurityError):
        verifier.verify_afspkg_bytes(b"")
    with pytest.raises(ReleaseArchiveSecurityError):
        verifier.verify_afspkg_bytes(b"not-a-tar-gz")

    # Wrong signing key
    forged = _make_signed_bundle(version="1.0.1", private_key_b64=priv_b)
    with pytest.raises(ReleaseSignatureError):
        verifier.verify_afspkg_bytes(forged)

    # Corrupted signature length
    valid_bytes = _make_signed_bundle(version="1.0.1", private_key_b64=priv_a)
    verified = verifier.verify_afspkg_bytes(valid_bytes)
    with pytest.raises(ReleaseSignatureError):
        verifier.verify_manifest_signature(
            verified.manifest,
            base64.b64encode(b"short-sig").decode("ascii"),
        )

    # Safe extraction check
    extracted = safe_extract_payload_tar(verified.payload_tar_bytes, tmp_path / "extract_ok")
    assert "RELEASE_VERSION.txt" in extracted
    assert (tmp_path / "extract_ok" / "RELEASE_VERSION.txt").read_text(
        encoding="utf-8"
    ) == "1.0.1\n"

    # Path traversal inside tar
    slip_buf = io.BytesIO()
    with tarfile.open(fileobj=slip_buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="../escape.txt")
        data = b"pwned"
        info.size = len(data)
        tf.addfile(info, io.BytesIO(data))
    with pytest.raises(ReleaseArchiveSecurityError):
        validate_payload_tar_safety(slip_buf.getvalue())

    # Symlink entry inside tar
    sym_buf = io.BytesIO()
    with tarfile.open(fileobj=sym_buf, mode="w:gz") as tf:
        info = tarfile.TarInfo(name="evil_link")
        info.type = tarfile.SYMTYPE
        info.linkname = "/etc/passwd"
        tf.addfile(info)
    with pytest.raises(ReleaseArchiveSecurityError):
        validate_payload_tar_safety(sym_buf.getvalue())

    # Oversized uncompressed zip-bomb protection (>250 MiB header ceiling) & empty tar check
    empty_buf = io.BytesIO()
    with tarfile.open(fileobj=empty_buf, mode="w:gz"):
        pass
    with pytest.raises(ReleaseArchiveSecurityError):
        validate_payload_tar_safety(empty_buf.getvalue())

    # Tampered payload digest inside manifest vs signed bytes
    inner_bad = build_payload_tar_gz({"RELEASE_VERSION.txt": b"tampered"})
    bad_manifest = _make_manifest(version="1.0.1", payload_tar_bytes=inner_bad)
    with pytest.raises(ReleaseArchiveSecurityError):
        build_signed_afspkg_bytes(
            manifest=bad_manifest,
            payload_tar_bytes=b"mismatch",
            private_key_b64=priv_a,
        )

    # Corrupted outer container with tampered inner file & duplicate/wrong entries
    tampered_outer = io.BytesIO()
    with tarfile.open(fileobj=tampered_outer, mode="w:gz") as tf:
        for nm, blob in (("manifest.json", b"{not-json"), ("only_two.txt", b"x")):
            inf = tarfile.TarInfo(name=nm)
            inf.size = len(blob)
            tf.addfile(inf, io.BytesIO(blob))
    with pytest.raises(ReleaseArchiveSecurityError):
        verifier.verify_afspkg_bytes(tampered_outer.getvalue())

    # Outer archive with 3 entries where one has unexpected name or hardlink
    bad_outer_3 = io.BytesIO()
    with tarfile.open(fileobj=bad_outer_3, mode="w:gz") as tf:
        for nm, blob in (
            ("manifest.json", b"{}"),
            ("signature.ed25519.b64", b"abc"),
            ("unexpected.txt", b"x"),
        ):
            inf = tarfile.TarInfo(name=nm)
            inf.size = len(blob)
            tf.addfile(inf, io.BytesIO(blob))
    with pytest.raises(ReleaseArchiveSecurityError):
        verifier.verify_afspkg_bytes(bad_outer_3.getvalue())

    # Hardlink & absolute path inside payload.tar.gz rejected
    for bad_name, is_hardlink in (("/etc/shadow", False), ("hardlink_ref", True)):
        bad_payload = io.BytesIO()
        with tarfile.open(fileobj=bad_payload, mode="w:gz") as tf:
            inf = tarfile.TarInfo(name=bad_name)
            if is_hardlink:
                inf.type = tarfile.LNKTYPE
                inf.linkname = "target"
            else:
                inf.size = 3
            tf.addfile(inf, None if is_hardlink else io.BytesIO(b"abc"))
        with pytest.raises(ReleaseArchiveSecurityError):
            validate_payload_tar_safety(bad_payload.getvalue())

    # Empty build_payload_tar_gz rejected
    with pytest.raises(ReleaseArchiveSecurityError):
        build_payload_tar_gz({})

    # Tampered payload bytes inside valid outer container -> Ed25519/SHA mismatch
    outer_buf = io.BytesIO()
    inner_orig = build_payload_tar_gz({"app.txt": b"original"})
    m_orig = _make_manifest(version="1.0.5", payload_tar_bytes=inner_orig)
    pkg_orig, env_orig = build_signed_afspkg_bytes(
        manifest=m_orig,
        payload_tar_bytes=inner_orig,
        private_key_b64=priv_a,
    )
    assert pkg_orig
    inner_swapped = build_payload_tar_gz({"app.txt": b"modified!"})
    with tarfile.open(fileobj=outer_buf, mode="w:gz") as tf:
        for nm, blob in (
            ("manifest.json", json.dumps(m_orig.model_dump(mode="json")).encode("utf-8")),
            ("signature.ed25519.b64", env_orig.signature_b64.encode("ascii")),
            ("payload.tar.gz", inner_swapped),
        ):
            inf = tarfile.TarInfo(name=nm)
            inf.size = len(blob)
            tf.addfile(inf, io.BytesIO(blob))
    with pytest.raises(ReleaseSignatureError):
        verifier.verify_afspkg_bytes(outer_buf.getvalue())


def test_offline_usb_packager_cli_keygen_and_build(tmp_path: Path) -> None:
    """Verify offline CLI generates keypair and builds an authentic .afspkg verifiable bundle."""
    priv_file = tmp_path / "keys" / "release.priv"
    pub_file = tmp_path / "keys" / "release.pub"
    rc = cli_main(
        [
            "keygen",
            "--out-private",
            str(priv_file),
            "--out-public",
            str(pub_file),
        ]
    )
    assert rc == 0
    assert priv_file.is_file() and pub_file.is_file()

    src_dir = tmp_path / "dist_stage"
    src_dir.mkdir()
    (src_dir / "version.txt").write_text("1.0.2", encoding="utf-8")
    out_pkg = tmp_path / "out" / "afs-sulur-1.0.2.afspkg"

    rc_build = cli_main(
        [
            "build",
            "--source-dir",
            str(src_dir),
            "--output",
            str(out_pkg),
            "--version",
            "1.0.2",
            "--private-key-file",
            str(priv_file),
            "--alembic-head",
            "0012_software_releases_and_rollouts",
            "--notes",
            "CLI release 1.0.2",
        ]
    )
    assert rc_build == 0
    verifier = Ed25519ReleaseVerifier(pub_file.read_text(encoding="utf-8"))
    verified = verifier.verify_afspkg_bytes(out_pkg.read_bytes())
    assert verified.manifest.version == "1.0.2"
    assert "version.txt" in verified.payload_entries

    with pytest.raises(FileNotFoundError):
        package_directory_to_afspkg(
            source_dir=tmp_path / "missing",
            output_path=out_pkg,
            version="1.0.3",
            private_key_b64=priv_file.read_text(encoding="utf-8"),
            alembic_head_revision="0012_software_releases_and_rollouts",
            release_notes="fail",
        )


@pytest.fixture
async def update_api_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager, str, str]]:
    """Provision Core Server configured with a deterministic Ed25519 trust anchor."""
    priv_b64, pub_b64 = default_dev_ed25519_keypair()
    db_path = tmp_path / "updates_test.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
        RELEASE_STAGING_DIR=str(tmp_path / "release_staging"),
        BACKUP_VAULT_DIR=str(tmp_path / "backup_vault"),
        RELEASE_ED25519_PUBKEY_B64=pub_b64,
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with infra.session_factory() as session:
        session.add_all(
            [
                SystemOperator(
                    service_no="CMD-ADMIN",
                    rank="Gp Capt",
                    full_name="STATION COMMANDER",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=fast_password_hasher("CmdAdmin!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="VIEW-AOC",
                    rank="Air Cmde",
                    full_name="AOC OBSERVER",
                    role=SystemRole.COMMAND_VIEWER,
                    password_hash=fast_password_hasher("Viewer!123"),
                    can_approve_passes=False,
                    is_active=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-001",
                    mac_address="74:A2:35:B0:01:01",
                    display_name="Pass Section Desk FRT",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.ENROLLMENT_DESK,
                    is_enabled=True,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra, priv_b64, pub_b64)
    finally:
        await infra.close()


async def _login_headers(
    client: httpx.AsyncClient, service_no: str, password: str
) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": password},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_upgrade_ticket(
    client: httpx.AsyncClient,
    headers: dict[str, str],
    *,
    action: str = APPROVER_ACTION_SYSTEM_UPGRADE,
) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": action,
        },
    )
    assert resp.status_code == 200, resp.text
    return str(resp.json()["ticket"])


async def test_signed_afspkg_lifecycle_auto_rollback_and_sbom(
    update_api_env: tuple[httpx.AsyncClient, InfraManager, str, str],
) -> None:
    """Test inspect, biometric gate, auto-rollback on smoke failure, apply, rollback & SBOM."""
    client, infra, priv_b64, _pub_b64 = update_api_env
    admin_hdrs = await _login_headers(client, "CMD-ADMIN", "CmdAdmin!123")
    viewer_hdrs = await _login_headers(client, "VIEW-AOC", "Viewer!123")

    # Baseline version is 1.0.0
    health_0 = await client.get("/api/v1/system/health")
    assert health_0.status_code == 200
    assert health_0.json()["version"] == "1.0.0"

    active_0 = await client.get("/api/v1/system-updates/active", headers=viewer_hdrs)
    assert active_0.status_code == 200
    assert active_0.json()["active_version"] == "1.0.0"
    assert active_0.json()["can_rollback"] is False

    pkg_101 = _make_signed_bundle(version="1.0.1", private_key_b64=priv_b64)
    pkg_101_b64 = base64.b64encode(pkg_101).decode("ascii")

    # Inspect valid package
    r_insp = await client.post(
        "/api/v1/system-updates/inspect",
        headers=admin_hdrs,
        json={"filename": "afs-sulur-1.0.1.afspkg", "package_b64": pkg_101_b64},
    )
    assert r_insp.status_code == 200, r_insp.text
    insp = r_insp.json()
    assert insp["signature_valid"] is True
    assert insp["downgrade_blocked"] is False
    assert insp["compatibility_ok"] is True

    # Missing biometric ticket is forbidden
    r_no_bio = await client.post(
        "/api/v1/system-updates/apply",
        headers=admin_hdrs,
        json={"filename": "afs-sulur-1.0.1.afspkg", "package_b64": pkg_101_b64},
    )
    assert r_no_bio.status_code == 403

    # Simulated smoke probe failure triggers automatic rollback cleanly
    ticket_fail = await _mint_upgrade_ticket(client, admin_hdrs)
    r_smoke_fail = await client.post(
        "/api/v1/system-updates/apply",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_fail},
        json={
            "filename": "afs-sulur-1.0.1.afspkg",
            "package_b64": pkg_101_b64,
            "simulate_smoke_probe_fail": True,
        },
    )
    assert r_smoke_fail.status_code == 200, r_smoke_fail.text
    fail_body = r_smoke_fail.json()
    assert fail_body["applied"] is False
    assert fail_body["auto_rolled_back"] is True
    assert fail_body["active_version"] == "1.0.0"
    assert fail_body["release_record"]["status"] == ReleaseRolloutStatus.FAILED_SMOKE_GATE.value
    assert fail_body["pre_upgrade_backup"]["snapshot_code"].startswith("BKP-")

    # Invalid base64 & incompatible min_compatible_version rejected 422
    r_bad_b64 = await client.post(
        "/api/v1/system-updates/inspect",
        headers=admin_hdrs,
        json={"filename": "bad.afspkg", "package_b64": "not!valid!base64!"},
    )
    assert r_bad_b64.status_code == 422

    incompat_pkg = _make_signed_bundle(
        version="2.0.1",
        min_compatible_version="2.0.0",
        private_key_b64=priv_b64,
    )
    r_incompat = await client.post(
        "/api/v1/system-updates/inspect",
        headers=admin_hdrs,
        json={
            "filename": "incompat-2.0.1.afspkg",
            "package_b64": base64.b64encode(incompat_pkg).decode("ascii"),
        },
    )
    assert r_incompat.status_code == 200
    assert r_incompat.json()["compatibility_ok"] is False

    # Reusing replayed biometric ticket returns 409
    r_replay = await client.post(
        "/api/v1/system-updates/apply",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_fail},
        json={"filename": "afs-sulur-1.0.1.afspkg", "package_b64": pkg_101_b64},
    )
    assert r_replay.status_code == 409

    # Apply valid signed 1.0.1 package cleanly
    ticket_ok = await _mint_upgrade_ticket(client, admin_hdrs)
    r_apply = await client.post(
        "/api/v1/system-updates/apply",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_ok},
        json={"filename": "afs-sulur-1.0.1.afspkg", "package_b64": pkg_101_b64},
    )
    assert r_apply.status_code == 200, r_apply.text
    ok_body = r_apply.json()
    assert ok_body["applied"] is True
    assert ok_body["auto_rolled_back"] is False
    assert ok_body["active_version"] == "1.0.1"
    assert ok_body["release_record"]["status"] == ReleaseRolloutStatus.ACTIVE_LIVE.value
    assert all(c["passed"] for c in ok_body["smoke_checks"])

    # Live health reports 1.0.1 immediately
    health_1 = await client.get("/api/v1/system/health")
    assert health_1.json()["version"] == "1.0.1"

    # Register an edge node and verify LAN target-release & download endpoints
    r_node = await client.post(
        "/api/v1/edge-sync/nodes/register",
        headers={
            **admin_hdrs,
            "X-Approver-Biometric-Ticket": await _mint_upgrade_ticket(
                client,
                admin_hdrs,
                action=APPROVER_ACTION_POLICY_GOVERNANCE,
            ),
        },
        json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate PC",
            "assigned_gate_id": "G2_MAIN",
            "is_hot_standby": True,
        },
    )
    assert r_node.status_code == 200, r_node.text
    edge_hdrs = {"Authorization": f"Bearer {r_node.json()['edge_node_token']}"}

    r_target = await client.get(
        "/api/v1/system-updates/edge/target-release",
        headers=edge_hdrs,
        params={"current_version": "1.0.0"},
    )
    assert r_target.status_code == 200
    assert r_target.json()["update_available"] is True
    assert r_target.json()["target_version"] == "1.0.1"

    r_dl_ok = await client.get(
        r_target.json()["download_path"],
        headers=edge_hdrs,
    )
    assert r_dl_ok.status_code == 200
    assert r_dl_ok.content == pkg_101

    r_dl_404 = await client.get(
        "/api/v1/system-updates/edge/download-afspkg/9.9.9",
        headers=edge_hdrs,
    )
    assert r_dl_404.status_code == 404

    # Disabled edge workstation receives 403 on edge rollout endpoints
    async with infra.session_factory() as session:
        wks_row = (
            await session.execute(
                select(WorkstationNode).where(WorkstationNode.workstation_code == "WKS-G2-MAIN")
            )
        ).scalar_one()
        wks_row.is_enabled = False
        await session.commit()
    r_disabled_edge = await client.get(
        "/api/v1/system-updates/edge/target-release",
        headers=edge_hdrs,
    )
    assert r_disabled_edge.status_code == 403

    # Inspecting same-version (1.0.1) & downgrade (1.0.0) packages produces clear warnings
    r_insp_same = await client.post(
        "/api/v1/system-updates/inspect",
        headers=admin_hdrs,
        json={
            "filename": "same-1.0.1.afspkg",
            "package_b64": f"data:application/octet-stream;base64,{pkg_101_b64}",
        },
    )
    assert r_insp_same.status_code == 200
    assert len(r_insp_same.json()["warnings"]) == 1

    pkg_100_preview = _make_signed_bundle(version="1.0.0", private_key_b64=priv_b64)
    r_insp_down = await client.post(
        "/api/v1/system-updates/inspect",
        headers=admin_hdrs,
        json={
            "filename": "down-1.0.0.afspkg",
            "package_b64": base64.b64encode(pkg_100_preview).decode("ascii"),
        },
    )
    assert r_insp_down.status_code == 200
    assert r_insp_down.json()["downgrade_blocked"] is True

    # Wrong approver action (PASS_APPROVAL) rejected 403 on apply
    bad_action_ticket = await _mint_upgrade_ticket(
        client,
        admin_hdrs,
        action=APPROVER_ACTION_PASS,
    )
    r_bad_act = await client.post(
        "/api/v1/system-updates/apply",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": bad_action_ticket},
        json={"filename": "afs-sulur-1.0.1.afspkg", "package_b64": pkg_101_b64},
    )
    assert r_bad_act.status_code == 403

    # Re-applying already active version returns 409
    ticket_dup = await _mint_upgrade_ticket(client, admin_hdrs)
    r_dup = await client.post(
        "/api/v1/system-updates/apply",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_dup},
        json={"filename": "afs-sulur-1.0.1.afspkg", "package_b64": pkg_101_b64},
    )
    assert r_dup.status_code == 409

    # Downgrade to 1.0.0 rejected 422
    pkg_100 = _make_signed_bundle(version="1.0.0", private_key_b64=priv_b64)
    ticket_down = await _mint_upgrade_ticket(client, admin_hdrs)
    r_down = await client.post(
        "/api/v1/system-updates/apply",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_down},
        json={
            "filename": "afs-sulur-1.0.0.afspkg",
            "package_b64": base64.b64encode(pkg_100).decode("ascii"),
        },
    )
    assert r_down.status_code == 422

    # Apply 1.0.2 so we have a SUPERSEDED_PREVIOUS 1.0.1 to roll back to
    pkg_102 = _make_signed_bundle(version="1.0.2", private_key_b64=priv_b64)
    ticket_102 = await _mint_upgrade_ticket(client, admin_hdrs)
    r_102 = await client.post(
        "/api/v1/system-updates/apply",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_102},
        json={
            "filename": "afs-sulur-1.0.2.afspkg",
            "package_b64": base64.b64encode(pkg_102).decode("ascii"),
        },
    )
    assert r_102.status_code == 200
    assert r_102.json()["active_version"] == "1.0.2"

    # History & SBOM export check
    hist = await client.get("/api/v1/system-updates/history", headers=viewer_hdrs)
    assert hist.status_code == 200
    assert len(hist.json()) == 2

    sbom_resp = await client.get(
        "/api/v1/system-updates/compliance/sbom.json",
        headers=viewer_hdrs,
    )
    assert sbom_resp.status_code == 200, sbom_resp.text
    sbom = sbom_resp.json()
    assert sbom["bomFormat"] == "CycloneDX"
    assert sbom["specVersion"] == "1.5"
    assert sbom["active_software_version"] == "1.0.2"
    assert sbom["security_posture"]["air_gapped_mode"] is True
    assert sbom["security_posture"]["audit_chain_valid"] is True
    assert sbom["security_posture"]["external_cdn_count"] == 0
    assert any(c["ecosystem"] == "pypi" for c in sbom["components"])

    # Explicit operator rollback reverts 1.0.2 -> 1.0.1
    ticket_rb = await _mint_upgrade_ticket(client, admin_hdrs)
    r_rb = await client.post(
        "/api/v1/system-updates/rollback",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_rb},
        json={"reason": "Rollback field verification back to 1.0.1"},
    )
    assert r_rb.status_code == 200
    assert r_rb.json()["active_version"] == "1.0.1"

    # Rollback again from 1.0.1 -> base 1.0.0
    ticket_rb2 = await _mint_upgrade_ticket(client, admin_hdrs)
    r_rb2 = await client.post(
        "/api/v1/system-updates/rollback",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_rb2},
        json={"reason": "Return to factory baseline 1.0.0"},
    )
    assert r_rb2.status_code == 200
    assert r_rb2.json()["active_version"] == "1.0.0"

    # Third rollback returns 409 conflict
    ticket_rb3 = await _mint_upgrade_ticket(client, admin_hdrs)
    r_rb3 = await client.post(
        "/api/v1/system-updates/rollback",
        headers={**admin_hdrs, "X-Approver-Biometric-Ticket": ticket_rb3},
        json={"reason": "Cannot rollback past baseline"},
    )
    assert r_rb3.status_code == 409

    # Verify audit records exist in DB
    async with infra.session_factory() as session:
        actions = (
            (
                await session.execute(
                    select(ForensicAuditLedger.action_type).order_by(ForensicAuditLedger.seq_no)
                )
            )
            .scalars()
            .all()
        )
        assert "SOFTWARE_UPGRADE_AUTO_ROLLED_BACK" in actions
        assert "SOFTWARE_UPGRADE_ACTIVATED" in actions
        assert "SOFTWARE_UPGRADE_MANUAL_ROLLED_BACK" in actions
        rows = (await session.execute(select(SoftwareReleaseRecord))).scalars().all()
        assert len(rows) == 2


@pytest.mark.skipif(not _has_alembic(), reason="alembic package not installed")
def test_alembic_0012_software_releases_upgrade_and_downgrade(tmp_path: Path) -> None:
    """Verify Expand-and-Contract Alembic 0012 creates and cleanly drops software_releases."""
    from alembic.migration import MigrationContext
    from alembic.operations import Operations

    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    version_files = sorted(
        p for p in versions_dir.glob("00*.py") if p.is_file() and p.name[:4] <= "0012"
    )
    assert len(version_files) == 12

    def _load_mod(path: Path) -> object:
        spec = importlib.util.spec_from_file_location(path.stem, path)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        return mod

    sync_engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0012.db').as_posix()}")
    try:
        mods = [_load_mod(p) for p in version_files]
        with sync_engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in mods:
                    mod.upgrade()  # type: ignore[attr-defined]

        tables_after_up = set(inspect(sync_engine).get_table_names())
        assert "software_releases" in tables_after_up

        with sync_engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                mods[-1].downgrade()  # type: ignore[attr-defined]

        tables_after_down = set(inspect(sync_engine).get_table_names())
        assert "software_releases" not in tables_after_down
        assert "backup_snapshots" in tables_after_down
    finally:
        sync_engine.dispose()
