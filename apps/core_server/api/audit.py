"""Forensic hash-chain integrity and partitioned gate transaction query endpoints."""

import csv
import io
from datetime import UTC, datetime
from typing import Annotated, cast
from uuid import UUID
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, Query, Request, Response
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.models.transaction import GateTransaction
from core_server.security.auth_rbac import OperatorPrincipal, require_roles
from core_server.services.audit_service import AuditService
from core_server.services.command_watchdog_service import format_manual_action_by
from core_server.services.export_service import (
    build_tabular_docx_bytes,
    build_tabular_pdf_bytes,
    build_tabular_xlsx_bytes,
)
from core_server.services.transaction_logger import TransactionLogger
from shared_contracts.enums import PunchDecision, SystemRole
from shared_contracts.schemas import (
    AuditChainVerifyResponse,
    AuditLedgerPageResponse,
    GateTransactionResponse,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")


def _tx_to_response(tx: GateTransaction) -> GateTransactionResponse:
    base = GateTransactionResponse.model_validate(tx)
    return base.model_copy(
        update={
            "manual_action_by": format_manual_action_by(
                tx.approver_lineage_snapshot,
                verify_method=tx.verify_method,
            )
        }
    )


router = APIRouter(prefix="/api/v1/audit", tags=["audit"])


def _get_audit_service(request: Request) -> AuditService:
    return cast(AuditService, request.app.state.audit_service)


def _get_tx_logger(request: Request) -> TransactionLogger:
    return cast(TransactionLogger, request.app.state.tx_logger)


@router.get("/verify-chain", response_model=AuditChainVerifyResponse)
async def verify_audit_chain(
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
) -> AuditChainVerifyResponse:
    """Verify the entire SHA-256 hash chain and AES-GCM tags of forensic_audit_ledger."""
    del principal
    result = await audit_service.verify_chain(session)
    return AuditChainVerifyResponse(
        valid=result.valid,
        checked_count=result.checked_count,
        corrupted_seq_no=result.corrupted_seq_no,
        latest_entry_hash=result.latest_entry_hash,
    )


@router.get("/transactions", response_model=list[GateTransactionResponse])
async def list_gate_transactions(
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.GATE_SENTRY,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tx_logger: Annotated[TransactionLogger, Depends(_get_tx_logger)],
    gate_id: str | None = None,
    device_serial: str | None = None,
    identity_id: UUID | None = None,
    service_no: str | None = None,
    decision: PunchDecision | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 100,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> list[GateTransactionResponse]:
    """Query partitioned gate transactions with gate, terminal, identity, and time filters."""
    del principal
    rows = await tx_logger.query_transactions(
        session,
        gate_id=gate_id,
        device_serial=device_serial,
        identity_id=identity_id,
        service_no_snapshot=service_no,
        decision=decision,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
    return [_tx_to_response(row) for row in rows]


@router.get("/transactions/export")
async def export_gate_transactions(
    principal: Annotated[
        OperatorPrincipal,
        Depends(
            require_roles(
                SystemRole.MASTER_ADMIN,
                SystemRole.PASS_AUTHORIZER,
                SystemRole.GATE_SENTRY,
                SystemRole.COMMAND_VIEWER,
            )
        ),
    ],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    tx_logger: Annotated[TransactionLogger, Depends(_get_tx_logger)],
    export_format: str = "pdf",
    gate_id: str | None = None,
    device_serial: str | None = None,
    identity_id: UUID | None = None,
    service_no: str | None = None,
    decision: PunchDecision | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
) -> Response:
    """Export person-level or filtered gate movement logs as PDF, XLSX, DOCX, or CSV."""
    del principal
    rows = await tx_logger.query_transactions(
        session,
        gate_id=gate_id,
        device_serial=device_serial,
        identity_id=identity_id,
        service_no_snapshot=service_no,
        decision=decision,
        start_time=start_time,
        end_time=end_time,
        limit=500,
        offset=0,
    )
    items = [_tx_to_response(r) for r in rows]
    stamp = datetime.now(UTC).astimezone(_IST_TZ).strftime("%Y%m%d_%H%M")
    subject_label = service_no or (items[0].service_no_snapshot if items else None) or "station"
    title = f"AFS Sulur — Movement Log Export ({subject_label})"
    subtitle = f"Records: {len(items)} | Exported: {stamp} IST"
    headers = [
        "Time (IST)",
        "Pass / Identifier",
        "Name",
        "Gate",
        "Device",
        "Method",
        "Decision",
        "Presence",
        "Attribution",
    ]
    table_rows = [
        [
            (tx.event_time.replace(tzinfo=UTC) if tx.event_time.tzinfo is None else tx.event_time)
            .astimezone(_IST_TZ)
            .strftime("%Y-%m-%d %H:%M:%S"),
            tx.service_no_snapshot or str(tx.device_pin),
            tx.full_name_snapshot or "",
            tx.gate_id,
            tx.device_display_name,
            tx.verify_method.value,
            tx.decision.value,
            tx.resulting_presence.value if tx.resulting_presence else "",
            tx.manual_action_by or "",
        ]
        for tx in items
    ]
    fmt = export_format.strip().lower()
    stem = f"afs_sulur_person_logs_{stamp}"
    if fmt == "pdf":
        content = build_tabular_pdf_bytes(
            title=title, subtitle=subtitle, headers=headers, rows=table_rows
        )
        media_type = "application/pdf"
        filename = f"{stem}.pdf"
    elif fmt == "docx":
        content = build_tabular_docx_bytes(
            title=title, subtitle=subtitle, headers=headers, rows=table_rows
        )
        media_type = "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
        filename = f"{stem}.docx"
    elif fmt == "xlsx":
        content = build_tabular_xlsx_bytes(
            sheet_name="MovementLogs", headers=headers, rows=table_rows
        )
        media_type = "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet"
        filename = f"{stem}.xlsx"
    else:
        buf = io.StringIO(newline="")
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(headers)
        for row in table_rows:
            writer.writerow(["" if v is None else str(v) for v in row])
        content = buf.getvalue().encode("utf-8")
        media_type = "text/csv; charset=utf-8"
        filename = f"{stem}.csv"

    return Response(
        content=content,
        media_type=media_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )


@router.get("/ledger", response_model=AuditLedgerPageResponse)
async def list_audit_ledger(
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    audit_service: Annotated[AuditService, Depends(_get_audit_service)],
    category: str | None = None,
    action_type: str | None = None,
    actor_service_no: str | None = None,
    target_type: str | None = None,
    search: str | None = None,
    start_time: datetime | None = None,
    end_time: datetime | None = None,
    limit: Annotated[int, Query(ge=1, le=200)] = 50,
    offset: Annotated[int, Query(ge=0)] = 0,
) -> AuditLedgerPageResponse:
    """Query decrypted meaningful security/admin audit logs (MASTER_ADMIN only)."""
    del principal
    return await audit_service.query_ledger(
        session,
        category=category,
        action_type=action_type,
        actor_service_no=actor_service_no,
        target_type=target_type,
        search=search,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
