"""Configuration schema, precedence resolution (CLI > env > YAML > defaults), and validation."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path
from typing import Any, Literal

import yaml
from pydantic import BaseModel, ConfigDict, Field, SecretStr, ValidationError, field_validator, model_validator

DEFAULT_IN_STATE_CODES: tuple[str, ...] = (
    "AN",
    "AP",
    "AR",
    "AS",
    "BR",
    "CG",
    "CH",
    "DD",
    "DL",
    "DN",
    "GA",
    "GJ",
    "HP",
    "HR",
    "JH",
    "JK",
    "KA",
    "KL",
    "LA",
    "LD",
    "MH",
    "ML",
    "MN",
    "MP",
    "MZ",
    "NL",
    "OD",
    "OR",
    "PB",
    "PY",
    "RJ",
    "SK",
    "TG",
    "TN",
    "TR",
    "TS",
    "UK",
    "UP",
    "WB",
)


class ConfigError(ValueError):
    """Raised when configuration loading or validation fails."""


class CameraConfig(BaseModel):
    """Video capture and stream resilience settings."""

    model_config = ConfigDict(extra="forbid")

    source: str | int | None = None
    substream_source: str | int | None = None
    camera_id: str = Field(default="cam-01", min_length=1, max_length=128)
    label: str | None = None
    gate_id: str | None = None
    direction: Literal["IN", "OUT", "AUTO"] = "AUTO"
    lane_type: Literal["TWO_WHEELER", "FOUR_WHEELER", "HEAVY_VEHICLE"] = "FOUR_WHEELER"
    enabled: bool = True
    roi_polygon: list[tuple[float, float]] | None = None
    ignore_polygons: list[list[tuple[float, float]]] = Field(default_factory=list)
    rtsp_transport: Literal["tcp", "udp"] = "tcp"
    open_timeout_ms: int = Field(default=5000, ge=500, le=60000)
    read_timeout_ms: int = Field(default=5000, ge=500, le=60000)
    buffer_size: int = Field(default=1, ge=1, le=10)
    stall_timeout_sec: float = Field(default=10.0, ge=1.0, le=300.0)
    frozen_timeout_sec: float = Field(default=15.0, ge=0.0, le=600.0)
    frozen_diff_threshold: float = Field(default=0.8, ge=0.0, le=50.0)
    black_frame_timeout_sec: float = Field(default=10.0, ge=0.0, le=600.0)
    black_frame_luma_threshold: float = Field(default=5.0, ge=0.0, le=50.0)
    black_frame_std_threshold: float = Field(default=2.0, ge=0.0, le=50.0)
    reconnect_initial_delay_sec: float = Field(default=1.0, ge=0.1, le=60.0)
    reconnect_max_delay_sec: float = Field(default=30.0, ge=0.5, le=600.0)
    reconnect_multiplier: float = Field(default=2.0, ge=1.1, le=5.0)
    file_loop: bool = False
    file_realtime_pacing: bool = False

    @field_validator("direction", mode="before")
    @classmethod
    def _normalize_direction(cls, value: Any) -> str:
        text = str(value or "AUTO").strip().upper()
        if text in {"ENTRY", "ENTER"}:
            return "IN"
        if text in {"EXIT", "LEAVE"}:
            return "OUT"
        if text not in {"IN", "OUT", "AUTO"}:
            raise ValueError("camera.direction must be IN, OUT, or AUTO")
        return text

    @field_validator("gate_id", mode="before")
    @classmethod
    def _normalize_gate_id(cls, value: Any) -> str | None:
        if value is None:
            return None
        text = str(value).strip().upper()
        return text or None

    @field_validator("source", "substream_source", mode="before")
    @classmethod
    def _coerce_source(cls, value: Any) -> str | int | None:
        if value is None:
            return None
        if isinstance(value, bool):
            raise ValueError("camera.source cannot be a boolean")
        if isinstance(value, int):
            if value < 0:
                raise ValueError("camera.source index must be >= 0")
            return value
        text = str(value).strip()
        if not text:
            return None
        if text.isdigit():
            return int(text)
        return text

    @model_validator(mode="after")
    def _validate_delays(self) -> CameraConfig:
        if self.reconnect_max_delay_sec < self.reconnect_initial_delay_sec:
            raise ValueError("camera.reconnect_max_delay_sec must be >= reconnect_initial_delay_sec")
        return self


class ModelsConfig(BaseModel):
    """Detector and OCR ONNX model configuration."""

    model_config = ConfigDict(extra="forbid")

    cache_dir: Path = Field(default_factory=lambda: Path.home() / ".cache" / "anpr")
    allow_download_on_start: bool = False
    detector_model: str = "yolo-v9-t-384-license-plate-end2end"
    detector_model_path: Path | None = None
    detector_backend: Literal["yolo_v9", "rf_detr"] = "yolo_v9"
    detector_class_labels: list[str] = Field(default_factory=lambda: ["License Plate"])
    detector_conf_thresh: float = Field(default=0.40, ge=0.05, le=0.99)
    ocr_model: str = "cct-s-v2-global-model"
    ocr_model_path: Path | None = None
    ocr_config_path: Path | None = None
    device: Literal["auto", "cuda", "openvino", "coreml", "cpu"] = "auto"
    enable_coreml: bool = False
    providers: list[str] | None = None
    intra_op_threads: int = Field(default=2, ge=0, le=64)
    inter_op_threads: int = Field(default=1, ge=0, le=64)

    @model_validator(mode="after")
    def _validate_custom_paths(self) -> ModelsConfig:
        if (self.ocr_model_path is None) != (self.ocr_config_path is None):
            raise ValueError("models.ocr_model_path and models.ocr_config_path must both be provided together")
        if not self.detector_class_labels:
            raise ValueError("models.detector_class_labels must contain at least one label")
        return self


class PipelineConfig(BaseModel):
    """Throughput pacing, adaptive skipping, cropping, and quality gating."""

    model_config = ConfigDict(extra="forbid")

    target_fps: float = Field(default=15.0, ge=0.5, le=120.0)
    max_latency_ms: float = Field(default=250.0, ge=10.0, le=10000.0)
    max_adaptive_skip: int = Field(default=5, ge=0, le=30)
    crop_pad_x_ratio: float = Field(default=0.06, ge=0.0, le=0.5)
    crop_pad_y_ratio: float = Field(default=0.08, ge=0.0, le=0.5)
    min_plate_width_px: int = Field(default=60, ge=16, le=2000)
    min_plate_height_px: int = Field(default=16, ge=8, le=1000)
    max_plate_width_ratio: float = Field(default=0.85, ge=0.1, le=1.0)
    min_laplacian_var: float = Field(default=35.0, ge=0.0, le=5000.0)
    top_k_crops: int = Field(default=5, ge=1, le=20)
    max_ocr_per_track: int = Field(default=12, ge=1, le=100)
    enhance_mode: Literal["auto", "always", "off"] = "auto"
    upscale_below_width_px: int = Field(default=160, ge=32, le=1000)
    upscale_target_width_px: int = Field(default=220, ge=64, le=1200)
    low_contrast_std_thresh: float = Field(default=35.0, ge=1.0, le=128.0)
    low_brightness_mean_thresh: float = Field(default=75.0, ge=1.0, le=200.0)
    enhance_below_laplacian_var: float = Field(default=100.0, ge=0.0, le=5000.0)
    two_line_split_enabled: bool = True
    two_line_max_aspect_ratio: float = Field(default=2.2, ge=0.5, le=5.0)
    two_line_min_height_px: int = Field(default=36, ge=16, le=500)


class TrackerConfig(BaseModel):
    """IoU and centroid fallback plate tracking parameters."""

    model_config = ConfigDict(extra="forbid")

    iou_threshold: float = Field(default=0.25, ge=0.05, le=0.95)
    centroid_max_distance_ratio: float = Field(default=0.18, ge=0.01, le=1.0)
    max_size_change_ratio: float = Field(default=2.2, ge=1.1, le=10.0)
    max_missed_frames: int = Field(default=10, ge=1, le=300)
    static_plate_check_enabled: bool = False
    static_duration_sec: float = Field(default=20.0, ge=1.0, le=3600.0)
    static_max_displacement_px: float = Field(default=8.0, ge=0.0, le=200.0)
    static_action: Literal["flag", "drop"] = "flag"


class ValidationConfig(BaseModel):
    """Country-specific plate normalization and format validation rules."""

    model_config = ConfigDict(extra="forbid")

    country: Literal["IN", "GENERIC"] = "IN"
    apply_confusion_fixes: bool = True
    state_codes: list[str] = Field(default_factory=lambda: list(DEFAULT_IN_STATE_CODES))
    allow_military: bool = True
    allow_other_formats: bool = True
    other_patterns: list[str] = Field(
        default_factory=lambda: [
            r"^DL[0-9][A-Z]{1,3}[0-9]{4}$",  # Delhi single-digit RTO class prefix
            r"^[0-9]{1,3}(?:CD|CC|UN)[0-9]{1,4}$",  # Diplomatic / UN plates
        ]
    )

    @field_validator("state_codes")
    @classmethod
    def _normalize_states(cls, values: list[str]) -> list[str]:
        cleaned = [v.strip().upper() for v in values if v.strip()]
        if not cleaned:
            raise ValueError("validation.state_codes cannot be empty")
        return cleaned

    @field_validator("other_patterns")
    @classmethod
    def _validate_regexes(cls, values: list[str]) -> list[str]:
        import re

        for pat in values:
            try:
                re.compile(pat)
            except re.error as exc:
                raise ValueError(f"Invalid regex in validation.other_patterns '{pat}': {exc}") from exc
        return values


class VoterConfig(BaseModel):
    """Temporal voting and deduplication cooldown parameters."""

    model_config = ConfigDict(extra="forbid")

    min_votes: int = Field(default=3, ge=1, le=50)
    min_votes_on_track_end: int = Field(default=2, ge=1, le=50)
    min_avg_confidence: float = Field(default=0.75, ge=0.0, le=1.0)
    min_char_confidence: float = Field(default=0.45, ge=0.0, le=1.0)
    min_char_consensus: float = Field(default=0.55, ge=0.1, le=1.0)
    cooldown_seconds: float = Field(default=60.0, ge=0.0, le=86400.0)
    low_confidence_policy: Literal["drop", "emit_flagged"] = "drop"

    @model_validator(mode="after")
    def _validate_votes(self) -> VoterConfig:
        if self.min_votes_on_track_end > self.min_votes:
            raise ValueError("voter.min_votes_on_track_end must be <= voter.min_votes")
        return self


class StorageConfig(BaseModel):
    """Artifact paths, image retention, and disk-space protection."""

    model_config = ConfigDict(extra="forbid")

    output_dir: Path = Field(default_factory=lambda: Path("data"))
    save_crops: bool = True
    save_snapshots: bool = True
    jpeg_quality: int = Field(default=90, ge=30, le=100)
    retention_days: int = Field(default=30, ge=0, le=3650)
    cleanup_interval_sec: float = Field(default=3600.0, ge=10.0, le=86400.0)
    min_free_disk_mb: float = Field(default=500.0, ge=10.0, le=1_000_000.0)
    min_free_disk_percent: float = Field(default=5.0, ge=0.1, le=50.0)


class JsonlSinkConfig(BaseModel):
    """JSONL rotating file sink."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    path: Path | None = None
    max_bytes: int = Field(default=50 * 1024 * 1024, ge=1024, le=2 * 1024 * 1024 * 1024)
    backup_count: int = Field(default=10, ge=0, le=200)


class SqliteSinkConfig(BaseModel):
    """SQLite WAL sink."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    path: Path | None = None
    busy_timeout_ms: int = Field(default=5000, ge=100, le=60000)
    max_retries: int = Field(default=4, ge=0, le=20)


class WebhookSinkConfig(BaseModel):
    """Optional HTTP webhook sink with retry and disk-backed spool."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    url: str | None = None
    timeout_sec: float = Field(default=5.0, ge=0.5, le=60.0)
    max_retries: int = Field(default=3, ge=0, le=10)
    auth_header: SecretStr | None = None
    hmac_secret: SecretStr | None = None
    spool_db_path: Path | None = None
    max_spool_events: int = Field(default=10000, ge=10, le=1_000_000)
    drain_batch_size: int = Field(default=20, ge=1, le=500)

    @model_validator(mode="after")
    def _validate_enabled(self) -> WebhookSinkConfig:
        if self.enabled:
            if not self.url or not self.url.startswith(("http://", "https://")):
                raise ValueError("sinks.webhook.url must be a valid http(s) URL when webhook is enabled")
        return self


class MqttSinkConfig(BaseModel):
    """Optional MQTT sink."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    host: str | None = None
    port: int = Field(default=1883, ge=1, le=65535)
    topic_template: str = "anpr/{camera_id}/events"
    client_id: str = "anpr-publisher"
    username: str | None = None
    password: SecretStr | None = None
    qos: Literal[0, 1, 2] = 1
    retain: bool = False
    tls_enabled: bool = False
    ca_certs: Path | None = None

    @model_validator(mode="after")
    def _validate_enabled(self) -> MqttSinkConfig:
        if self.enabled and not self.host:
            raise ValueError("sinks.mqtt.host is required when MQTT sink is enabled")
        return self


class StdoutSinkConfig(BaseModel):
    """Stdout JSONL sink."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True


class SinksConfig(BaseModel):
    """Sink configuration container."""

    model_config = ConfigDict(extra="forbid")

    queue_size: int = Field(default=256, ge=8, le=10000)
    jsonl: JsonlSinkConfig = Field(default_factory=JsonlSinkConfig)
    sqlite: SqliteSinkConfig = Field(default_factory=SqliteSinkConfig)
    webhook: WebhookSinkConfig = Field(default_factory=WebhookSinkConfig)
    mqtt: MqttSinkConfig = Field(default_factory=MqttSinkConfig)
    stdout: StdoutSinkConfig = Field(default_factory=StdoutSinkConfig)


class PrivacyConfig(BaseModel):
    """Privacy controls for plate PII."""

    model_config = ConfigDict(extra="forbid")

    hash_plates: bool = False
    hash_salt: SecretStr | None = None
    redact_images_when_hashed: bool = False

    @model_validator(mode="after")
    def _validate_salt(self) -> PrivacyConfig:
        if self.hash_plates:
            salt_val = self.hash_salt.get_secret_value() if self.hash_salt else ""
            if len(salt_val) < 8:
                raise ValueError("privacy.hash_salt (min 8 chars) is required when privacy.hash_plates=true")
        return self


class SupervisorConfig(BaseModel):
    """Heartbeat, health reporting, thread watchdog, and shutdown timing."""

    model_config = ConfigDict(extra="forbid")

    heartbeat_interval_sec: float = Field(default=30.0, ge=1.0, le=3600.0)
    watchdog_poll_sec: float = Field(default=1.0, ge=0.2, le=30.0)
    max_thread_restarts_per_hour: int = Field(default=10, ge=0, le=1000)
    shutdown_timeout_sec: float = Field(default=10.0, ge=1.0, le=120.0)
    health_file: Path | None = None
    http_health_enabled: bool = False
    http_health_host: str = "127.0.0.1"
    http_health_port: int = Field(default=8080, ge=1, le=65535)


class LoggingConfig(BaseModel):
    """Application logging configuration."""

    model_config = ConfigDict(extra="forbid")

    level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
    file: Path | None = None
    max_bytes: int = Field(default=20 * 1024 * 1024, ge=1024, le=500 * 1024 * 1024)
    backup_count: int = Field(default=5, ge=0, le=50)


class SecondGateConfig(BaseModel):
    """Optional lightweight ONNX vehicle/plate verification gate following motion trigger."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = False
    model: str = "yolo-v9-t-256-license-plate-end2end"
    model_path: Path | None = None
    backend: Literal["yolo_v9", "rf_detr"] = "yolo_v9"
    class_labels: list[str] = Field(default_factory=lambda: ["License Plate"])
    target_labels: list[str] | None = None
    conf_thresh: float = Field(default=0.30, ge=0.05, le=0.99)
    max_fps: float = Field(default=2.0, ge=0.2, le=10.0)


class TriggerConfig(BaseModel):
    """External and manual wake trigger inputs (HTTP / MQTT / file-GPIO / serial)."""

    model_config = ConfigDict(extra="forbid")

    http_enabled: bool = True
    mqtt_enabled: bool = False
    mqtt_topic: str = "anpr/{camera_id}/trigger"
    gpio_trigger_file: Path | None = None
    serial_device: str | None = None
    serial_baudrate: int = Field(default=9600, ge=1200, le=921600)
    default_hold_sec: float = Field(default=5.0, ge=0.5, le=300.0)


class AdaptiveConfig(BaseModel):
    """Event-driven adaptive processing configuration (IDLE -> WAKING -> ACTIVE -> COOLDOWN)."""

    model_config = ConfigDict(extra="forbid")

    idle_fps: float = Field(default=6.0, ge=0.5, le=30.0)
    motion_width_px: int = Field(default=320, ge=64, le=1280)
    motion_method: Literal["mog2", "frame_diff"] = "mog2"
    mog2_history: int = Field(default=300, ge=20, le=5000)
    mog2_var_threshold: float = Field(default=25.0, ge=4.0, le=200.0)
    mog2_detect_shadows: bool = True
    mog2_learning_rate: float = Field(default=0.002, ge=0.0, le=1.0)
    frame_diff_alpha: float = Field(default=0.05, ge=0.001, le=0.9)
    frame_diff_threshold: float = Field(default=22.0, ge=2.0, le=150.0)
    min_motion_area_pct: float = Field(default=1.5, ge=0.05, le=95.0)
    wake_confirm_frames: int = Field(default=2, ge=1, le=30)
    hangover_sec: float = Field(default=5.0, ge=0.0, le=120.0)
    cooldown_hysteresis_ratio: float = Field(default=0.7, ge=0.1, le=1.0)
    min_active_sec: float = Field(default=0.5, ge=0.0, le=30.0)
    probe_interval_sec: float = Field(default=30.0, ge=0.0, le=3600.0)
    probe_on_startup: bool = True
    global_luma_jump_thresh: float = Field(default=18.0, ge=1.0, le=128.0)
    global_change_max_area_pct: float = Field(default=65.0, ge=20.0, le=100.0)
    global_suppress_sec: float = Field(default=1.0, ge=0.0, le=10.0)
    roi_polygon: list[tuple[float, float]] | None = None
    ignore_polygons: list[list[tuple[float, float]]] = Field(default_factory=list)
    pre_roll_sec: float = Field(default=2.0, ge=0.0, le=15.0)
    max_buffer_mb: float = Field(default=64.0, ge=1.0, le=2048.0)
    preroll_compression: Literal["none", "jpeg"] = "none"
    idle_decode_mode: Literal["auto", "substream", "keyframe_only", "hwaccel", "skip_infer"] = "auto"
    idle_unload_minutes: float = Field(default=0.0, ge=0.0, le=1440.0)
    active_crop_to_roi: bool = True
    roi_crop_margin_ratio: float = Field(default=0.10, ge=0.0, le=0.5)
    active_steady_fps: float = Field(default=4.0, ge=0.5, le=60.0)
    steady_scene_delay_sec: float = Field(default=1.5, ge=0.1, le=60.0)
    second_gate: SecondGateConfig = Field(default_factory=SecondGateConfig)
    triggers: TriggerConfig = Field(default_factory=TriggerConfig)

    @field_validator("roi_polygon")
    @classmethod
    def _validate_roi(
        cls,
        value: list[tuple[float, float]] | None,
    ) -> list[tuple[float, float]] | None:
        if value is None:
            return None
        if len(value) < 3:
            raise ValueError("adaptive.roi_polygon must have at least 3 (x, y) points")
        for x, y in value:
            if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                raise ValueError("adaptive.roi_polygon coordinates must be normalized in [0.0, 1.0]")
        return value

    @field_validator("ignore_polygons")
    @classmethod
    def _validate_ignores(
        cls,
        values: list[list[tuple[float, float]]],
    ) -> list[list[tuple[float, float]]]:
        for poly in values:
            if len(poly) < 3:
                raise ValueError("Each polygon in adaptive.ignore_polygons must have at least 3 points")
            for x, y in poly:
                if not (0.0 <= x <= 1.0 and 0.0 <= y <= 1.0):
                    raise ValueError("adaptive.ignore_polygons coordinates must be normalized in [0.0, 1.0]")
        return values

    @model_validator(mode="after")
    def _validate_effective_roi(self) -> AdaptiveConfig:
        if self.roi_polygon is not None or self.ignore_polygons:
            import cv2
            import numpy as np

            w, h = 160, 90
            mask = np.zeros((h, w), dtype=np.uint8)
            if self.roi_polygon is None:
                mask[:, :] = 255
            else:
                pts = np.array([[int(round(x * (w - 1))), int(round(y * (h - 1)))] for x, y in self.roi_polygon])
                cv2.fillPoly(mask, [pts], 255)
            for poly in self.ignore_polygons:
                pts = np.array([[int(round(x * (w - 1))), int(round(y * (h - 1)))] for x, y in poly])
                cv2.fillPoly(mask, [pts], 0)
            if int(np.count_nonzero(mask)) == 0:
                raise ValueError(
                    "adaptive.ignore_polygons completely covers adaptive.roi_polygon (0 active pixels)"
                )
        return self


class ApiConfig(BaseModel):
    """Local engine REST & SSE API configuration (binds to 127.0.0.1 by default)."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = Field(default=8780, ge=1, le=65535)
    auth_token: SecretStr | None = None
    sse_buffer_size: int = Field(default=200, ge=10, le=5000)


class DisplayConfig(BaseModel):
    """Second-display server, layout, retention, and kiosk monitor configuration."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    host: str = "127.0.0.1"
    port: int = Field(default=8790, ge=1, le=65535)
    output: str = "auto"
    resolution: str | None = None
    rotation: Literal["normal", "left", "right", "inverted"] = "normal"
    position: Literal["extend", "mirror"] = "extend"
    event_hold_sec: float = Field(default=8.0, ge=1.0, le=600.0)
    queue_policy: Literal["replace", "queue"] = "replace"
    defence_policy: Literal["hide", "mask", "show"] = "mask"
    remote_enabled: bool = False
    remote_token: SecretStr | None = None
    remote_allow_defence: bool = False
    beep_on_blocked: bool = True
    burn_in_shift_px: int = Field(default=4, ge=0, le=20)
    blocked_plates: list[str] = Field(default_factory=list)
    allowed_plates: list[str] = Field(default_factory=list)
    night_sleep_start: str | None = None
    night_sleep_end: str | None = None
    stream_fps: float = Field(default=15.0, ge=1.0, le=60.0)
    stream_jpeg_quality: int = Field(default=75, ge=20, le=98)
    stream_overlay: bool = True
    theme: Literal["default", "iaf"] = "default"
    motion: Literal["full", "minimal", "off"] = "full"
    idle_animation: Literal["off", "on"] = "off"
    bilingual_hi: bool = False
    branding_file: Path = Path("branding.yaml")


class BrandingConfig(BaseModel):
    """Official/dev-only insignia verification and placement policy."""

    model_config = ConfigDict(extra="forbid")

    require_official: bool = True
    crest_min_height_px: int = Field(default=48, ge=24, le=128)
    tokens_file: Path = Path("theme/tokens.json")
    assets_lock_file: Path = Path("assets.lock.json")


class InferenceConfig(BaseModel):
    """Cross-OS ONNX Runtime execution provider and parity guard."""

    model_config = ConfigDict(extra="forbid")

    provider: Literal["auto", "cpu", "cuda", "directml", "coreml", "openvino"] = "cpu"
    parity_check: bool = True


class EngineConfig(BaseModel):
    """OS service vs user-session run mode (e.g. Windows USB camera access)."""

    model_config = ConfigDict(extra="forbid")

    run_mode: Literal["service", "user-session"] = "service"


class VehicleLookupConfig(BaseModel):
    """Gate server ANPR transaction + vehicle compliance lookup configuration."""

    model_config = ConfigDict(extra="forbid")

    enabled: bool = True
    mode: Literal["anpr_event", "lookup_only"] = "anpr_event"
    base_url: str = "http://127.0.0.1:8003/api/v1/vehicles"
    event_url: str | None = None
    auth_token: SecretStr | None = None
    gate_id: str = "G2_MAIN"
    direction: Literal["IN", "OUT", "AUTO"] = "AUTO"
    save_only_if_valid: bool = True
    presence_cache_sec: float = Field(default=90.0, ge=0.0, le=3600.0)
    display_refresh_interval_sec: float = Field(default=3.0, ge=0.5, le=60.0)
    timeout_sec: float = Field(default=1.5, ge=0.1, le=10.0)
    cache_ttl_sec: float = Field(default=10.0, ge=0.0, le=300.0)

    @field_validator("gate_id", mode="before")
    @classmethod
    def _normalize_lookup_gate(cls, value: Any) -> str:
        return str(value or "G2_MAIN").strip().upper() or "G2_MAIN"

    @field_validator("direction", mode="before")
    @classmethod
    def _normalize_lookup_direction(cls, value: Any) -> str:
        text = str(value or "AUTO").strip().upper()
        if text in {"ENTRY", "ENTER"}:
            return "IN"
        if text in {"EXIT", "LEAVE"}:
            return "OUT"
        if text not in {"IN", "OUT", "AUTO"}:
            raise ValueError("vehicle_lookup.direction must be IN, OUT, or AUTO")
        return text


class UiConfig(BaseModel):
    """UI motion profile and 3D performance governor budgets."""

    model_config = ConfigDict(extra="forbid")

    motion: Literal["cinematic", "balanced", "minimal", "off"] = "cinematic"
    max_3d_fps: int = Field(default=30, ge=10, le=60)
    max_dpr: float = Field(default=1.5, ge=1.0, le=2.0)
    fps_downgrade_threshold: float = Field(default=24.0, ge=10.0, le=60.0)


def default_platform_paths() -> Any:
    """Return OS-standard config, data, and log paths from the active platform backend."""
    from anpr_core.platform import get_platform_backend

    return get_platform_backend().paths()


class PlateCoverageConfig(BaseModel):
    """Isolated configuration for Phase 0-4 bike, two-row, and multi-condition plate coverage."""

    model_config = ConfigDict(extra="forbid")

    mode: Literal["off", "shadow", "on"] = "off"
    timeout_ms: float = Field(default=300.0, ge=10.0, le=10000.0)
    enable_tile_fallback: bool = True
    enable_vehicle_zoom: bool = True
    tile_overlap: float = Field(default=0.20, ge=0.05, le=0.45)
    reject_implausible_boxes: bool = True
    min_aspect_ratio: float = Field(default=0.80, ge=0.3, le=3.0)
    max_aspect_ratio: float = Field(default=6.50, ge=2.0, le=12.0)
    category_thresholds: dict[str, float] = Field(
        default_factory=lambda: {"car": 0.70, "bike": 0.58, "auto": 0.60, "truck": 0.62, "two_row": 0.60}
    )
    collect_hard_cases: bool = False
    review_dir: Path = Path("data/coverage_review")
    two_row_ocr_model_path: Path | None = None
    two_row_ocr_config_path: Path | None = None

    @field_validator("mode", mode="before")
    @classmethod
    def _coerce_yaml_bool_mode(cls, value: Any) -> Any:
        if isinstance(value, bool):
            return "on" if value else "off"
        return value


class AnprConfig(BaseModel):
    """Top-level ANPR configuration."""

    model_config = ConfigDict(extra="forbid")

    power_mode: Literal["always_on", "adaptive"] = "always_on"
    camera: CameraConfig = Field(default_factory=CameraConfig)
    cameras: list[CameraConfig] = Field(default_factory=list)
    models: ModelsConfig = Field(default_factory=ModelsConfig)
    pipeline: PipelineConfig = Field(default_factory=PipelineConfig)
    tracker: TrackerConfig = Field(default_factory=TrackerConfig)
    validation: ValidationConfig = Field(default_factory=ValidationConfig)
    voter: VoterConfig = Field(default_factory=VoterConfig)
    storage: StorageConfig = Field(default_factory=StorageConfig)
    sinks: SinksConfig = Field(default_factory=SinksConfig)
    privacy: PrivacyConfig = Field(default_factory=PrivacyConfig)
    supervisor: SupervisorConfig = Field(default_factory=SupervisorConfig)
    logging: LoggingConfig = Field(default_factory=LoggingConfig)
    adaptive: AdaptiveConfig = Field(default_factory=AdaptiveConfig)
    api: ApiConfig = Field(default_factory=ApiConfig)
    display: DisplayConfig = Field(default_factory=DisplayConfig)
    branding: BrandingConfig = Field(default_factory=BrandingConfig)
    inference: InferenceConfig = Field(default_factory=InferenceConfig)
    engine: EngineConfig = Field(default_factory=EngineConfig)
    vehicle_lookup: VehicleLookupConfig = Field(default_factory=VehicleLookupConfig)
    ui: UiConfig = Field(default_factory=UiConfig)
    plate_coverage: PlateCoverageConfig = Field(default_factory=PlateCoverageConfig)

    def resolved_jsonl_path(self) -> Path:
        """Return resolved JSONL output path."""
        return self.sinks.jsonl.path or (self.storage.output_dir / "events.jsonl")

    def resolved_sqlite_path(self) -> Path:
        """Return resolved SQLite DB path."""
        return self.sinks.sqlite.path or (self.storage.output_dir / "anpr_events.db")

    def resolved_webhook_spool_path(self) -> Path:
        """Return resolved webhook spool DB path."""
        return self.sinks.webhook.spool_db_path or (self.storage.output_dir / "webhook_spool.db")

    def resolved_cameras(self) -> list[CameraConfig]:
        """Return enabled gate cameras (multi-camera list or legacy single camera fallback)."""
        items = [c for c in self.cameras if c.enabled] if self.cameras else [self.camera]
        resolved: list[CameraConfig] = []
        for idx, cam in enumerate(items, start=1):
            updates: dict[str, Any] = {}
            if not cam.gate_id:
                updates["gate_id"] = self.vehicle_lookup.gate_id
            if cam.direction == "AUTO" and self.vehicle_lookup.direction != "AUTO":
                updates["direction"] = self.vehicle_lookup.direction
            if not cam.camera_id:
                updates["camera_id"] = f"cam-{idx:02d}"
            resolved.append(cam.model_copy(update=updates) if updates else cam)
        return resolved

    def config_for_camera(self, cam: CameraConfig) -> AnprConfig:
        """Build a per-camera config slice applying camera ROI and direction overrides."""
        updates: dict[str, Any] = {"camera": cam, "cameras": []}
        if cam.roi_polygon is not None or cam.ignore_polygons:
            adaptive_updates: dict[str, Any] = {}
            if cam.roi_polygon is not None:
                adaptive_updates["roi_polygon"] = cam.roi_polygon
            if cam.ignore_polygons:
                adaptive_updates["ignore_polygons"] = cam.ignore_polygons
            updates["adaptive"] = self.adaptive.model_copy(update=adaptive_updates)
        return self.model_copy(update=updates)

    def resolved_health_file(self) -> Path:
        """Return resolved atomic health status JSON path."""
        return self.supervisor.health_file or (self.storage.output_dir / "health.json")

    def secret_values(self) -> tuple[str, ...]:
        """Collect configured secret strings for log redaction."""
        secrets: list[str] = []
        for secret in (
            self.sinks.webhook.auth_header,
            self.sinks.webhook.hmac_secret,
            self.sinks.mqtt.password,
            self.privacy.hash_salt,
            self.api.auth_token,
            self.display.remote_token,
            self.vehicle_lookup.auth_token,
        ):
            if secret is not None:
                val = secret.get_secret_value()
                if val:
                    secrets.append(val)
        return tuple(secrets)

    def safe_dump(self) -> dict[str, Any]:
        """Serialize configuration with secrets masked."""
        return self.model_dump(mode="json")


_ENV_ALIASES: dict[str, tuple[str, ...]] = {
    "ANPR_POWER_MODE": ("power_mode",),
    "ANPR_SOURCE": ("camera", "source"),
    "ANPR_SUBSTREAM_SOURCE": ("camera", "substream_source"),
    "ANPR_CAMERA_ID": ("camera", "camera_id"),
    "ANPR_RTSP_TRANSPORT": ("camera", "rtsp_transport"),
    "ANPR_MODEL_CACHE_DIR": ("models", "cache_dir"),
    "ANPR_DETECTOR_MODEL": ("models", "detector_model"),
    "ANPR_DETECTOR_MODEL_PATH": ("models", "detector_model_path"),
    "ANPR_OCR_MODEL": ("models", "ocr_model"),
    "ANPR_OCR_MODEL_PATH": ("models", "ocr_model_path"),
    "ANPR_OCR_CONFIG_PATH": ("models", "ocr_config_path"),
    "ANPR_DEVICE": ("models", "device"),
    "ANPR_COUNTRY": ("validation", "country"),
    "ANPR_OUTPUT_DIR": ("storage", "output_dir"),
    "ANPR_RETENTION_DAYS": ("storage", "retention_days"),
    "ANPR_WEBHOOK_URL": ("sinks", "webhook", "url"),
    "ANPR_WEBHOOK_AUTH_HEADER": ("sinks", "webhook", "auth_header"),
    "ANPR_WEBHOOK_HMAC_SECRET": ("sinks", "webhook", "hmac_secret"),
    "ANPR_MQTT_HOST": ("sinks", "mqtt", "host"),
    "ANPR_MQTT_PORT": ("sinks", "mqtt", "port"),
    "ANPR_MQTT_USERNAME": ("sinks", "mqtt", "username"),
    "ANPR_MQTT_PASSWORD": ("sinks", "mqtt", "password"),
    "ANPR_HASH_PLATES": ("privacy", "hash_plates"),
    "ANPR_HASH_SALT": ("privacy", "hash_salt"),
    "ANPR_LOG_LEVEL": ("logging", "level"),
    "ANPR_GATE_ID": ("vehicle_lookup", "gate_id"),
    "ANPR_DIRECTION": ("vehicle_lookup", "direction"),
    "ANPR_EVENT_URL": ("vehicle_lookup", "event_url"),
    "ANPR_SERVER_TOKEN": ("vehicle_lookup", "auth_token"),
    "AFS_EDGE_EDGE_NODE_TOKEN": ("vehicle_lookup", "auth_token"),
    "ANPR_PRESENCE_CACHE_SEC": ("vehicle_lookup", "presence_cache_sec"),
    "ANPR_EVENT_HOLD_SEC": ("display", "event_hold_sec"),
    "ANPR_DISPLAY_REMOTE": ("display", "remote_enabled"),
}


def _deep_merge(base: dict[str, Any], override: Mapping[str, Any]) -> dict[str, Any]:
    """Recursively merge override mapping into a copy of base."""
    result = dict(base)
    for key, val in override.items():
        if isinstance(val, Mapping) and isinstance(result.get(key), Mapping):
            result[key] = _deep_merge(dict(result[key]), val)
        else:
            result[key] = val
    return result


def _set_nested(target: dict[str, Any], path: tuple[str, ...], value: Any) -> None:
    """Set a nested dictionary key creating intermediate dicts as needed."""
    cursor = target
    for part in path[:-1]:
        nxt = cursor.get(part)
        if not isinstance(nxt, dict):
            nxt = {}
            cursor[part] = nxt
        cursor = nxt
    cursor[path[-1]] = value


def _parse_env_value(raw: str) -> Any:
    """Parse structured scalar/list values from environment strings using YAML safe_load."""
    stripped = raw.strip()
    if not stripped:
        return ""
    try:
        parsed = yaml.safe_load(stripped)
    except yaml.YAMLError:
        return raw
    return raw if parsed is None else parsed


def extract_env_overrides(environ: Mapping[str, str] | None = None) -> dict[str, Any]:
    """Extract configuration overrides from ANPR_* and ANPR__SECTION__KEY environment vars."""
    env = os.environ if environ is None else environ
    overrides: dict[str, Any] = {}

    # 1. Explicit convenient flat aliases.
    for env_key, path in _ENV_ALIASES.items():
        if env_key in env and env[env_key] != "":
            val: Any = env[env_key]
            # Keep secret/URL strings exact instead of YAML-parsing numeric passwords.
            raw_keys = {
                "url",
                "base_url",
                "event_url",
                "auth_header",
                "auth_token",
                "remote_token",
                "hmac_secret",
                "password",
                "hash_salt",
                "source",
                "substream_source",
                "camera_id",
                "gate_id",
            }
            if path[-1] not in raw_keys:
                val = _parse_env_value(val)
            _set_nested(overrides, path, val)

    # 2. Structured ANPR__SECTION__SUBKEY overrides (takes precedence over aliases if both set).
    for env_key, raw_val in sorted(env.items()):
        if not env_key.startswith("ANPR__"):
            continue
        parts = tuple(p.lower() for p in env_key[len("ANPR__") :].split("__") if p)
        if not parts:
            continue
        raw_keys = {
            "url",
            "base_url",
            "event_url",
            "auth_header",
            "auth_token",
            "remote_token",
            "hmac_secret",
            "password",
            "hash_salt",
            "source",
            "substream_source",
            "camera_id",
            "gate_id",
        }
        val = raw_val if parts[-1] in raw_keys else _parse_env_value(raw_val)
        _set_nested(overrides, parts, val)

    return overrides


def load_yaml_file(path: Path) -> dict[str, Any]:
    """Load and type-check a YAML configuration file."""
    if not path.is_file():
        raise ConfigError(f"Configuration file not found: {path}")
    try:
        with path.open("r", encoding="utf-8") as handle:
            loaded = yaml.safe_load(handle)
    except yaml.YAMLError as exc:
        raise ConfigError(f"Invalid YAML syntax in {path}: {exc}") from exc
    if loaded is None:
        return {}
    if not isinstance(loaded, dict):
        raise ConfigError(f"Top-level YAML document in {path} must be a mapping, got {type(loaded).__name__}")
    return loaded


def load_config(
    config_path: Path | None = None,
    cli_overrides: Mapping[str, Any] | None = None,
    environ: Mapping[str, str] | None = None,
) -> AnprConfig:
    """
    Load and validate configuration with precedence:
    CLI > environment variables > YAML file > defaults.
    """
    env = os.environ if environ is None else environ

    effective_yaml_path = config_path
    if effective_yaml_path is None:
        env_cfg = env.get("ANPR_CONFIG", "").strip()
        if env_cfg:
            effective_yaml_path = Path(env_cfg)

    merged: dict[str, Any] = {}
    if effective_yaml_path is not None:
        merged = _deep_merge(merged, load_yaml_file(effective_yaml_path))

    env_overrides = extract_env_overrides(env)
    if env_overrides:
        merged = _deep_merge(merged, env_overrides)

    if cli_overrides:
        merged = _deep_merge(merged, cli_overrides)

    try:
        return AnprConfig.model_validate(merged)
    except ValidationError as exc:
        details = "; ".join(
            f"{'.'.join(str(p) for p in err['loc'])}: {err['msg']}"
            for err in exc.errors()
        )
        raise ConfigError(f"Configuration validation failed: {details}") from exc
