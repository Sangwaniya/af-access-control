"""Transactional Ed25519-signed .afspkg station updater with pre-flight backup and rollback."""

from __future__ import annotations

import asyncio
import base64
import json
import shutil
from datetime import UTC, datetime
from pathlib import Path
from uuid import UUID

from sqlalchemy import desc, select, text
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.config import Settings
from core_server.models.policy_governance import StationPolicyVersion
from core_server.models.software_release import SoftwareReleaseRecord
from core_server.security.release_signer import (
    Ed25519ReleaseVerifier,
    ReleaseCryptoError,
    VerifiedAfspkgBundle,
    compare_semver,
    safe_extract_payload_tar,
)
from core_server.services.audit_service import AuditService
from core_server.services.ha_backup_service import HaBackupService
from core_server.services.vehicle_service import normalize_indian_and_military_plate
from shared_contracts.enums import ReleaseRolloutStatus, parse_adms_verify_mode
from shared_contracts.schemas import (
    ActiveReleaseInfoResponse,
    AfspkgInspectionResponse,
    ApproverStampRecord,
    EdgeTargetReleaseResponse,
    ReleaseApplyResponse,
    SmokeGateCheckItem,
    SoftwareReleaseRecordResponse,
)


class UpdateVerificationError(ValueError):
    """Raised when an .afspkg fails cryptographic signature, schema, or compatibility checks."""


class UpdateConflictError(ValueError):
    """Raised when an upgrade or rollback conflicts with active rollout state."""


class UpdateNotFoundError(ValueError):
    """Raised when a requested release artifact cannot be found."""


def _to_release_dto(row: SoftwareReleaseRecord) -> SoftwareReleaseRecordResponse:
    return SoftwareReleaseRecordResponse(
        id=row.id,
        version=row.version,
        min_compatible_version=row.min_compatible_version,
        alembic_head_revision=row.alembic_head_revision,
        package_filename=row.package_filename,
        package_sha256=row.package_sha256,
        payload_tar_sha256=row.payload_tar_sha256,
        package_byte_size=row.package_byte_size,
        signer_key_id=row.signer_key_id,
        signature_algo=row.signature_algo,
        status=row.status,
        release_notes=row.release_notes,
        pre_upgrade_backup_id=row.pre_upgrade_backup_id,
        pre_upgrade_backup_code=row.pre_upgrade_backup_code,
        smoke_checks_passed=row.smoke_checks_passed,
        rolled_back_from_version=row.rolled_back_from_version,
        rollback_reason=row.rollback_reason,
        installed_by_service_no=row.installed_by_service_no,
        approver_service_no=row.approver_service_no,
        installed_at=row.installed_at,
        activated_at=row.activated_at,
        rolled_back_at=row.rolled_back_at,
    )


class UsbUpdateService:
    """Manages offline signed .afspkg inspection, transactional apply, and rollback."""

    def __init__(
        self,
        *,
        settings: Settings,
        ha_backup_service: HaBackupService,
        audit_service: AuditService,
    ) -> None:
        self._settings = settings
        self._ha_backup_service = ha_backup_service
        self._audit_service = audit_service
        self._verifier = Ed25519ReleaseVerifier.from_configured_key(
            settings.RELEASE_ED25519_PUBKEY_B64
        )
        self._staging_root = Path(settings.RELEASE_STAGING_DIR)
        self._runtime_active_version: str = settings.APP_VERSION

    @property
    def current_version(self) -> str:
        """Return currently active software version without blocking on DB I/O."""
        return self._runtime_active_version

    @property
    def verifier(self) -> Ed25519ReleaseVerifier:
        """Return pinned Ed25519 verifier instance."""
        return self._verifier

    @staticmethod
    def decode_package_b64(package_b64: str) -> bytes:
        """Decode base64-encoded .afspkg payload cleanly."""
        cleaned = package_b64.strip()
        if "," in cleaned and cleaned.lower().startswith("data:"):
            cleaned = cleaned.split(",", 1)[1].strip()
        try:
            raw = base64.b64decode(cleaned.encode("ascii"), validate=True)
        except Exception as exc:
            raise UpdateVerificationError("Invalid base64 encoding for .afspkg upload") from exc
        if not raw:
            raise UpdateVerificationError("Uploaded .afspkg file is empty")
        return raw

    async def _get_active_row(self, session: AsyncSession) -> SoftwareReleaseRecord | None:
        stmt = (
            select(SoftwareReleaseRecord)
            .where(SoftwareReleaseRecord.status == ReleaseRolloutStatus.ACTIVE_LIVE)
            .order_by(
                desc(SoftwareReleaseRecord.activated_at),
                desc(SoftwareReleaseRecord.installed_at),
            )
            .limit(1)
        )
        return (await session.execute(stmt)).scalar_one_or_none()

    async def resolve_active_version(self, session: AsyncSession) -> str:
        """Resolve active station software version from DB ledger and refresh cached state."""
        active = await self._get_active_row(session)
        resolved = active.version if active is not None else self._settings.APP_VERSION
        self._runtime_active_version = resolved
        return resolved

    async def inspect_afspkg_bytes(
        self,
        session: AsyncSession,
        *,
        filename: str,
        package_bytes: bytes,
    ) -> AfspkgInspectionResponse:
        """Perform read-only Ed25519 verification and version compatibility preview."""
        try:
            verified = self._verifier.verify_afspkg_bytes(package_bytes)
        except ReleaseCryptoError as exc:
            raise UpdateVerificationError(str(exc)) from exc

        current_active = await self.resolve_active_version(session)
        downgrade_blocked = compare_semver(verified.manifest.version, current_active) < 0
        compatibility_ok = (
            compare_semver(current_active, verified.manifest.min_compatible_version) >= 0
        )
        warnings: list[str] = []
        if downgrade_blocked:
            warnings.append(
                f"Downgrade rejected: package version {verified.manifest.version} is older "
                f"than active {current_active}."
            )
        elif compare_semver(verified.manifest.version, current_active) == 0:
            warnings.append(
                f"Package version {verified.manifest.version} matches the currently active version."
            )
        if not compatibility_ok:
            warnings.append(
                f"Active version {current_active} does not meet minimum compatible version "
                f"{verified.manifest.min_compatible_version}."
            )

        return AfspkgInspectionResponse(
            filename=filename,
            package_sha256=verified.package_sha256,
            package_byte_size=verified.package_byte_size,
            signature_valid=True,
            signature_algo="Ed25519",
            manifest=verified.manifest,
            current_active_version=current_active,
            downgrade_blocked=downgrade_blocked,
            compatibility_ok=compatibility_ok,
            payload_entries_count=len(verified.payload_entries),
            payload_entries_preview=list(verified.payload_entries[:25]),
            warnings=warnings,
        )

    async def run_internal_smoke_gate(
        self,
        session: AsyncSession,
        *,
        verified: VerifiedAfspkgBundle,
        staging_extract_dir: Path,
        simulate_smoke_probe_fail: bool = False,
    ) -> list[SmokeGateCheckItem]:
        """Run offline internal self-tests before promoting a staged .afspkg to ACTIVE_LIVE."""
        checks: list[SmokeGateCheckItem] = []

        # 1. Database read/write heartbeat
        await session.execute(text("SELECT 1"))
        checks.append(
            SmokeGateCheckItem(
                check_name="db_connectivity_probe",
                passed=True,
                detail="PostgreSQL/SQLite transactional query succeeded",
            )
        )

        # 2. Extracted payload integrity check
        missing_files = [
            rel for rel in verified.payload_entries if not (staging_extract_dir / rel).is_file()
        ]
        checks.append(
            SmokeGateCheckItem(
                check_name="staged_payload_integrity_probe",
                passed=len(missing_files) == 0,
                detail=(
                    f"Verified {len(verified.payload_entries)} extracted payload files"
                    if not missing_files
                    else f"Missing extracted entries: {', '.join(missing_files)}"
                ),
            )
        )

        # 3. Policy table readiness check
        policy_count = len(
            (await session.execute(select(StationPolicyVersion.version_no).limit(10)))
            .scalars()
            .all()
        )
        checks.append(
            SmokeGateCheckItem(
                check_name="policy_cache_readiness_probe",
                passed=True,
                detail=f"Policy store accessible ({policy_count} version rows inspected)",
            )
        )

        # 4. Forensic SHA-256 audit chain integrity check
        audit_check = await self._audit_service.verify_chain(session)
        checks.append(
            SmokeGateCheckItem(
                check_name="forensic_audit_chain_probe",
                passed=audit_check.valid,
                detail=(
                    f"SHA-256 audit chain verified across {audit_check.checked_count} entries"
                    if audit_check.valid
                    else f"Audit chain break at seq_no={audit_check.corrupted_seq_no}"
                ),
            )
        )

        # 5. Core runtime parsers self-test
        plate_norm, _ = normalize_indian_and_military_plate("TN-37-AB-1234")
        verify_mode = parse_adms_verify_mode(15)
        checks.append(
            SmokeGateCheckItem(
                check_name="core_parsers_self_test",
                passed=bool(plate_norm) and verify_mode.value == "FACE",
                detail=f"Verified plate parser ({plate_norm}) & ADMS mode ({verify_mode.value})",
            )
        )

        if simulate_smoke_probe_fail:
            checks.append(
                SmokeGateCheckItem(
                    check_name="post_stage_canary_probe",
                    passed=False,
                    detail="Simulated canary health-check failure triggered transactional rollback",
                )
            )

        return checks

    def _write_active_marker(
        self,
        *,
        version: str,
        package_sha256: str,
        staged_bundle_path: Path,
        activated_at: datetime,
    ) -> None:
        self._staging_root.mkdir(parents=True, exist_ok=True)
        marker_tmp = self._staging_root / "active_release.json.tmp"
        marker_dst = self._staging_root / "active_release.json"
        marker_tmp.write_text(
            json.dumps(
                {
                    "active_version": version,
                    "package_sha256": package_sha256,
                    "staged_bundle_path": str(staged_bundle_path),
                    "activated_at": activated_at.isoformat(),
                },
                indent=2,
            ),
            encoding="utf-8",
        )
        marker_tmp.replace(marker_dst)

    async def apply_signed_afspkg(
        self,
        session: AsyncSession,
        *,
        filename: str,
        package_bytes: bytes,
        actor_service_no: str,
        actor_role: str,
        actor_id: UUID | None,
        approver_stamp: ApproverStampRecord | None,
        simulate_smoke_probe_fail: bool = False,
        now_utc: datetime | None = None,
    ) -> ReleaseApplyResponse:
        """Verify, snapshot, smoke-test, and either activate or auto-roll-back an .afspkg."""
        effective_now = now_utc or datetime.now(UTC)
        try:
            verified = self._verifier.verify_afspkg_bytes(package_bytes)
        except ReleaseCryptoError as exc:
            raise UpdateVerificationError(str(exc)) from exc

        current_active = await self.resolve_active_version(session)
        cmp = compare_semver(verified.manifest.version, current_active)
        if cmp < 0:
            raise UpdateVerificationError(
                f"Downgrade blocked: {verified.manifest.version} < active {current_active}"
            )
        if cmp == 0:
            raise UpdateConflictError(
                f"Release {verified.manifest.version} is already active on this station"
            )
        if compare_semver(current_active, verified.manifest.min_compatible_version) < 0:
            raise UpdateVerificationError(
                f"Active version {current_active} is below min_compatible_version "
                f"{verified.manifest.min_compatible_version}"
            )

        existing_same_sha = (
            await session.execute(
                select(SoftwareReleaseRecord).where(
                    SoftwareReleaseRecord.package_sha256 == verified.package_sha256
                )
            )
        ).scalar_one_or_none()
        if (
            existing_same_sha is not None
            and existing_same_sha.status == ReleaseRolloutStatus.ACTIVE_LIVE
        ):
            raise UpdateConflictError("This .afspkg bundle is already active live")

        # 1. Mandatory pre-upgrade encrypted .afsbkp snapshot
        pre_backup = await self._ha_backup_service.create_encrypted_backup(
            session,
            trigger_reason=f"PRE_UPGRADE_{verified.manifest.version}",
            actor_service_no=actor_service_no,
            approver_stamp=approver_stamp,
            actor_id=actor_id,
            actor_role=actor_role,
            now_utc=effective_now,
        )

        # 2. Stage verified .afspkg and safely extract into isolated directory
        version_dir = self._staging_root / verified.manifest.version
        version_dir.mkdir(parents=True, exist_ok=True)
        bundle_path = version_dir / f"afs-sulur-{verified.manifest.version}.afspkg"
        tmp_bundle = version_dir / "bundle.afspkg.tmp"
        tmp_bundle.write_bytes(package_bytes)
        tmp_bundle.replace(bundle_path)

        extract_dir = version_dir / "extracted"
        if extract_dir.exists():
            shutil.rmtree(extract_dir)
        safe_extract_payload_tar(verified.payload_tar_bytes, extract_dir)

        approver_svc = approver_stamp.approver_service_no if approver_stamp is not None else None
        if existing_same_sha is not None:
            record = existing_same_sha
            record.status = ReleaseRolloutStatus.STAGED_VERIFIED
            record.pre_upgrade_backup_id = pre_backup.id
            record.pre_upgrade_backup_code = pre_backup.snapshot_code
            record.smoke_checks_passed = False
            record.rollback_reason = None
            record.rolled_back_from_version = None
            record.rolled_back_at = None
            record.installed_by_service_no = actor_service_no
            record.approver_service_no = approver_svc
            record.installed_at = effective_now
            record.staged_package_path = str(bundle_path)
        else:
            record = SoftwareReleaseRecord(
                version=verified.manifest.version,
                min_compatible_version=verified.manifest.min_compatible_version,
                alembic_head_revision=verified.manifest.alembic_head_revision,
                package_filename=filename,
                package_sha256=verified.package_sha256,
                payload_tar_sha256=verified.manifest.payload_tar_sha256,
                package_byte_size=verified.package_byte_size,
                signer_key_id=verified.manifest.signer_key_id,
                signature_algo="Ed25519",
                signature_b64=verified.signature_b64,
                status=ReleaseRolloutStatus.STAGED_VERIFIED,
                release_notes=verified.manifest.release_notes,
                staged_package_path=str(bundle_path),
                pre_upgrade_backup_id=pre_backup.id,
                pre_upgrade_backup_code=pre_backup.snapshot_code,
                smoke_checks_passed=False,
                installed_by_service_no=actor_service_no,
                approver_service_no=approver_svc,
                installed_at=effective_now,
            )
            session.add(record)
        await session.flush()

        # 3. Execute atomic internal smoke gate
        checks = await self.run_internal_smoke_gate(
            session,
            verified=verified,
            staging_extract_dir=extract_dir,
            simulate_smoke_probe_fail=simulate_smoke_probe_fail,
        )
        all_passed = all(c.passed for c in checks)

        if not all_passed:
            failed_details = "; ".join(
                f"{c.check_name}: {c.detail}" for c in checks if not c.passed
            )
            if extract_dir.exists():
                shutil.rmtree(extract_dir)
            if bundle_path.exists():
                bundle_path.unlink()
            record.status = ReleaseRolloutStatus.FAILED_SMOKE_GATE
            record.smoke_checks_passed = False
            record.rolled_back_from_version = verified.manifest.version
            record.rollback_reason = failed_details
            record.rolled_back_at = effective_now
            self._runtime_active_version = current_active

            await self._audit_service.record_event(
                session,
                actor_id=actor_id,
                actor_service_no=actor_service_no,
                actor_role=actor_role,
                action_type="SOFTWARE_UPGRADE_AUTO_ROLLED_BACK",
                target_type="SOFTWARE_RELEASE",
                target_id=str(record.id),
                before_state={"active_version": current_active},
                after_state={
                    "attempted_version": verified.manifest.version,
                    "active_version": current_active,
                    "status": record.status.value,
                    "pre_upgrade_backup_code": pre_backup.snapshot_code,
                    "failure_reason": failed_details,
                },
                recorded_at=effective_now,
            )
            await session.commit()
            return ReleaseApplyResponse(
                applied=False,
                auto_rolled_back=True,
                active_version=current_active,
                previous_version=current_active,
                pre_upgrade_backup=pre_backup,
                smoke_checks=checks,
                release_record=_to_release_dto(record),
                detail=f"Smoke gate failed; automatically rolled back to {current_active}.",
            )

        # 4. Promote staged release atomically to ACTIVE_LIVE
        prior_active_rows = (
            (
                await session.execute(
                    select(SoftwareReleaseRecord).where(
                        SoftwareReleaseRecord.status == ReleaseRolloutStatus.ACTIVE_LIVE,
                        SoftwareReleaseRecord.id != record.id,
                    )
                )
            )
            .scalars()
            .all()
        )
        for prev in prior_active_rows:
            prev.status = ReleaseRolloutStatus.SUPERSEDED_PREVIOUS

        record.status = ReleaseRolloutStatus.ACTIVE_LIVE
        record.smoke_checks_passed = True
        record.activated_at = effective_now
        self._write_active_marker(
            version=verified.manifest.version,
            package_sha256=verified.package_sha256,
            staged_bundle_path=bundle_path,
            activated_at=effective_now,
        )
        self._runtime_active_version = verified.manifest.version

        await self._audit_service.record_event(
            session,
            actor_id=actor_id,
            actor_service_no=actor_service_no,
            actor_role=actor_role,
            action_type="SOFTWARE_UPGRADE_ACTIVATED",
            target_type="SOFTWARE_RELEASE",
            target_id=str(record.id),
            before_state={"active_version": current_active},
            after_state={
                "active_version": verified.manifest.version,
                "package_sha256": verified.package_sha256,
                "pre_upgrade_backup_code": pre_backup.snapshot_code,
                "approver_service_no": approver_svc,
            },
            recorded_at=effective_now,
        )
        await session.commit()
        return ReleaseApplyResponse(
            applied=True,
            auto_rolled_back=False,
            active_version=verified.manifest.version,
            previous_version=current_active,
            pre_upgrade_backup=pre_backup,
            smoke_checks=checks,
            release_record=_to_release_dto(record),
            detail=f"Signed release {verified.manifest.version} verified and activated.",
        )

    async def rollback_to_previous_release(
        self,
        session: AsyncSession,
        *,
        reason: str,
        actor_service_no: str,
        actor_role: str,
        actor_id: UUID | None,
        approver_stamp: ApproverStampRecord | None,
        now_utc: datetime | None = None,
    ) -> ActiveReleaseInfoResponse:
        """Roll back the current ACTIVE_LIVE release to the previous version."""
        effective_now = now_utc or datetime.now(UTC)
        current = await self._get_active_row(session)
        if current is None:
            raise UpdateConflictError("No active upgraded release to roll back from base install")

        prev_stmt = (
            select(SoftwareReleaseRecord)
            .where(SoftwareReleaseRecord.status == ReleaseRolloutStatus.SUPERSEDED_PREVIOUS)
            .order_by(
                desc(SoftwareReleaseRecord.activated_at),
                desc(SoftwareReleaseRecord.installed_at),
            )
            .limit(1)
        )
        previous_row = (await session.execute(prev_stmt)).scalar_one_or_none()

        rolled_from = current.version
        current.status = ReleaseRolloutStatus.ROLLED_BACK
        current.rolled_back_from_version = rolled_from
        current.rollback_reason = reason
        current.rolled_back_at = effective_now

        if previous_row is not None:
            previous_row.status = ReleaseRolloutStatus.ACTIVE_LIVE
            previous_row.activated_at = effective_now
            new_active_version = previous_row.version
            self._write_active_marker(
                version=previous_row.version,
                package_sha256=previous_row.package_sha256,
                staged_bundle_path=Path(previous_row.staged_package_path),
                activated_at=effective_now,
            )
        else:
            new_active_version = self._settings.APP_VERSION
            marker_dst = self._staging_root / "active_release.json"
            if marker_dst.exists():
                marker_dst.unlink()

        self._runtime_active_version = new_active_version
        await self._audit_service.record_event(
            session,
            actor_id=actor_id,
            actor_service_no=actor_service_no,
            actor_role=actor_role,
            action_type="SOFTWARE_UPGRADE_MANUAL_ROLLED_BACK",
            target_type="SOFTWARE_RELEASE",
            target_id=str(current.id),
            before_state={"active_version": rolled_from},
            after_state={
                "active_version": new_active_version,
                "reason": reason,
                "approver_service_no": (
                    approver_stamp.approver_service_no if approver_stamp is not None else None
                ),
            },
            recorded_at=effective_now,
        )
        await session.commit()
        return await self.get_active_release_info(session)

    async def get_active_release_info(self, session: AsyncSession) -> ActiveReleaseInfoResponse:
        """Return currently active software version and rollback eligibility."""
        active_row = await self._get_active_row(session)
        prev_row = (
            await session.execute(
                select(SoftwareReleaseRecord)
                .where(SoftwareReleaseRecord.status == ReleaseRolloutStatus.SUPERSEDED_PREVIOUS)
                .order_by(desc(SoftwareReleaseRecord.activated_at))
                .limit(1)
            )
        ).scalar_one_or_none()

        active_version = (
            active_row.version if active_row is not None else self._settings.APP_VERSION
        )
        self._runtime_active_version = active_version
        previous_version: str | None = None
        if prev_row is not None:
            previous_version = prev_row.version
        elif active_row is not None:
            previous_version = self._settings.APP_VERSION

        return ActiveReleaseInfoResponse(
            active_version=active_version,
            previous_version=previous_version,
            release_record=_to_release_dto(active_row) if active_row is not None else None,
            pinned_pubkey_fingerprint_sha256=self._verifier.fingerprint_sha256,
            can_rollback=active_row is not None,
        )

    async def list_releases(
        self,
        session: AsyncSession,
        *,
        limit: int = 25,
    ) -> list[SoftwareReleaseRecordResponse]:
        """List rollout history sorted newest first."""
        stmt = (
            select(SoftwareReleaseRecord)
            .order_by(desc(SoftwareReleaseRecord.installed_at))
            .limit(max(1, min(limit, 100)))
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [_to_release_dto(row) for row in rows]

    async def get_edge_target_release(
        self,
        session: AsyncSession,
        *,
        workstation_current_version: str | None = None,
    ) -> EdgeTargetReleaseResponse:
        """Expose active signed release target to authenticated edge workstations over LAN."""
        active_row = await self._get_active_row(session)
        if active_row is None:
            return EdgeTargetReleaseResponse(
                target_version=self._settings.APP_VERSION,
                update_available=False,
            )

        staged_file = Path(active_row.staged_package_path)
        has_staged_bundle = await asyncio.to_thread(staged_file.is_file)
        needs_update = has_staged_bundle and (
            workstation_current_version is None
            or compare_semver(active_row.version, workstation_current_version.strip()) > 0
        )
        return EdgeTargetReleaseResponse(
            target_version=active_row.version,
            update_available=needs_update,
            package_sha256=active_row.package_sha256,
            payload_tar_sha256=active_row.payload_tar_sha256,
            package_byte_size=active_row.package_byte_size,
            alembic_head_revision=active_row.alembic_head_revision,
            download_path=(
                f"/api/v1/system-updates/edge/download-afspkg/{active_row.version}"
                if has_staged_bundle
                else None
            ),
            released_at=active_row.activated_at or active_row.installed_at,
        )

    async def read_staged_afspkg_bytes(
        self,
        session: AsyncSession,
        *,
        version: str,
    ) -> tuple[SoftwareReleaseRecord, bytes]:
        """Load the staged Ed25519-signed .afspkg bytes for an active release version."""
        stmt = (
            select(SoftwareReleaseRecord)
            .where(
                SoftwareReleaseRecord.version == version.strip(),
                SoftwareReleaseRecord.status == ReleaseRolloutStatus.ACTIVE_LIVE,
            )
            .limit(1)
        )
        row = (await session.execute(stmt)).scalar_one_or_none()
        if row is None:
            raise UpdateNotFoundError(f"Active release package for version {version!r} not found")
        staged_path = Path(row.staged_package_path)
        exists = await asyncio.to_thread(staged_path.is_file)
        if not exists:
            raise UpdateNotFoundError(f"Staged .afspkg file missing on disk for {version!r}")
        raw_bytes = await asyncio.to_thread(staged_path.read_bytes)
        return row, raw_bytes
