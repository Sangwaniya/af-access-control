"""Workstation-local hardware bridge adapters (QR, ADB Breathalyzer, Edge ANPR)."""

from edge_agent.hardware.adb_ba_adapter import (
    AdbBreathalyzerReading,
    AdbCommandError,
    AdbDeviceError,
    AdbRunnerProtocol,
    AdbValidationError,
    Sc806XlsRecord,
    SubprocessAdbRunner,
    WorkstationAdbBreathalyzerAdapter,
    parse_sc806_biff8_xls,
    validate_adb_serial,
)
from edge_agent.hardware.anpr_edge_adapter import EdgeAnprAdapter
from edge_agent.hardware.qr_reader_adapter import (
    EdgeHardwareDisabledError,
    QrDecodeError,
    QrSerialListenerProtocol,
    QrSignatureVerificationError,
    SerialDeviceQrListener,
    WorkstationQrReaderAdapter,
)

__all__ = [
    "AdbBreathalyzerReading",
    "AdbCommandError",
    "AdbDeviceError",
    "AdbRunnerProtocol",
    "AdbValidationError",
    "EdgeAnprAdapter",
    "EdgeHardwareDisabledError",
    "QrDecodeError",
    "QrSerialListenerProtocol",
    "QrSignatureVerificationError",
    "Sc806XlsRecord",
    "SerialDeviceQrListener",
    "SubprocessAdbRunner",
    "WorkstationAdbBreathalyzerAdapter",
    "WorkstationQrReaderAdapter",
    "parse_sc806_biff8_xls",
    "validate_adb_serial",
]
