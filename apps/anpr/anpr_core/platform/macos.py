"""macOS platform backend: AVFoundation camera handling, system_profiler discovery, and dev mocks."""

from __future__ import annotations

import json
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


def render_launchd_plist(
    label: str,
    program_args: list[str],
    log_dir: Path,
    *,
    working_dir: Path | None = None,
    keep_alive: bool = True,
) -> str:
    """Render a macOS launchd plist (LaunchDaemon or LaunchAgent) with KeepAlive throttling."""
    import plistlib

    payload: dict[str, Any] = {
        "Label": label,
        "ProgramArguments": program_args,
        "RunAtLoad": True,
        "KeepAlive": {"SuccessfulExit": False} if keep_alive else False,
        "ThrottleInterval": 10,
        "StandardOutPath": str(log_dir / f"{label}.out.log"),
        "StandardErrorPath": str(log_dir / f"{label}.err.log"),
    }
    if working_dir is not None:
        payload["WorkingDirectory"] = str(working_dir)
    return plistlib.dumps(payload).decode("utf-8")


class MacOSBackend:
    """macOS development & testing backend (never imports Linux-only modules)."""

    def __init__(self) -> None:
        self.mocks = HardwareMocks()
        self._caffeinate_proc: subprocess.Popen[bytes] | None = None

    @property
    def name(self) -> str:
        """Short platform identifier."""
        return "macos"

    def list_cameras(self) -> list[CameraDevice]:
        """Enumerate macOS cameras via system_profiler (with Continuity Camera detection)."""
        devices: list[CameraDevice] = []
        try:
            proc = subprocess.run(
                ["system_profiler", "SPCameraDataType", "-json"],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                items = data.get("SPCameraDataType", [])
                for idx, item in enumerate(items):
                    cname = str(item.get("_name", f"Camera {idx}"))
                    model_id = str(item.get("spcamera_model-id", ""))
                    is_iphone = "iphone" in cname.lower() or "continuity" in model_id.lower()
                    devices.append(
                        CameraDevice(
                            index=idx,
                            name=cname,
                            backend="AVFoundation",
                            is_continuity_camera=is_iphone,
                        )
                    )
        except Exception as exc:
            LOGGER.debug("system_profiler SPCameraDataType failed: %s", exc)

        if not devices:
            for idx in range(3):
                cap = cv2.VideoCapture(idx, cv2.CAP_AVFOUNDATION)
                if cap.isOpened():
                    devices.append(
                        CameraDevice(index=idx, name=f"AVFoundation Camera {idx}", backend="AVFoundation")
                    )
                    cap.release()
        return devices

    def list_displays(self) -> list[DisplayOutput]:
        """Enumerate connected displays on macOS via system_profiler SPDisplaysDataType."""
        displays: list[DisplayOutput] = []
        try:
            proc = subprocess.run(
                ["system_profiler", "SPDisplaysDataType", "-json"],
                capture_output=True,
                text=True,
                timeout=5.0,
                check=False,
            )
            if proc.returncode == 0 and proc.stdout.strip():
                data = json.loads(proc.stdout)
                idx = 0
                for gpu in data.get("SPDisplaysDataType", []):
                    for ndrv in gpu.get("spdisplays_ndrvs", []):
                        name = str(ndrv.get("_name", f"Display {idx}"))
                        res = str(ndrv.get("_spdisplays_resolution", "unknown"))
                        is_main = str(ndrv.get("spdisplays_main", "")).lower() == "spdisplays_yes"
                        displays.append(
                            DisplayOutput(
                                index=idx,
                                name=name,
                                resolution=res,
                                is_primary=is_main,
                                connected=True,
                            )
                        )
                        idx += 1
        except Exception as exc:
            LOGGER.debug("system_profiler SPDisplaysDataType failed: %s", exc)

        if not displays:
            displays.append(DisplayOutput(index=0, name="Built-in Display", resolution="unknown", is_primary=True))
        return displays

    def open_camera_capture(self, source: int | str, width: int | None = None, height: int | None = None) -> Any:
        """Open webcam by index or name via AVFoundation, with Continuity Camera & permission checks."""
        resolved_index: int | str = source
        if isinstance(source, str) and not source.isdigit():
            # Allow matching camera by substring name
            cams = self.list_cameras()
            for cam in cams:
                if source.lower() in cam.name.lower():
                    resolved_index = cam.index
                    LOGGER.info(
                        "Resolved macOS camera name %r to AVFoundation index %d (%s)",
                        source,
                        cam.index,
                        cam.name,
                    )
                    break

        if isinstance(resolved_index, int) or (isinstance(resolved_index, str) and resolved_index.isdigit()):
            idx = int(resolved_index)
            if idx == 0:
                cams = self.list_cameras()
                if cams and cams[0].is_continuity_camera:
                    LOGGER.warning(
                        "Camera index 0 (%s) appears to be an iPhone Continuity Camera. "
                        "Run `python anpr_ctl.py camera list` to select the built-in or USB webcam index.",
                        cams[0].name,
                    )
            cap = cv2.VideoCapture(idx, cv2.CAP_AVFOUNDATION)
            if not cap.isOpened():
                raise PermissionError(
                    f"Failed to open macOS camera index {idx} via AVFoundation. "
                    "Check System Settings -> Privacy & Security -> Camera and allow access "
                    "for Terminal/iTerm/VS Code."
                )
            if width:
                cap.set(cv2.CAP_PROP_FRAME_WIDTH, float(width))
            if height:
                cap.set(cv2.CAP_PROP_FRAME_HEIGHT, float(height))
            return cap

        return cv2.VideoCapture(str(resolved_index))

    def open_display_browser(self, url: str, fullscreen: bool = False, screen_index: int = 0) -> bool:
        """Open the display URL in the default browser (or Chromium/Chrome app window on screen N)."""
        if fullscreen:
            chrome_app = "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"
            try:
                if subprocess.run(["test", "-x", chrome_app], check=False).returncode == 0:
                    pos_x = 1440 * max(0, screen_index)
                    subprocess.Popen(
                        [
                            chrome_app,
                            f"--app={url}",
                            "--start-fullscreen",
                            f"--window-position={pos_x},0",
                        ],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                    return True
            except Exception as exc:
                LOGGER.debug("Chrome fullscreen launch failed (%s), falling back to default browser", exc)
        return bool(webbrowser.open(url))

    def notify_ready(self) -> None:
        """No-op readiness hook on macOS."""
        return None

    def notify_watchdog(self) -> None:
        """Increment mock watchdog heartbeat on macOS."""
        self.mocks.ping_watchdog()

    def notify_stopping(self) -> None:
        """No-op shutdown hook on macOS."""
        return None

    def paths(self) -> PlatformPaths:
        """Return macOS Library paths."""
        app_sup = Path("/Library/Application Support/ANPR")
        return PlatformPaths(
            config_dir=app_sup / "config",
            data_dir=app_sup / "data",
            log_dir=Path("/Library/Logs/ANPR"),
            auth_file=app_sup / "config" / "auth.json",
        )

    def service_action(self, action: str) -> int:
        """Manage macOS launchd LaunchAgent plists for ANPR engine, display, and kiosk."""
        agents_dir = Path.home() / "Library" / "LaunchAgents"
        log_dir = Path.home() / "Library" / "Logs" / "ANPR"
        labels = ("com.anpr.engine", "com.anpr.display", "com.anpr.kiosk")
        if action == "install":
            agents_dir.mkdir(parents=True, exist_ok=True)
            log_dir.mkdir(parents=True, exist_ok=True)
            py = sys.executable
            specs = {
                "com.anpr.engine": [py, "anpr.py", "--config", "config.yaml"],
                "com.anpr.display": [py, "-m", "anpr_core.display_runner", "--config", "config.yaml"],
                "com.anpr.kiosk": [py, "-m", "anpr_core.kiosk", "--config", "config.yaml"],
            }
            for lbl, args in specs.items():
                plist_path = agents_dir / f"{lbl}.plist"
                plist_path.write_text(
                    render_launchd_plist(lbl, args, log_dir, working_dir=Path.cwd()),
                    encoding="utf-8",
                )
            sys.stdout.write(f"Installed launchd plists in {agents_dir}\n")
            return 0
        if action == "uninstall":
            for lbl in labels:
                plist_path = agents_dir / f"{lbl}.plist"
                subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True, check=False)
                if plist_path.is_file():
                    plist_path.unlink()
            return 0
        if action in ("start", "stop", "restart"):
            for lbl in labels:
                plist_path = agents_dir / f"{lbl}.plist"
                if not plist_path.is_file():
                    continue
                if action in ("stop", "restart"):
                    subprocess.run(["launchctl", "unload", str(plist_path)], capture_output=True, check=False)
                if action in ("start", "restart"):
                    subprocess.run(["launchctl", "load", "-w", str(plist_path)], capture_output=True, check=False)
            return 0
        if action == "status":
            for lbl in labels:
                rc = subprocess.run(["launchctl", "list", lbl], capture_output=True, check=False).returncode
                sys.stdout.write(f"{lbl}: {'loaded' if rc == 0 else 'stopped'}\n")
            return 0
        return 2

    def tail_logs(self, lines: int = 100) -> int:
        """Print recent macOS ANPR log lines if present."""
        log_file = Path("dev-data/anpr.log")
        if not log_file.is_file():
            log_file = self.paths().log_dir / "anpr.log"
        if log_file.is_file():
            content = log_file.read_text(encoding="utf-8", errors="replace").splitlines()
            sys.stdout.write("\n".join(content[-lines:]) + "\n")
            return 0
        sys.stderr.write("No macOS log file found.\n")
        return 2

    def secure_file(self, path: Path) -> None:
        """Restrict file permissions to owner read/write (0600)."""
        os.chmod(path, 0o600)

    def inhibit_sleep(self, enable: bool = True) -> bool:
        """Spawn or stop macOS `caffeinate -dimsu` to prevent idle/display sleep."""
        proc = self._caffeinate_proc
        if enable:
            if proc is None or proc.poll() is not None:
                try:
                    self._caffeinate_proc = subprocess.Popen(
                        ["caffeinate", "-dimsu", "-w", str(os.getpid())],
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                    )
                except Exception as exc:
                    LOGGER.debug("caffeinate unavailable: %s", exc)
            self.mocks.sleep_inhibited = True
            return True
        if proc is not None and proc.poll() is None:
            proc.terminate()
            self._caffeinate_proc = None
        self.mocks.sleep_inhibited = False
        return True

    def configure_firewall(self, port: int, allow_lan: bool = False) -> bool:
        """Record firewall state on macOS."""
        if allow_lan and port not in self.mocks.firewall_ports:
            self.mocks.firewall_ports.append(port)
        elif not allow_lan and port in self.mocks.firewall_ports:
            self.mocks.firewall_ports.remove(port)
        return True
