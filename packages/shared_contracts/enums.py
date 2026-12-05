"""Domain enumerations shared across afs-sulur services and simulators."""

from enum import StrEnum


class DeviceOperationalMode(StrEnum):
    """Operational assignment for each registered eSSL terminal."""

    BIDIRECTIONAL_GATE = "BIDIRECTIONAL_GATE"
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
