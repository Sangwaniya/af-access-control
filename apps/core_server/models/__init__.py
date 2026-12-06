"""SQLAlchemy ORM models for afs-sulur."""

from core_server.models.audit_ledger import GENESIS_PREV_HASH, ForensicAuditLedger
from core_server.models.base import Base, PortableJSON
from core_server.models.device import DeviceRecord, GateAccessWindow, HardwareSpoofAlertError
from core_server.models.identity import (
    DevicePinAllocator,
    IdentityGatePermission,
    IdentityProfile,
    IdentitySponsorLink,
    SchoolStudentGuardianLink,
)
from core_server.models.operator import SystemOperator
from core_server.models.transaction import (
    GateTransaction,
    build_monthly_partition_ddl,
    compute_event_uid,
)

__all__ = [
    "GENESIS_PREV_HASH",
    "Base",
    "DevicePinAllocator",
    "DeviceRecord",
    "ForensicAuditLedger",
    "GateAccessWindow",
    "GateTransaction",
    "HardwareSpoofAlertError",
    "IdentityGatePermission",
    "IdentityProfile",
    "IdentitySponsorLink",
    "PortableJSON",
    "SchoolStudentGuardianLink",
    "SystemOperator",
    "build_monthly_partition_ddl",
    "compute_event_uid",
]
