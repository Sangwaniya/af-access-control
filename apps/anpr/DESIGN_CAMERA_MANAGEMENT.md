# Camera Management & Multi-Camera Runtime Design

## 1. Goals & Compatibility
- Add full camera management (RTSP/RTSPS, ONVIF discovery, HTTP/HTTPS MJPEG, USB device, video file, plus opt-in generic FFmpeg URLs) and a dashboard UI (`/cameras`, Add Camera wizard, Test Connection diagnostics, Stream Quality Advisor, live preview + ROI editor, JSON import/export).
- **Zero regression**: Detection, OCR, tracking, display logic, `--source` CLI flag, and legacy single-camera `config.yaml` remain intact (single source migrates automatically into camera #1).

## 2. Architectural Decisions & Licenses
1. **ONVIF & WS-Discovery**: Implemented in **pure Python stdlib** (`anpr_core/onvif.py`: UDP multicast `239.255.255.250:3702` WS-Discovery + SOAP `GetProfiles`/`GetStreamUri` over HTTP/HTTPS with WS-UsernameToken/Digest). Avoids `zeep`/`onvif-zeep` dependency bloat and keeps the module 100% Apache-2.0/MIT-compatible and offline-clean.
2. **FFmpeg / PyAV / OpenCV Licenses**:
   - `opencv-python-headless` (`5.1.0.95`): **Apache-2.0**; bundled FFmpeg binaries are **LGPL-2.1+** (no `--enable-gpl` x264/x265 encoders).
   - `av` (`PyAV 19.1.0`): **BSD-3-Clause**; bundled `libav*` libraries (`libavutil 61`, `libavcodec 63`, `libavformat 63`) are **LGPL-2.1+** (note: if a user supplies a GPL system FFmpeg build, GPL terms apply to that external binary).
   - `fast-alpr`, `onnxruntime`, `pydantic`, `pyyaml`: **MIT**.
3. **Credential & Network Safety**:
   - Passwords are **write-only**: encrypted at rest using authenticated stream encryption (`ENCv1` via stdlib `hmac` + `hashlib.sha256` with a 256-bit key stored outside the SQLite `data/` directory, or OS keychain when configured).
   - Every URL rendered in UI, logs, API responses, audit log, and diagnostics bundles passes through `redact_url()`. Special characters (`@ : / # ?`) are percent-encoded with `urllib.parse.quote(safe="")`.
   - URL scheme allowlist: `rtsp`, `rtsps`, `http`, `https` (plus `OPENCV_FFMPEG_CAPTURE_OPTIONS="protocol_whitelist;file,rtsp,rtsps,rtp,udp,tcp,http,https,tls"` / PyAV `protocol_whitelist` when not local file). Blocks `file://`, `concat:`, `pipe:`, `data:`, loopback (`127.0.0.0/8`, `::1`), and link-local / cloud metadata (`169.254.0.0/16`, `fe80::/10`) unless `allow_private_ranges` is explicitly enabled by an admin.
4. **Multi-Camera Runtime**:
   - One supervised capture worker per enabled camera (`CameraManager` in `anpr_core/camera_manager.py`) feeding a shared, fairly scheduled inference pool (round-robin per camera with bounded queues and existing load shedding).
   - Per-camera isolated `camera_id` state: tracker, voter, adaptive state machine, and display routing.

## 3. Implementation Order
1. Stream source layer + capture worker (`anpr_core/sources.py`, `anpr_core/capture.py`)
2. SQLite `cameras` table + secret store + security/SSRF controls (`anpr_core/camera_store.py`)
3. REST API + OpenAPI spec (`anpr_core/camera_api.py`, `docs/openapi_cameras.yaml`)
4. Dashboard UI (`/cameras`, Add Camera wizard, Test Connection, Advisor, ROI preview)
5. ONVIF discovery + editable brand preset templates (`anpr_core/onvif.py`, `anpr_core/camera_presets.yaml`)
6. Multi-camera runtime + capacity benchmark (`anpr_core/camera_manager.py`, `tools/bench_capacity.py`)
7. Full tests, RTSP/ONVIF simulators, docs, and regression verification
