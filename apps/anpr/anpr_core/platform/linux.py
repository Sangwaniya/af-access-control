"""Linux platform backend: systemd sd_notify, v4l2 cameras, xrandr/DRM display outputs."""

from __future__ import annotations

import logging
import os
import re
import shutil
import socket
import subprocess
import sys
from pathlib import Path
from typing import Any

import cv2

from anpr_core.platform.base import CameraDevice, DisplayOutput, PlatformPaths

LOGGER = logging.getLogger(__name__)


class LinuxBackend:
    """Production Linux backend (never imported on macOS)."""

    @property
    def name(self) -> str:
        """Short platform identifier."""
        return "linux"

    def _sd_notify(self, state: str) -> None:
        sock_path = os.environ.get("NOTIFY_SOCKET")
        if not sock_path:
            return
        if sock_path.startswith("@"):
            sock_path = "\0" + sock_path[1:]
        af_unix = getattr(socket, "AF_UNIX", None)
        if af_unix is None:
            return
        try:
            with socket.socket(af_unix, socket.SOCK_DGRAM) as sock:
                sock.sendto(state.encode("utf-8"), sock_path)
        except Exception as exc:
            LOGGER.debug("sd_notify(%s) failed: %s", state, exc)

    def list_cameras(self) -> list[CameraDevice]:
        """Enumerate V4L2 video capture devices under /dev/video*."""
        devices: list[CameraDevice] = []
        for dev in sorted(Path("/dev").glob("video*")):
            suffix = dev.name.replace("video", "")
            if not suffix.isdigit():
                continue
            idx = int(suffix)
            sys_name = Path(f"/sys/class/video4linux/{dev.name}/name")
            cname = sys_name.read_text(encoding="utf-8").strip() if sys_name.is_file() else dev.name
            devices.append(CameraDevice(index=idx, name=cname, backend="V4L2"))
        return devices

    def list_displays(self) -> list[DisplayOutput]:
        """Enumerate connected X11 (xrandr) or DRM (/sys/class/drm) display outputs."""
        displays: list[DisplayOutput] = []
        try:
            proc = subprocess.run(["xrandr", "--query"], capture_output=True, text=True, timeout=3.0, check=False)
            if proc.returncode == 0:
                idx = 0
                for line in proc.stdout.splitlines():
                    m = re.match(r"^(\S+)\s+connected\s*(primary)?\s*(\d+x\d+)?", line)
                    if m:
                        displays.append(
                            DisplayOutput(
                                index=idx,
                                name=m.group(1),
                                resolution=m.group(3) or "unknown",
                                is_primary=bool(m.group(2)),
                                connected=True,
                            )
                        )
                        idx += 1
                if displays:
                    return displays
        except Exception:
            pass

        drm_dir = Path("/sys/class/drm")
        if drm_dir.is_dir():
            idx = 0
            for status_file in sorted(drm_dir.glob("card*-*/status")):
                if status_file.read_text(encoding="utf-8").strip() == "connected":
                    name = status_file.parent.name.split("-", 1)[-1]
                    displays.append(DisplayOutput(index=idx, name=name, resolution="unknown", connected=True))
                    idx += 1
        return displays

    def open_camera_capture(self, source: int | str, width: int | None = None, height: int | None = None) -> Any:
        """Open a V4L2 camera or video/RTSP source on Linux."""
        if isinstance(source, int) or (isinstance(source, str) and source.isdigit()):
            cap = cv2.VideoCapture(int(source), cv2.CAP_V4L2)
            if width:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(width))
            if height:
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(height))
            return cap
        return cv2.VideoCapture(str(source))

    def open_display_browser(self, url: str, fullscreen: bool = False, screen_index: int = 0) -> bool:
        """Kiosk browser launch is managed by the anpr-kiosk systemd unit on Linux."""
        return False

    def notify_ready(self) -> None:
        """Send READY=1 to systemd via NOTIFY_SOCKET."""
        self._sd_notify("READY=1")

    def notify_watchdog(self) -> None:
        """Send WATCHDOG=1 heartbeat to systemd via NOTIFY_SOCKET."""
        self._sd_notify("WATCHDOG=1")

    def notify_stopping(self) -> None:
        """Send STOPPING=1 to systemd via NOTIFY_SOCKET."""
        self._sd_notify("STOPPING=1")

    def paths(self) -> PlatformPaths:
        """Return standard Linux FHS paths."""
        return PlatformPaths(
            config_dir=Path("/etc/anpr"),
            data_dir=Path("/var/lib/anpr"),
            log_dir=Path("/var/log/anpr"),
            auth_file=Path("/etc/anpr/auth.json"),
        )

    def service_action(self, action: str) -> int:
        """Control ANPR systemd units on Linux."""
        if not shutil.which("systemctl"):
            sys.stderr.write(f"`anpr-ctl {action}` requires systemd.\n")
            return 2
        units = ["anpr-engine.service", "anpr-display.service", "anpr-kiosk.service"]
        cmd = ["systemctl", action, *units]
        return subprocess.run(cmd, check=False).returncode

    def tail_logs(self, lines: int = 100) -> int:
        """Stream journalctl logs for ANPR systemd services."""
        if not shutil.which("journalctl"):
            sys.stderr.write("`anpr-ctl logs` requires journalctl on Linux.\n")
            return 2
        cmd = [
            "journalctl",
            "-u",
            "anpr-engine",
            "-u",
            "anpr-display",
            "-u",
            "anpr-kiosk",
            "-n",
            str(lines),
            "--no-pager",
        ]
        return subprocess.run(cmd, check=False).returncode

    def secure_file(self, path: Path) -> None:
        """Restrict file permissions to owner read/write (0600)."""
        os.chmod(path, 0o600)

    def inhibit_sleep(self, enable: bool = True) -> bool:
        """Disable/enable X11 DPMS blanking when xset is available."""
        if not shutil.which("xset"):
            return False
        args = ["xset", "s", "off", "-dpms"] if enable else ["xset", "s", "on", "+dpms"]
        return subprocess.run(args, capture_output=True, check=False).returncode == 0

    def configure_firewall(self, port: int, allow_lan: bool = False) -> bool:
        """Configure ufw rule on Linux if ufw is installed."""
        if not shutil.which("ufw"):
            return False
        cmd = ["ufw", "allow", f"{port}/tcp"] if allow_lan else ["ufw", "delete", "allow", f"{port}/tcp"]
        return subprocess.run(cmd, capture_output=True, check=False).returncode == 0
