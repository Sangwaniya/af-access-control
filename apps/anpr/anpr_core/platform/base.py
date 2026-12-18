"""Platform abstraction protocols and shared data models for Linux, macOS, and Windows."""

from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol


@dataclass(frozen=True)
class CameraDevice:
    """Discovered local camera device."""

    index: int
    name: str
    backend: str
    device_id: str = ""
    is_continuity_camera: bool = False


@dataclass(frozen=True)
class DisplayOutput:
    """Discovered local monitor/display output."""

    index: int
    name: str
    resolution: str
    is_primary: bool = False
    connected: bool = True


@dataclass(frozen=True)
class PlatformPaths:
    """OS-standard configuration, data, and log directory locations."""

    config_dir: Path
    data_dir: Path
    log_dir: Path
    auth_file: Path


@dataclass(frozen=True)
class ServiceStatus:
    """Unified service state across systemd, launchd, and Windows Services."""

    name: str
    installed: bool
    running: bool
    detail: str = ""


class HardwareMocks:
    """Dev-mode mocks for hardware/OS controls (relay, gate, watchdog, sleep, firewall)."""

    def __init__(self) -> None:
        self.relay_triggers: list[str] = []
        self.gate_opens: list[str] = []
        self.watchdog_pings: int = 0
        self.sleep_inhibited: bool = False
        self.firewall_ports: list[int] = []

    def trigger_relay(self, reason: str) -> None:
        """Record a mock relay trigger."""
        self.relay_triggers.append(reason)

    def open_gate(self, plate: str) -> None:
        """Record a mock gate open command."""
        self.gate_opens.append(plate)

    def ping_watchdog(self) -> None:
        """Record a mock watchdog ping."""
        self.watchdog_pings += 1


class PlatformServices(Protocol):
    """OS-specific operations isolated behind a cross-platform interface."""

    @property
    def name(self) -> str:
        """Short platform identifier ('linux', 'macos', 'windows', or 'mock')."""

    def paths(self) -> PlatformPaths:
        """Return OS-standard config, data, log, and auth paths."""

    def list_cameras(self) -> list[CameraDevice]:
        """Enumerate available local cameras."""

    def list_displays(self) -> list[DisplayOutput]:
        """Enumerate connected display outputs."""

    def open_camera_capture(self, source: int | str, width: int | None = None, height: int | None = None) -> Any:
        """Open a camera source using the preferred OS backend."""

    def open_display_browser(self, url: str, fullscreen: bool = False, screen_index: int = 0) -> bool:
        """Open the display UI URL in the OS browser (optionally fullscreen on a target monitor)."""

    def notify_ready(self) -> None:
        """Signal service readiness to the OS service manager."""

    def notify_watchdog(self) -> None:
        """Signal watchdog heartbeat to the OS service manager."""

    def notify_stopping(self) -> None:
        """Signal graceful shutdown to the OS service manager."""

    def service_action(self, action: str) -> int:
        """Run a service lifecycle action (install|uninstall|start|stop|restart|status)."""

    def tail_logs(self, lines: int = 100) -> int:
        """Stream or print recent service logs."""

    def secure_file(self, path: Path) -> None:
        """Restrict file permissions (0600 on POSIX, icacls ACL on Windows)."""

    def inhibit_sleep(self, enable: bool = True) -> bool:
        """Prevent or restore system/display sleep while ANPR is running."""

    def configure_firewall(self, port: int, allow_lan: bool = False) -> bool:
        """Open or close LAN firewall access for the display/API port."""


PlatformBackend = PlatformServices
