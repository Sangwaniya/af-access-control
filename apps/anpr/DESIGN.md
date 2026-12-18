# ANPR Service — Architecture & Engineering Design

## 1. Overview & System Architecture

The ANPR service is an offline-capable, multi-threaded streaming pipeline built on ONNX Runtime (`fast-alpr`: YOLOv9-tiny license plate detector + `fast-plate-ocr` CCT-S v2 OCR) and OpenCV. It prioritizes **bounded resource usage**, **deterministic failure isolation**, **clock-drift safety**, and **unattended recoverability**.

```
                 +----------------------+
  Camera/RTSP/   |   CaptureThread      |  LatestFrameBuffer (cap=1, drop-old)
  Video File --->|  TCP, timeouts,      |-------------------------------------+
                 |  backoff+jitter,     |                                     |
                 |  frozen/black/stall  |                                     v
                 +----------------------+                          +----------------------+
                                                                   |   InferenceWorker    |
  +----------------------------------------------------------------|  Adaptive skip       |
  |  Supervisor / Watchdog                                         |  Detector (ORT)      |
  |  - Heartbeat logs (FPS, p95, queue depth, drops, reconnects)   |  Crop + quality gate |
  |  - Atomic health.json + optional /health HTTP endpoint         |  IoU+Centroid Track  |
  |  - Restarts dead worker threads (rate-limited)                 |  Preprocess + 2-line |
  |  - SIGINT / SIGTERM drain & flush                              |  OCR (ORT) + Voter   |
  +----------------------------------------------------------------|  Normalizer/Validator|
                                                                   +----------+-----------+
                                                                              |
                                                                 Bounded      | Event
                                                                 Queue (N)    v
                                                                   +----------------------+
                                                                   |     SinkWorker       |
                                                                   |  Failure-isolated:   |
                                                                   |  - Crops & Snapshots |
                                                                   |    (disk guard+TTL)  |
                                                                   |  - JSONL (rotating)  |
                                                                   |  - SQLite (WAL+retry)|
                                                                   |  - Webhook (+spool)  |
                                                                   |  - MQTT (optional)   |
                                                                   |  - Stdout            |
                                                                   +----------------------+
```

### Key Design Decisions
1. **Monotonic vs. Wall Clocks**: All timeouts, stall detection, frame pacing, adaptive skipping, track expiration, and cooldown windows use `time.monotonic()`. Only emitted event `ts_utc`, SQLite timestamps, and JSONL logs use `datetime.now(timezone.utc)` so NTP clock jumps never corrupt deduplication or trigger false stalls.
2. **Latest-Frame Slot (Capacity 1)**: The capture thread continuously drains `VideoCapture` and overwrites a single-slot buffer (`LatestFrameBuffer`) instead of growing a FIFO queue. Under CPU/GPU pressure, old frames are dropped immediately so detection latency stays bounded.
3. **Top-K Sharpness Gate + Incremental Confidence-Weighted Voting**: Rather than running OCR blindly on blurred frames or blocking until a vehicle exits, each active track retains the `K` sharpest crops (via Laplacian variance) above minimum pixel dimensions, enhances degraded crops (upscale + LAB CLAHE + bilateral denoise), splits two-line plates via horizontal energy-valley projection, and accumulates per-character confidence votes until `min_votes` + consensus + `min_avg_confidence` are met (or flushes at track expiration).
4. **Non-Mutating Format Validation**: Normalization strips punctuation/spaces and applies position-aware character confusion fixes (`O/0`, `I/1`, `B/8`, `S/5`, `Z/2`, `Q/0`) *only* when a candidate string is invalid and only in positions with unambiguous digit/letter expectations (`SS NN X{1,3} NNNN` or `NN BH NNNN XX`). An already-valid plate is never mutated.
5. **Failure-Isolated Sinks**: Sinks run on a dedicated worker thread behind a bounded queue (`sink_queue_size`), isolating capture and inference from disk/network stalls. Each sink executes inside its own fault boundary; webhook outages spill to a bounded disk-backed SQLite spool and drain automatically on recovery.

---

## 2. Adaptive, Event-Driven Processing (`power_mode: adaptive`)

When `power_mode: always_on` (the default), the original capture -> inference -> sink pipeline executes identically without extra overhead. When `power_mode: adaptive`, the camera connection stays connected 24/7 while plate detection, OCR, and tracking run only when a vehicle is present or triggered.

### State Machine (`IDLE -> WAKING -> ACTIVE -> COOLDOWN -> IDLE`)

```
                       motion >= min_motion_area_pct
  +------+  ------------------------------------------------>  +--------+
  | IDLE |                                                     | WAKING |
  +------+  <------------------------------------------------  +--------+
     ^ |      noise / second_gate rejected                       |
     | |                                                         | confirmed over
     | |  startup_probe / periodic_probe /                       | wake_confirm_frames
     | |  external_trigger / motion fail-open                    v
     | |                                                      +--------+
     | +--------------------------------------------------->  | ACTIVE |<--+
     |                                                        +--------+   |
     |                                                           |         | track resumed or
     |     hangover_sec elapsed &                                | tracks  | cooldown hysteresis
     |     no hysteresis motion                                  v == 0    | motion/trigger
  +----------+  <------------------------------------------------+         |
  | COOLDOWN | ------------------------------------------------------------+
  +----------+
```

- **IDLE**: Decodes at `idle_fps` (default `6.0`), downscales to ~`320 px` grayscale, applies normalized ROI & ignore-region masks, suppresses triggers for `1.0 s` on sudden global brightness jumps (IR-cut switching / AE / full-frame headlight flash), and runs `MOG2` (`detectShadows=True`) or adaptive `frame_diff`. Runs an immediate startup probe + periodic full-detector probe (`probe_interval_sec`) so already-parked vehicles are never missed. Fail-open: any motion exception forces `ACTIVE`.
- **WAKING**: Confirms motion over `wake_confirm_frames`, optionally runs a lightweight ONNX second-gate check at `1–2 FPS` (`yolo-v9-t-256-license-plate-end2end`, `7.9 ms` median CPU), transitions to `ACTIVE`, warms up OCR if unloaded, and replays the bounded RAM pre-roll buffer (`pre_roll_sec`, capped by `max_buffer_mb`) chronologically without adaptive frame skipping so the first frames of `60+ km/h` vehicles reach OCR.
- **ACTIVE**: Runs full detection/OCR/tracking at `target_fps`. Optional `active_crop_to_roi` crops detection input to the lane ROI; when all tracks are emitted and no new motion appears, reduces detector cadence to `active_steady_fps`.
- **COOLDOWN**: Holds `ACTIVE` for `hangover_sec` after `active_tracks == 0` to catch following vehicles, using hysteresis (`cooldown_hysteresis_ratio * min_motion_area_pct`) to prevent flapping on continuous traffic.

### Decode-Cost Reduction: Measured Choice (`auto`)
Measured on this Apple Silicon host (`10 s` 1080p @ 30 FPS H.264 / 360p @ 15 FPS H.264):

| Mode | Wall (s) | CPU (s) | Decode CPU vs Baseline | Peak RSS (MB) | Notes |
| :--- | ---: | ---: | ---: | ---: | :--- |
| Baseline `cv2` 1080p full decode | 0.552 | 1.157 | 100.0% | 123.0 | Full 300-frame BGR decode |
| `cv2` `grab()` + 6 FPS `retrieve()` | 0.433 | 0.894 | 77.3% (-22.7%) | 138.1 | `grab()` still decodes H.264 P/B frames |
| `cv2` `VIDEO_ACCELERATION_ANY` | 0.481 | 1.089 | 94.1% (-5.9%) | 138.0 | Not exposed in macOS pip wheel (`hw_prop=0`) |
| Option B: PyAV `skip_frame=NONKEY` | 0.155 | 0.461 | 39.8% (-60.2%) | 80.8 | 10 I-frames/10s; misses intra-GOP cars if GOP > 1s |
| Option A: 360p sub-stream + PyAV main pkt drain | 0.082 | 0.122 | 10.6% (-89.4%) | 80.4 | Zero join delay + full `idle_fps` motion |

**Default choice (`auto`)**: Use **Option A (`substream`)** whenever `camera.substream_source` is configured (`89.4%` decode CPU reduction with full `idle_fps` sampling and compressed main-stream GOP pre-roll drain). For single-stream cameras without a sub-stream, default to `hwaccel` where available or `skip_infer` (decode/sample at full rate without running ONNX in IDLE), keeping `keyframe_only` opt-in when camera `GOP <= 1 s`, so zero fast vehicles are missed.

---

## 3. Failure Modes & Mitigations

| Failure Mode | Detection | Mitigation |
| :--- | :--- | :--- |
| Camera unplugged / RTSP drop | `cap.read()` fails, times out (`CAP_PROP_READ_TIMEOUT_MSEC` / FFmpeg `rw_timeout`), or stall age > `stall_timeout_sec` | Release handle and reconnect with exponential backoff + jitter; sanitize credentials in all logs |
| Motion gate error / exception | Exception inside `MotionGate.evaluate()` | Fail open immediately (`IDLE -> ACTIVE`), log error |
| Global brightness jump (IR-cut / AE) | Frame-wide luma jump or area change >= threshold | Suppress triggers for `global_suppress_sec` (~1s) and adapt background |
| Parked / stopped vehicle at startup | Motion fades while vehicle remains | Startup probe + periodic full-detector probe (`probe_interval_sec`) |
| Fast vehicle on wake (`60+ km/h`) | First frames occurred during `WAKING` | Replay bounded `PreRollBuffer` chronologically without adaptive skip |
| Frozen / hung encoder frame | Consecutive downsampled luma MAE `< frozen_diff_threshold` for `frozen_timeout_sec` | Log warning, force reconnect |
| Black / covered lens | Frame mean luma & std below thresholds for `black_frame_timeout_sec` | Log health degradation (`degraded`), optionally reconnect |
| Resolution change mid-stream | `(H, W)` differs from prior frame | Log warning, expire active pixel-space tracks cleanly, rebuild ROI masks dynamically |
| CPU / GPU overload | `ema_latency_ms > max_latency_ms` | Adaptive stride skipping + bounded capture/sink queues + steady-track detector throttling |
| Worker thread crash | Watchdog polls `thread.is_alive()` every ~1s | Logs traceback, restarts dead worker with restart-rate limit; marks health `unhealthy` if restart budget exhausted |
| Webhook outage | Connection error / timeout / HTTP 5xx | Bounded retry with backoff, then enqueue into bounded disk-backed spool (`webhook_spool.db`); replay on recovery |
| SQLite lock contention | `sqlite3.OperationalError` (`locked` / `busy`) | WAL mode + `busy_timeout=5000` + bounded retry backoff |
| Disk full | `shutil.disk_usage()` check prior to artifact write | Trigger immediate retention sweep; if still below `min_free_disk_mb` or `min_free_disk_percent`, drop crop/snapshot saving and log critical alert |
| Unclean shutdown | `SIGINT` / `SIGTERM` | Stop capture -> flush remaining frame & active tracks -> drain bounded sink queue (with timeout) -> close DB/MQTT/HTTP |

---

## 4. Assumptions & Boundaries

1. **Offline Runtime**: After running `--download-models`, all models reside in `models.cache_dir` (or user-provided custom ONNX paths). Runtime initialization does not call external servers unless `models.allow_download_on_start: true` is explicitly configured.
2. **Model Compatibility**: The default global OCR model (`cct-s-v2-global-model`) has `max_plate_slots: 10`; 11-character Indian plates (`SS NN XXX NNNN`) require fine-tuning a custom OCR model (`max_plate_slots: 11`) (documented in `README.md`).
3. **Hardware Execution**: ONNX Runtime auto-selects `CUDAExecutionProvider` > `OpenVINOExecutionProvider` > `CPUExecutionProvider`. OpenCV hardware video decode requires platform FFmpeg/OpenCV builds compiled with NVDEC/VAAPI/QSV.
4. **No AGPL Dependencies**: Uses `fast-alpr`, `open-image-models`, `fast-plate-ocr`, `onnxruntime`, `av`, `psutil`, and OpenCV (MIT / Apache-2.0 / BSD-3-Clause). Does not import or depend on Ultralytics.
5. **Authorization & Privacy**: License plates are personal data in many jurisdictions. Operators must establish lawful basis, notice, and minimal retention (`retention_days` / salted `hash_plates` mode).
