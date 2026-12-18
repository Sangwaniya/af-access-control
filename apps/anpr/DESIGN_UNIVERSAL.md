# Universal Cross-Platform ANPR Design (Windows 10/11, macOS 12+, Ubuntu/Debian LTS)

## 1. Current State Audit

### Already Cross-Platform
- **Core Pipeline (`anpr_core/`)**: Detection (`models.py`), preprocessing (`preprocess.py`), tracking (`tracker.py`), Indian & defence plate validation (`validator.py`), temporal voting (`voter.py`), adaptive motion/pre-roll (`adaptive.py`, `motion.py`, `preroll.py`), and bike/two-row coverage (`coverage_detect.py`, `two_row_reader.py`, `plate_conditions.py`).
- **Concurrency & Storage**: Threaded pipeline supervisor with bounded queues (`supervisor.py`), SQLite WAL + JSONL rotation + webhook spool + MQTT sinks (`sinks.py`).
- **Display & UI**: Local HTTP/SSE/MJPEG server (`display_server.py`), offline static HTML/CSS/JS + OFL fonts (`anpr_core/static/`), theme tokens (`theme/tokens.json`), and asset provenance verification (`assets_verify.py`).
- **Config & Models**: Pydantic v2 config (`config.py`) and ONNX Runtime CPU inference.

### Currently OS-Specific
- **Platform Layer (`anpr_core/platform/`)**: Only `linux.py` (`V4L2`, `xrandr`/DRM, `sd_notify`) and `macos.py` (`AVFoundation`, `system_profiler`, browser launch). Missing `windows.py` and `mock.py`.
- **CLI (`anpr_ctl.py`)**: Direct `sys.platform != "linux"` checks in `_cmd_systemd_action` and `_cmd_logs`, direct `os.chmod(..., 0o600)`, and hardcoded `/etc/anpr/auth.json`.
- **Kiosk (`anpr_core/kiosk.py`)**: Linux-only `xrandr` + non-snap Chromium launcher.
- **Paths & Defaults (`anpr_core/config.py`)**: Relative defaults (`data/...`) instead of OS-standard system paths (`/etc/anpr`, `/Library/Application Support/ANPR`, `%ProgramData%\ANPR`).
- **Packaging (`deploy/`)**: `.deb` + `systemd` for Linux and `ANPR.app` for macOS; no Windows `.msi`/Inno installer, no macOS `.pkg` notarized flow, and no unified multi-OS CI matrix.

## 2. Target Architecture
- All OS-specific logic (paths, service lifecycle, logs, camera enumeration/open, display/kiosk placement, sleep inhibition, file ACLs, firewall rules) lives exclusively in `anpr_core/platform/{base.py, linux.py, windows.py, macos.py, mock.py}`.
- OS-specific modules are imported lazily inside the active backend only on that OS.
- Automated AST/source lint test (`tests/test_platform_isolation.py`) forbids `sys.platform`, `os.name`, and OS-only stdlib imports (`fcntl`, `pwd`, `grp`, `winreg`, `msvcrt`) outside `anpr_core/platform/`.
- Detection, OCR, tracking, validation, voting, and UI behaviour remain **unchanged** (verified against `tests/golden_baseline/single_row_baseline.json`).

## 3. Phased Rollout
1. **Phase 1**: Design doc, expanded `PlatformServices` protocol, `windows.py` + `mock.py` backends, `anpr_ctl.py` platform cleanup, isolation lint test, and golden baseline verification.
2. **Phase 2**: Universal `anpr-ctl`, OS-aware path defaults, UTF-8/file-locking hardening, and `inference.provider` parity gate.
3. **Phase 3**: Service backends (`systemd`, Windows Service/User-Session Task, `launchd` LaunchDaemon/LaunchAgent) + sleep/power inhibition.
4. **Phase 4**: Cross-OS kiosk & second-monitor handling (`xrandr`/udev, Win32/Edge/Chrome, CoreGraphics/Chrome/Safari).
5. **Phase 5**: Packaging spike (Briefcase vs PyInstaller vs Nuitka vs uv venv), then `.deb`, `.pkg`, and `.msi`/Inno installers + browser first-run wizard.
6. **Phase 6**: Multi-OS CI matrix, parity/fault reports, Support Matrix, and per-OS README.
