"""AES-256-GCM biometric credential vault and ZAM70-NF70VA ADMS sync command builder."""

from __future__ import annotations

import base64
import hashlib
import json
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.biometric import BiometricCredential
from core_server.models.identity import IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.models.visitor_rfid import VisitorPass
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.security.crypto_vault import CryptoVault
from core_server.services.audit_service import AuditService
from core_server.services.identity_service import (
    IdentityConflictError,
    IdentityNotFoundError,
    IdentityValidationError,
)
from shared_contracts.enums import BiometricCredentialKind, IdentityStatus, SecurityZone
from shared_contracts.schemas import (
    AdmsBiometricSyncBatchesResponse,
    ApproverStampRecord,
    BiometricCredentialSummary,
    BiometricCredentialUpsertRequest,
    OperatorBiometricCredentialSummary,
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


def build_operator_biometric_aad_context(
    operator_id: UUID,
    credential_kind: BiometricCredentialKind,
    slot_no: int,
) -> str:
    """Return canonical AAD context binding an encrypted operator biometric template."""
    return f"op_biometric:{operator_id}:{credential_kind.value}:{slot_no}"


def _resolve_factor_kinds(factor: str) -> set[BiometricCredentialKind]:
    norm = factor.strip().lower()
    if norm == "face":
        return {
            BiometricCredentialKind.VISIBLE_FACE_BIODATA,
            BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
        }
    if norm == "fingerprint":
        return {BiometricCredentialKind.FINGERPRINT_TMP}
    if norm == "photo":
        return {BiometricCredentialKind.USER_REFERENCE_PIC}
    if norm == "all":
        return set(BiometricCredentialKind)
    raise IdentityValidationError(
        f"Unsupported biometric factor {factor!r}; expected face, fingerprint, photo, or all"
    )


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


def _format_raw_adms_credential_command(
    *,
    cmd_id: int,
    device_pin: int,
    credential_kind: BiometricCredentialKind,
    slot_no: int,
    major_ver: int,
    minor_ver: int,
    is_duress: bool,
    byte_size: int,
    plaintext_b64: str,
) -> str:
    """Format a bench-verified ZAM70-NF70VA-3.4.13 tab-delimited ADMS upload command."""
    if cmd_id < 1 or cmd_id > _MAX_ADMS_CMD_ID:
        raise IdentityValidationError("ADMS command ID must be a positive 32-bit integer")

    if credential_kind is BiometricCredentialKind.VISIBLE_FACE_BIODATA:
        return (
            f"C:{cmd_id}:DATA UPDATE BIODATA\t"
            f"Pin={device_pin}\t"
            f"No={slot_no}\t"
            f"Index=0\t"
            f"Valid=1\t"
            f"Duress={int(is_duress)}\t"
            f"Type=9\t"
            f"MajorVer={major_ver}\t"
            f"MinorVer={minor_ver}\t"
            f"Format=0\t"
            f"Tmp={plaintext_b64}"
        )
    if credential_kind is BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO:
        return (
            f"C:{cmd_id}:DATA UPDATE BIOPHOTO\t"
            f"PIN={device_pin}\t"
            f"Type=9\t"
            f"Size={byte_size}\t"
            f"Content={plaintext_b64}\t"
            f"Format=0\t"
            f"Url="
        )
    if credential_kind is BiometricCredentialKind.FINGERPRINT_TMP:
        return (
            f"C:{cmd_id}:DATA UPDATE FINGERTMP\t"
            f"PIN={device_pin}\t"
            f"FID={slot_no}\t"
            f"Size={len(plaintext_b64)}\t"
            f"Valid=1\t"
            f"TMP={plaintext_b64}"
        )
    return (
        f"C:{cmd_id}:DATA UPDATE USERPIC\t"
        f"PIN={device_pin}\t"
        f"Size={byte_size}\t"
        f"Content={plaintext_b64}"
    )


def _format_adms_credential_command(
    *,
    cmd_id: int,
    device_pin: int,
    credential: BiometricCredential,
    plaintext_b64: str,
) -> str:
    """Format a bench-verified ZAM70-NF70VA-3.4.13 tab-delimited ADMS upload command."""
    return _format_raw_adms_credential_command(
        cmd_id=cmd_id,
        device_pin=device_pin,
        credential_kind=credential.credential_kind,
        slot_no=credential.slot_no,
        major_ver=credential.major_ver,
        minor_ver=credential.minor_ver,
        is_duress=credential.is_duress,
        byte_size=credential.byte_size,
        plaintext_b64=plaintext_b64,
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

    async def get_decrypted_profile_photo(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
    ) -> tuple[bytes, str]:
        """Decrypt stored USER_REFERENCE_PIC or VISIBLE_FACE_BIOPHOTO bytes for pass display."""
        identity = await self._get_identity_or_404(session, identity_id)
        rows = (
            (
                await session.execute(
                    select(BiometricCredential)
                    .where(
                        BiometricCredential.identity_id == identity.id,
                        BiometricCredential.credential_kind.in_(
                            [
                                BiometricCredentialKind.USER_REFERENCE_PIC,
                                BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
                            ]
                        ),
                    )
                    .order_by(BiometricCredential.updated_at.desc())
                )
            )
            .scalars()
            .all()
        )
        preferred = sorted(
            rows,
            key=lambda r: (
                0 if r.credential_kind is BiometricCredentialKind.USER_REFERENCE_PIC else 1,
                r.slot_no,
            ),
        )
        for row in preferred:
            aad_context = build_biometric_aad_context(
                identity.id,
                row.credential_kind,
                row.slot_no,
            )
            b64_payload = self._vault.decrypt_str(row.template_encrypted, aad_context=aad_context)
            cleaned_b64 = (
                b64_payload.split(",", 1)[1].strip() if "," in b64_payload else b64_payload.strip()
            )
            raw_bytes = base64.b64decode(cleaned_b64.encode("ascii"), validate=False)
            if not raw_bytes:
                continue
            mime_type = "image/png" if raw_bytes.startswith(b"\x89PNG") else "image/jpeg"
            return raw_bytes, mime_type
        raise IdentityNotFoundError(f"No reference face photo stored for identity {identity_id}")

    async def delete_credentials(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        principal: OperatorPrincipal,
        factor: str = "all",
    ) -> tuple[int | None, list[tuple[BiometricCredentialKind, int]]]:
        """Clear encrypted face/fingerprint/photo credentials from DB and return cleared slots."""
        identity = await self._get_identity_or_404(session, identity_id)
        kinds = _resolve_factor_kinds(factor)
        rows = (
            (
                await session.execute(
                    select(BiometricCredential).where(
                        BiometricCredential.identity_id == identity.id,
                        BiometricCredential.credential_kind.in_(kinds),
                    )
                )
            )
            .scalars()
            .all()
        )
        cleared_pairs: list[tuple[BiometricCredentialKind, int]] = []
        for row in rows:
            cleared_pairs.append((row.credential_kind, row.slot_no))
            await session.delete(row)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="BIOMETRIC_CREDENTIAL_CLEARED",
            target_type="biometric_credentials",
            target_id=f"{identity.display_pass_code}:{factor.lower()}",
            after_state={
                "factor": factor.lower(),
                "cleared_count": len(cleared_pairs),
                "cleared_kinds": [k.value for k, _ in cleared_pairs],
            },
        )
        return (identity.device_pin, cleared_pairs)

    async def _get_operator_or_404(
        self,
        session: AsyncSession,
        operator_id: UUID,
    ) -> SystemOperator:
        operator = (
            await session.execute(
                select(SystemOperator).where(SystemOperator.id == operator_id).limit(1)
            )
        ).scalar_one_or_none()
        if operator is None:
            raise IdentityNotFoundError(f"Operator {operator_id} not found")
        return operator

    async def upsert_operator_credential(
        self,
        session: AsyncSession,
        *,
        operator_id: UUID,
        payload: BiometricCredentialUpsertRequest,
        principal: OperatorPrincipal,
        approver_stamp: ApproverStampRecord | None = None,
    ) -> OperatorBiometricCredentialSummary:
        """Encrypt and upsert a Face or Fingerprint template for a Verifying Officer."""
        operator = await self._get_operator_or_404(session, operator_id)
        if operator.device_pin is None:
            raise IdentityValidationError(
                f"Operator {operator.service_no} has no allocated desk FRT PIN"
            )

        raw_bytes = base64.b64decode(payload.template_b64.encode("ascii"), validate=True)
        byte_size = len(raw_bytes)
        payload_sha256 = hashlib.sha256(raw_bytes).hexdigest()
        bio_type_code = (
            payload.bio_type_code
            if payload.bio_type_code is not None
            else _DEFAULT_BIO_TYPE_CODE[payload.credential_kind]
        )
        aad_context = build_operator_biometric_aad_context(
            operator.id,
            payload.credential_kind,
            payload.slot_no,
        )
        template_encrypted = self._vault.encrypt_str(payload.template_b64, aad_context=aad_context)
        now_utc = datetime.now(UTC)
        captured_at = payload.captured_at or now_utc

        existing = (
            await session.execute(
                select(OperatorBiometricCredential)
                .where(
                    OperatorBiometricCredential.operator_id == operator.id,
                    OperatorBiometricCredential.credential_kind == payload.credential_kind,
                    OperatorBiometricCredential.slot_no == payload.slot_no,
                )
                .limit(1)
            )
        ).scalar_one_or_none()

        if existing is not None:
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
            record = OperatorBiometricCredential(
                operator_id=operator.id,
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
            action_type="OPERATOR_BIOMETRIC_UPSERTED",
            target_type="operator_biometric_credentials",
            target_id=f"{operator.service_no}:{payload.credential_kind.value}:{payload.slot_no}",
            after_state={
                "credential_kind": record.credential_kind.value,
                "slot_no": record.slot_no,
                "byte_size": record.byte_size,
                "payload_sha256": record.payload_sha256,
                "captured_by_device_serial": record.captured_by_device_serial,
            },
            approver_stamp=approver_stamp,
        )
        await session.flush()
        return OperatorBiometricCredentialSummary.model_validate(record)

    async def list_operator_credentials(
        self,
        session: AsyncSession,
        operator_id: UUID,
    ) -> list[OperatorBiometricCredentialSummary]:
        """Return encrypted biometric credential metadata for a SystemOperator."""
        await self._get_operator_or_404(session, operator_id)
        rows = (
            (
                await session.execute(
                    select(OperatorBiometricCredential)
                    .where(OperatorBiometricCredential.operator_id == operator_id)
                    .order_by(
                        OperatorBiometricCredential.credential_kind.asc(),
                        OperatorBiometricCredential.slot_no.asc(),
                    )
                )
            )
            .scalars()
            .all()
        )
        return [OperatorBiometricCredentialSummary.model_validate(row) for row in rows]

    async def delete_operator_credentials(
        self,
        session: AsyncSession,
        *,
        operator_id: UUID,
        principal: OperatorPrincipal,
        factor: str = "all",
    ) -> tuple[int | None, list[tuple[BiometricCredentialKind, int]]]:
        """Delete stored biometric templates for a SystemOperator so they can re-register."""
        operator = await self._get_operator_or_404(session, operator_id)
        kinds = _resolve_factor_kinds(factor)
        rows = (
            (
                await session.execute(
                    select(OperatorBiometricCredential).where(
                        OperatorBiometricCredential.operator_id == operator.id,
                        OperatorBiometricCredential.credential_kind.in_(kinds),
                    )
                )
            )
            .scalars()
            .all()
        )
        cleared_pairs: list[tuple[BiometricCredentialKind, int]] = []
        for row in rows:
            cleared_pairs.append((row.credential_kind, row.slot_no))
            await session.delete(row)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="OPERATOR_BIOMETRIC_CLEARED",
            target_type="operator_biometric_credentials",
            target_id=f"{operator.service_no}:{factor.lower()}",
            after_state={
                "factor": factor.lower(),
                "cleared_count": len(cleared_pairs),
                "cleared_kinds": [k.value for k, _ in cleared_pairs],
            },
        )
        return (operator.device_pin, cleared_pairs)

    async def delete_visitor_credentials(
        self,
        session: AsyncSession,
        *,
        visitor_pass_id: UUID,
        principal: OperatorPrincipal,
        factor: str = "all",
    ) -> tuple[int | None, list[tuple[BiometricCredentialKind, int]]]:
        """Delete stored biometric templates for a VisitorPass so they can be re-captured."""
        visitor_pass = (
            await session.execute(
                select(VisitorPass).where(VisitorPass.id == visitor_pass_id).limit(1)
            )
        ).scalar_one_or_none()
        if visitor_pass is None:
            raise IdentityNotFoundError(f"Visitor pass {visitor_pass_id} not found")
        cleared_pairs = clear_visitor_biometric_entries(self._vault, visitor_pass, factor=factor)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="VISITOR_BIOMETRIC_CLEARED",
            target_type="visitor_passes",
            target_id=f"{visitor_pass.pass_number}:{factor.lower()}",
            after_state={
                "factor": factor.lower(),
                "cleared_count": len(cleared_pairs),
                "cleared_kinds": [k.value for k, _ in cleared_pairs],
            },
        )
        return (visitor_pass.device_pin, cleared_pairs)

    async def build_operator_adms_commands(
        self,
        session: AsyncSession,
        operator_id: UUID,
        *,
        starting_cmd_id: int = 1,
    ) -> list[str]:
        """Decrypt operator templates verifying AAD and format ADMS upload commands."""
        operator = await self._get_operator_or_404(session, operator_id)
        if operator.device_pin is None:
            return []
        stmt = (
            select(OperatorBiometricCredential)
            .where(OperatorBiometricCredential.operator_id == operator.id)
            .order_by(
                OperatorBiometricCredential.credential_kind.asc(),
                OperatorBiometricCredential.slot_no.asc(),
            )
        )
        rows = (await session.execute(stmt)).scalars().all()
        commands: list[str] = []
        next_cmd_id = starting_cmd_id
        for row in rows:
            aad_context = build_operator_biometric_aad_context(
                row.operator_id,
                row.credential_kind,
                row.slot_no,
            )
            plaintext_b64 = self._vault.decrypt_str(row.template_encrypted, aad_context=aad_context)
            commands.append(
                _format_raw_adms_credential_command(
                    cmd_id=next_cmd_id,
                    device_pin=operator.device_pin,
                    credential_kind=row.credential_kind,
                    slot_no=row.slot_no,
                    major_ver=row.major_ver,
                    minor_ver=row.minor_ver,
                    is_duress=row.is_duress,
                    byte_size=row.byte_size,
                    plaintext_b64=plaintext_b64,
                )
            )
            next_cmd_id += 1
        return commands


_VISITOR_FACE_KINDS = frozenset(
    {
        BiometricCredentialKind.VISIBLE_FACE_BIODATA,
        BiometricCredentialKind.VISIBLE_FACE_BIOPHOTO,
    }
)
_VISITOR_FINGER_KINDS = frozenset({BiometricCredentialKind.FINGERPRINT_TMP})


def build_visitor_biometric_aad_context(visitor_pass_id: UUID) -> str:
    """Return canonical AES-256-GCM AAD context binding a visitor biometric payload."""
    return f"visitor_bio:{visitor_pass_id}"


def visitor_zone_allowed_gates(
    assigned_zone: SecurityZone,
    *,
    checked_in_gate_id: str | None = None,
) -> set[str]:
    """Return permitted station gate IDs for a visitor pass security zone."""
    if assigned_zone is SecurityZone.SCHOOL_AMBER:
        allowed = {"G1_PASS", "G4_KV_SCHOOL"}
    elif assigned_zone is SecurityZone.TECHNICAL_RED:
        allowed = {"G1_PASS", "G2_MAIN", "G3_MAIN_PED", "G5_TECH", "G7_TARANG"}
    else:
        allowed = {"G1_PASS", "G2_MAIN", "G3_MAIN_PED", "G6_WELFARE"}
    if checked_in_gate_id and checked_in_gate_id.strip():
        norm_gate = checked_in_gate_id.strip().upper()
        if assigned_zone is not SecurityZone.SCHOOL_AMBER or norm_gate in allowed:
            allowed.add(norm_gate)
    return allowed


def load_visitor_biometric_entries(
    vault: CryptoVault,
    visitor_pass: VisitorPass,
) -> list[dict[str, Any]]:
    """Decrypt stored encrypted biometric template entries for a VisitorPass."""
    if not visitor_pass.biometrics_encrypted:
        return []
    raw_json = vault.decrypt_str(
        visitor_pass.biometrics_encrypted,
        aad_context=build_visitor_biometric_aad_context(visitor_pass.id),
    )
    parsed = json.loads(raw_json)
    return [dict(item) for item in parsed if isinstance(item, dict)]


def save_visitor_biometric_entry(
    vault: CryptoVault,
    visitor_pass: VisitorPass,
    *,
    credential_kind: BiometricCredentialKind,
    slot_no: int,
    bio_type_code: int,
    major_ver: int,
    minor_ver: int,
    is_duress: bool,
    byte_size: int,
    template_b64: str,
    captured_by_device_serial: str,
    captured_at: datetime,
) -> list[dict[str, Any]]:
    """Encrypt and upsert a captured ADMS biometric template on a VisitorPass."""
    entries = load_visitor_biometric_entries(vault, visitor_pass)
    raw_bytes = base64.b64decode(template_b64.encode("ascii"), validate=True)
    payload_sha256 = hashlib.sha256(raw_bytes).hexdigest()
    now_iso = captured_at.astimezone(UTC).isoformat()

    next_entry: dict[str, Any] = {
        "credential_kind": credential_kind.value,
        "slot_no": int(slot_no),
        "bio_type_code": int(bio_type_code),
        "major_ver": int(major_ver),
        "minor_ver": int(minor_ver),
        "is_duress": bool(is_duress),
        "byte_size": int(byte_size),
        "payload_sha256": payload_sha256,
        "template_b64": template_b64,
        "captured_by_device_serial": captured_by_device_serial,
        "captured_at": now_iso,
        "updated_at": now_iso,
    }
    filtered = [
        item
        for item in entries
        if not (
            str(item.get("credential_kind")) == credential_kind.value
            and int(item.get("slot_no", 0)) == int(slot_no)
        )
    ]
    filtered.append(next_entry)
    filtered.sort(
        key=lambda item: (str(item.get("credential_kind", "")), int(item.get("slot_no", 0)))
    )
    visitor_pass.biometrics_encrypted = vault.encrypt_str(
        json.dumps(filtered, separators=(",", ":")),
        aad_context=build_visitor_biometric_aad_context(visitor_pass.id),
    )
    return filtered


def clear_visitor_biometric_entries(
    vault: CryptoVault,
    visitor_pass: VisitorPass,
    *,
    factor: str = "all",
) -> list[tuple[BiometricCredentialKind, int]]:
    """Remove stored visitor templates matching factor ('all', 'face', 'finger')."""
    kinds = {k.value for k in _resolve_factor_kinds(factor)}
    entries = load_visitor_biometric_entries(vault, visitor_pass)
    kept: list[dict[str, Any]] = []
    cleared_pairs: list[tuple[BiometricCredentialKind, int]] = []
    for item in entries:
        raw_kind = str(item.get("credential_kind", ""))
        slot_no = int(item.get("slot_no", 0))
        if raw_kind in kinds:
            cleared_pairs.append((BiometricCredentialKind(raw_kind), slot_no))
        else:
            kept.append(item)
    if not kept:
        visitor_pass.biometrics_encrypted = None
    else:
        visitor_pass.biometrics_encrypted = vault.encrypt_str(
            json.dumps(kept, separators=(",", ":")),
            aad_context=build_visitor_biometric_aad_context(visitor_pass.id),
        )
    return cleared_pairs


def summarize_visitor_biometrics(
    vault: CryptoVault,
    visitor_pass: VisitorPass,
) -> tuple[bool, bool, list[BiometricCredentialSummary]]:
    """Build safe metadata summaries and enrollment flags for a VisitorPass."""
    entries = load_visitor_biometric_entries(vault, visitor_pass)
    summaries: list[BiometricCredentialSummary] = []
    face_enrolled = False
    finger_enrolled = False
    for item in entries:
        kind = BiometricCredentialKind(str(item["credential_kind"]))
        if kind in _VISITOR_FACE_KINDS:
            face_enrolled = True
        if kind in _VISITOR_FINGER_KINDS:
            finger_enrolled = True
        captured_dt = datetime.fromisoformat(str(item["captured_at"]))
        updated_dt = datetime.fromisoformat(str(item.get("updated_at") or item["captured_at"]))
        summaries.append(
            BiometricCredentialSummary(
                id=visitor_pass.id,
                identity_id=visitor_pass.id,
                credential_kind=kind,
                slot_no=int(item.get("slot_no", 0)),
                bio_type_code=int(item.get("bio_type_code", 0)),
                major_ver=int(item.get("major_ver", 0)),
                minor_ver=int(item.get("minor_ver", 0)),
                is_duress=bool(item.get("is_duress", False)),
                byte_size=int(item.get("byte_size", 0)),
                payload_sha256=str(item.get("payload_sha256", "")),
                captured_by_device_serial=str(item.get("captured_by_device_serial", "")),
                captured_at=captured_dt,
                updated_at=updated_dt,
            )
        )
    return face_enrolled, finger_enrolled, summaries


def build_visitor_adms_biometric_raw_commands(
    vault: CryptoVault,
    visitor_pass: VisitorPass,
) -> list[str]:
    """Return unprefixed ADMS biometric DATA UPDATE commands for a VisitorPass."""
    if visitor_pass.device_pin is None or visitor_pass.device_pin < 1:
        return []
    entries = load_visitor_biometric_entries(vault, visitor_pass)
    commands: list[str] = []
    for item in entries:
        cmd = _format_raw_adms_credential_command(
            cmd_id=1,
            device_pin=visitor_pass.device_pin,
            credential_kind=BiometricCredentialKind(str(item["credential_kind"])),
            slot_no=int(item.get("slot_no", 0)),
            major_ver=int(item.get("major_ver", 0)),
            minor_ver=int(item.get("minor_ver", 0)),
            is_duress=bool(item.get("is_duress", False)),
            byte_size=int(item.get("byte_size", 0)),
            plaintext_b64=str(item["template_b64"]),
        )
        if cmd.startswith("C:1:"):
            cmd = cmd.removeprefix("C:1:")
        commands.append(cmd)
    return commands
