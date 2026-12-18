# ANPR Product Architecture & Design Document

## 1. Process Architecture (Isolated Failures)
- **anpr-engine** (`anpr.py` / `PipelineSupervisor`): Headless detection, OCR, tracking, SQLite WAL + JSONL storage, and local health/artifacts. Detection/OCR logic (`models.py`, `preprocess.py`, `validator.py`, `voter.py`) is untouched.
- **anpr-display** (`anpr_core/display_server.py`): Read-only HTTP + SSE (`Last-Event-ID` resume) server serving the offline static display UI (`/display`, `/static/display.css`, `/static/display.js`) from a bounded `DisplayEventBus` (`deque(maxlen=200)` + per-subscriber bounded `Queue(maxsize=64)`). Slow or crashed display clients drop only from their own subscriber queue and **never** block or slow down the engine.
- **anpr-kiosk** (Linux Phase 4): Launches a minimal X11 kiosk browser fullscreen on the configured monitor (`HDMI-1`, `VGA-1`, `auto`, or index) and restarts cleanly on crash or monitor hotplug.

## 2. Cross-Platform `platform/` Layer
- `anpr_core/platform/__init__.py` (`get_platform_backend()`) lazy-imports `anpr_core/platform/macos.py` on `darwin` and `anpr_core/platform/linux.py` on `linux`. Linux-only modules (`sd_notify`, `xrandr`, DRM sysfs, systemd) are **never** imported on macOS.
- **macOS (`macos.py`)**: Uses OpenCV `CAP_AVFOUNDATION`, `system_profiler SPCameraDataType` (warns if index 0 is Continuity Camera / iPhone), `system_profiler SPDisplaysDataType`, clear TCC camera permission instructions, and `HardwareMocks` for relay/gate/watchdog.
- **Linux (`linux.py`)**: Uses `V4L2`, `xrandr` / `/sys/class/drm`, and `NOTIFY_SOCKET` (`sd_notify`).

## 3. Security & Privacy Defaults
- Both `api` (`127.0.0.1:8780`) and `display` (`127.0.0.1:8790`) bind to localhost by default.
- LAN exposure (`display.remote_enabled: true`) is opt-in and requires `display.remote_token` (`Bearer` header or `?token=...`).
- Remote displays never show defence plates unless `display.remote_allow_defence: true`.

## 4. Test Matrix (What Each Environment Proves)
| Environment | What It Proves | Limitations |
| :--- | :--- | :--- |
| **macOS (native)** | Engine, OCR, tracking, API, SSE display UI & all states, second-screen fullscreen, LAN phone display, `--simulate` | Cannot prove systemd, udev, xrandr/DRM, or 72h Linux soak |
| **Linux VM (ARM64/x86_64)** | systemd units, watchdog (`sd_notify`), `.deb` install/upgrade/uninstall, service ordering, udev rules, RTSP simulator | Cannot prove real HDMI/VGA EDID or physical camera hardware |
| **Xvfb / virtual outputs** | Kiosk placement and simulated hotplug logic | Cannot prove real monitor power-cycling or EDID-less VGA |
| **Real Linux hardware** | Boot-without-login, HDMI & EDID-less VGA, real hotplug, power-loss recovery, real USB/RTSP camera, GPU, 72h soak | Requires target hardware |
