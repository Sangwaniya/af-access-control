"""Mock platform backend for cross-OS unit and integration testing."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from anpr_core.platform.base import CameraDevice, DisplayOutput, HardwareMocks, PlatformPaths


class MockPlatformBackend:
    """Deterministic in-memory platform backend for tests."""

    def __init__(self, root: Path | None = None) -> None:
        base = root or Path("dev-data")
        self._paths = PlatformPaths(
            config_dir=base / "etc",
            data_dir=base / "var",
            log_dir=base / "log",
            auth_file=base / "etc" / "auth.json",
        )
        self.mocks = HardwareMocks()
        self.service_calls: list[str] = []
        self.secured_files: list[Path] = []
        self.opened_urls: list[tuple[str, bool, int]] = []

    @property
    def name(self) -> str:
        """Short platform identifier."""
        return "mock"

    def paths(self) -> PlatformPaths:
        """Return isolated mock paths."""
        return self._paths

    def list_cameras(self) -> list[CameraDevice]:
        """Return deterministic mock cameras."""
        return [
            CameraDevice(index=0, name="Mock Camera 0", backend="MOCK", device_id="mock-cam-0"),
            CameraDevice(index=1, name="Mock Camera 1", backend="MOCK", device_id="mock-cam-1"),
        ]

    def list_displays(self) -> list[DisplayOutput]:
        """Return deterministic mock displays (primary + secondary)."""
        return [
            DisplayOutput(index=0, name="MOCK-PRIMARY", resolution="1920x1080", is_primary=True, connected=True),
            DisplayOutput(index=1, name="MOCK-HDMI-1", resolution="1920x1080", is_primary=False, connected=True),
        ]

    def open_camera_capture(self, source: int | str, width: int | None = None, height: int | None = None) -> Any:
        """Return None in mock mode (callers use MockVideoCapture or cv2 directly)."""
        return None

    def open_display_browser(self, url: str, fullscreen: bool = False, screen_index: int = 0) -> bool:
        """Record browser open call without launching a GUI process."""
        self.opened_urls.append((url, fullscreen, screen_index))
        return True

    def notify_ready(self) -> None:
        """No-op readiness signal."""

    def notify_watchdog(self) -> None:
        """Record watchdog heartbeat."""
        self.mocks.ping_watchdog()

    def notify_stopping(self) -> None:
        """No-op stop signal."""

    def service_action(self, action: str) -> int:
        """Record service lifecycle action."""
        self.service_calls.append(action)
        return 0

    def tail_logs(self, lines: int = 100) -> int:
        """Record log tail request."""
        self.service_calls.append(f"logs:{lines}")
        return 0

    def secure_file(self, path: Path) -> None:
        """Record file ACL hardening."""
        self.secured_files.append(path)

    def inhibit_sleep(self, enable: bool = True) -> bool:
        """Toggle mock sleep inhibition state."""
        self.mocks.sleep_inhibited = enable
        return True

    def configure_firewall(self, port: int, allow_lan: bool = False) -> bool:
        """Record mock firewall rule change."""
        if allow_lan and port not in self.mocks.firewall_ports:
            self.mocks.firewall_ports.append(port)
        elif not allow_lan and port in self.mocks.firewall_ports:
            self.mocks.firewall_ports.remove(port)
        return True
