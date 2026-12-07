"""HA cluster telemetry, cold-boot reconciler, encrypted backup & edge mirror APIs."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Annotated, cast
from uuid import UUID

from fastapi import APIRouter, Depends, Header, HTTPException, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.db import InfraManager, get_db_session
from core_server.security.approver_stamp import (
    ApproverBiometricError,
    ApproverTicketManager,
    TicketReplayError,
    TicketValidationError,
)
from core_server.security.auth_rbac import (
    OperatorPrincipal,
    WorkstationNodePrincipal,
    get_current_principal,
    require_edge_node,
    require_roles,
)
from core_server.services.boot_reconciler import BootReconciler
from core_server.services.edge_sync_service import EdgeSyncForbiddenError, EdgeSyncService
from core_server.services.ha_backup_service import (
    BackupIntegrityError,
    BackupNotFoundError,
    HaBackupService,
)
from shared_contracts.enums import SystemRole
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    APPROVER_ACTION_POLICY_GOVERNANCE,
    ApproverStampRecord,
    BackupCreateRequest,
    BackupLatestMetaResponse,
    BackupPruneRequest,
    BackupPruneResponse,
    BackupRestoreDrillResponse,
    BackupSnapshotResponse,
    ColdBootReconcileSummary,
    HaClusterStatusResponse,
)

router = APIRouter(prefix="/api/v1/ha", tags=["ha-cluster"])


def _get_infra(request: Request) -> InfraManager:
    return cast(InfraManager, request.app.state.infra)


def _get_boot_reconciler(request: Request) -> BootReconciler:
    return cast(BootReconciler, request.app.state.boot_reconciler)


def _get_ha_backup_service(request: Request) -> HaBackupService:
    return cast(HaBackupService, request.app.state.ha_backup_service)


def _get_edge_sync_service(request: Request) -> EdgeSyncService:
    return cast(EdgeSyncService, request.app.state.edge_sync_service)


def _get_approver_manager(request: Request) -> ApproverTicketManager:
    return cast(ApproverTicketManager, request.app.state.approver_manager)


async def _consume_optional_backup_ticket(
    approver_manager: ApproverTicketManager,
    ticket_header: str | None,
) -> ApproverStampRecord | None:
    if not ticket_header:
        return None
    for expected_action in (APPROVER_ACTION_POLICY_GOVERNANCE, APPROVER_ACTION_PASS):
        try:
            return await approver_manager.consume_ticket(
                ticket_header,
                expected_action=expected_action,
            )
        except TicketReplayError as exc:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc
        except (TicketValidationError, ApproverBiometricError) as exc:
            if (
                "action mismatch" in str(exc).lower()
                and expected_action == APPROVER_ACTION_POLICY_GOVERNANCE
            ):
                continue
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    return None  # pragma: no cover


def _translate_ha_error(exc: Exception) -> HTTPException:
    if isinstance(exc, EdgeSyncForbiddenError):
        return HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc))
    if isinstance(exc, BackupNotFoundError):
        return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc))
    if isinstance(exc, BackupIntegrityError):
        return HTTPException(status_code=422, detail=str(exc))
    raise exc


@router.post("/boot-reconcile", response_model=ColdBootReconcileSummary)
async def trigger_cold_boot_reconcile(
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    boot_reconciler: Annotated[BootReconciler, Depends(_get_boot_reconciler)],
) -> ColdBootReconcileSummary:
    """Run ML110 cold-boot partition check, expiry sweep, ADMS recovery & audit seal."""
    del principal
    return await boot_reconciler.run_cold_boot_reconciliation(session)


@router.get("/cluster-status", response_model=HaClusterStatusResponse)
async def get_ha_cluster_status(
    principal: Annotated[OperatorPrincipal, Depends(get_current_principal)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    infra: Annotated[InfraManager, Depends(_get_infra)],
    ha_backup_service: Annotated[HaBackupService, Depends(_get_ha_backup_service)],
) -> HaClusterStatusResponse:
    """Return ML110 Primary, NVMe Hot-Standby lag & 5-workstation HDD mirror telemetry."""
    del principal
    return await ha_backup_service.get_cluster_ha_status(session, infra=infra)


@router.get("/backups", response_model=list[BackupSnapshotResponse])
async def list_backup_snapshots(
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
    ha_backup_service: Annotated[HaBackupService, Depends(_get_ha_backup_service)],
) -> list[BackupSnapshotResponse]:
    """List encrypted .afsbkp backup snapshots ordered newest-first."""
    del principal
    return await ha_backup_service.list_backups(session)


@router.post(
    "/backups/create",
    response_model=BackupSnapshotResponse,
    status_code=status.HTTP_201_CREATED,
)
async def create_encrypted_backup_snapshot(
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    approver_manager: Annotated[ApproverTicketManager, Depends(_get_approver_manager)],
    ha_backup_service: Annotated[HaBackupService, Depends(_get_ha_backup_service)],
    payload: BackupCreateRequest | None = None,
    approver_ticket: Annotated[str | None, Header(alias="X-Approver-Biometric-Ticket")] = None,
) -> BackupSnapshotResponse:
    """Create an AES-256-GCM encrypted, SHA-256 sealed .afsbkp station backup snapshot."""
    approver_stamp = await _consume_optional_backup_ticket(approver_manager, approver_ticket)
    req = payload or BackupCreateRequest()
    return await ha_backup_service.create_encrypted_backup(
        session,
        trigger_reason=req.trigger_reason,
        actor_service_no=principal.service_no,
        actor_id=principal.id,
        actor_role=principal.role.value,
        approver_stamp=approver_stamp,
    )


@router.get("/backups/latest-meta", response_model=BackupLatestMetaResponse)
async def get_latest_backup_meta_for_edge(
    principal: Annotated[WorkstationNodePrincipal, Depends(require_edge_node)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    ha_backup_service: Annotated[HaBackupService, Depends(_get_ha_backup_service)],
) -> BackupLatestMetaResponse:
    """Return latest downloadable .afsbkp descriptor to an enabled EDGE_NODE workstation."""
    try:
        await edge_sync_service.verify_enabled_node(session, principal)
    except EdgeSyncForbiddenError as exc:
        raise _translate_ha_error(exc) from exc
    return await ha_backup_service.get_latest_backup_meta(session)


@router.post("/backups/prune", response_model=BackupPruneResponse)
async def prune_expired_backups(
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ha_backup_service: Annotated[HaBackupService, Depends(_get_ha_backup_service)],
    payload: BackupPruneRequest | None = None,
) -> BackupPruneResponse:
    """Prune expired backups strictly beyond the 200-day MoD retention window."""
    req = payload or BackupPruneRequest()
    effective_as_of = req.as_of_utc or datetime.now(UTC)
    pruned_codes = await ha_backup_service.prune_expired_backups(
        session,
        as_of_utc=effective_as_of,
        actor_service_no=principal.service_no,
        actor_role=principal.role.value,
        actor_id=principal.id,
    )
    active_list = await ha_backup_service.list_backups(session)
    retained_count = sum(
        1 for item in active_list if item.status.value in {"AVAILABLE", "VERIFIED_RESTORABLE"}
    )
    return BackupPruneResponse(
        as_of_utc=effective_as_of,
        pruned_snapshot_codes=pruned_codes,
        retained_count=retained_count,
    )


@router.post("/backups/{backup_id}/verify-restore-drill", response_model=BackupRestoreDrillResponse)
async def verify_backup_restore_drill(
    backup_id: UUID,
    principal: Annotated[OperatorPrincipal, Depends(require_roles(SystemRole.MASTER_ADMIN))],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    ha_backup_service: Annotated[HaBackupService, Depends(_get_ha_backup_service)],
) -> BackupRestoreDrillResponse:
    """Execute live in-memory restore drill verifying SHA-256, GCM, counts, and audit chain."""
    try:
        return await ha_backup_service.verify_backup_restore_drill(
            session,
            backup_id=backup_id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            actor_id=principal.id,
        )
    except (BackupNotFoundError, BackupIntegrityError) as exc:
        raise _translate_ha_error(exc) from exc


@router.get("/backups/{backup_id}/download-mirror")
async def download_backup_mirror(
    backup_id: UUID,
    principal: Annotated[WorkstationNodePrincipal, Depends(require_edge_node)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    edge_sync_service: Annotated[EdgeSyncService, Depends(_get_edge_sync_service)],
    ha_backup_service: Annotated[HaBackupService, Depends(_get_ha_backup_service)],
) -> Response:
    """Stream encrypted .afsbkp bytes to an enabled workstation for 1TB SATA HDD mirroring."""
    try:
        await edge_sync_service.verify_enabled_node(session, principal)
        meta, raw_bytes = await ha_backup_service.read_backup_archive_bytes(session, backup_id)
    except (EdgeSyncForbiddenError, BackupNotFoundError, BackupIntegrityError) as exc:
        raise _translate_ha_error(exc) from exc

    return Response(
        content=raw_bytes,
        media_type="application/octet-stream",
        headers={
            "Content-Disposition": f'attachment; filename="{meta.archive_filename}"',
            "X-Backup-Sha256": meta.ciphertext_sha256,
            "X-Backup-Snapshot-Code": meta.snapshot_code,
        },
    )
