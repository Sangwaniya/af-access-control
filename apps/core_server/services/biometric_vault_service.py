"""AES-256-GCM biometric credential vault and ZAM70-NF70VA ADMS sync command builder."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.biometric import BiometricCredential
from core_server.models.identity import IdentityProfile
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.security.crypto_vault import CryptoVault
from core_server.services.audit_service import AuditService
from core_server.services.identity_service import (
    IdentityConflictError,
    IdentityNotFoundError,
    IdentityValidationError,
)
from shared_contracts.enums import BiometricCredentialKind, IdentityStatus
from shared_contracts.schemas import (
    AdmsBiometricSyncBatchesResponse,
    ApproverStampRecord,
    BiometricCredentialSummary,
    BiometricCredentialUpsertRequest,
)

_MAX_ADMS_CMD_ID = 2_147_483_647
_LARGE_PHOTO_ISOLATION_BYTES = 128_000
_DEFAULT_BIO_TYPE_CODE: dict[BiometricCredentialKind, int] = {
    BiometricCredentialKind.VISIBLE_FACE_BIODATA: 9,
    BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO: 9,
    BiometricCredentialKind.FINGERPRINT_TMP: 1,
    BiometricCredentialKind.USER_REFERENCE_PIC: 0,
}


def build_biometric_aad_context(
    identity_id: UUID,
    credential_kind: BiometricCredentialKind,
    slot_no: int,
) -> str:
    """Return the canonical per-slot Associated Authenticated Data binding string."""
    return f"biometric:{identity_id}:{credential_kind.value}:{slot_no}"


def _credential_audit_metadata(credential: BiometricCredential) -> dict[str, Any]:
    """Extract non-sensitive metadata for forensic audit logging (never raw templates)."""
    return {
        "credential_kind": credential.credential_kind.value,
        "slot_no": credential.slot_no,
        "bio_type_code": credential.bio_type_code,
        "major_ver": credential.major_ver,
        "minor_ver": credential.minor_ver,
        "is_duress": credential.is_duress,
        "payload_sha256": credential.payload_sha256,
        "byte_size": credential.byte_size,
        "captured_by_device_serial": credential.captured_by_device_serial,
    }


def _format_adms_credential_command(
    *,
    cmd_id: int,
    device_pin: int,
    credential: BiometricCredential,
    plaintext_b64: str,
) -> str:
    """Format a bench-verified ZAM70-NF70VA-3.4.13 tab-delimited ADMS upload command."""
    if cmd_id < 1 or cmd_id > _MAX_ADMS_CMD_ID:
        raise IdentityValidationError("ADMS command ID must be a positive 32-bit integer")

    kind = credential.credential_kind
    if kind is BiometricCredentialKind.VISIBLE_FACE_BIODATA:
        return (
            f"C:{cmd_id}:DATA UPDATE BIODATA\t"
            f"Pin={device_pin}\t"
            f"No={credential.slot_no}\t"
            f"Index=0\t"
            f"Valid=1\t"
            f"Duress={int(credential.is_duress)}\t"
            f"Type=9\t"
            f"MajorVer={credential.major_ver}\t"
            f"MinorVer={credential.minor_ver}\t"
            f"Format=0\t"
            f"Tmp={plaintext_b64}"
        )
    if kind is BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO:
        return (
            f"C:{cmd_id}:DATA UPDATE BIOPHOTO\t"
            f"PIN={device_pin}\t"
            f"Type=9\t"
            f"Size={credential.byte_size}\t"
            f"Content={plaintext_b64}\t"
            f"Format=0\t"
            f"Url="
        )
    if kind is BiometricCredentialKind.FINGERPRINT_TMP:
        return (
            f"C:{cmd_id}:DATA UPDATE FP\t"
            f"PIN={device_pin}\t"
            f"FID={credential.slot_no}\t"
            f"Size={credential.byte_size}\t"
            f"Valid=1\t"
            f"TMP={plaintext_b64}"
        )
    return (
        f"C:{cmd_id}:DATA UPDATE USERPIC\t"
        f"PIN={device_pin}\t"
        f"Size={credential.byte_size}\t"
        f"Content={plaintext_b64}"
    )


class BiometricVaultService:
    """Encrypts, stores, summarizes, and formats biometric credentials via CryptoVault."""

    def __init__(self, *, vault: CryptoVault, audit_service: AuditService) -> None:
        self._vault = vault
        self._audit_service = audit_service

    async def _get_identity_or_404(
        self,
        session: AsyncSession,
        identity_id: UUID,
    ) -> IdentityProfile:
        stmt = select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
        identity = (await session.execute(stmt)).scalar_one_or_none()
        if identity is None:
            raise IdentityNotFoundError(f"Identity {identity_id} not found")
        return identity

    async def upsert_credential(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        payload: BiometricCredentialUpsertRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord,
    ) -> BiometricCredentialSummary:
        """Encrypt and upsert a biometric template or photo bound to an active IdentityProfile."""
        identity = await self._get_identity_or_404(session, identity_id)
        if identity.device_pin is None:
            raise IdentityValidationError(
                f"Identity {identity.display_pass_code} is a dormant unactivated student "
                "(device_pin is None); activate biometrics before enrolling templates"
            )
        if identity.status in {IdentityStatus.POSTED_OUT, IdentityStatus.SOFT_DELETED}:
            raise IdentityConflictError(
                f"Cannot store biometric credentials for {identity.status.value} identity "
                f"{identity.display_pass_code}"
            )

        raw_bytes = base64.b64decode(payload.template_b64.encode("ascii"), validate=True)
        byte_size = len(raw_bytes)
        payload_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        bio_type_code = (
            payload.bio_type_code
            if payload.bio_type_code is not None
            else _DEFAULT_BIO_TYPE_CODE[payload.credential_kind]
        )

        aad_context = build_biometric_aad_context(
            identity.id,
            payload.credential_kind,
            payload.slot_no,
        )
        template_encrypted = self._vault.encrypt_str(payload.template_b64, aad_context=aad_context)

        now_utc = datetime.now(UTC)
        captured_at = payload.captured_at or now_utc

        existing = (
            await session.execute(
                select(BiometricCredential)
                .where(
                    BiometricCredential.identity_id == identity.id,
                    BiometricCredential.credential_kind == payload.credential_kind,
                    BiometricCredential.slot_no == payload.slot_no,
                )
                .limit(1)
            )
        ).scalar_one_or_none()

        before_state: dict[str, Any] | None = None
        if existing is not None:
            before_state = _credential_audit_metadata(existing)
            existing.bio_type_code = bio_type_code
            existing.major_ver = payload.major_ver
            existing.minor_ver = payload.minor_ver
            existing.is_duress = payload.is_duress
            existing.template_encrypted = template_encrypted
            existing.payload_sha256 = payload_sha256
            existing.byte_size = byte_size
            existing.captured_by_device_serial = payload.captured_by_device_serial
            existing.captured_at = captured_at
            existing.updated_at = now_utc
            record = existing
        else:
            record = BiometricCredential(
                identity_id=identity.id,
                credential_kind=payload.credential_kind,
                slot_no=payload.slot_no,
                bio_type_code=bio_type_code,
                major_ver=payload.major_ver,
                minor_ver=payload.minor_ver,
                is_duress=payload.is_duress,
                template_encrypted=template_encrypted,
                payload_sha256=payload_sha256,
                byte_size=byte_size,
                captured_by_device_serial=payload.captured_by_device_serial,
                captured_at=captured_at,
                updated_at=now_utc,
            )
            session.add(record)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="BIOMETRIC_CREDENTIAL_UPSERTED",
            target_type="biometric_credentials",
            target_id=(
                f"{identity.display_pass_code}:{payload.credential_kind.value}:{payload.slot_no}"
            ),
            before_state=before_state,
            after_state=_credential_audit_metadata(record),
            approver_stamp=approver_stamp,
        )
        await session.commit()
        return BiometricCredentialSummary.model_validate(record)

    async def get_credential_summary(
        self,
        session: AsyncSession,
        identity_id: UUID,
    ) -> list[BiometricCredentialSummary]:
        """Return non-sensitive metadata summaries for an identity without raw templates."""
        await self._get_identity_or_404(session, identity_id)
        stmt = (
            select(BiometricCredential)
            .where(BiometricCredential.identity_id == identity_id)
            .order_by(
                BiometricCredential.credential_kind.asc(),
                BiometricCredential.slot_no.asc(),
            )
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [BiometricCredentialSummary.model_validate(row) for row in rows]

    async def build_adms_sync_commands(
        self,
        session: AsyncSession,
        identity_id: UUID,
        *,
        starting_cmd_id: int = 1,
        max_batch_bytes: int = 2_000_000,
    ) -> list[list[str]]:
        """Decrypt credentials verifying AAD and split into <4MB ZAM70 ADMS batches."""
        response = await self.build_adms_sync_response(
            session,
            identity_id,
            starting_cmd_id=starting_cmd_id,
            max_batch_bytes=max_batch_bytes,
        )
        return response.batches

    async def build_adms_sync_response(
        self,
        session: AsyncSession,
        identity_id: UUID,
        *,
        starting_cmd_id: int = 1,
        max_batch_bytes: int = 2_000_000,
    ) -> AdmsBiometricSyncBatchesResponse:
        """Build paginated ZAM70-NF70VA-3.4.13 ADMS sync command batches with metadata."""
        if starting_cmd_id < 1 or starting_cmd_id > _MAX_ADMS_CMD_ID:
            raise IdentityValidationError("starting_cmd_id must be a positive 32-bit integer")
        if max_batch_bytes < 256:
            raise IdentityValidationError("max_batch_bytes must be at least 256 bytes")

        identity = await self._get_identity_or_404(session, identity_id)
        if identity.device_pin is None:
            raise IdentityValidationError(
                f"Identity {identity.display_pass_code} has no allocated hardware device_pin"
            )

        stmt = (
            select(BiometricCredential)
            .where(BiometricCredential.identity_id == identity.id)
            .order_by(
                BiometricCredential.credential_kind.asc(),
                BiometricCredential.slot_no.asc(),
            )
        )
        rows = (await session.execute(stmt)).scalars().all()

        batches: list[list[str]] = []
        current_batch: list[str] = []
        current_bytes = 0
        next_cmd_id = starting_cmd_id

        for row in rows:
            aad_context = build_biometric_aad_context(
                row.identity_id,
                row.credential_kind,
                row.slot_no,
            )
            plaintext_b64 = self._vault.decrypt_str(row.template_encrypted, aad_context=aad_context)
            cmd = _format_adms_credential_command(
                cmd_id=next_cmd_id,
                device_pin=identity.device_pin,
                credential=row,
                plaintext_b64=plaintext_b64,
            )
            next_cmd_id += 1
            cmd_bytes = len(cmd.encode("utf-8"))
            if cmd_bytes > max_batch_bytes:
                raise IdentityValidationError(
                    f"Single ADMS command for {row.credential_kind.value} slot {row.slot_no} "
                    f"({cmd_bytes} bytes) exceeds max_batch_bytes ({max_batch_bytes} bytes)"
                )

            is_large_photo = (
                row.credential_kind
                in {
                    BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
                    BiometricCredentialKind.USER_REFERENCE_PIC,
                }
                and row.byte_size > _LARGE_PHOTO_ISOLATION_BYTES
            )
            if is_large_photo:
                if current_batch:
                    batches.append(current_batch)
                    current_batch = []
                    current_bytes = 0
                batches.append([cmd])
                continue

            separator_cost = 1 if current_batch else 0
            if current_batch and (current_bytes + separator_cost + cmd_bytes > max_batch_bytes):
                batches.append(current_batch)
                current_batch = [cmd]
                current_bytes = cmd_bytes
            else:
                current_batch.append(cmd)
                current_bytes += separator_cost + cmd_bytes

        if current_batch:
            batches.append(current_batch)

        total_commands = sum(len(batch) for batch in batches)
        return AdmsBiometricSyncBatchesResponse(
            identity_id=identity.id,
            display_pass_code=identity.display_pass_code,
            device_pin=identity.device_pin,
            starting_cmd_id=starting_cmd_id,
            max_batch_bytes=max_batch_bytes,
            total_commands=total_commands,
            batch_count=len(batches),
            batches=batches,
        )
