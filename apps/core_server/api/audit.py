"""Forensic hash-chain integrity, gate transactions, and sanitized system logs endpoints."""

import asyncio
import json
import os
from contextlib import suppress
from datetime import datetime
from typing import Annotated, Any, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import get_db_session
from core_server.logging_guard import get_buffered_system_logs, scrub_text, scrub_value
from core_server.security.auth_rbac import OperatorPrincipal, require_roles
from core_server.services.audit_service import AuditService
from core_server.services.transaction_logger import TransactionLogger
from shared_contracts.enums import PunchDecision, SystemRole
from shared_contracts.schemas import (
    AuditChainVerifyResponse,
    AuditLedgerPageResponse,
    GateTransactionResponse,
    SystemLogEntryItem,
    SystemLogsPageResponse,
)

router = APIRouter(prefix="/api/v1/audit", tags=["audit"])

_SENTRY_EXCLUDED_LOG_EVENTS = ("operator_login", "bootstrap_password", "release_", "policy_")


async def _read_linux_journal_logs(limit: int) -> list[SystemLogEntryItem]:
    if os.name == "nt":
        return []
    cmd = [
        "journalctl",
        "-u",
        "afs-core",
        "-u",
        "afs-ml110-stack",
        "-u",
        "caddy",
        "-n",
        str(max(1, min(limit, 200))),
        "-o",
        "json",
        "--no-pager",
    ]
    try:
        proc = await asyncio.create_subprocess_exec(
            *cmd,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.DEVNULL,
        )
        stdout, _ = await asyncio.wait_for(proc.communicate(), timeout=2.0)
    except (OSError, TimeoutError):
        return []

    if proc.returncode != 0 or not stdout:
        return []

    items: list[SystemLogEntryItem] = []
    for idx, line in enumerate(stdout.decode("utf-8", errors="ignore").splitlines(), start=1):
        if not line.strip():
            continue
        with suppress(ValueError):
            raw = json.loads(line)
            if not isinstance(raw, dict):
                continue
            msg = scrub_text(str(raw.get("MESSAGE") or ""))[:500]
            if not msg:
                continue
            unit = str(raw.get("_SYSTEMD_UNIT") or raw.get("SYSLOG_IDENTIFIER") or "systemd")
            prio = str(raw.get("PRIORITY") or "6")
            level = (
                "ERROR" if prio in {"0", "1", "2", "3"} else ("WARNING" if prio == "4" else "INFO")
            )
            raw_fields: dict[str, Any] = scrub_value({"unit": unit, "pid": raw.get("_PID")})
            items.append(
                SystemLogEntryItem(
                    seq=-idx,
                    timestamp=str(raw.get("__REALTIME_TIMESTAMP") or ""),
                    level=level,
                    logger=unit,
                    event=msg,
                    source="systemd_journal",
                    fields=raw_fields if isinstance(raw_fields, dict) else {},
                )
            )
    return list(reversed(items))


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
        decision=decision,
        start_time=start_time,
        end_time=end_time,
        limit=limit,
        offset=offset,
    )
    return [GateTransactionResponse.model_validate(row) for row in rows]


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


@router.get("/system-logs", response_model=SystemLogsPageResponse)
async def list_system_logs(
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
    level: str | None = None,
    search: str | None = None,
    limit: Annotated[int, Query(ge=1, le=500)] = 150,
    include_journal: bool = False,
) -> SystemLogsPageResponse:
    """Return DPDP-scrubbed Core Server runtime logs (role-scoped after login)."""
    raw_entries, total_buffered = get_buffered_system_logs(
        level=level,
        search=search,
        limit=limit,
    )
    entries = [SystemLogEntryItem(**item) for item in raw_entries]

    if principal.role is SystemRole.GATE_SENTRY:
        entries = [
            entry
            for entry in entries
            if not any(tok in entry.event.lower() for tok in _SENTRY_EXCLUDED_LOG_EVENTS)
        ]

    journal_included = False
    if include_journal and principal.role in {SystemRole.MASTER_ADMIN, SystemRole.COMMAND_VIEWER}:
        journal_entries = await _read_linux_journal_logs(min(limit, 100))
        if journal_entries:
            journal_included = True
            norm_level = level.strip().upper() if level and level.strip() else None
            norm_search = search.strip().lower() if search and search.strip() else None
            filtered_journal = [
                je
                for je in journal_entries
                if (not norm_level or norm_level == "ALL" or je.level == norm_level)
                and (
                    not norm_search or norm_search in f"{je.event} {je.logger} {je.fields}".lower()
                )
            ]
            entries = (entries + filtered_journal)[:limit]

    return SystemLogsPageResponse(
        source="core_server",
        entries=entries,
        total_buffered=total_buffered,
        journal_included=journal_included,
    )
