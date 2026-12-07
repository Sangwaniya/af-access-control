"""AES-256-GCM encrypted supporting document storage and preview service."""

from __future__ import annotations

import base64
import hashlib
from datetime import UTC, datetime
from uuid import UUID, uuid4

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.identity import IdentityProfile
from core_server.models.identity_document import IdentityDocument
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.security.crypto_vault import CryptoVault
from core_server.services.audit_service import AuditService
from core_server.services.identity_service import IdentityNotFoundError, IdentityValidationError
from shared_contracts.schemas import (
    IdentityDocumentSummaryResponse,
    IdentityDocumentUploadRequest,
)


def build_identity_doc_aad_context(identity_id: UUID, document_id: UUID) -> str:
    """Return canonical Associated Authenticated Data binding string for a stored doc."""
    return f"identity_doc:{identity_id}:{document_id}"


class IdentityDocumentNotFoundError(LookupError):
    """Raised when an identity document record does not exist."""


class IdentityDocumentService:
    """Encrypts, stores, lists, decrypts, and deletes supporting identity documents."""

    def __init__(self, *, vault: CryptoVault, audit_service: AuditService) -> None:
        self._vault = vault
        self._audit_service = audit_service

    async def _require_identity(
        self,
        session: AsyncSession,
        identity_id: UUID,
    ) -> IdentityProfile:
        row = (
            await session.execute(
                select(IdentityProfile).where(IdentityProfile.id == identity_id).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise IdentityNotFoundError(f"Identity {identity_id} not found")
        return row

    async def list_documents(
        self,
        session: AsyncSession,
        identity_id: UUID,
    ) -> list[IdentityDocumentSummaryResponse]:
        """List non-sensitive metadata for uploaded supporting documents."""
        await self._require_identity(session, identity_id)
        rows = (
            (
                await session.execute(
                    select(IdentityDocument)
                    .where(IdentityDocument.identity_id == identity_id)
                    .order_by(IdentityDocument.uploaded_at.desc())
                )
            )
            .scalars()
            .all()
        )
        return [IdentityDocumentSummaryResponse.model_validate(row) for row in rows]

    async def upload_document(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        payload: IdentityDocumentUploadRequest,
        principal: OperatorPrincipal,
    ) -> IdentityDocumentSummaryResponse:
        """Encrypt and persist a supporting document for an enrolled identity."""
        identity = await self._require_identity(session, identity_id)
        raw_bytes = base64.b64decode(payload.content_b64.encode("ascii"), validate=True)
        if not raw_bytes:
            raise IdentityValidationError("Uploaded document must not be empty")

        doc_id = uuid4()
        sha256_hex = hashlib.sha256(raw_bytes).hexdigest()
        aad_context = build_identity_doc_aad_context(identity.id, doc_id)
        encrypted_b64 = self._vault.encrypt_str(payload.content_b64, aad_context=aad_context)
        now_utc = datetime.now(UTC)

        row = IdentityDocument(
            id=doc_id,
            identity_id=identity.id,
            doc_title=payload.doc_title,
            doc_kind=payload.doc_kind,
            original_filename=payload.original_filename,
            mime_type=payload.mime_type,
            byte_size=len(raw_bytes),
            payload_sha256=sha256_hex,
            content_encrypted=encrypted_b64,
            uploaded_by_service_no=principal.service_no,
            uploaded_at=now_utc,
        )
        session.add(row)
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="IDENTITY_DOCUMENT_UPLOADED",
            target_type="identity_documents",
            target_id=f"{identity.display_pass_code}:{doc_id}",
            after_state={
                "doc_id": str(doc_id),
                "doc_title": row.doc_title,
                "doc_kind": row.doc_kind,
                "mime_type": row.mime_type,
                "byte_size": row.byte_size,
                "payload_sha256": row.payload_sha256,
            },
        )
        await session.commit()
        return IdentityDocumentSummaryResponse.model_validate(row)

    async def get_document_content(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        document_id: UUID,
    ) -> tuple[IdentityDocument, bytes]:
        """Decrypt and verify integrity of a stored supporting document for offline viewing."""
        row = (
            await session.execute(
                select(IdentityDocument)
                .where(
                    IdentityDocument.id == document_id,
                    IdentityDocument.identity_id == identity_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise IdentityDocumentNotFoundError(
                f"Document {document_id} not found for identity {identity_id}"
            )
        aad_context = build_identity_doc_aad_context(identity_id, document_id)
        plaintext_b64 = self._vault.decrypt_str(row.content_encrypted, aad_context=aad_context)
        raw_bytes = base64.b64decode(plaintext_b64.encode("ascii"), validate=True)
        if hashlib.sha256(raw_bytes).hexdigest() != row.payload_sha256:
            raise IdentityValidationError("Document SHA-256 verification failed")
        return (row, raw_bytes)

    async def delete_document(
        self,
        session: AsyncSession,
        *,
        identity_id: UUID,
        document_id: UUID,
        principal: OperatorPrincipal,
    ) -> None:
        """Delete an uploaded supporting document under full forensic audit."""
        identity = await self._require_identity(session, identity_id)
        row = (
            await session.execute(
                select(IdentityDocument)
                .where(
                    IdentityDocument.id == document_id,
                    IdentityDocument.identity_id == identity_id,
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise IdentityDocumentNotFoundError(
                f"Document {document_id} not found for identity {identity_id}"
            )
        before_state = {
            "doc_id": str(row.id),
            "doc_title": row.doc_title,
            "doc_kind": row.doc_kind,
            "payload_sha256": row.payload_sha256,
        }
        await session.delete(row)
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="IDENTITY_DOCUMENT_DELETED",
            target_type="identity_documents",
            target_id=f"{identity.display_pass_code}:{document_id}",
            before_state=before_state,
        )
        await session.commit()
