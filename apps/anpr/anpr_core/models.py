"""Model cache downloading, ONNX Runtime provider selection, and detector/OCR wrappers."""

from __future__ import annotations

import gc
import logging
import threading
import time
from collections.abc import Callable, Mapping, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Protocol, cast

import numpy as np
import onnxruntime as ort
from fast_alpr.base import BaseOCR, DetectionResult, OcrResult
from fast_alpr.default_ocr import DefaultOCR
from fast_plate_ocr.inference import hub as ocr_hub
from open_image_models.detection.core import hub as det_hub
from open_image_models.detection.core.base import ObjectDetector
from open_image_models.detection.factory import create_detector

from anpr_core.config import ModelsConfig, SecondGateConfig

LOGGER = logging.getLogger(__name__)


class ModelLoadError(RuntimeError):
    """Raised when required ANPR models cannot be resolved or loaded."""


class DetectorProtocol(Protocol):
    """Minimal detector interface required by the ANPR pipeline."""

    def predict(self, frame: np.ndarray) -> list[DetectionResult]:
        """Run plate detection on a BGR frame."""


class OcrProtocol(Protocol):
    """Minimal OCR interface required by the ANPR pipeline."""

    def predict(self, cropped_plate: np.ndarray) -> OcrResult | None:
        """Run OCR on a cropped BGR plate image."""


@dataclass(frozen=True)
class ResolvedModelPaths:
    """Resolved local filesystem paths for detector and OCR ONNX assets."""

    detector_path: Path
    detector_label: str
    detector_backend: str
    detector_class_labels: tuple[str, ...]
    ocr_model_path: Path
    ocr_config_path: Path
    ocr_label: str


@dataclass(frozen=True)
class OcrReading:
    """Decoded OCR text and aligned per-character confidence scores."""

    text: str
    char_confidences: list[float]
    avg_confidence: float


def select_ort_providers(
    device: str = "auto",
    explicit_providers: Sequence[str] | None = None,
) -> list[str]:
    """
    Select ONNX Runtime execution providers.

    In 'auto' mode, prefers CUDAExecutionProvider -> OpenVINOExecutionProvider -> CPUExecutionProvider
    based on providers available in the current runtime.
    """
    available = ort.get_available_providers()
    if explicit_providers:
        selected = [p for p in explicit_providers if p in available]
        if not selected:
            raise ModelLoadError(
                f"None of requested ONNX Runtime providers {list(explicit_providers)} are available; "
                f"available={available}"
            )
        if "CPUExecutionProvider" in available and "CPUExecutionProvider" not in selected:
            selected.append("CPUExecutionProvider")
        return selected

    normalized = device.lower()
    if normalized == "auto":
        preferred_order = (
            "CUDAExecutionProvider",
            "OpenVINOExecutionProvider",
            "CPUExecutionProvider",
        )
        selected = [p for p in preferred_order if p in available]
        return selected or list(available)

    if normalized == "cuda":
        if "CUDAExecutionProvider" not in available:
            raise ModelLoadError(
                f"CUDAExecutionProvider requested (device=cuda), but available providers are {available}"
            )
        providers = ["CUDAExecutionProvider"]
        if "CPUExecutionProvider" in available:
            providers.append("CPUExecutionProvider")
        return providers

    if normalized == "openvino":
        if "OpenVINOExecutionProvider" not in available:
            raise ModelLoadError(
                f"OpenVINOExecutionProvider requested (device=openvino), but available providers are {available}"
            )
        providers = ["OpenVINOExecutionProvider"]
        if "CPUExecutionProvider" in available:
            providers.append("CPUExecutionProvider")
        return providers

    if normalized in ("directml", "coreml"):
        target = "DmlExecutionProvider" if normalized == "directml" else "CoreMLExecutionProvider"
        if target not in available:
            LOGGER.warning(
                "%s requested (provider=%s), but available=%s; falling back to CPUExecutionProvider",
                target,
                normalized,
                available,
            )
            return ["CPUExecutionProvider"]
        providers = [target]
        if "CPUExecutionProvider" in available:
            providers.append("CPUExecutionProvider")
        return providers

    if normalized == "cpu":
        if "CPUExecutionProvider" not in available:
            raise ModelLoadError(f"CPUExecutionProvider unavailable; available={available}")
        return ["CPUExecutionProvider"]

    raise ModelLoadError(f"Unsupported device selection: {device}")


def verify_provider_parity(
    candidate_providers: Sequence[str],
    eval_fn: Callable[[list[str]], tuple[str, bool]] | None = None,
) -> list[str]:
    """Verify an accelerator provider matches CPUExecutionProvider on plate text and validity."""
    cand = list(candidate_providers)
    if not cand or cand == ["CPUExecutionProvider"] or eval_fn is None:
        return cand or ["CPUExecutionProvider"]
    try:
        cpu_res = eval_fn(["CPUExecutionProvider"])
        acc_res = eval_fn(cand)
        if acc_res == cpu_res:
            return cand
        LOGGER.warning(
            "Accelerator parity mismatch (%s=%s vs CPU=%s); falling back to CPUExecutionProvider",
            cand[0],
            acc_res,
            cpu_res,
        )
    except Exception as exc:
        LOGGER.warning(
            "Accelerator parity check failed (%s): %s; falling back to CPUExecutionProvider",
            cand[0],
            exc,
        )
    return ["CPUExecutionProvider"]


def build_session_options(config: ModelsConfig) -> ort.SessionOptions:
    """Build ONNX Runtime session options with bounded thread counts."""
    opts = ort.SessionOptions()
    opts.graph_optimization_level = ort.GraphOptimizationLevel.ORT_ENABLE_ALL
    if config.intra_op_threads > 0:
        opts.intra_op_num_threads = config.intra_op_threads
    if config.inter_op_threads > 0:
        opts.inter_op_num_threads = config.inter_op_threads
    return opts


def _cached_detector_path(config: ModelsConfig) -> tuple[Path, det_hub.DetectorBackend, tuple[str, ...]]:
    model_name = config.detector_model
    if model_name not in det_hub.DETECTION_MODELS:
        available = ", ".join(sorted(det_hub.DETECTION_MODELS))
        raise ModelLoadError(f"Unknown detector_model '{model_name}'. Available: [{available}]")
    spec = det_hub.DETECTION_MODELS[model_name]
    filename = spec.url.split("/")[-1]
    target = config.cache_dir / "detector" / model_name / filename
    labels = (
        tuple(spec.class_labels.values())
        if isinstance(spec.class_labels, Mapping)
        else tuple(spec.class_labels)
    )
    return target, spec.backend, labels


def _cached_ocr_paths(config: ModelsConfig) -> tuple[Path, Path]:
    model_name = config.ocr_model
    if model_name not in ocr_hub.AVAILABLE_ONNX_MODELS:
        available = ", ".join(sorted(ocr_hub.AVAILABLE_ONNX_MODELS))
        raise ModelLoadError(f"Unknown ocr_model '{model_name}'. Available: [{available}]")
    model_url, cfg_url = ocr_hub.AVAILABLE_ONNX_MODELS[model_name]
    save_dir = config.cache_dir / "ocr" / model_name
    return save_dir / model_url.split("/")[-1], save_dir / cfg_url.split("/")[-1]


def download_models(config: ModelsConfig, force: bool = False) -> ResolvedModelPaths:
    """
    Pre-fetch detector and OCR ONNX models into the local model cache directory.

    Skips hub downloads for any model where a custom local override path is configured.
    """
    config.cache_dir.mkdir(parents=True, exist_ok=True)

    if config.detector_model_path is not None:
        det_path = config.detector_model_path
        if not det_path.is_file():
            raise ModelLoadError(f"Custom detector_model_path does not exist: {det_path}")
        det_backend: det_hub.DetectorBackend = config.detector_backend
        det_labels = tuple(config.detector_class_labels)
        det_name = det_path.name
    else:
        det_target, det_backend, det_labels = _cached_detector_path(config)
        LOGGER.info("Ensuring detector model '%s' in %s", config.detector_model, det_target.parent)
        det_path = det_hub.download_model(
            model_name=cast(det_hub.DetectionModelName, config.detector_model),
            save_directory=det_target.parent,
            force_download=force,
        )
        if not det_path.is_file() or det_path.stat().st_size == 0:
            raise ModelLoadError(f"Downloaded detector model is missing or empty: {det_path}")
        det_name = config.detector_model

    if config.ocr_model_path is not None and config.ocr_config_path is not None:
        ocr_path = config.ocr_model_path
        ocr_cfg_path = config.ocr_config_path
        if not ocr_path.is_file() or not ocr_cfg_path.is_file():
            raise ModelLoadError(
                f"Custom OCR model/config path missing: model={ocr_path}, config={ocr_cfg_path}"
            )
        ocr_name = ocr_path.name
    else:
        ocr_target, _ = _cached_ocr_paths(config)
        LOGGER.info("Ensuring OCR model '%s' in %s", config.ocr_model, ocr_target.parent)
        ocr_path, ocr_cfg_path = ocr_hub.download_model(
            model_name=cast(ocr_hub.OcrModel, config.ocr_model),
            save_directory=ocr_target.parent,
            force_download=force,
        )
        if (
            not ocr_path.is_file()
            or ocr_path.stat().st_size == 0
            or not ocr_cfg_path.is_file()
            or ocr_cfg_path.stat().st_size == 0
        ):
            raise ModelLoadError(f"Downloaded OCR model/config missing or empty: {ocr_path}")
        ocr_name = config.ocr_model

    return ResolvedModelPaths(
        detector_path=det_path,
        detector_label=det_name,
        detector_backend=det_backend,
        detector_class_labels=det_labels,
        ocr_model_path=ocr_path,
        ocr_config_path=ocr_cfg_path,
        ocr_label=ocr_name,
    )


def resolve_local_models(config: ModelsConfig) -> ResolvedModelPaths:
    """
    Resolve model files from custom overrides or the local cache without network access,
    unless allow_download_on_start is explicitly enabled.
    """
    if config.detector_model_path is not None:
        det_path = config.detector_model_path
        if not det_path.is_file():
            raise ModelLoadError(f"Custom detector_model_path not found: {det_path}")
        det_backend: det_hub.DetectorBackend = config.detector_backend
        det_labels = tuple(config.detector_class_labels)
        det_name = det_path.name
    else:
        det_path, det_backend, det_labels = _cached_detector_path(config)
        det_name = config.detector_model
        if not det_path.is_file() or det_path.stat().st_size == 0:
            if config.allow_download_on_start:
                LOGGER.warning("Detector missing from cache; downloading '%s' on startup", det_name)
                return download_models(config, force=False)
            raise ModelLoadError(
                f"Detector model '{det_name}' not found in local cache ({det_path}). "
                "Run with --download-models first or provide models.detector_model_path."
            )

    if config.ocr_model_path is not None and config.ocr_config_path is not None:
        ocr_path = config.ocr_model_path
        ocr_cfg_path = config.ocr_config_path
        if not ocr_path.is_file() or not ocr_cfg_path.is_file():
            raise ModelLoadError(
                f"Custom OCR files not found: model={ocr_path}, config={ocr_cfg_path}"
            )
        ocr_name = ocr_path.name
    else:
        ocr_path, ocr_cfg_path = _cached_ocr_paths(config)
        ocr_name = config.ocr_model
        if (
            not ocr_path.is_file()
            or ocr_path.stat().st_size == 0
            or not ocr_cfg_path.is_file()
            or ocr_cfg_path.stat().st_size == 0
        ):
            if config.allow_download_on_start:
                LOGGER.warning("OCR model missing from cache; downloading '%s' on startup", ocr_name)
                return download_models(config, force=False)
            raise ModelLoadError(
                f"OCR model '{ocr_name}' not found in local cache ({ocr_path}). "
                "Run with --download-models first or provide models.ocr_model_path & models.ocr_config_path."
            )

    return ResolvedModelPaths(
        detector_path=det_path,
        detector_label=det_name,
        detector_backend=det_backend,
        detector_class_labels=det_labels,
        ocr_model_path=ocr_path,
        ocr_config_path=ocr_cfg_path,
        ocr_label=ocr_name,
    )


class _ObjectDetectorAdapter:
    """Adapt open_image_models ObjectDetector to DetectorProtocol."""

    def __init__(self, detector: ObjectDetector) -> None:
        self._detector = detector

    def predict(self, frame: np.ndarray) -> list[DetectionResult]:
        result = self._detector.predict(frame)
        if not result:
            return []
        if isinstance(result[0], list):
            return cast(list[DetectionResult], result[0])
        return cast(list[DetectionResult], result)


class AlprEngine:
    """Encapsulates loaded ONNX detector and OCR models for thread-safe inference."""

    def __init__(
        self,
        detector: DetectorProtocol,
        ocr: BaseOCR | OcrProtocol,
        detector_version: str,
        ocr_version: str,
        providers: list[str],
        ocr_loader: Callable[[], BaseOCR | OcrProtocol] | None = None,
    ) -> None:
        self._detector = detector
        self._ocr: BaseOCR | OcrProtocol | None = ocr
        self._ocr_loader = ocr_loader
        self._detect_lock = threading.Lock()
        self._ocr_lock = threading.RLock()
        self.providers = providers
        self._pad_char: str = "_"
        self._refresh_pad_char(ocr)
        self.model_versions: dict[str, str] = {
            "detector": detector_version,
            "ocr": ocr_version,
        }

    def _refresh_pad_char(self, ocr: BaseOCR | OcrProtocol) -> None:
        ocr_inner = getattr(ocr, "ocr_model", None)
        ocr_cfg = getattr(ocr_inner, "config", None)
        pad_char = getattr(ocr_cfg, "pad_char", None)
        if isinstance(pad_char, str) and pad_char:
            self._pad_char = pad_char

    @property
    def is_ocr_loaded(self) -> bool:
        """Return True if OCR session is currently resident in memory."""
        with self._ocr_lock:
            return self._ocr is not None

    def unload_ocr(self) -> bool:
        """Unload OCR ONNX session during long IDLE periods when ocr_loader is available."""
        with self._ocr_lock:
            if self._ocr is None or self._ocr_loader is None:
                return False
            self._ocr = None
        gc.collect()
        LOGGER.info("Unloaded OCR ONNX session to reduce idle memory")
        return True

    def ensure_ocr_loaded(self) -> float:
        """Reload and warm up the OCR ONNX session if unloaded. Returns warmup time in ms."""
        with self._ocr_lock:
            if self._ocr is not None:
                return 0.0
            if self._ocr_loader is None:
                raise ModelLoadError("OCR was unloaded without an ocr_loader configured")
            t0 = time.perf_counter()
            loaded = self._ocr_loader()
            # Warm up ORT execution buffers on a tiny dummy plate patch.
            dummy = np.zeros((64, 128, 3), dtype=np.uint8)
            loaded.predict(dummy)
            self._ocr = loaded
            self._refresh_pad_char(loaded)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            LOGGER.info("Reloaded & warmed up OCR session in %.1f ms", elapsed_ms)
            return elapsed_ms

    @classmethod
    def from_config(cls, config: ModelsConfig) -> AlprEngine:
        """Instantiate ONNX Runtime detector and OCR sessions from local models."""
        paths = resolve_local_models(config)
        providers = select_ort_providers(config.device, config.providers)
        sess_options = build_session_options(config)

        LOGGER.info(
            "Loading detector='%s' (%s), ocr='%s', providers=%s",
            paths.detector_label,
            paths.detector_backend,
            paths.ocr_label,
            providers,
        )

        raw_detector = create_detector(
            paths.detector_path,
            backend=cast(det_hub.DetectorBackend, paths.detector_backend),
            class_labels=paths.detector_class_labels,
            conf_thresh=config.detector_conf_thresh,
            providers=providers,
            sess_options=sess_options,
        )

        def _load_ocr() -> DefaultOCR:
            return DefaultOCR(
                hub_ocr_model=None,
                providers=providers,
                sess_options=sess_options,
                model_path=paths.ocr_model_path,
                config_path=paths.ocr_config_path,
                force_download=False,
            )

        ocr = _load_ocr()
        return cls(
            detector=_ObjectDetectorAdapter(raw_detector),
            ocr=ocr,
            detector_version=paths.detector_label,
            ocr_version=paths.ocr_label,
            providers=providers,
            ocr_loader=_load_ocr,
        )

    def detect(self, frame: np.ndarray) -> list[DetectionResult]:
        """Run license plate detection on a BGR image."""
        with self._detect_lock:
            return self._detector.predict(frame)

    def recognize(self, crop_bgr: np.ndarray) -> OcrReading | None:
        """Run OCR on a cropped BGR plate image and return aligned per-character confidences."""
        if crop_bgr is None or crop_bgr.size == 0:
            return None
        with self._ocr_lock:
            if self._ocr is None:
                self.ensure_ocr_loaded()
            ocr_session = self._ocr
            assert ocr_session is not None
            result = ocr_session.predict(crop_bgr)
        if result is None:
            return None

        text = (result.text or "").strip()
        if not text:
            return None

        raw_conf = result.confidence
        if isinstance(raw_conf, list):
            # fast-plate-ocr returns char_probs for max_plate_slots even after rstrip(pad_char).
            # Align strictly to decoded non-pad characters without fabricating or padding characters.
            pairs = [
                (ch, float(raw_conf[idx]))
                for idx, ch in enumerate(text)
                if idx < len(raw_conf) and ch != self._pad_char
            ]
            if not pairs:
                return None
            clean_text = "".join(ch for ch, _ in pairs)
            aligned_probs = [prob for _, prob in pairs]
        else:
            clean_text = text.replace(self._pad_char, "")
            if not clean_text:
                return None
            aligned_probs = [float(raw_conf)] * len(clean_text)

        avg_conf = sum(aligned_probs) / len(aligned_probs)
        return OcrReading(text=clean_text, char_confidences=aligned_probs, avg_confidence=avg_conf)


def download_second_gate_model(
    models_cfg: ModelsConfig,
    gate_cfg: SecondGateConfig,
    force: bool = False,
) -> Path | None:
    """Pre-fetch optional second-gate ONNX model into local cache."""
    if not gate_cfg.enabled:
        return None
    if gate_cfg.model_path is not None:
        if not gate_cfg.model_path.is_file():
            raise ModelLoadError(f"Custom second_gate.model_path not found: {gate_cfg.model_path}")
        return gate_cfg.model_path

    if gate_cfg.model not in det_hub.DETECTION_MODELS:
        available = ", ".join(sorted(det_hub.DETECTION_MODELS))
        raise ModelLoadError(f"Unknown second_gate.model '{gate_cfg.model}'. Available: [{available}]")
    save_dir = models_cfg.cache_dir / "second_gate" / gate_cfg.model
    path = det_hub.download_model(
        model_name=gate_cfg.model,
        save_directory=save_dir,
        force_download=force,
    )
    if not path.is_file() or path.stat().st_size == 0:
        raise ModelLoadError(f"Downloaded second_gate model missing or empty: {path}")
    return path


class SecondGateDetector:
    """Lightweight ONNX vehicle/plate verification gate run only after motion trigger passes."""

    def __init__(
        self,
        detector: DetectorProtocol,
        conf_thresh: float,
        target_labels: list[str] | None = None,
    ) -> None:
        self._detector = detector
        self._conf_thresh = conf_thresh
        self._targets = {lbl.lower() for lbl in target_labels} if target_labels else None

    @classmethod
    def from_config(
        cls,
        models_cfg: ModelsConfig,
        gate_cfg: SecondGateConfig,
    ) -> SecondGateDetector:
        """Load local cached or custom second-gate ONNX model."""
        providers = select_ort_providers(models_cfg.device, models_cfg.providers)
        sess_options = build_session_options(models_cfg)
        if gate_cfg.model_path is not None:
            path = gate_cfg.model_path
            if not path.is_file():
                raise ModelLoadError(f"Custom second_gate.model_path not found: {path}")
            backend: det_hub.DetectorBackend = gate_cfg.backend
            labels: tuple[str, ...] | Mapping[int, str] = tuple(gate_cfg.class_labels)
        else:
            if gate_cfg.model not in det_hub.DETECTION_MODELS:
                raise ModelLoadError(f"Unknown second_gate.model '{gate_cfg.model}'")
            spec = det_hub.DETECTION_MODELS[gate_cfg.model]
            filename = spec.url.split("/")[-1]
            path = models_cfg.cache_dir / "second_gate" / gate_cfg.model / filename
            if not path.is_file() or path.stat().st_size == 0:
                if models_cfg.allow_download_on_start:
                    path = det_hub.download_model(gate_cfg.model, save_directory=path.parent, force_download=False)
                else:
                    raise ModelLoadError(
                        f"Second-gate model '{gate_cfg.model}' missing from {path}. "
                        "Run --download-models first."
                    )
            backend = spec.backend
            labels = (
                tuple(spec.class_labels.values())
                if isinstance(spec.class_labels, Mapping)
                else tuple(spec.class_labels)
            )

        raw = create_detector(
            path,
            backend=backend,
            class_labels=labels,
            conf_thresh=gate_cfg.conf_thresh,
            providers=providers,
            sess_options=sess_options,
        )
        return cls(
            detector=_ObjectDetectorAdapter(raw),
            conf_thresh=gate_cfg.conf_thresh,
            target_labels=gate_cfg.target_labels,
        )

    def has_vehicle(self, frame_bgr: np.ndarray) -> bool:
        """Return True if a qualifying vehicle or plate detection appears in the frame."""
        dets = self._detector.predict(frame_bgr)
        for det in dets:
            if det.confidence < self._conf_thresh:
                continue
            if self._targets is None or det.label.lower() in self._targets:
                return True
        return False

