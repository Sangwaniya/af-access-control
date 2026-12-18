# Phase 5 Packaging Spike & Decision

## Candidates Evaluated
For a multi-process 24/7 ANPR system (`anpr-engine`, `anpr-display`, `anpr-kiosk`, `anpr-ctl`) bundling `onnxruntime`, `opencv-python-headless`/`opencv-python`, `av` (FFmpeg), ONNX models (`~40 MB`), and offline UI assets:

| Criterion | PyInstaller (onefile/onedir) | Nuitka (standalone) | Briefcase (BeeWare) | **uv-managed venv + Native Installer (Recommended)** |
| :--- | :--- | :--- | :--- | :--- |
| **Bundle Size** | ~420–550 MB (duplicated per binary if 3 entrypoints) | ~380–480 MB | ~450 MB | **~320 MB shared runtime** across all 3 processes |
| **Cold Startup** | Slow in `onefile` (2–5s unpack); ~0.8s `onedir` | Fast (~0.4s) | ~0.8s | **~0.5s** (no archive unpack) |
| **AV False Positives** | High on Windows (`onefile` bootloader frequently flagged) | Medium | Low | **Low** (standard Python + signed native installer) |
| **Multi-Process Services** | Awkward (3 separate bundles or dispatcher flags) | Awkward | Poor (GUI-app oriented, weak systemd/WinSW support) | **Native** (`systemd` `.deb`, `launchd` `.pkg`, WinSW/Task Inno `.exe`) |
| **Code Signing / Notarization** | Complex (must sign nested `.so`/`.pyd`/`.dylib`) | Complex | Built-in for GUI only | **Standard** (`signtool.exe`, `codesign`/`notarytool`, `dpkg-sig`) |
| **ONNX Runtime + OpenCV** | Occasional missing hidden imports/DLLs | Long C compile times (15–30 min) | Manual hooks | **100% wheel fidelity** (zero C-recompilation risk) |

## Decision
Use a **shared isolated virtualenv (`uv` / `venv`, excluding dev/test dependencies) wrapped in native OS installers**:
- **Ubuntu/Debian LTS**: `.deb` (`deploy/deb/build_deb.py`) installing `/opt/anpr`, `/etc/anpr`, `/var/lib/anpr`, systemd units, and udev rules.
- **Windows 10/11 (x64)**: Inno Setup `.exe` (`deploy/windows/anpr.iss`) installing `%ProgramFiles%\ANPR` + `%ProgramData%\ANPR`, WinSW services / user-session scheduled task, and optional firewall rules.
- **macOS 12+ (arm64 / x86_64)**: `.pkg` (`deploy/macos/build_pkg.py`) installing `/Library/Application Support/ANPR` + `LaunchDaemon`/`LaunchAgent` plists (Developer ID signed & notarized for distribution; works unsigned locally).
- **Portable**: `.zip` / `.tar.gz` (`deploy/portable/build_portable.py`) with `SHA256SUMS.txt`, `sbom.spdx.json`, and `LICENSES.txt`.
