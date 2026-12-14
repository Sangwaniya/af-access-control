"""SQLAlchemy ORM models for afs-sulur."""

from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.audit_ledger import GENESIS_PREV_HASH, ForensicAuditLedger
from core_server.models.backup_snapshot import BackupSnapshotRecord
from core_server.models.base import Base, PortableJSON
from core_server.models.biometric import BiometricCredential
from core_server.models.device import (
    DeviceRecord,
    GateAccessWindow,
    HardwareSpoofAlertError,
    PendingAdmsDevice,
)
from core_server.models.form_template import (
    DynamicFormTemplate,
    DynamicFormTemplateVersion,
    FormFieldAttachment,
)
from core_server.models.identity import (
    DevicePinAllocator,
    IdentityGatePermission,
    IdentityProfile,
    IdentitySponsorLink,
    SchoolStudentGuardianLink,
)
from core_server.models.identity_document import IdentityDocument
from core_server.models.navigation_shortcut import NavigationShortcut
from core_server.models.operator import SystemOperator
from core_server.models.operator_biometric import OperatorBiometricCredential
from core_server.models.pass_card_template import PassCardTemplate, StationUnitEntry
from core_server.models.policy_governance import (
    CustomAccessRule,
    GateCapabilityProfile,
    RoleCapabilityGrant,
    StationPolicyVersion,
)
from core_server.models.software_release import SoftwareReleaseRecord
from core_server.models.transaction import (
    GateTransaction,
    build_monthly_partition_ddl,
    compute_event_uid,
)
from core_server.models.vehicle import VehicleGateLog, VehicleRecord
from core_server.models.visitor_rfid import (
    BreathalyzerCheck,
    RfidCardInventory,
    VisitorPass,
)
from core_server.models.watchdog_alert import SecurityWatchdogAlert
from core_server.models.workstation_node import EdgeReconciledEvent, WorkstationNode

__all__ = [
    "GENESIS_PREV_HASH",
    "BackupSnapshotRecord",
    "Base",
    "BiometricCredential",
    "BreathalyzerCheck",
    "CustomAccessRule",
    "DeviceCommandQueue",
    "DevicePinAllocator",
    "DeviceRecord",
    "DynamicFormTemplate",
    "DynamicFormTemplateVersion",
    "EdgeReconciledEvent",
    "ForensicAuditLedger",
    "FormFieldAttachment",
    "GateAccessWindow",
    "GateCapabilityProfile",
    "GateTransaction",
    "HardwareSpoofAlertError",
    "IdentityDocument",
    "IdentityGatePermission",
    "IdentityProfile",
    "IdentitySponsorLink",
    "NavigationShortcut",
    "OperatorBiometricCredential",
    "PassCardTemplate",
    "PendingAdmsDevice",
    "PortableJSON",
    "RfidCardInventory",
    "RoleCapabilityGrant",
    "SchoolStudentGuardianLink",
    "SecurityWatchdogAlert",
    "SoftwareReleaseRecord",
    "StationPolicyVersion",
    "StationUnitEntry",
    "SystemOperator",
    "VehicleGateLog",
    "VehicleRecord",
    "VisitorPass",
    "WorkstationNode",
    "build_monthly_partition_ddl",
    "compute_event_uid",
]
