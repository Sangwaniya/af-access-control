"""Production-grade ANPR CLI entry point."""

from __future__ import annotations

import argparse
import logging
import sys
from pathlib import Path
from typing import Any

from anpr_core.config import AnprConfig, ConfigError, load_config
from anpr_core.dev_mode import run_dev, run_sim_rtsp, run_simulate
from anpr_core.diagnose import diagnose_folder
from anpr_core.logging_setup import configure_logging
from anpr_core.models import ModelLoadError, download_models, download_second_gate_model
from anpr_core.runner import run_bench, run_bench_adaptive, run_eval, run_live, run_self_test

LOGGER = logging.getLogger("anpr")


def build_parser() -> argparse.ArgumentParser:
    """Build command-line argument parser."""
    parser = argparse.ArgumentParser(
        prog="anpr.py",
        description="Production-grade plug-in Automatic Number Plate Recognition (ANPR) service.",
    )
    parser.add_argument(
        "--source",
        type=str,
        default=None,
        help="Video source: camera index (0), rtsp:// URL, or file path",
    )
    parser.add_argument("--config", type=Path, default=None, help="Path to YAML config file")
    parser.add_argument(
        "--power-mode",
        type=str,
        choices=["always_on", "adaptive"],
        default=None,
        help="Processing power mode (always_on or event-driven adaptive)",
    )
    parser.add_argument(
        "--substream-source",
        type=str,
        default=None,
        help="Optional low-res sub-stream source for adaptive IDLE watching",
    )
    parser.add_argument(
        "--idle-decode-mode",
        type=str,
        choices=["auto", "substream", "keyframe_only", "hwaccel", "skip_infer"],
        default=None,
        help="Adaptive IDLE decode-cost reduction mode",
    )
    parser.add_argument("--camera-id", type=str, default=None, help="Override camera identifier")
    parser.add_argument(
        "--country",
        type=str,
        choices=["IN", "GENERIC"],
        default=None,
        help="Override plate validation country",
    )
    parser.add_argument(
        "--device",
        type=str,
        choices=["auto", "cuda", "openvino", "coreml", "cpu"],
        default=None,
        help="ONNX Runtime execution device",
    )
    parser.add_argument("--model-cache-dir", type=Path, default=None, help="Directory for cached ONNX models")
    parser.add_argument("--detector-model", type=str, default=None, help="Hub detector model name")
    parser.add_argument("--detector-model-path", type=Path, default=None, help="Custom local detector .onnx path")
    parser.add_argument("--ocr-model", type=str, default=None, help="Hub OCR model name")
    parser.add_argument("--ocr-model-path", type=Path, default=None, help="Custom local OCR .onnx path")
    parser.add_argument(
        "--ocr-config-path",
        type=Path,
        default=None,
        help="Custom local OCR plate config .yaml path",
    )
    parser.add_argument("--min-confidence", type=float, default=None, help="Override voter min_avg_confidence")
    parser.add_argument("--output-dir", type=Path, default=None, help="Override storage output directory")
    parser.add_argument(
        "--log-level",
        type=str,
        choices=["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"],
        default=None,
        help="Logging verbosity level",
    )

    mode_group = parser.add_mutually_exclusive_group()
    mode_group.add_argument(
        "--download-models",
        action="store_true",
        help="Pre-fetch models into local cache and exit",
    )
    mode_group.add_argument("--self-test", action="store_true", help="Verify models, camera, inference, and sinks")
    mode_group.add_argument("--bench", action="store_true", help="Benchmark per-stage FPS and p50/p95 latency")
    mode_group.add_argument(
        "--bench-adaptive",
        action="store_true",
        help="Benchmark adaptive IDLE vs ACTIVE vs always_on CPU, RAM, and OCR wake latency",
    )
    mode_group.add_argument(
        "--eval",
        type=Path,
        default=None,
        metavar="FOLDER",
        help="Evaluate labelled plate images in FOLDER",
    )
    mode_group.add_argument(
        "--diagnose",
        type=Path,
        default=None,
        metavar="FOLDER",
        help="Run Phase 0 failure diagnosis on FOLDER (writes diagnosis.csv + diagnosis.html)",
    )
    mode_group.add_argument(
        "--dev",
        action="store_true",
        help="Run macOS/dev foreground mode with ./dev-data, engine, API, and display UI",
    )
    mode_group.add_argument(
        "--simulate",
        action="store_true",
        help="Generate synthetic vehicle events (civilian, blocked, multi, degraded) for display testing",
    )
    mode_group.add_argument(
        "--sim-rtsp",
        action="store_true",
        help="Restream webcam or video file over local RTSP (requires ffmpeg + mediamtx)",
    )

    parser.add_argument("--force-download", action="store_true", help="Force re-download with --download-models")
    parser.add_argument("--dev-fullscreen", action="store_true", help="Open display UI fullscreen in dev mode")
    parser.add_argument("--screen", type=int, default=0, help="Target monitor index for --dev-fullscreen")
    parser.add_argument("--no-browser", action="store_true", help="Do not auto-open browser in --dev/--simulate")
    parser.add_argument(
        "--show",
        action="store_true",
        help="Display live annotated OpenCV window (q quit, p pause, s snapshot)",
    )
    parser.add_argument("--bench-frames", type=int, default=50, help="Number of frames for --bench")
    parser.add_argument(
        "--eval-cropped",
        action="store_true",
        help="Fallback to treating eval images as cropped plates when detector finds none",
    )
    return parser


def _build_cli_overrides(args: argparse.Namespace) -> dict[str, Any]:
    overrides: dict[str, Any] = {}

    def _set(section: str, key: str, value: Any) -> None:
        if value is not None:
            overrides.setdefault(section, {})[key] = value

    _set("camera", "source", args.source)
    _set("camera", "substream_source", args.substream_source)
    _set("camera", "camera_id", args.camera_id)
    _set("adaptive", "idle_decode_mode", args.idle_decode_mode)
    if args.power_mode is not None:
        overrides["power_mode"] = args.power_mode
    _set("validation", "country", args.country)
    _set("models", "device", args.device)
    _set("models", "cache_dir", args.model_cache_dir)
    _set("models", "detector_model", args.detector_model)
    _set("models", "detector_model_path", args.detector_model_path)
    _set("models", "ocr_model", args.ocr_model)
    _set("models", "ocr_model_path", args.ocr_model_path)
    _set("models", "ocr_config_path", args.ocr_config_path)
    _set("voter", "min_avg_confidence", args.min_confidence)
    _set("storage", "output_dir", args.output_dir)
    _set("logging", "level", args.log_level)
    return overrides


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint returning process exit code."""
    parser = build_parser()
    args = parser.parse_args(argv)

    # Configure early logging for startup validation failures before full config loads.
    configure_logging(level=args.log_level or "INFO")

    try:
        config = load_config(config_path=args.config, cli_overrides=_build_cli_overrides(args))
    except ConfigError as exc:
        LOGGER.error("%s", exc)
        return 2

    configure_logging(
        level=config.logging.level,
        log_file=config.logging.file,
        max_bytes=config.logging.max_bytes,
        backup_count=config.logging.backup_count,
        secrets=config.secret_values(),
    )

    try:
        if args.download_models:
            paths = download_models(config.models, force=args.force_download)
            sg_path = download_second_gate_model(
                config.models,
                config.adaptive.second_gate,
                force=args.force_download,
            )
            sg_line = f"  second_gate: {sg_path}\n" if sg_path is not None else ""
            sys.stdout.write(
                f"Models ready in {config.models.cache_dir}:\n"
                f"  detector ({paths.detector_label}): {paths.detector_path}\n"
                f"  ocr ({paths.ocr_label}): {paths.ocr_model_path}\n"
                f"  ocr_config: {paths.ocr_config_path}\n"
                f"{sg_line}"
            )
            sys.stdout.flush()
            return 0

        if args.self_test:
            return run_self_test(config)

        if args.bench:
            return run_bench(
                config,
                num_frames=max(1, args.bench_frames),
                use_source=args.source is not None,
            )

        if args.bench_adaptive:
            return run_bench_adaptive(config, num_frames=max(20, args.bench_frames))

        if args.eval is not None:
            return run_eval(config, folder=args.eval, cropped_fallback=args.eval_cropped)

        if args.diagnose is not None:
            import json

            summary = diagnose_folder(args.diagnose, config)
            sys.stdout.write(json.dumps(summary, indent=2) + "\n")
            return 0

        cli_overrides = _build_cli_overrides(args)

        def _reload_cfg() -> AnprConfig:
            return load_config(config_path=args.config, cli_overrides=cli_overrides)

        if args.dev:
            return run_dev(
                config,
                fullscreen=args.dev_fullscreen,
                screen_index=max(0, args.screen),
                open_browser=not args.no_browser,
                config_reload_fn=_reload_cfg,
            )

        if args.simulate:
            return run_simulate(
                config,
                fullscreen=args.dev_fullscreen,
                screen_index=max(0, args.screen),
                open_browser=not args.no_browser,
            )

        if args.sim_rtsp:
            return run_sim_rtsp(source=str(args.source or "0"))

        return run_live(config, show=args.show, config_reload_fn=_reload_cfg)
    except ModelLoadError as exc:
        LOGGER.error("Model error: %s", exc)
        return 1
    except Exception as exc:
        LOGGER.exception("Unhandled fatal error: %s", exc)
        return 1


if __name__ == "__main__":
    sys.exit(main())
