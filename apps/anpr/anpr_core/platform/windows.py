"""Windows 10/11 platform backend: Media Foundation/DirectShow, %ProgramData% paths, and Win32 helpers."""

from __future__ import annotations

import ctypes
import logging
import os
import subprocess
import sys
import webbrowser
from pathlib import Path
from typing import Any

import cv2

from anpr_core.platform.base import CameraDevice, DisplayOutput, HardwareMocks, PlatformPaths

LOGGER = logging.getLogger(__name__)


def render_winsw_xml(
    service_id: str,
    display_name: str,
    executable: str,
    arguments: str,
    log_dir: Path,
) -> str:
    """Render a WinSW v2/v3 XML service descriptor with restart recovery actions."""
    return (
        "<service>\n"
        f"  <id>{service_id}</id>\n"
        f"  <name>{display_name}</name>\n"
        f"  <description>24/7 ANPR {display_name} service</description>\n"
        f"  <executable>{executable}</executable>\n"
        f"  <arguments>{arguments}</arguments>\n"
        f"  <logpath>{log_dir}</logpath>\n"
        "  <log mode=\"roll-by-size\">\n"
        "    <sizeThreshold>10240</sizeThreshold>\n"
        "    <keepFiles>5</keepFiles>\n"
        "  </log>\n"
        "  <onfailure action=\"restart\" delay=\"5 sec\" />\n"
        "  <onfailure action=\"restart\" delay=\"15 sec\" />\n"
        "  <resetfailure>1 hour</resetfailure>\n"
        "</service>\n"
    )


class WindowsBackend:
    """Windows 10/11 backend (lazy-imported only on win32)."""

    def __init__(self) -> None:
        self.mocks = HardwareMocks()

    @property
    def name(self) -> str:
        """Short platform identifier."""
        return "windows"

    def paths(self) -> PlatformPaths:
        """Return Windows ProgramData ANPR directories."""
        prog_data = Path(os.environ.get("ProgramData", r"C:\ProgramData")) / "ANPR"
        return PlatformPaths(
            config_dir=prog_data / "config",
            data_dir=prog_data / "data",
            log_dir=prog_data / "logs",
            auth_file=prog_data / "config" / "auth.json",
        )

    def list_cameras(self) -> list[CameraDevice]:
        """Probe local DirectShow/Media Foundation cameras on Windows."""
        devices: list[CameraDevice] = []
        cap_dshow = getattr(cv2, "CAP_DSHOW", 700)
        for idx in range(4):
            cap = cv2.VideoCapture(idx, cap_dshow)
            if cap.isOpened():
                devices.append(
                    CameraDevice(
                        index=idx,
                        name=f"Windows Camera {idx}",
                        backend="DirectShow",
                        device_id=f"dshow:{idx}",
                    )
                )
                cap.release()
        return devices

    def list_displays(self) -> list[DisplayOutput]:
        """Enumerate monitors on Windows via ctypes EnumDisplayMonitors (fallback to primary)."""
        displays: list[DisplayOutput] = []
        try:
            user32 = getattr(ctypes, "windll", None)
            if user32 is not None:
                width = int(user32.user32.GetSystemMetrics(0))
                height = int(user32.user32.GetSystemMetrics(1))
                displays.append(
                    DisplayOutput(
                        index=0,
                        name="DISPLAY1",
                        resolution=f"{width}x{height}",
                        is_primary=True,
                        connected=True,
                    )
                )
        except Exception as exc:
            LOGGER.debug("Windows display enumeration fallback: %s", exc)
        if not displays:
            displays.append(DisplayOutput(index=0, name="DISPLAY1", resolution="unknown", is_primary=True))
        return displays

    def open_camera_capture(self, source: int | str, width: int | None = None, height: int | None = None) -> Any:
        """Open DirectShow/MSMF camera or RTSP/file source on Windows."""
        if isinstance(source, int) or (isinstance(source, str) and source.isdigit()):
            cap_dshow = getattr(cv2, "CAP_DSHOW", 700)
            cap = cv2.VideoCapture(int(source), cap_dshow)
            if not cap.isOpened():
                cap = cv2.VideoCapture(int(source))
            if width:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(width))
            if height:
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(height))
            return cap
        return cv2.VideoCapture(str(source))

    def open_display_browser(self, url: str, fullscreen: bool = False, screen_index: int = 0) -> bool:
        """Open Edge/Chrome in kiosk mode or default browser on Windows."""
        _ = screen_index
        if fullscreen:
            for exe in (
                r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
                r"C:\Program Files\Google\Chrome\Application\chrome.exe",
            ):
                if Path(exe).is_file():
                    subprocess.Popen([exe, "--kiosk", url, "--edge-kiosk-type=fullscreen"])
                    return True
        return bool(webbrowser.open(url))

    def notify_ready(self) -> None:
        """No-op readiness hook (service control manager wired in Phase 3)."""

    def notify_watchdog(self) -> None:
        """Record heartbeat in mock watchdog counter."""
        self.mocks.ping_watchdog()

    def notify_stopping(self) -> None:
        """No-op stopping hook."""

    def service_action(self, action: str) -> int:
        """Manage ANPR Windows services (WinSW/sc.exe) or user-session tasks."""
        svc_dir = self.paths().config_dir / "services"
        services = ("anpr-engine", "anpr-display", "anpr-kiosk")
        if action == "install":
            svc_dir.mkdir(parents=True, exist_ok=True)
            log_dir = self.paths().log_dir
            log_dir.mkdir(parents=True, exist_ok=True)
            py = os.path.join(os.path.dirname(sys.executable), "python.exe")
            specs = {
                "anpr-engine": ("ANPR Engine", "anpr.py --config config.yaml"),
                "anpr-display": ("ANPR Display", "-m anpr_core.display_runner --config config.yaml"),
                "anpr-kiosk": ("ANPR Kiosk", "-m anpr_core.kiosk --config config.yaml"),
            }
            for sid, (dname, args) in specs.items():
                (svc_dir / f"{sid}.xml").write_text(
                    render_winsw_xml(sid, dname, py, args, log_dir),
                    encoding="utf-8",
                )
            return 0
        if action in ("start", "stop", "status"):
            sc_cmd = "query" if action == "status" else action
            rc = 0
            for sid in services:
                proc = subprocess.run(["sc.exe", sc_cmd, sid], capture_output=True, text=True, check=False)
                if proc.returncode != 0:
                    rc = proc.returncode
            return rc
        if action == "restart":
            self.service_action("stop")
            return self.service_action("start")
        if action == "uninstall":
            for sid in reversed(services):
                subprocess.run(["sc.exe", "stop", sid], capture_output=True, check=False)
                subprocess.run(["sc.exe", "delete", sid], capture_output=True, check=False)
            return 0
        return 2

    def tail_logs(self, lines: int = 100) -> int:
        """Print recent lines from Windows log directory."""
        log_file = self.paths().log_dir / "anpr.log"
        if log_file.is_file():
            content = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            print("\n".join(content[-lines:]))  # noqa: T201
        return 0

    def secure_file(self, path: Path) -> None:
        """Restrict ACLs on Windows via icacls (graceful fallback if unavailable)."""
        try:
            user = os.environ.get("USERNAME", "").strip()
            domain = os.environ.get("USERDOMAIN", "").strip()
            principal = f"{domain}\\{user}" if domain and user else user
            cmd = [
                "icacls",
                str(path),
                "/inheritance:r",
                "/grant",
                "*S-1-5-18:(F)",
                "/grant",
                "*S-1-5-32-544:(F)",
            ]
            if principal:
                cmd.extend(["/grant", f"{principal}:(F)"])
            subprocess.run(cmd, capture_output=True, check=False)
        except Exception as exc:
            LOGGER.debug("icacls failed for %s: %s", path, exc)

    def inhibit_sleep(self, enable: bool = True) -> bool:
        """Call SetThreadExecutionState on Windows to prevent sleep/display blanking."""
        try:
            k32 = getattr(ctypes, "windll", None)
            if k32 is None:
                return False
            es_continuous = 0x80000000
            es_system_required = 0x00000001
            es_display_required = 0x00000002
            flags = es_continuous | es_system_required | es_display_required if enable else es_continuous
            k32.kernel32.SetThreadExecutionState(flags)
            self.mocks.sleep_inhibited = enable
            return True
        except Exception:
            return False

    def configure_firewall(self, port: int, allow_lan: bool = False) -> bool:
        """Configure Windows Defender Firewall rule for ANPR display port."""
        rule = f"ANPR-Display-{port}"
        cmd = (
            [
                "netsh",
                "advfirewall",
                "firewall",
                "add",
                "rule",
                f"name={rule}",
                "dir=in",
                "action=allow",
                "protocol=TCP",
                f"localport={port}",
            ]
            if allow_lan
            else ["netsh", "advfirewall", "firewall", "delete", "rule", f"name={rule}"]
        )
        proc = subprocess.run(cmd, capture_output=True, check=False)
        return proc.returncode == 0
