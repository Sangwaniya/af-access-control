"""Domain enumerations shared across afs-sulur services and simulators."""

from enum import StrEnum
from typing import Final


class DeviceOperationalMode(StrEnum):
    """Operational assignment for each registered eSSL terminal."""

    BIDIRECTIONAL_GATE = "BIDIRECTIONAL_GATE"
    DEDICATED_ENTRY = "DEDICATED_ENTRY"
    DEDICATED_EXIT = "DEDICATED_EXIT"
    PASS_GATE_ENROLL_IN = "PASS_GATE_ENROLL_IN"  # noqa: S105
    ENROLLMENT_DESK = "ENROLLMENT_DESK"
    HANDHELD_ROAMING = "HANDHELD_ROAMING"
    DORMANT_STANDBY = "DORMANT_STANDBY"


class DeviceDockState(StrEnum):
    """Physical mounting or Gumti docking synchronization state."""

    OUTDOOR_MOUNTED = "OUTDOOR_MOUNTED"
    GUMTI_DOCKED_SYNC = "GUMTI_DOCKED_SYNC"
    OFFLINE_ROAMING = "OFFLINE_ROAMING"


class LaneType(StrEnum):
    """Traffic or counter lane served by an edge terminal."""

    PEDESTRIAN = "PEDESTRIAN"
    TWO_WHEELER = "TWO_WHEELER"
    FOUR_WHEELER = "FOUR_WHEELER"
    HEAVY_VEHICLE = "HEAVY_VEHICLE"
    PASS_COUNTER = "PASS_COUNTER"  # noqa: S105
    QRT_MOBILE = "QRT_MOBILE"


class PresenceState(StrEnum):
    """Tracked station boundary state of an identity."""

    INSIDE = "INSIDE"
    OUTSIDE = "OUTSIDE"


class PunchDecision(StrEnum):
    """Deterministic access or cooldown decision produced for a hardware event."""

    ACCEPTED_IN = "ACCEPTED_IN"
    ACCEPTED_OUT = "ACCEPTED_OUT"
    DUPLICATE_IGNORED = "DUPLICATE_IGNORED"
    DENIED_TIME_WINDOW = "DENIED_TIME_WINDOW"
    DENIED_GATE_UNAUTHORIZED = "DENIED_GATE_UNAUTHORIZED"
    DENIED_EXPIRED = "DENIED_EXPIRED"
    DENIED_SUSPENDED = "DENIED_SUSPENDED"
    APPROVER_BIOMETRIC_STAMP = "APPROVER_BIOMETRIC_STAMP"


class VerificationMethod(StrEnum):
    """Biometric or credential verification factor captured at a terminal."""

    FACE = "FACE"
    FINGERPRINT = "FINGERPRINT"
    RFID_CARD = "RFID_CARD"
    SENTRY_OVERRIDE_BIO = "SENTRY_OVERRIDE_BIO"


class SystemRole(StrEnum):
    """Application RBAC roles enforced across command UI and API boundaries."""

    MASTER_ADMIN = "MASTER_ADMIN"
    PASS_AUTHORIZER = "PASS_AUTHORIZER"  # noqa: S105
    DATA_FEEDER = "DATA_FEEDER"
    GATE_SENTRY = "GATE_SENTRY"
    COMMAND_VIEWER = "COMMAND_VIEWER"


class EnrollmentModule(StrEnum):
    """Consolidated 5-module enrollment engine routing all 12 station categories."""

    MASTER_PERSONNEL = "MASTER_PERSONNEL"
    DEPENDENT_FAMILY = "DEPENDENT_FAMILY"
    DOMESTIC_AND_GUEST = "DOMESTIC_AND_GUEST"
    CONTRACTOR_INSTITUTIONAL = "CONTRACTOR_INSTITUTIONAL"
    SCHOOL_AND_VETERAN = "SCHOOL_AND_VETERAN"


class StationCategory(StrEnum):
    """Granular station access categories tracked by AFS Sulur."""

    IAF_SERVING = "IAF_SERVING"
    DEFENCE_CIVILIAN = "DEFENCE_CIVILIAN"
    ALLIED_FORCE_DRDO = "ALLIED_FORCE_DRDO"
    DSC_PERSONNEL = "DSC_PERSONNEL"
    FAMILY_DEPENDENT = "FAMILY_DEPENDENT"
    DOMESTIC_SERVANT = "DOMESTIC_SERVANT"
    DOMESTIC_SERVANT_FAMILY_GUEST = "DOMESTIC_SERVANT_FAMILY_GUEST"
    QUARTER_GUEST = "QUARTER_GUEST"
    MES_WORKER = "MES_WORKER"
    PARTNER_AGENCY = "PARTNER_AGENCY"
    COMMERCIAL_SHOP_MESS = "COMMERCIAL_SHOP_MESS"
    SERVICE_VISITOR = "SERVICE_VISITOR"
    SCHOOL_GUARDIAN_STUDENT = "SCHOOL_GUARDIAN_STUDENT"
    EX_SERVICEMAN = "EX_SERVICEMAN"


class SponsorType(StrEnum):
    """Authorized sponsor or employer hierarchy types."""

    AF_PERSONNEL = "AF_PERSONNEL"
    ALLIED_DRDO = "ALLIED_DRDO"
    DSC_MES = "DSC_MES"
    SHOPKEEPER = "SHOPKEEPER"
    DHABA_OWNER = "DHABA_OWNER"
    LABOUR_SUPERVISOR = "LABOUR_SUPERVISOR"
    MESS_ADMIN = "MESS_ADMIN"
    PARTNER_ORG = "PARTNER_ORG"
    SCHOOL_ADMIN = "SCHOOL_ADMIN"


class IdentityStatus(StrEnum):
    """Lifecycle status of an enrolled station identity."""

    ACTIVE = "ACTIVE"
    PENDING_APPROVAL = "PENDING_APPROVAL"
    SUSPENDED = "SUSPENDED"
    POSTED_OUT = "POSTED_OUT"
    EXPIRED = "EXPIRED"
    SOFT_DELETED = "SOFT_DELETED"


class ResidencyType(StrEnum):
    """Station housing or enclave residency classification."""

    INSIDE_QUARTER = "INSIDE_QUARTER"
    OUTSIDE_CIVIL = "OUTSIDE_CIVIL"
    INSTITUTIONAL_ENCLAVE = "INSTITUTIONAL_ENCLAVE"
    LIVING_IN_CPL_BELOW = "LIVING_IN_CPL_BELOW"


class PoliceVerificationStatus(StrEnum):
    """Police verification tracking status for domestic staff and contractors."""

    NOT_REQUIRED = "NOT_REQUIRED"
    VERIFIED = "VERIFIED"
    PROVISIONAL_ONLINE = "PROVISIONAL_ONLINE"
    EXPIRED = "EXPIRED"


class StatusTransitionReason(StrEnum):
    """Auditable reason codes explaining identity lifecycle state transitions."""

    INITIAL_ENROLLMENT = "INITIAL_ENROLLMENT"
    SPONSOR_POSTED_OUT = "SPONSOR_POSTED_OUT"
    SPONSOR_SUSPENDED = "SPONSOR_SUSPENDED"
    SPONSOR_UNLINKED_LAST = "SPONSOR_UNLINKED_LAST"
    MANUAL_SUSPENSION = "MANUAL_SUSPENSION"
    MANUAL_REVOCATION = "MANUAL_REVOCATION"
    VALIDITY_EXPIRED_SOFT_DELETE = "VALIDITY_EXPIRED_SOFT_DELETE"
    PV_GRACE_EXPIRED = "PV_GRACE_EXPIRED"
    PASS_RENEWED = "PASS_RENEWED"  # noqa: S105
    SPONSOR_REINSTATED = "SPONSOR_REINSTATED"
    MANUAL_REINSTATEMENT = "MANUAL_REINSTATEMENT"
    FAILED_BA_CHECK = "FAILED_BA_CHECK"


class EdgeSyncAction(StrEnum):
    """Edge terminal ADMS USERINFO synchronization directive action."""

    UPSERT_USERINFO = "UPSERT_USERINFO"
    DELETE_USERINFO = "DELETE_USERINFO"


class BiometricCredentialKind(StrEnum):
    """Enrolled biometric template or reference photo kind bound to an IdentityProfile."""

    VISIBLE_FACE_BIODATA = "VISIBLE_FACE_BIODATA"
    VISIBLE_FACE_BIOPHOTO = "VISIBLE_FACE_BIOPHOTO"
    FINGERPRINT_TMP = "FINGERPRINT_TMP"
    USER_REFERENCE_PIC = "USER_REFERENCE_PIC"


class SecurityZone(StrEnum):
    """Station security zones governing visitor escort and RFID card color rules."""

    DOMESTIC_GREEN = "DOMESTIC_GREEN"
    SCHOOL_AMBER = "SCHOOL_AMBER"
    TECHNICAL_RED = "TECHNICAL_RED"


class RfidCardColorBatch(StrEnum):
    """Physical color-coded card batch across the 200-card visitor RFID pool."""

    PINK_DOMESTIC = "PINK_DOMESTIC"
    AMBER_SCHOOL = "AMBER_SCHOOL"
    RED_TECHNICAL = "RED_TECHNICAL"
    BLUE_SPECIAL = "BLUE_SPECIAL"


class RfidCardStatus(StrEnum):
    """Lifecycle status of an individual serialized physical visitor RFID card."""

    AVAILABLE = "AVAILABLE"
    ISSUED = "ISSUED"
    LOST_BLACKLISTED = "LOST_BLACKLISTED"
    DAMAGED_RETIRED = "DAMAGED_RETIRED"


class VisitorPassStatus(StrEnum):
    """Lifecycle state of an issued daily visitor pass."""

    CHECKED_IN_ACTIVE = "CHECKED_IN_ACTIVE"
    CHECKED_OUT_CLOSED = "CHECKED_OUT_CLOSED"
    OVERSTAY_ALERT = "OVERSTAY_ALERT"
    EXPIRED = "EXPIRED"
    REVOKED = "REVOKED"


class BreathalyzerResult(StrEnum):
    """Outcome classification of a gate Breathalyzer (BA Check) test."""

    PASS_ZERO_BAC = "PASS_ZERO_BAC"  # noqa: S105
    FAIL_POSITIVE_BAC = "FAIL_POSITIVE_BAC"
    REFUSED_TEST = "REFUSED_TEST"


class PlateFormat(StrEnum):
    """Normalized Indian civilian, Bharat Series, military broad-arrow, or plant plate format."""

    CIVILIAN_HSRP = "CIVILIAN_HSRP"
    BHARAT_SERIES = "BHARAT_SERIES"
    MILITARY_BROAD_ARROW = "MILITARY_BROAD_ARROW"
    SPECIAL_INSTITUTIONAL = "SPECIAL_INSTITUTIONAL"


class VehicleCategory(StrEnum):
    """Operational vehicle classification governing station compliance rules."""

    TWO_WHEELER = "TWO_WHEELER"
    FOUR_WHEELER = "FOUR_WHEELER"
    HEAVY_COMMERCIAL = "HEAVY_COMMERCIAL"
    SCHOOL_BUS = "SCHOOL_BUS"
    MILITARY_SERVICE_VEHICLE = "MILITARY_SERVICE_VEHICLE"
    EMERGENCY_CONVOY = "EMERGENCY_CONVOY"


class VehicleStatus(StrEnum):
    """Lifecycle status of an enrolled station vehicle pass (.C1/.C2)."""

    ACTIVE = "ACTIVE"
    SUSPENDED = "SUSPENDED"
    EXPIRED = "EXPIRED"
    BLACKLISTED = "BLACKLISTED"


class VehicleDocKind(StrEnum):
    """Tracked vehicle compliance certificates and station permit documents."""

    RC = "RC"
    DL = "DL"
    INSURANCE = "INSURANCE"
    PUC = "PUC"
    STATION_PERMIT = "STATION_PERMIT"


class ComplianceAlertTier(StrEnum):
    """3-tier gate compliance matrix rendered on 22-inch Sentry UI and 55-inch Smart TV."""

    GREEN = "GREEN"
    YELLOW = "YELLOW"
    RED = "RED"


class DeviceCommandStatus(StrEnum):
    """Lifecycle states of an encrypted ADMS command queued for an eSSL terminal."""

    PENDING = "PENDING"
    SENT = "SENT"
    ACKED_OK = "ACKED_OK"
    FAILED_TERMINAL = "FAILED_TERMINAL"
    SUPERSEDED = "SUPERSEDED"


class AdmsCommandVerb(StrEnum):
    """Normalized command verb classification stored in device_command_queue."""

    USERINFO_UPSERT = "USERINFO_UPSERT"
    USERINFO_DELETE = "USERINFO_DELETE"
    BIODATA_UPSERT = "BIODATA_UPSERT"
    BIOPHOTO_UPSERT = "BIOPHOTO_UPSERT"
    FP_UPSERT = "FP_UPSERT"
    USERPIC_UPSERT = "USERPIC_UPSERT"
    ENROLL_BIO = "ENROLL_BIO"
    DEVICE_INFO = "DEVICE_INFO"
    RAW_ADMIN = "RAW_ADMIN"


class WatchdogAlertKind(StrEnum):
    """Automated overstay and late-exit security watchdog alert classifications."""

    PERSONNEL_SHIFT_OVERSTAY = "PERSONNEL_SHIFT_OVERSTAY"
    PERSONNEL_MAX_HOURS_OVERSTAY = "PERSONNEL_MAX_HOURS_OVERSTAY"
    VISITOR_PASS_OVERSTAY = "VISITOR_PASS_OVERSTAY"  # noqa: S105
    VEHICLE_OVERSTAY = "VEHICLE_OVERSTAY"
    LATE_EXIT_ATTEMPT = "LATE_EXIT_ATTEMPT"


class AlertSeverity(StrEnum):
    """Operational severity tier for security watchdog alerts."""

    INFO = "INFO"
    WARNING = "WARNING"
    CRITICAL = "CRITICAL"


class AlertStatus(StrEnum):
    """Lifecycle status of a security watchdog alert."""

    OPEN = "OPEN"
    ACKNOWLEDGED = "ACKNOWLEDGED"
    RESOLVED = "RESOLVED"


class WallEventKind(StrEnum):
    """Event types streamed over the sub-30ms 55-inch gate TV and command WebSocket bus."""

    PERSONNEL_PUNCH = "PERSONNEL_PUNCH"
    VEHICLE_ANPR_DECISION = "VEHICLE_ANPR_DECISION"
    WATCHDOG_ALERT = "WATCHDOG_ALERT"
    HEARTBEAT_STATE = "HEARTBEAT_STATE"


class ManualCheckoutSubjectKind(StrEnum):
    """Subject kinds eligible for audited manual workstation checkout and watchdog tracking."""

    IDENTITY = "IDENTITY"
    VISITOR_PASS = "VISITOR_PASS"  # noqa: S105
    VEHICLE = "VEHICLE"


class GatePostureLevel(StrEnum):
    """Per-gate operational security posture levels managed self-service from Station UI."""

    LEVEL_4_HIGH_ALERT = "LEVEL_4_HIGH_ALERT"
    LEVEL_3_STANDARD = "LEVEL_3_STANDARD"
    LEVEL_2_DEGRADED_HARDWARE = "LEVEL_2_DEGRADED_HARDWARE"
    LEVEL_1_EMERGENCY_SCRAMBLE = "LEVEL_1_EMERGENCY_SCRAMBLE"


class LateExitActionMode(StrEnum):
    """Station policy behavior when an inside pass holder exits outside permitted shift hours."""

    ALLOW_WITH_ALERT = "ALLOW_WITH_ALERT"
    HARD_DENY_EXIT = "HARD_DENY_EXIT"


class CustomFieldType(StrEnum):
    """Supported data types for no-code custom enrollment metadata fields."""

    TEXT = "TEXT"
    INTEGER = "INTEGER"
    BOOLEAN = "BOOLEAN"
    DATE_ISO = "DATE_ISO"
    SELECT_ENUM = "SELECT_ENUM"


class FormTargetScope(StrEnum):
    """Base application forms customizable by the Super Admin Form Builder Studio."""

    PASS_MASTER_PERSONNEL = "PASS_MASTER_PERSONNEL"  # noqa: S105
    PASS_DEPENDENT_FAMILY = "PASS_DEPENDENT_FAMILY"  # noqa: S105
    PASS_DOMESTIC_AND_GUEST = "PASS_DOMESTIC_AND_GUEST"  # noqa: S105
    PASS_CONTRACTOR_INSTITUTIONAL = "PASS_CONTRACTOR_INSTITUTIONAL"  # noqa: S105
    PASS_SCHOOL_AND_VETERAN = "PASS_SCHOOL_AND_VETERAN"  # noqa: S105
    VEHICLE_ENROLLMENT = "VEHICLE_ENROLLMENT"
    VISITOR_PASS = "VISITOR_PASS"  # noqa: S105
    OPERATOR_REGISTRATION = "OPERATOR_REGISTRATION"


class FormFieldInputType(StrEnum):
    """Supported field input types in the Super Admin dynamic Form Builder."""

    TEXT = "TEXT"
    ALPHABETIC = "ALPHABETIC"
    ALPHANUMERIC = "ALPHANUMERIC"
    NUMBER_INT = "NUMBER_INT"
    NUMBER_DECIMAL = "NUMBER_DECIMAL"
    DATE = "DATE"
    TIME = "TIME"
    DATETIME = "DATETIME"
    PHONE = "PHONE"
    BOOLEAN = "BOOLEAN"
    DROPDOWN = "DROPDOWN"
    FILE_UPLOAD = "FILE_UPLOAD"
    CAMERA_CAPTURE = "CAMERA_CAPTURE"


class FormFieldSource(StrEnum):
    """Origin of a form field inside a customizable template."""

    BUILTIN = "BUILTIN"
    CUSTOM = "CUSTOM"


class RuleTargetScope(StrEnum):
    """Gate enforcement pipeline targeted by a no-code CustomAccessRule."""

    PERSONNEL_PUNCH = "PERSONNEL_PUNCH"
    VEHICLE_ANPR = "VEHICLE_ANPR"


class RuleEffectKind(StrEnum):
    """Deterministic action applied when a no-code CustomAccessRule matches."""

    DENY_ACCESS = "DENY_ACCESS"
    ALLOW_TEMPORARY_WINDOW_BYPASS = "ALLOW_TEMPORARY_WINDOW_BYPASS"
    OVERRIDE_COOLDOWN_SEC = "OVERRIDE_COOLDOWN_SEC"
    REQUIRE_BA_CHECK_PROMPT = "REQUIRE_BA_CHECK_PROMPT"


class RoleCapabilityKey(StrEnum):
    """Granular sub-capability toggles configurable per non-MASTER_ADMIN system role."""

    ENROLL_MASTER_PERSONNEL = "ENROLL_MASTER_PERSONNEL"
    ENROLL_DEPENDENT_AND_DOMESTIC = "ENROLL_DEPENDENT_AND_DOMESTIC"
    ENROLL_CONTRACTOR_AND_SCHOOL = "ENROLL_CONTRACTOR_AND_SCHOOL"
    ISSUE_VISITOR_PASS = "".join(("ISSUE_VISITOR_", "PASS"))
    REGISTER_AND_UPDATE_VEHICLE = "REGISTER_AND_UPDATE_VEHICLE"
    SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET = "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET"
    RUN_WATCHDOG_AND_ACK_ALERTS = "RUN_WATCHDOG_AND_ACK_ALERTS"
    EXPORT_EVACUATION_AND_DAILY_REPORTS = "EXPORT_EVACUATION_AND_DAILY_REPORTS"


class EdgeOperatingMode(StrEnum):
    """Connectivity and autonomy operating state of a workstation edge agent."""

    ONLINE_SYNCED = "ONLINE_SYNCED"
    ISLAND_AUTONOMOUS = "ISLAND_AUTONOMOUS"
    DEGRADED_BOOTSTRAPPING = "DEGRADED_BOOTSTRAPPING"


class EdgeOutboxEventKind(StrEnum):
    """Encrypted offline workstation outbox event kinds reconciled to ML110."""

    OFFLINE_ADMS_PUNCH = "OFFLINE_ADMS_PUNCH"
    OFFLINE_VEHICLE_ANPR = "OFFLINE_VEHICLE_ANPR"
    OFFLINE_VISITOR_CHECKOUT = "OFFLINE_VISITOR_CHECKOUT"
    OFFLINE_BA_CHECK = "OFFLINE_BA_CHECK"
    OFFLINE_MANUAL_CHECKOUT = "OFFLINE_MANUAL_CHECKOUT"


class BackupSnapshotStatus(StrEnum):
    """Lifecycle and verification status of an encrypted .afsbkp station backup."""

    AVAILABLE = "AVAILABLE"
    VERIFIED_RESTORABLE = "VERIFIED_RESTORABLE"
    PRUNED_EXPIRED = "PRUNED_EXPIRED"
    CORRUPTED = "CORRUPTED"


class HaNodeRole(StrEnum):
    """High-availability topology role assigned to ML110 or edge workstations."""

    PRIMARY_SERVER = "PRIMARY_SERVER"
    NVME_HOT_STANDBY = "NVME_HOT_STANDBY"
    EDGE_HDD_MIRROR = "EDGE_HDD_MIRROR"


class EdgeHardwareDeviceState(StrEnum):
    """Health & authorization state of a workstation-attached USB/serial peripheral."""

    CONNECTED_READY = "CONNECTED_READY"
    DEVICE_UNAUTHORIZED = "DEVICE_UNAUTHORIZED"
    DISCONNECTED = "DISCONNECTED"
    DISABLED_ON_THIS_WORKSTATION = "DISABLED_ON_THIS_WORKSTATION"


class EdgeHardwareEventKind(StrEnum):
    """Real-time hardware events streamed over /ws/edge/hardware/events."""

    LOCAL_QR_DECODED = "LOCAL_QR_DECODED"
    ADB_BA_STATUS_CHANGED = "ADB_BA_STATUS_CHANGED"
    ADB_BA_CHECK_CAPTURED = "ADB_BA_CHECK_CAPTURED"
    EDGE_ANPR_DETECTED = "EDGE_ANPR_DETECTED"
    HEARTBEAT = "HEARTBEAT"


class ReleaseRolloutStatus(StrEnum):
    """Lifecycle states of a cryptographically signed .afspkg station release."""

    STAGED_VERIFIED = "STAGED_VERIFIED"
    ACTIVE_LIVE = "ACTIVE_LIVE"
    ROLLED_BACK = "ROLLED_BACK"
    FAILED_SMOKE_GATE = "FAILED_SMOKE_GATE"
    SUPERSEDED_PREVIOUS = "SUPERSEDED_PREVIOUS"


class WorkstationRole(StrEnum):
    """Operational role assigned to a registered Ubuntu gate/counter workstation."""

    PASS_SECTION_WORKSTATION = "PASS_SECTION_WORKSTATION"  # noqa: S105
    MAIN_GATE_WORKSTATION = "MAIN_GATE_WORKSTATION"
    TECH_GATE_WORKSTATION = "TECH_GATE_WORKSTATION"
    DATA_FEEDING_WORKSTATION = "DATA_FEEDING_WORKSTATION"


class UniversalSearchCategory(StrEnum):
    """Searchable domain scopes across station records, form schemas, hardware, and logs."""

    IDENTITY = "IDENTITY"
    VEHICLE = "VEHICLE"
    VISITOR_PASS = "VISITOR_PASS"  # noqa: S105
    FORM_TEMPLATE = "FORM_TEMPLATE"
    FORM_FIELD = "FORM_FIELD"
    BA_CHECK = "BA_CHECK"
    DEVICE = "DEVICE"
    OPERATOR = "OPERATOR"
    AUDIT_EVENT = "AUDIT_EVENT"


MODULE_ALLOWED_CATEGORIES: Final[dict[EnrollmentModule, frozenset[StationCategory]]] = {
    EnrollmentModule.MASTER_PERSONNEL: frozenset(
        {
            StationCategory.IAF_SERVING,
            StationCategory.DEFENCE_CIVILIAN,
            StationCategory.ALLIED_FORCE_DRDO,
            StationCategory.DSC_PERSONNEL,
        }
    ),
    EnrollmentModule.DEPENDENT_FAMILY: frozenset({StationCategory.FAMILY_DEPENDENT}),
    EnrollmentModule.DOMESTIC_AND_GUEST: frozenset(
        {
            StationCategory.DOMESTIC_SERVANT,
            StationCategory.DOMESTIC_SERVANT_FAMILY_GUEST,
            StationCategory.QUARTER_GUEST,
        }
    ),
    EnrollmentModule.CONTRACTOR_INSTITUTIONAL: frozenset(
        {
            StationCategory.MES_WORKER,
            StationCategory.PARTNER_AGENCY,
            StationCategory.COMMERCIAL_SHOP_MESS,
            StationCategory.SERVICE_VISITOR,
        }
    ),
    EnrollmentModule.SCHOOL_AND_VETERAN: frozenset(
        {
            StationCategory.SCHOOL_GUARDIAN_STUDENT,
            StationCategory.EX_SERVICEMAN,
        }
    ),
}

ADMS_VERIFY_MODE_MAP: Final[dict[int, VerificationMethod]] = {
    1: VerificationMethod.FINGERPRINT,
    4: VerificationMethod.RFID_CARD,
    15: VerificationMethod.FACE,
}


def parse_adms_verify_mode(code: int) -> VerificationMethod:
    """Translate a hardware ATTLOG integer VerifyMode into VerificationMethod."""
    method = ADMS_VERIFY_MODE_MAP.get(code)
    if method is None:
        raise ValueError(f"Unsupported ADMS VerifyMode code: {code}")
    return method
