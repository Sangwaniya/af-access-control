"""ML110 unattended cold-boot partition verifier, offline expiry sweep, and ADMS recovery."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID
from zoneinfo import ZoneInfo

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.identity import IdentityProfile
from core_server.models.transaction import build_monthly_partition_ddl
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.audit_service import AuditService
from core_server.services.lifecycle_service import LifecycleService
from shared_contracts.enums import DeviceCommandStatus
from shared_contracts.schemas import ColdBootReconcileSummary

_IST_TZ = ZoneInfo("Asia/Kolkata")


def _ensure_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class BootReconciler:
    """Reconciles monthly partitions, expired passes, stuck SENT commands, and audit chain."""

    def __init__(
        self,
        *,
        lifecycle_service: LifecycleService,
        audit_service: AuditService,
        adms_orchestrator: AdmsSyncOrchestrator | None = None,
    ) -> None:
        self._lifecycle_service = lifecycle_service
        self._audit_service = audit_service
        self._adms_orchestrator = adms_orchestrator

    async def run_cold_boot_reconciliation(
        self,
        session: AsyncSession,
        *,
        now_utc: datetime | None = None,
        actor_service_no: str = "SYSTEM_COLD_BOOT",
        actor_role: str = "SYSTEM",
        actor_id: UUID | None = None,
    ) -> ColdBootReconcileSummary:
        """Execute cold-boot startup checks and seal SYSTEM_COLD_BOOT_READY to audit ledger."""
        effective_now_utc = _ensure_utc(now_utc) if now_utc is not None else datetime.now(UTC)
        now_ist = effective_now_utc.astimezone(_IST_TZ)

        next_year, next_month = (
            (now_ist.year + 1, 1) if now_ist.month == 12 else (now_ist.year, now_ist.month + 1)
        )
        months = ((now_ist.year, now_ist.month), (next_year, next_month))

        bind = session.get_bind()
        dialect_name = bind.dialect.name if bind is not None else "unknown"
        verified_partitions: list[str] = []
        partitions_ddl_executed = False
        for part_year, part_month in months:
            ddl_statements = build_monthly_partition_ddl(part_year, part_month)
            verified_partitions.append(f"gate_transactions_y{part_year:04d}m{part_month:02d}")
            if dialect_name == "postgresql":  # pragma: no cover - verified on live PostgreSQL 16
                for ddl in ddl_statements:
                    await session.execute(text(ddl))
                partitions_ddl_executed = True

        # On cold boot, no ADMS HTTP response is in flight: recover all SENT commands to PENDING.
        sent_rows = (
            (
                await session.execute(
                    select(DeviceCommandQueue)
                    .where(DeviceCommandQueue.status == DeviceCommandStatus.SENT)
                    .order_by(DeviceCommandQueue.cmd_id.asc())
                )
            )
            .scalars()
            .all()
        )
        recovered_sent_commands = 0
        for cmd_row in sent_rows:
            cmd_row.status = DeviceCommandStatus.PENDING
            cmd_row.sent_at = None
            if cmd_row.attempt_count >= cmd_row.max_attempts:
                cmd_row.attempt_count = max(0, cmd_row.max_attempts - 1)
            recovered_sent_commands += 1
        if recovered_sent_commands:
            await session.flush()

        sweep_result = await self._lifecycle_service.run_expiry_and_pv_sweep(
            session,
            as_of_date=now_ist.date(),
            actor_service_no="SYSTEM_COLD_BOOT",
            actor_role="SYSTEM",
        )

        affected_codes = list(
            dict.fromkeys(
                [*sweep_result.soft_deleted_pass_codes, *sweep_result.pv_expired_pass_codes]
            )
        )
        adms_delete_commands_queued = 0
        if affected_codes and self._adms_orchestrator is not None:
            affected_ids = (
                (
                    await session.execute(
                        select(IdentityProfile.id).where(
                            IdentityProfile.display_pass_code.in_(affected_codes)
                        )
                    )
                )
                .scalars()
                .all()
            )
            for uid in affected_ids:
                queued = await self._adms_orchestrator.sync_identity_to_authorized_devices(
                    session,
                    uid,
                )
                adms_delete_commands_queued += len(queued)
            await session.flush()

        chain_check = await self._audit_service.verify_chain(session)
        seal_entry = await self._audit_service.record_event(
            session,
            actor_id=actor_id,
            actor_service_no=actor_service_no,
            actor_role=actor_role,
            action_type="SYSTEM_COLD_BOOT_READY",
            target_type="system",
            target_id=f"COLD_BOOT:{now_ist.date().isoformat()}",
            after_state={
                "as_of_date_ist": now_ist.date().isoformat(),
                "dialect_name": dialect_name,
                "verified_partitions": verified_partitions,
                "partitions_ddl_executed": partitions_ddl_executed,
                "soft_deleted_pass_codes": sweep_result.soft_deleted_pass_codes,
                "pv_expired_pass_codes": sweep_result.pv_expired_pass_codes,
                "adms_delete_commands_queued": adms_delete_commands_queued,
                "recovered_sent_commands": recovered_sent_commands,
                "audit_chain_valid": chain_check.valid,
                "audit_checked_count": chain_check.checked_count,
                "audit_corrupted_seq_no": chain_check.corrupted_seq_no,
            },
            recorded_at=effective_now_utc,
        )
        await session.commit()

        return ColdBootReconcileSummary(
            reconciled_at_utc=effective_now_utc,
            as_of_date_ist=now_ist.date(),
            dialect_name=dialect_name,
            verified_partitions=verified_partitions,
            partitions_ddl_executed=partitions_ddl_executed,
            soft_deleted_pass_codes=list(sweep_result.soft_deleted_pass_codes),
            pv_expired_pass_codes=list(sweep_result.pv_expired_pass_codes),
            adms_delete_commands_queued=adms_delete_commands_queued,
            recovered_sent_commands=recovered_sent_commands,
            audit_chain_valid=chain_check.valid,
            audit_checked_count=chain_check.checked_count,
            audit_seal_id=seal_entry.audit_id,
            audit_seal_hash=seal_entry.entry_hash,
        )
