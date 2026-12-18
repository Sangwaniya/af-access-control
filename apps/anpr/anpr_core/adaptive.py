"""Adaptive event-driven state machine, per-state resource telemetry, and external triggers."""

from __future__ import annotations

import logging
import os
import threading
import time
from collections import Counter, deque
from collections.abc import Callable
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from typing import Any, Literal

import numpy as np
import psutil

from anpr_core.config import AdaptiveConfig, TriggerConfig
from anpr_core.motion import MotionGate, MotionResult

LOGGER = logging.getLogger(__name__)


class AdaptiveState(str, Enum):
    """Per-camera adaptive processing states."""

    IDLE = "IDLE"
    WAKING = "WAKING"
    ACTIVE = "ACTIVE"
    COOLDOWN = "COOLDOWN"


@dataclass(frozen=True)
class StateStepDecision:
    """Action produced by AdaptiveStateMachine for the current frame."""

    state: AdaptiveState
    action: Literal["skip", "probe", "run_active"]
    just_woke_to_active: bool
    reason: str
    motion_pct: float


class ProcessTelemetry:
    """Tracks per-state CPU%, RAM MB, FPS, time-in-state, wake latencies, and energy estimates."""

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._proc = psutil.Process(os.getpid())
        self._num_cores = max(1, psutil.cpu_count(logical=True) or 1)
        self._last_sample_ts = clock()
        self._last_cpu_s = self._read_cpu_seconds()

        self._time_by_state: dict[str, float] = {s.value: 0.0 for s in AdaptiveState}
        self._cpu_by_state: dict[str, float] = {s.value: 0.0 for s in AdaptiveState}
        self._rss_samples_by_state: dict[str, deque[float]] = {
            s.value: deque(maxlen=120) for s in AdaptiveState
        }
        self._frames_by_state: dict[str, int] = {s.value: 0 for s in AdaptiveState}
        self._wake_latencies_ms: deque[float] = deque(maxlen=256)
        self._last_wake_latency_ms: float = 0.0
        self._last_ocr_warmup_ms: float = 0.0
        self._transitions: Counter[str] = Counter()

    def _read_cpu_seconds(self) -> float:
        ct = self._proc.cpu_times()
        return float(ct.user + ct.system)

    def sample(self, state: AdaptiveState, frames_increment: int = 0) -> None:
        """Record elapsed wall time, CPU seconds, RSS memory, and frame count for state."""
        now = self._clock()
        cpu_now = self._read_cpu_seconds()
        rss_mb = float(self._proc.memory_info().rss) / (1024.0 * 1024.0)

        with self._lock:
            dt = max(0.0, now - self._last_sample_ts)
            dcpu = max(0.0, cpu_now - self._last_cpu_s)
            self._last_sample_ts = now
            self._last_cpu_s = cpu_now

            key = state.value
            self._time_by_state[key] += dt
            self._cpu_by_state[key] += dcpu
            self._rss_samples_by_state[key].append(rss_mb)
            self._frames_by_state[key] += frames_increment

    def record_transition(self, from_state: AdaptiveState, to_state: AdaptiveState) -> None:
        """Increment transition counter."""
        with self._lock:
            self._transitions[f"{from_state.value}->{to_state.value}"] += 1

    def record_wake_latency(self, latency_ms: float) -> None:
        """Record wake-to-first-plate latency in milliseconds."""
        with self._lock:
            val = max(0.0, float(latency_ms))
            self._wake_latencies_ms.append(val)
            self._last_wake_latency_ms = val

    def record_ocr_warmup(self, warmup_ms: float) -> None:
        """Record OCR reload + warmup latency on wake."""
        with self._lock:
            self._last_ocr_warmup_ms = max(0.0, float(warmup_ms))

    def snapshot(
        self,
        total_wakes: int,
        false_wakes: int,
        missed_vehicles: int,
        probes_run: int,
        external_triggers: int,
    ) -> dict[str, Any]:
        """Return JSON-serializable telemetry across all adaptive states."""
        with self._lock:
            total_t = sum(self._time_by_state.values())
            total_cpu = sum(self._cpu_by_state.values())

            pct_time: dict[str, float] = {}
            cpu_pct_by_state: dict[str, float] = {}
            ram_mb_by_state: dict[str, float] = {}
            fps_by_state: dict[str, float] = {}

            for st in AdaptiveState:
                k = st.value
                t_s = self._time_by_state[k]
                c_s = self._cpu_by_state[k]
                pct_time[k] = round(100.0 * t_s / total_t, 2) if total_t > 0 else 0.0
                # Express CPU% normalized to 100% of one core (or host total); single-core % is standard in psutil.
                cpu_pct_by_state[k] = round(100.0 * c_s / t_s, 2) if t_s > 1e-4 else 0.0
                rss_list = list(self._rss_samples_by_state[k])
                ram_mb_by_state[k] = round(sum(rss_list) / len(rss_list), 2) if rss_list else 0.0
                fps_by_state[k] = round(self._frames_by_state[k] / t_s, 2) if t_s > 1e-4 else 0.0

            lats = list(self._wake_latencies_ms)
            wake_p50 = float(np.percentile(lats, 50)) if lats else 0.0
            wake_p95 = float(np.percentile(lats, 95)) if lats else 0.0

            # Energy-saving estimate vs continuous ACTIVE operation.
            active_cpu_rate = cpu_pct_by_state.get(AdaptiveState.ACTIVE.value, 0.0)
            overall_cpu_rate = (100.0 * total_cpu / total_t) if total_t > 1e-4 else 0.0
            if active_cpu_rate > 0.5:
                saving_pct = max(0.0, min(99.0, 100.0 * (1.0 - overall_cpu_rate / active_cpu_rate)))
            else:
                # Before any ACTIVE episode, use idle time share as proxy saving vs always_on.
                idle_share = pct_time.get(AdaptiveState.IDLE.value, 0.0)
                saving_pct = round(idle_share * 0.70, 2)

            false_wake_rate = (float(false_wakes) / float(total_wakes)) if total_wakes > 0 else 0.0
            rss_now = float(self._proc.memory_info().rss) / (1024.0 * 1024.0)

            return {
                "pct_time_in_state": pct_time,
                "cpu_pct_per_state": cpu_pct_by_state,
                "ram_mb_per_state": ram_mb_by_state,
                "current_rss_mb": round(rss_now, 2),
                "fps_per_state": fps_by_state,
                "transitions": dict(self._transitions),
                "wake_latency_ms": {
                    "last": round(self._last_wake_latency_ms, 2),
                    "p50": round(wake_p50, 2),
                    "p95": round(wake_p95, 2),
                },
                "ocr_wake_warmup_ms": round(self._last_ocr_warmup_ms, 2),
                "total_wakes": total_wakes,
                "false_wakes": false_wakes,
                "false_wake_rate": round(false_wake_rate, 4),
                "missed_vehicle_count": missed_vehicles,
                "probes_run": probes_run,
                "external_triggers": external_triggers,
                "energy_saving_estimate_pct": round(saving_pct, 2),
            }


class AdaptiveStateMachine:
    """
    Thread-safe 4-state controller (IDLE -> WAKING -> ACTIVE -> COOLDOWN -> IDLE)
    with hysteresis, hangover, periodic/startup probes, external wake bypass,
    optional second-gate verification, and fail-open error handling.
    """

    def __init__(
        self,
        cfg: AdaptiveConfig,
        motion_gate: MotionGate | None = None,
        second_gate_fn: Callable[[np.ndarray], bool] | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._lock = threading.Lock()
        self._cfg = cfg
        self._motion = motion_gate or MotionGate(cfg)
        self._second_gate_fn = second_gate_fn
        self._clock = clock
        self.telemetry = ProcessTelemetry(clock=clock)

        now = clock()
        self._state = AdaptiveState.IDLE
        self._state_entered_ts = now
        self._confirm_count = 0
        self._wake_candidate_ts: float | None = None
        self._wake_result_recorded = False
        self._session_saw_vehicle = False
        self._cooldown_since: float | None = None
        self._last_probe_ts: float | None = None
        self._startup_probe_done = not cfg.probe_on_startup
        self._last_second_gate_ts = 0.0
        self._external_hold_until_ts = 0.0
        self._pending_external_reason: str | None = None

        self._total_wakes = 0
        self._false_wakes = 0
        self._missed_vehicles = 0
        self._probes_run = 0
        self._external_triggers = 0
        self._last_motion_pct: float = 0.0

    @property
    def state(self) -> AdaptiveState:
        """Current adaptive state."""
        with self._lock:
            return self._state

    @property
    def time_in_state_sec(self) -> float:
        """Elapsed monotonic seconds spent in current state."""
        with self._lock:
            return max(0.0, self._clock() - self._state_entered_ts)

    def update_config(self, new_cfg: AdaptiveConfig) -> None:
        """Hot-reload adaptive parameters safely even mid-transition."""
        with self._lock:
            self._cfg = new_cfg
            self._motion.update_config(new_cfg)
            LOGGER.info(
                "Adaptive configuration hot-reloaded in state=%s (idle_fps=%.1f, hangover=%.1fs)",
                self._state.value,
                new_cfg.idle_fps,
                new_cfg.hangover_sec,
            )

    def trigger_wake(self, reason: str = "external_trigger", hold_sec: float | None = None) -> None:
        """Force an immediate wake into ACTIVE, bypassing the motion gate."""
        now = self._clock()
        with self._lock:
            effective_hold = self._cfg.triggers.default_hold_sec if hold_sec is None else max(0.5, hold_sec)
            self._external_hold_until_ts = max(self._external_hold_until_ts, now + effective_hold)
            self._external_triggers += 1
            if self._state != AdaptiveState.ACTIVE:
                self._pending_external_reason = reason
                if self._wake_candidate_ts is None:
                    self._wake_candidate_ts = now
                self._wake_result_recorded = False
                self._transition_locked(AdaptiveState.ACTIVE, reason=reason, now=now)
                self._total_wakes += 1
                self._session_saw_vehicle = False
            else:
                LOGGER.info("External trigger '%s' extended ACTIVE hold by %.1fs", reason, effective_hold)

    def record_active_track_seen(self) -> None:
        """Mark current active session as containing at least one detected plate/vehicle."""
        with self._lock:
            self._session_saw_vehicle = True

    def record_plate_result(self, now_monotonic: float | None = None) -> None:
        """Record latency from wake start to the first plate result for this wake episode."""
        now = self._clock() if now_monotonic is None else now_monotonic
        with self._lock:
            if self._wake_candidate_ts is not None and not self._wake_result_recorded:
                self.telemetry.record_wake_latency((now - self._wake_candidate_ts) * 1000.0)
                self._wake_result_recorded = True

    def record_probe_result(self, vehicle_present: bool, now_monotonic: float | None = None) -> bool:
        """
        Handle result of a startup or periodic IDLE probe.
        Returns True if the probe triggered a wake to ACTIVE.
        """
        now = self._clock() if now_monotonic is None else now_monotonic
        with self._lock:
            if vehicle_present and self._state in (AdaptiveState.IDLE, AdaptiveState.WAKING):
                if self._wake_candidate_ts is None:
                    self._wake_candidate_ts = now
                self._wake_result_recorded = False
                self._transition_locked(AdaptiveState.ACTIVE, reason="probe_vehicle_detected", now=now)
                self._total_wakes += 1
                self._session_saw_vehicle = True
                return True
            return False

    def increment_missed_vehicles(self, count: int = 1) -> None:
        """Increment missed vehicle counter (primarily for test/eval harness reporting)."""
        with self._lock:
            self._missed_vehicles += count

    def _transition_locked(self, target: AdaptiveState, reason: str, now: float) -> None:
        prev = self._state
        if prev == target:
            return
        dwell = max(0.0, now - self._state_entered_ts)
        self._state = target
        self._state_entered_ts = now
        self.telemetry.record_transition(prev, target)
        LOGGER.info(
            "Adaptive state transition: %s -> %s (reason=%s, time_in_prev=%.2fs)",
            prev.value,
            target.value,
            reason,
            dwell,
        )

    def step(
        self,
        frame_bgr: np.ndarray,
        active_tracks: int,
        now_monotonic: float | None = None,
    ) -> tuple[StateStepDecision, MotionResult]:
        """
        Advance the adaptive state machine on a frame and return (decision, motion_result).
        """
        now = self._clock() if now_monotonic is None else now_monotonic
        motion = self._motion.evaluate(frame_bgr, now)

        with self._lock:
            self._last_motion_pct = float(motion.motion_area_pct)
            cfg = self._cfg
            prev_state = self._state

            # Fail-open safety invariant: any motion detector error immediately enters ACTIVE.
            if motion.fail_open:
                if self._wake_candidate_ts is None:
                    self._wake_candidate_ts = now
                self._wake_result_recorded = False
                if self._state != AdaptiveState.ACTIVE:
                    self._transition_locked(AdaptiveState.ACTIVE, reason="motion_fail_open", now=now)
                    self._total_wakes += 1
                    self._session_saw_vehicle = False
                self.telemetry.sample(self._state, frames_increment=1)
                return (
                    StateStepDecision(
                        state=self._state,
                        action="run_active",
                        just_woke_to_active=(prev_state != AdaptiveState.ACTIVE),
                        reason="motion_fail_open",
                        motion_pct=motion.motion_area_pct,
                    ),
                    motion,
                )

            if active_tracks > 0:
                self._session_saw_vehicle = True

            # Handle external trigger bypass if already scheduled via trigger_wake().
            ext_reason = self._pending_external_reason
            self._pending_external_reason = None
            ext_hold = now < self._external_hold_until_ts

            if self._state == AdaptiveState.IDLE:
                if self._last_probe_ts is None:
                    self._last_probe_ts = now
                # 1. Startup probe (immediate on first frame) or periodic probe.
                need_startup_probe = not self._startup_probe_done
                need_periodic_probe = (
                    cfg.probe_interval_sec > 0 and (now - self._last_probe_ts) >= cfg.probe_interval_sec
                )
                if need_startup_probe or need_periodic_probe:
                    self._startup_probe_done = True
                    self._last_probe_ts = now
                    self._probes_run += 1
                    reason = "startup_probe" if need_startup_probe else "periodic_probe"
                    self.telemetry.sample(AdaptiveState.IDLE, frames_increment=1)
                    return (
                        StateStepDecision(
                            state=AdaptiveState.IDLE,
                            action="probe",
                            just_woke_to_active=False,
                            reason=reason,
                            motion_pct=motion.motion_area_pct,
                        ),
                        motion,
                    )

                # 2. Check motion candidate inside ROI (ignoring global jump suppression).
                if not motion.suppressed and motion.motion_area_pct >= cfg.min_motion_area_pct:
                    self._wake_candidate_ts = now
                    self._wake_result_recorded = False
                    self._confirm_count = 1
                    self._transition_locked(AdaptiveState.WAKING, reason="motion_candidate", now=now)
                    if cfg.wake_confirm_frames <= 1:
                        return self._try_confirm_waking_locked(
                            frame_bgr=frame_bgr,
                            motion=motion,
                            now=now,
                            prev_state=prev_state,
                        )
                    self.telemetry.sample(AdaptiveState.WAKING, frames_increment=1)
                    return (
                        StateStepDecision(
                            state=AdaptiveState.WAKING,
                            action="skip",
                            just_woke_to_active=False,
                            reason="motion_candidate",
                            motion_pct=motion.motion_area_pct,
                        ),
                        motion,
                    )

                self.telemetry.sample(AdaptiveState.IDLE, frames_increment=1)
                return (
                    StateStepDecision(
                        state=AdaptiveState.IDLE,
                        action="skip",
                        just_woke_to_active=False,
                        reason="global_jump_suppressed" if motion.suppressed else "idle_watching",
                        motion_pct=motion.motion_area_pct,
                    ),
                    motion,
                )

            if self._state == AdaptiveState.WAKING:
                if not motion.suppressed and motion.motion_area_pct >= cfg.min_motion_area_pct:
                    self._confirm_count += 1
                    if self._confirm_count >= cfg.wake_confirm_frames:
                        return self._try_confirm_waking_locked(
                            frame_bgr=frame_bgr,
                            motion=motion,
                            now=now,
                            prev_state=prev_state,
                        )
                    self.telemetry.sample(AdaptiveState.WAKING, frames_increment=1)
                    return (
                        StateStepDecision(
                            state=AdaptiveState.WAKING,
                            action="skip",
                            just_woke_to_active=False,
                            reason="confirming_motion",
                            motion_pct=motion.motion_area_pct,
                        ),
                        motion,
                    )

                # Motion disappeared before wake_confirm_frames completed -> reject noise.
                self._confirm_count = 0
                self._wake_candidate_ts = None
                self._transition_locked(AdaptiveState.IDLE, reason="wake_noise_rejected", now=now)
                self.telemetry.sample(AdaptiveState.IDLE, frames_increment=1)
                return (
                    StateStepDecision(
                        state=AdaptiveState.IDLE,
                        action="skip",
                        just_woke_to_active=False,
                        reason="wake_noise_rejected",
                        motion_pct=motion.motion_area_pct,
                    ),
                    motion,
                )

            if self._state == AdaptiveState.ACTIVE:
                just_woke = ext_reason is not None
                min_active_elapsed = (now - self._state_entered_ts) >= cfg.min_active_sec
                if active_tracks == 0 and not ext_hold and min_active_elapsed:
                    # Also allow hysteresis motion to keep ACTIVE if traffic is actively passing.
                    hyst_thresh = cfg.min_motion_area_pct * cfg.cooldown_hysteresis_ratio
                    if motion.suppressed or motion.motion_area_pct < hyst_thresh:
                        self._cooldown_since = now
                        self._transition_locked(AdaptiveState.COOLDOWN, reason="no_active_tracks", now=now)
                        self.telemetry.sample(AdaptiveState.COOLDOWN, frames_increment=1)
                        return (
                            StateStepDecision(
                                state=AdaptiveState.COOLDOWN,
                                action="run_active",
                                just_woke_to_active=False,
                                reason="no_active_tracks",
                                motion_pct=motion.motion_area_pct,
                            ),
                            motion,
                        )

                self.telemetry.sample(AdaptiveState.ACTIVE, frames_increment=1)
                return (
                    StateStepDecision(
                        state=AdaptiveState.ACTIVE,
                        action="run_active",
                        just_woke_to_active=just_woke,
                        reason=ext_reason or "active_tracking",
                        motion_pct=motion.motion_area_pct,
                    ),
                    motion,
                )

            # AdaptiveState.COOLDOWN
            hyst_thresh = cfg.min_motion_area_pct * cfg.cooldown_hysteresis_ratio
            if active_tracks > 0:
                self._cooldown_since = None
                self._transition_locked(AdaptiveState.ACTIVE, reason="track_resumed", now=now)
                self.telemetry.sample(AdaptiveState.ACTIVE, frames_increment=1)
                return (
                    StateStepDecision(
                        state=AdaptiveState.ACTIVE,
                        action="run_active",
                        just_woke_to_active=False,
                        reason="track_resumed",
                        motion_pct=motion.motion_area_pct,
                    ),
                    motion,
                )

            if ext_hold or (not motion.suppressed and motion.motion_area_pct >= hyst_thresh):
                self._cooldown_since = None
                self._transition_locked(AdaptiveState.ACTIVE, reason="cooldown_hysteresis_motion", now=now)
                self.telemetry.sample(AdaptiveState.ACTIVE, frames_increment=1)
                return (
                    StateStepDecision(
                        state=AdaptiveState.ACTIVE,
                        action="run_active",
                        just_woke_to_active=False,
                        reason="cooldown_hysteresis_motion",
                        motion_pct=motion.motion_area_pct,
                    ),
                    motion,
                )

            cd_start = self._cooldown_since if self._cooldown_since is not None else self._state_entered_ts
            if (now - cd_start) >= cfg.hangover_sec:
                if not self._session_saw_vehicle:
                    self._false_wakes += 1
                self._session_saw_vehicle = False
                self._cooldown_since = None
                self._wake_candidate_ts = None
                self._confirm_count = 0
                self._transition_locked(AdaptiveState.IDLE, reason="hangover_expired", now=now)
                self.telemetry.sample(AdaptiveState.IDLE, frames_increment=1)
                return (
                    StateStepDecision(
                        state=AdaptiveState.IDLE,
                        action="skip",
                        just_woke_to_active=False,
                        reason="hangover_expired",
                        motion_pct=motion.motion_area_pct,
                    ),
                    motion,
                )

            self.telemetry.sample(AdaptiveState.COOLDOWN, frames_increment=1)
            return (
                StateStepDecision(
                    state=AdaptiveState.COOLDOWN,
                    action="run_active",
                    just_woke_to_active=False,
                    reason="cooldown_hangover",
                    motion_pct=motion.motion_area_pct,
                ),
                motion,
            )

    def _try_confirm_waking_locked(
        self,
        frame_bgr: np.ndarray,
        motion: MotionResult,
        now: float,
        prev_state: AdaptiveState,
    ) -> tuple[StateStepDecision, MotionResult]:
        cfg = self._cfg
        if cfg.second_gate.enabled and self._second_gate_fn is not None:
            min_gate_interval = 1.0 / max(0.1, cfg.second_gate.max_fps)
            if (now - self._last_second_gate_ts) >= min_gate_interval:
                self._last_second_gate_ts = now
                try:
                    has_vehicle = self._second_gate_fn(frame_bgr)
                except Exception as exc:
                    LOGGER.error("Second gate error (%s); failing open", exc)
                    has_vehicle = True
                if not has_vehicle:
                    self._confirm_count = 0
                    self._wake_candidate_ts = None
                    self._false_wakes += 1
                    self._total_wakes += 1
                    self._transition_locked(AdaptiveState.IDLE, reason="second_gate_rejected", now=now)
                    self.telemetry.sample(AdaptiveState.IDLE, frames_increment=1)
                    return (
                        StateStepDecision(
                            state=AdaptiveState.IDLE,
                            action="skip",
                            just_woke_to_active=False,
                            reason="second_gate_rejected",
                            motion_pct=motion.motion_area_pct,
                        ),
                        motion,
                    )

        self._confirm_count = 0
        self._session_saw_vehicle = False
        self._transition_locked(AdaptiveState.ACTIVE, reason="motion_confirmed", now=now)
        self._total_wakes += 1
        self.telemetry.sample(AdaptiveState.ACTIVE, frames_increment=1)
        return (
            StateStepDecision(
                state=AdaptiveState.ACTIVE,
                action="run_active",
                just_woke_to_active=(prev_state != AdaptiveState.ACTIVE),
                reason="motion_confirmed",
                motion_pct=motion.motion_area_pct,
            ),
            motion,
        )

    def snapshot(self) -> dict[str, Any]:
        """Snapshot adaptive state, dwell time, and full telemetry for /health and heartbeats."""
        with self._lock:
            now = self._clock()
            state_name = self._state.value
            dwell = round(max(0.0, now - self._state_entered_ts), 2)
            total_wakes = self._total_wakes
            false_wakes = self._false_wakes
            missed = self._missed_vehicles
            probes = self._probes_run
            ext = self._external_triggers
            last_motion = self._last_motion_pct

        stats = self.telemetry.snapshot(
            total_wakes=total_wakes,
            false_wakes=false_wakes,
            missed_vehicles=missed,
            probes_run=probes,
            external_triggers=ext,
        )
        stats["state"] = state_name
        stats["time_in_state_sec"] = dwell
        stats["last_motion_pct"] = round(last_motion, 2)
        return stats


class ExternalTriggerWatcher:
    """
    Optional external loop/radar/GPIO/MQTT trigger bridge calling state_machine.trigger_wake().
    Loads MQTT only when triggers.mqtt_enabled=True.
    """

    def __init__(
        self,
        cfg: TriggerConfig,
        camera_id: str,
        mqtt_host: str | None,
        mqtt_port: int,
        state_machine: AdaptiveStateMachine,
    ) -> None:
        self._cfg = cfg
        self._camera_id = camera_id
        self._mqtt_host = mqtt_host
        self._mqtt_port = mqtt_port
        self._sm = state_machine
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self._mqtt_client: Any = None
        self._last_gpio_mtime: float = 0.0

    def start(self) -> None:
        """Start configured background trigger listeners."""
        if self._cfg.gpio_trigger_file is not None:
            t = threading.Thread(target=self._watch_gpio_file, name="gpio-trigger", daemon=True)
            self._threads.append(t)
            t.start()

        if self._cfg.mqtt_enabled and self._mqtt_host:
            self._start_mqtt()

    def _watch_gpio_file(self) -> None:
        path = self._cfg.gpio_trigger_file
        assert isinstance(path, Path)
        while not self._stop.is_set():
            try:
                if path.is_file():
                    st = path.stat()
                    if st.st_mtime > self._last_gpio_mtime:
                        self._last_gpio_mtime = st.st_mtime
                        content = path.read_text(encoding="utf-8", errors="ignore").strip().lower()
                        if content in ("1", "true", "wake", "trigger", "high"):
                            self._sm.trigger_wake(reason="gpio_file_trigger")
            except OSError as exc:
                LOGGER.warning("GPIO trigger file watch error: %s", exc)
            self._stop.wait(timeout=0.1)

    def _start_mqtt(self) -> None:
        import importlib

        mqtt_mod = importlib.import_module("paho.mqtt.client")
        topic = self._cfg.mqtt_topic.format(camera_id=self._camera_id)
        client = mqtt_mod.Client(
            callback_api_version=mqtt_mod.CallbackAPIVersion.VERSION2,
            client_id=f"anpr-trigger-{self._camera_id}",
        )

        def _on_connect(_client: Any, _userdata: Any, _flags: Any, rc: Any, _props: Any = None) -> None:
            if rc == 0:
                _client.subscribe(topic)
                LOGGER.info("Subscribed to MQTT wake trigger topic '%s'", topic)

        def _on_message(_client: Any, _userdata: Any, msg: Any) -> None:
            payload = msg.payload.decode("utf-8", errors="ignore").strip()
            LOGGER.info("Received MQTT wake trigger on '%s': %s", msg.topic, payload[:64])
            self._sm.trigger_wake(reason="mqtt_trigger")

        client.on_connect = _on_connect
        client.on_message = _on_message
        client.connect_async(str(self._mqtt_host), self._mqtt_port, keepalive=60)
        client.loop_start()
        self._mqtt_client = client

    def stop(self) -> None:
        """Stop trigger listeners cleanly."""
        self._stop.set()
        for t in self._threads:
            t.join(timeout=1.0)
        if self._mqtt_client is not None:
            try:
                self._mqtt_client.loop_stop()
                self._mqtt_client.disconnect()
            except Exception:
                pass
