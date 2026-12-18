# Universal Support Matrix & OS Tiers

## OS Support Tiers
- **Tier 1 (Production 24/7 Kiosk & Gate Appliance):** Ubuntu/Debian LTS (`x86_64`, `ARM64` optional)
- **Tier 2 (Supported Production RTSP / Dev / Desktop Gate):** Windows 10/11 (`x64`), macOS 12+ (Apple Silicon `arm64` & Intel `x86_64`)

## Feature × OS Matrix

| Feature | Ubuntu/Debian LTS | Windows 10/11 (x64) | macOS 12+ (arm64 / x86_64) | Notes & Honest Limitations |
| :--- | :--- | :--- | :--- | :--- |
| **Core Detection, OCR, Tracking, Defence & Two-Row** | **Full** | **Full** | **Full** | CPU ONNX Runtime default; identical plate text & validity |
| **RTSP / Video File Capture** | **Full** | **Full** | **Full** | Recommended for 24/7 unattended production |
| **Local USB / Built-in Camera** | **Full** (`V4L2`) | **Partial** (`DirectShow` in `user-session` mode) | **Partial** (`AVFoundation` in `LaunchAgent` user session) | Windows Session-0 services & macOS LaunchDaemons cannot access USB/TCC cameras |
| **GPU / NPU Acceleration** | **Full** (CUDA, OpenVINO) | **Partial** (CUDA, DirectML, OpenVINO) | **Partial** (CoreML behind parity gate) | Falls back to CPU automatically if parity check mismatches |
| **24/7 Background Service** | **Full** (`systemd` + `WatchdogSec`) | **Full** (WinSW + recovery / Scheduled Task) | **Full** (`launchd` `LaunchDaemon` / `LaunchAgent`) | |
| **Second-Monitor Kiosk & Hotplug** | **Full** (`xrandr` + `udev` + EDID-less VGA) | **Partial** (Edge/Chrome `--kiosk` + `EnumDisplayMonitors`) | **Partial** (Chrome/Safari fullscreen + `system_profiler`) | EDID-less VGA mode forcing is Linux X11-only |
| **Sleep / Screen-Blanking Inhibit** | **Full** (`xset` DPMS / `systemd-inhibit`) | **Full** (`SetThreadExecutionState`) | **Full** (`caffeinate -dimsu`) | |
| **Unattended Boot Without Login** | **Full** (auto-login kiosk session) | **Partial** (requires AutoAdminLogon + disabled auto-reboot for Windows Update) | **Partial** (requires FileVault off or authenticated restart + auto-login for LaunchAgent/camera) | |
| **Installers** | **Full** (`.deb` + `install.sh`) | **Full** (Inno Setup `anpr.iss` + portable `.zip`) | **Full** (`.pkg` + `ANPR.app` + portable `.zip`) | Windows `.exe` / macOS `.pkg` signing requires customer certs |
| **Display / Dashboard UI & `/wizard`** | **Full** | **Full** | **Full** | Identical offline HTML/CSS/JS + OFL fonts |
