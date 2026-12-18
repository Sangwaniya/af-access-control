# ANPR — Production Plug-in Automatic Number Plate Recognition

An offline-capable, unattended ANPR service in Python 3.10+ built on **ONNX Runtime** (`fast-alpr` YOLOv9-tiny plate detector + `fast-plate-ocr` `cct-s-v2-global-model`), **OpenCV**, **Pydantic**, and **SQLite WAL**. No Ultralytics / AGPL dependencies.

> **Privacy & Legal Notice**: Vehicle registration numbers and captured frames constitute personal data in many jurisdictions (e.g., India's DPDP Act, GDPR). Only deploy on cameras where you have explicit authorization, a documented lawful basis, visible signage where required, and minimal retention (`retention_days` / salted `hash_plates` mode).

---

## 1. Installation

### Prerequisites
- Python **3.10+** (tested on 3.12)
- FFmpeg / V4L2 camera drivers (for RTSP / USB cameras on Linux)

### Create Virtual Environment & Install
```bash
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt
```

**Hardware acceleration (optional):**
- **NVIDIA CUDA**: replace `onnxruntime` with `onnxruntime-gpu` (matching your CUDA/cuDNN version).
- **Intel OpenVINO**: install `onnxruntime-openvino`.
- **`--show` GUI window on Linux**: `requirements.txt` pins `opencv-python-headless` for server/container deployments. If `cv2.imshow` reports no GUI support on desktop Linux, install `opencv-python` (matching version) instead of `opencv-python-headless` in your desktop environment.

### Pre-fetch Models for Offline Operation
```bash
python anpr.py --config config.yaml --download-models
```
This downloads `yolo-v9-t-384-license-plate-end2end` and `cct-s-v2-global-model` (+ config YAML) into `models.cache_dir` (default `./models_cache`). At runtime, `allow_download_on_start: false` guarantees **zero external network calls**.

---

## 2. Configuration & Precedence

Precedence order (highest to lowest):
1. **CLI flags** (`--source`, `--camera-id`, `--device`, `--country`, `--min-confidence`, etc.)
2. **Environment variables**:
   - Flat aliases: `ANPR_SOURCE`, `ANPR_CAMERA_ID`, `ANPR_COUNTRY`, `ANPR_DEVICE`, `ANPR_MODEL_CACHE_DIR`, `ANPR_OUTPUT_DIR`, `ANPR_WEBHOOK_URL`, `ANPR_WEBHOOK_AUTH_HEADER`, `ANPR_WEBHOOK_HMAC_SECRET`, `ANPR_MQTT_HOST`, `ANPR_MQTT_USERNAME`, `ANPR_MQTT_PASSWORD`, `ANPR_HASH_PLATES`, `ANPR_HASH_SALT`, `ANPR_LOG_LEVEL`
   - Nested overrides: `ANPR__SECTION__KEY` (e.g., `ANPR__VOTER__MIN_VOTES=4`, `ANPR__SINKS__WEBHOOK__ENABLED=true`)
   - Config path override: `ANPR_CONFIG=/etc/anpr/config.yaml`
3. **YAML config** (`--config config.yaml`)
4. **Pydantic defaults**

Configuration is validated at startup; invalid types, unknown keys, missing conditional fields (e.g. `hash_plates: true` without `hash_salt`), or malformed regexes fail fast with exit code `2`.

---

## 3. Running & Testing

### Live Webcam (Visual Verification First)
```bash
python anpr.py --source 0 --config config.yaml --show
```
Controls in the `--show` window:
- `q` or `Esc`: graceful shutdown (flushes tracks & sinks)
- `p`: pause / resume frame capture and inference
- `s`: save an immediate manual snapshot to `<output_dir>/snapshots/`

**Webcam test method (printed plate or phone screen):**
- Print a high-contrast Indian plate (e.g., `MH12AB1234` in black uppercase font on white paper) or display it full-screen on a phone.
- Hold it steady 30–60 cm from the webcam so the plate spans at least ~120 px horizontally.
- **Known limits of phone-screen tests**: screen PWM flicker, glossy reflections/glare from room lights, low webcam resolution (480p/720p), or motion blur when moving the hand too fast can lower OCR confidence or cause character swaps (`8`/`B`, `0`/`O`). Angle the screen slightly away from overhead lights to avoid specular glare.
- Note: if `tracker.static_plate_check_enabled` is `true`, holding a printed plate completely stationary longer than `static_duration_sec` will flag it (`static_plate: true`). Leave `static_plate_check_enabled: false` while testing stationary props.

### RTSP Stream or Video File (Headless)
```bash
# Inject RTSP credentials via env var so secrets never appear in config.yaml or ps history
export ANPR_SOURCE="rtsp://user:pass@192.0.2.10:554/Streaming/Channels/101"
python anpr.py --config config.yaml
```
```bash
# Run on a local video file (set ANPR__CAMERA__FILE_REALTIME_PACING=true to replay at video FPS instead of dropping rapid reads)
python anpr.py --source sample.mp4 --config config.yaml
```

### Self-Test, Benchmark, and Evaluation
```bash
# Verify config, local models, synthetic inference, camera open, and sink writability
python anpr.py --config config.yaml --source 0 --self-test

# Benchmark per-stage FPS and p50/p95 latencies (uses synthetic plate frame or --source)
python anpr.py --config config.yaml --bench --bench-frames 100

# Evaluate labelled images (filename = ground-truth plate, e.g., MH12AB1234.jpg or MH12AB1234__rain.png)
python anpr.py --config config.yaml --eval ./eval_images
# Add --eval-cropped if eval_images are pre-cropped plates rather than full vehicle scenes
```

### Unit & Integration Tests, Lint, Type Check
```bash
pip install -r requirements-dev.txt
pytest
ruff check .
mypy
```

---

## 4. Deployment

### Systemd Service (Linux)
1. Create service user and directories:
   ```bash
   sudo useradd --system --no-create-home --shell /usr/sbin/nologin anpr
   sudo mkdir -p /opt/anpr /etc/anpr /var/lib/anpr /var/log/anpr
   sudo chown -R anpr:anpr /var/lib/anpr /var/log/anpr
   ```
2. Copy code into `/opt/anpr`, install `.venv`, pre-fetch models (`--download-models --model-cache-dir /var/lib/anpr/models`), copy `config.yaml` to `/etc/anpr/config.yaml`, and place secrets in `/etc/anpr/anpr.env` (`chmod 600`):
   ```ini
   ANPR_SOURCE=rtsp://user:password@camera-host:554/stream1
   ANPR_OUTPUT_DIR=/var/lib/anpr
   ANPR_MODEL_CACHE_DIR=/var/lib/anpr/models
   ANPR_HASH_SALT=replace-with-random-32-char-secret
   ```
3. Install and enable unit:
   ```bash
   sudo cp deploy/anpr.service /etc/systemd/system/anpr.service
   sudo systemctl daemon-reload
   sudo systemctl enable --now anpr.service
   sudo journalctl -u anpr -f
   ```

### Docker
```bash
docker build -t anpr-service:latest .
docker run --rm -d \
  --name anpr \
  -e ANPR_SOURCE="rtsp://user:pass@camera:554/stream1" \
  -v $(pwd)/models_cache:/app/models_cache:ro \
  -v $(pwd)/data:/app/data \
  anpr-service:latest
```
If baking models into the image instead of mounting `models_cache`, uncomment the `--download-models` line in `Dockerfile`.

### Health Monitoring
- Atomic health file written to `<output_dir>/health.json` (`healthy`, `degraded`, `unhealthy`, `stopped`).
- Optional HTTP endpoint (`supervisor.http_health_enabled: true`): `GET http://127.0.0.1:8080/health` returns `200` when `healthy`/`degraded` and `503` when `unhealthy`.

---

## 5. Camera Placement Guidance

Proper optics improve recognition far more than post-processing:
- **Plate pixel width**: Aim for **>= 120 px** plate width across the capture zone (160–240 px is ideal for dirty or two-line plates). On a 1080p stream (`1920 px` wide), keep lane field-of-view around `3.5–5 m` wide at the trigger line.
- **Shutter speed**: Use manual exposure / fast shutter (`1/1000 s` or faster for moving traffic up to 50 km/h; `1/500 s` minimum for gate/barrier speeds) to eliminate motion blur.
- **Night / IR illumination**: Dedicated 850nm IR illuminator aligned near the lens axis paired with an IR-cut / monochrome night profile prevents headlight bloom and retroreflective HSRP washout. Avoid over-exposing white HSRP plates; tune camera WDR/BLC or cap max gain/exposure so characters don't clip to solid white.
- **Mounting angle**: Keep horizontal yaw and vertical pitch between **15° and 30°** relative to the plate normal. Angles steeper than ~35–40° shrink horizontal character spacing and degrade global OCR accuracy.

---

## 6. Tuning Guide

| Parameter | Default | Effect & When to Tune |
| :--- | :---: | :--- |
| `models.detector_conf_thresh` | `0.40` | Lower (`0.25–0.35`) if distant/occluded plates are missed; raise (`0.50+`) if vehicle decals/grilles trigger false detections. |
| `pipeline.target_fps` | `15.0` | Set to `8–12` on weak CPUs/SBCs; `15–25` for fast highway traffic. |
| `pipeline.max_latency_ms` | `250.0` | Adaptive frame-skipping engages when EMA frame latency exceeds this value. |
| `pipeline.min_plate_width_px` | `60` | Raise to `100–120` in fixed-lane deployments to reject background plates in adjacent lanes. |
| `pipeline.min_laplacian_var` | `35.0` | Sharpness gate. Raise (`60–100`) if blurred reads slip through; lower (`15–25`) for soft/low-contrast analog-style streams. |
| `pipeline.top_k_crops` | `5` | Number of sharpest crops retained per track for OCR and artifact saving. |
| `pipeline.two_line_max_aspect_ratio` | `2.2` | Aspect ratio (`w/h`) below which two-line splitting runs (Indian motorcycles/autos). |
| `tracker.iou_threshold` | `0.25` | Lower (`0.15`) for fast vehicles or lower `target_fps`; centroid fallback handles remaining gaps. |
| `tracker.max_missed_frames` | `10` | Frames a plate can disappear (brief occlusion) before flushing and expiring its track. |
| `voter.min_votes` | `3` | Increase (`4–6`) at slow gates for higher precision; decrease (`2`) for fast single-pass lanes. |
| `voter.min_avg_confidence` | `0.75` | Minimum average character probability (`0..1`). Raise (`0.82+`) for automated barrier opening; lower (`0.65`) for audit logging with `low_confidence_policy: emit_flagged`. |
| `voter.min_char_consensus` | `0.55` | Minimum vote weight share per character slot across frames. Prevents emitting tied ambiguities. |
| `voter.cooldown_seconds` | `60.0` | Deduplication window per `(camera_id, plate)`. Increase at long-dwell parking stalls; decrease (`10–20s`) at busy multi-pass weighbridges. |
| `storage.retention_days` | `30` | Age limit for crops, snapshots, rotated JSONLs, and SQLite rows. |
| `storage.min_free_disk_mb` | `500.0` | Stops saving JPEGs if free disk drops below threshold (JSONL/SQLite logging continues). |

---

## Adaptive mode

Set `power_mode: "adaptive"` (or pass `--power-mode adaptive` / `ANPR_POWER_MODE=adaptive`) to keep the camera connection alive 24/7 while running heavy detection, OCR, and tracking only when vehicles are present. `power_mode: "always_on"` remains the default.

### State Lifecycle & Pre-Roll Replay
1. **`IDLE`**: Watches at `adaptive.idle_fps` (`6.0`) inside `roi_polygon` minus `ignore_polygons` on ~320 px grayscale frames (`MOG2` with shadow exclusion or `frame_diff`). Runs an immediate startup probe + periodic full-detector probe (`probe_interval_sec: 30.0`) to catch already-parked vehicles. Any motion-gate exception **fails open** into `ACTIVE`.
2. **`WAKING`**: Confirms motion over `wake_confirm_frames` (`2`) to filter glitches, optionally validates with a lightweight second-gate ONNX detector (`adaptive.second_gate.enabled`), warms up OCR if unloaded, and transitions to `ACTIVE`.
3. **`ACTIVE`**: Replays the RAM `PreRollBuffer` (`pre_roll_sec: 2.0`, capped by `max_buffer_mb: 64.0`) chronologically without adaptive frame skipping so the very first frames of `60+ km/h` vehicles reach OCR. Crops detection input to the lane ROI (`active_crop_to_roi: true`) and lowers detector cadence to `active_steady_fps` (`4.0`) when existing tracks have already stabilized with no new motion outside their boxes.
4. **`COOLDOWN`**: Remains `ACTIVE` for `hangover_sec` (`5.0`) after the last track disappears to catch trailing vehicles, using hysteresis (`cooldown_hysteresis_ratio * min_motion_area_pct`) to prevent flapping in dense traffic.

### Tuning Thresholds, ROI, and Ignore-Regions
- **Normalized coordinates (`[0.0 .. 1.0]`)**: Both `roi_polygon` and `ignore_polygons` use `(x, y)` coordinates normalized to frame width/height so masks work identically across sub-streams (`360p`), main streams (`1080p`), and mid-run resolution changes:
  ```yaml
  power_mode: "adaptive"
  adaptive:
    roi_polygon: [[0.10, 0.25], [0.90, 0.25], [0.95, 0.95], [0.05, 0.95]]
    ignore_polygons:
      - [[0.00, 0.00], [0.35, 0.00], [0.35, 0.15], [0.00, 0.15]]  # Camera OSD clock
      - [[0.75, 0.10], [1.00, 0.10], [1.00, 0.45], [0.75, 0.45]]  # Swaying tree canopy
  ```
- **`adaptive.idle_fps`** (`6.0`): Keep between `5.0–8.0` for gate/street cameras so `pre_roll_sec` captures sharp pre-wake frames of fast vehicles.
- **`adaptive.min_motion_area_pct`** (`1.5`): Percentage of active ROI pixels that must move. Lower (`0.6–1.0%`) for distant lanes or motorcycles; raise (`2.5–4.0%`) in heavy rain/snow.
- **`adaptive.wake_confirm_frames`** (`2`): Increase (`3–4`) to ignore lightning/bird glitches; keep `1–2` at short capture zones where `60+ km/h` cars cross rapidly.
- **`adaptive.hangover_sec`** (`5.0`) & **`cooldown_hysteresis_ratio`** (`0.7`): Increase `hangover_sec` (`8–12 s`) for queued barrier lanes; keep hysteresis `< 1.0` so continuous traffic stays `ACTIVE`.
- **`adaptive.global_luma_jump_thresh`** (`18.0`) & **`global_suppress_sec`** (`1.0`): Suppresses false triggers for 1 s on sudden IR-cut filter switches, auto-exposure jumps, and full-frame flashes while rapidly adapting the background model.
- **`adaptive.probe_interval_sec`** (`30.0`): Catches vehicles that crept in slowly or were parked before startup.
- **`adaptive.idle_unload_minutes`** (`0.0`): Set `> 0` (e.g. `10.0`) on tight-RAM devices to release the OCR ONNX session during long idle windows (`~42 ms` reload+warmup on wake on this machine).

### Decode-Cost Reduction & Measured Benchmark Report
Measured on Apple Silicon (`CPUExecutionProvider`, 10 s 1080p @ 30 FPS H.264 / 360p @ 15 FPS H.264 + `anpr.py --bench-adaptive`):

| Stage / Option | Measured CPU | RSS (MB) | Notes |
| :--- | ---: | ---: | :--- |
| Decode: Baseline `cv2` 1080p full read | `1.157 s` / 10 s clip | `123.0` | Decodes all 300 frames |
| Decode: `cv2.grab()` + 6 FPS `retrieve()` | `0.894 s` (-22.7%) | `138.1` | FFmpeg still decodes H.264 P/B inside `grab()` |
| Decode: Option B PyAV `skip_frame=NONKEY` | `0.461 s` (-60.2%) | `80.8` | Decodes I-frames only (10 frames/10 s) |
| Decode: Option A `360p` sub-stream + PyAV main pkt drain | `0.122 s` (-89.4%) | `80.4` | Zero join delay + full `idle_fps` motion |
| Pipeline: `always_on` empty scene | `57.79 ms` CPU/frame | `93.1` | Full detector every frame (`15 FPS`) |
| Pipeline: `adaptive_IDLE` (`MOG2` + pre-roll) | `0.95 ms` CPU/frame | `96.8` | **99.3% IDLE inference CPU saving** (paced `6` vs `15` FPS) |
| Pipeline: `adaptive_ACTIVE` (det + OCR) | `107.80 ms` CPU/frame | `121.0` | Full recognition on plate frames |
| OCR wake latency (`warm` vs `after_unload`) | `16.85 ms` vs `42.26 ms` | — | Only ~25 ms added when OCR unloaded in long IDLE |

**Chosen default (`idle_decode_mode: auto`)**: Uses **Option A (`substream`)** automatically when `camera.substream_source` is configured (`-89.4%` decode CPU, zero missed fast vehicles), and `skip_infer` (or `hwaccel` where supported) for single-stream setups rather than `keyframe_only` so `60+ km/h` cars between I-frames are never missed. Opt into `keyframe_only` only when camera `GOP <= 1 s`.

### External Triggers & Config Hot-Reload
- **HTTP**: With `supervisor.http_health_enabled: true` and `adaptive.triggers.http_enabled: true`, `POST http://127.0.0.1:8080/trigger` with `{"reason": "radar", "hold_sec": 5.0}` wakes immediately into `ACTIVE` and replays pre-roll.
- **MQTT / GPIO / GUI**: Configure `adaptive.triggers.mqtt_enabled`, `adaptive.triggers.gpio_trigger_file`, or press `w` in `--show` mode.
- **Hot-reload**: Send `SIGHUP` on Linux/macOS to reload `config.yaml` thresholds, ROI, and ignore-regions live without disconnecting the stream.

### Adaptive Mode Limitations
- `idle_decode_mode: keyframe_only` depends on camera keyframe spacing (`GOP`); a long `GOP` (>1–2 s) can delay or miss motion triggers for fast vehicles between I-frames unless paired with an external radar/loop trigger.
- `PreRollBuffer` with `preroll_compression: none` is bounded by `max_buffer_mb`: at 1080p raw BGR (~6.2 MB/frame), `64 MB` holds ~10 full-resolution frames (~1.6 s at 6 FPS); increase `max_buffer_mb` or set `preroll_compression: jpeg` if longer full-res pre-rolls are needed on 1080p/4K streams.
- Option A (`substream`) keeps two stream handles open; if the camera's sub-stream drops out-of-sync with the main stream, `CaptureThread` falls back to reading the main stream until reconnect.
- Moving headlight beams sweeping across dry asphalt at night may still enter `WAKING` (counted as a `false_wake` if no vehicle/plate follows), unless `second_gate.enabled: true` filters them or `roi_polygon` excludes distant glare zones.

---

## 7. Fine-Tuning `fast-plate-ocr` on Indian Plate Datasets

The bundled `cct-s-v2-global-model` is a general multi-country model. To boost accuracy on regional Indian fonts, curved bumpers, and two-line HSRP plates, fine-tune with `fast-plate-ocr`:

1. **Prepare dataset**: Collect cropped plate images (`crops/*.png`) and a CSV (`labels.csv` with `image_path,plate_text`), normalized uppercase without spaces (`MH12AB1234`). Split into `train.csv` and `val.csv` by vehicle/session (never leak adjacent frames from the same track across splits).
2. **Train / fine-tune**: Install training extras (`pip install "fast-plate-ocr[train]"`), generate/adjust a `plate_config.yaml` (`max_plate_slots: 11`, `alphabet: "0123456789ABCDEFGHIJKLMNOPQRSTUVWXYZ_"`, `pad_char: "_"`), and fine-tune starting from the pretrained `cct-s-v2-global` weights using `fast-plate-ocr train` (see `fast-plate-ocr` CLI `--help`).
3. **Export to ONNX**: Export the best checkpoint via `fast-plate-ocr export` to produce `custom_in_ocr.onnx` alongside `custom_plate_config.yaml`.
4. **Plug into this tool** (zero code changes):
   ```yaml
   models:
     ocr_model_path: "/opt/anpr/custom_models/custom_in_ocr.onnx"
     ocr_config_path: "/opt/anpr/custom_models/custom_plate_config.yaml"
   ```
   (Similarly, a custom fine-tuned YOLOv9 ONNX detector can be plugged in via `models.detector_model_path`.)

---

## 8. Privacy & Data Governance

- **Minimal retention**: Set `storage.retention_days` to the shortest operationally required period (e.g., `7` or `30` days), or set `storage.save_snapshots: false` / `storage.save_crops: false` if images aren't needed.
- **Pseudonymized analytics mode**: Set `privacy.hash_plates: true` and supply `ANPR_HASH_SALT` (at least 8 high-entropy characters) to replace `plate` with a keyed `sha256:<hmac>` digest and redact `raw_text`. Enable `privacy.redact_images_when_hashed: true` to also disable crop/snapshot writes.
- **Credential safety**: Never commit `ANPR_SOURCE` passwords, webhook tokens, or `ANPR_HASH_SALT` to `config.yaml` or git. The logger masks URL credentials, Bearer headers, and configured secrets automatically.

---

## 9. Known Limitations & Honest Expected Accuracy

- **No ANPR system achieves 100% accuracy.** Under good conditions (daylight or proper IR illumination, >= 120 px plate width, clean HSRP plates within 15–30° angle, multi-frame temporal voting), expect roughly **90–96% exact plate match** with the default global OCR model, and higher only after fine-tuning on local site data with strict confidence thresholds (at the cost of rejecting borderline reads as `low_confidence`).
- **11-character Indian plates (`SS NN XXX NNNN`)**: The default `cct-s-v2-global-model` uses `max_plate_slots: 10`, so 11-character three-letter-series plates (e.g. `UP16ABC1234`) cannot be represented completely by that pretrained model without fine-tuning a custom OCR model with `max_plate_slots: 11` (Section 7).
- **Degraded scenarios**: Severe motion blur, heavy rain/mud occlusion, damaged/hand-painted non-standard lettering, extreme yaw (>40°), intense headlight bloom at night, and crowded multi-line ornamental bumper stickers can drop single-frame read accuracy substantially.
- **Two-line plates**: Energy-valley splitting handles standard stacked two-line plates well when >= 36 px tall, but heavily skewed (perspective-tilted) two-line plates where top and bottom lines overlap horizontally in Y-projection can still mis-split.
- **Anti-spoofing boundary**: The optional `static_plate_check` flags stationary plates (posters, parked cars, screen holds), which also triggers on a real car stopped longer than `static_duration_sec`. Tune or keep `static_action: "flag"` at toll/gate lanes where vehicles queue.

## macOS Development & Second-Display Testing

### Quick Start (`make dev-setup`)
```bash
make dev-setup
```
This creates `.venv`, installs pinned dependencies (`onnxruntime` CPU by default on macOS arm64/x86_64), pre-downloads models, and runs `--self-test`.

### Running Dev Mode (`--dev`) & Display Simulation (`--simulate`)
- **Live webcam + API + Display UI:**
  ```bash
  .venv/bin/python anpr.py --dev --source 0 --config config.yaml
  ```
- **Second monitor fullscreen on macOS:**
  ```bash
  .venv/bin/python anpr_ctl.py display list
  .venv/bin/python anpr.py --dev --dev-fullscreen --screen 1 --config config.yaml
  ```
- **Simulated vehicle events (no camera needed):**
  ```bash
  .venv/bin/python anpr.py --simulate --config config.yaml
  ```
- **Local RTSP simulator (requires `brew install ffmpeg mediamtx`):**
  ```bash
  .venv/bin/python anpr.py --sim-rtsp --source 0
  ```

### macOS Troubleshooting
- **Camera permission denied:** Go to **System Settings → Privacy & Security → Camera** and enable access for Terminal / iTerm / VS Code.
- **Continuity Camera warning on index 0:** Run `.venv/bin/python anpr_ctl.py camera list` to find the built-in/USB camera index and pass `--source <index>`.
- **ONNX Runtime on macOS:** Runs on `CPUExecutionProvider` by default; `CoreML` is only used if explicitly enabled and verified against CPU outputs.

### Phone / LAN Display Setup
1. Set `display.remote_enabled: true` and `display.remote_token: "<strong-random-token>"` in [config.yaml](file:///Users/nikhilmahla/Desktop/anpr/config.yaml).
2. Print the phone URL: `.venv/bin/python anpr_ctl.py display url --config config.yaml`.
3. Open that URL on a phone/tablet on the same Wi-Fi network (ensure macOS/Linux firewall allows TCP port `8790`).

## Linux Production Install, Kiosk, & Hardware Checklist

### Install via `.deb` or `install.sh` (Ubuntu 24.04 LTS / Debian 12)
```bash
make deb
sudo dpkg -i dist/anpr_1.0.0_amd64.deb
sudo anpr-ctl wizard --config /etc/anpr/config.yaml
sudo anpr-ctl start
```
*(Fallback without `.deb`: `sudo bash deploy/install.sh install`.)*

### Second Monitor & Kiosk Notes (X11 vs Wayland)
- Uses a minimal **X11** kiosk session (`xrandr` + `xset` + `anpr_core/kiosk.py`) for deterministic `--window-position` placement, EDID-less VGA modeline injection (`1024x768_60.00`), and DPMS blanking control.
- **Browser packaging:** Install native `.deb` Chromium or Google Chrome (`apt`), **not** Snap Chromium (Snap confinement breaks unattended `systemd` kiosk launches).
- **Commands:** `anpr-ctl display list`, `anpr-ctl display set HDMI-1 --resolution 1920x1080 --position extend`, `anpr-ctl display test HDMI-1`.

### Real Linux Hardware Acceptance Checklist
- [ ] Cold boot into `anpr-engine`, `anpr-display`, and auto-login `anpr-kiosk` without manual login.
- [ ] Verify HDMI and VGA second-display output (`1024×768` and `1920×1080`), including EDID-less VGA fallback.
- [ ] Unplug and replug monitor cable / power-cycle monitor; confirm `anpr-kiosk` recovers automatically while `anpr-engine` stays running.
- [ ] Simulate power cut; verify SQLite WAL DB integrity and service auto-recovery.
- [ ] Verify real USB/RTSP camera feed, GPU provider (`CUDAExecutionProvider`), and 72-hour soak stability.

### Security Checklist
- Engine API and Display Server bind to `127.0.0.1` by default; enable `display.remote_enabled: true` only with a strong `display.remote_token`.
- No default admin password: run `sudo anpr-ctl wizard` on first install to set a salted PBKDF2-SHA256 admin password (`0600`).
- `anpr-ctl export-diagnostics` masks secrets and excludes plate numbers/images unless `--include-plates` is explicitly passed.

### Test Matrix (Honest Coverage)
- **macOS (native):** Engine, OCR, tracking, API, SSE display UI (`1024×768` & `4K`), second-screen fullscreen, phone LAN display, `--simulate`, and `ANPR.app`.
- **Linux VM (Multipass/UTM):** `systemd` units, `sd_notify` watchdog, `.deb` install/upgrade/uninstall, service ordering, `udev` rules, RTSP simulator.
- **Xvfb / virtual outputs:** Kiosk placement and simulated hotplug logic only.
- **Real Linux hardware:** Boot-without-login, HDMI/VGA + EDID-less VGA, real hotplug, power-loss recovery, real camera, GPU, and 72-hour soak.

## Bike, Two-Row, & Multi-Condition Plate Coverage (`plate_coverage`)

### Rollout (`off` → `shadow` → `on`)
1. `plate_coverage.mode: "off"` (default): single-row car pipeline runs untouched with zero overhead.
2. `plate_coverage.mode: "shadow"`: runs `COVERAGE_SHADOW` / `COVERAGE_TWO_ROW_SHADOW` logging on detector misses and two-row crops without altering output events.
3. `plate_coverage.mode: "on"`: enables two-stage bike/small-plate zoom recovery (`anpr_core/coverage_detect.py`), two-row rectification/splitting/dual-OCR (`anpr_core/two_row_reader.py`), and condition profiles (`anpr_core/plate_conditions.py`).

### Adding State Codes or Tuning
- Edit [indian_states.yaml](file:///Users/nikhilmahla/Desktop/anpr/anpr_core/indian_states.yaml) to add or adjust Indian state/UT codes (includes both `TS` and `TG`).
- Run failure diagnosis on any sample folder: `.venv/bin/python anpr_ctl.py diagnose <folder>` (writes `diagnosis.csv` + `diagnosis.html`).
- Evaluate baseline vs coverage: `.venv/bin/python tools/eval_coverage.py <folder>`.
- Generate synthetic two-row training data: `.venv/bin/python tools/generate_two_row_plates.py --count 2000`.
- Export reviewed hard cases: `.venv/bin/python tools/label_hard_cases.py --review-dir data/coverage_review`.

## White-Label & IAF Station Theming (`theme: default | iaf`)

> **Authorization Notice:** Official IAF insignia and station crests in `/branding/` must only be supplied and displayed with authorization from the unit. Missing insignia files render as neutral labelled placeholders ([ASSETS_MANIFEST.md](file:///Users/nikhilmahla/Desktop/anpr/ASSETS_MANIFEST.md)).

### Switching Themes (No Code Changes)
- Set `display.theme: "iaf"` in [config.yaml](file:///Users/nikhilmahla/Desktop/anpr/config.yaml) to enable the Air Force Station Sulur theme, or set `display.theme: "default"` to revert to the neutral white-label theme.
- Control motion with `ui.motion: "cinematic" | "balanced" | "minimal" | "off"` (plus `max_3d_fps`, `max_dpr`, `fps_downgrade_threshold`) in [config.yaml](file:///Users/nikhilmahla/Desktop/anpr/config.yaml). The 3D governor (`anpr_core/static/scene3d.js` + MIT `three.min.js`) automatically steps down `cinematic -> balanced -> minimal -> off` if FPS drops below 24 for 5s or WebGL/reduced-motion requires it.
- See [docs/ui-redesign.md](file:///Users/nikhilmahla/Desktop/anpr/docs/ui-redesign.md) for the UI audit, 6-destination Information Architecture, feature-parity matrix, and 3D model/license inventory.

### Customizing Logos, Station Name, Colors, & Fonts
1. **Station, Gate, & Motto:** Edit [branding.yaml](file:///Users/nikhilmahla/Desktop/anpr/branding.yaml) (`station_name`, `unit_name`, `gate_name`, `motto_enabled`, `motto_text`, `banner_text`).
2. **Official vs Dev-Only Assets:**
   - Place unit-authorized files in `branding/official/` (`iaf_crest`, `iaf_roundel`, `iaf_ensign`, `iaf_wordmark`, `station_crest`), update `assets.lock.json` (`official: true`, `approved_by`), and point [branding.yaml](file:///Users/nikhilmahla/Desktop/anpr/branding.yaml) to them.
   - Development stop-gaps in `branding/dev-only/` (`official: false`) automatically display a `DEV ASSET` corner tag.
   - Verify provenance, hashes, SVG safety, and aspect ratios with `.venv/bin/python anpr_ctl.py assets verify` (pass `--allow-dev-assets` in dev; production builds with `branding.require_official: true` fail if any dev-only asset is referenced).
3. **Colors & Fonts:** Palette tokens live in [theme/tokens.json](file:///Users/nikhilmahla/Desktop/anpr/theme/tokens.json) and CSS variables under `[data-theme="iaf"]` in [themes.css](file:///Users/nikhilmahla/Desktop/anpr/anpr_core/static/themes.css); all bundled fonts in `anpr_core/static/fonts/` are SIL OFL 1.1 offline fonts.

## Universal Cross-OS Install & Operations (Linux, Windows, macOS)
See [SUPPORT_MATRIX.md](file:///Users/nikhilmahla/Desktop/anpr/SUPPORT_MATRIX.md) for OS tiers and feature parity, and [PACKAGING_SPIKE.md](file:///Users/nikhilmahla/Desktop/anpr/docs/PACKAGING_SPIKE.md) for installer architecture.
- **Unified Service CLI:** `anpr-ctl service install|uninstall|start|stop|restart|status` and `anpr-ctl logs` work across `systemd` (Linux), `launchd` (macOS), and WinSW/Scheduled Tasks (Windows).
- **Web First-Run Wizard:** Open `http://127.0.0.1:8790/wizard` on any OS to inspect cameras, displays, and paths, then run `anpr-ctl wizard` to set the initial admin password.
- **Unattended Boot Notes:**
  - **Linux:** Enable auto-login X11 kiosk session (`anpr-kiosk.service`).
  - **Windows:** Use `engine.run_mode: user-session` for USB cameras (or `service` for RTSP), configure active hours / disable auto-reboot for Windows Update, and enable AutoAdminLogon if using kiosk display.
  - **macOS:** Keep FileVault off (or use `fdesetup authrestart`) and enable user auto-login when using `LaunchAgent` for webcam TCC permissions and second-display kiosk.

## Connecting Cameras (`/cameras-ui` & Multi-Camera Runtime)
See [DESIGN_CAMERA_MANAGEMENT.md](file:///Users/nikhilmahla/Desktop/anpr/DESIGN_CAMERA_MANAGEMENT.md), [openapi_cameras.yaml](file:///Users/nikhilmahla/Desktop/anpr/docs/openapi_cameras.yaml), [camera_presets.yaml](file:///Users/nikhilmahla/Desktop/anpr/anpr_core/camera_presets.yaml), and [LICENSES_CAMERA.md](file:///Users/nikhilmahla/Desktop/anpr/LICENSES_CAMERA.md).
- **Recommended Camera Settings:** H.264 CBR, 15 FPS, 1-2s I-frame/keyframe interval, 1280x720 or 1920x1080 main stream (plates >= 120 px wide), sub-stream ~640x360 for adaptive idle. Avoid H.265+/smart-codec motion blur.
- **Starter URL Examples:**
  - Hikvision: `rtsp://<ip>:554/Streaming/Channels/101` (main), `/102` (sub)
  - Dahua / CP Plus: `rtsp://<ip>:554/cam/realmonitor?channel=1&subtype=0` (main), `subtype=1` (sub)
  - Axis: `rtsp://<ip>:554/axis-media/media.amp`
- **Troubleshooting (`Test Connection`):** `401` = wrong credentials; `404` = wrong RTSP path/channel; `timeout` = check IP/port/firewall; `UNSUPPORTED_CODEC` = switch camera stream to H.264.
- **Security:** Passwords are write-only (encrypted outside `data/`), URLs are redacted in UI/logs/audit/diagnostics, `file://`/`concat:`/`pipe:`/`data:` and loopback/link-local metadata targets are blocked by default, and plain RTSP with passwords triggers a warning (prefer `rtsps://`).
- **Capacity Benchmark:** Run `.venv/bin/python tools/bench_capacity.py` to measure max concurrent cameras on this machine.

## React 18 + TypeScript Gate UI (`/ui/`)
See [docs/ui-revamp.md](file:///Users/nikhilmahla/Desktop/anpr/docs/ui-revamp.md) for the audit, 5-item navigation IA (`Gate`, `History`, `Cameras`, `Settings`, `System`), and Registry API contract.
- **Point at the real Registry API:** Set `vehicle_lookup.base_url` in [config.yaml](file:///Users/nikhilmahla/Desktop/anpr/config.yaml) (default `http://127.0.0.1:8003/api/v1/vehicles`) or update **Settings > Registry API Address** in `/ui/`.
- **Detail Level & Privacy:** Choose `Minimal` (verdict & reason only), `Standard`, or `Full` in **Settings > Privacy Detail Level**; personal data is never placed in URLs or `localStorage`.
- **Add an API field:** Update `RawRegistryResponseSchema` and `adaptRegistryResponse()` in [registrySchema.ts](file:///Users/nikhilmahla/Desktop/anpr/ui/src/api/registrySchema.ts), then rebuild offline static assets with `cd ui && npm run build`.
- **Light / Dark / Auto Theme & Tokens:** Default is clean white + IAF logo colours (`theme/tokens.json`, `anpr_core/static/themes.css`). Switch between `Light`, `Dark`, and `Auto (dark at night)` in **Settings > Theme**.
- **Add a human label mapping or adjust Expiring Soon threshold:** Edit `LABEL_MAP` in [labels.ts](file:///Users/nikhilmahla/Desktop/anpr/ui/src/i18n/labels.ts) and `expiringSoonDays` (default `60`) in **Settings**.
