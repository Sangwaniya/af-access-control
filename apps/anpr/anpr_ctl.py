"""Cross-platform ANPR control CLI (services, diagnostics, camera/display, wizard)."""

from __future__ import annotations

import argparse
import getpass
import hashlib
import io
import json
import os
import secrets
import sys
import tarfile
from datetime import datetime, timezone
from pathlib import Path

import psutil
import yaml

from anpr_core.config import load_config
from anpr_core.diagnose import diagnose_folder
from anpr_core.display_server import get_lan_ip
from anpr_core.platform import get_platform_backend
from anpr_core.runner import run_self_test

SYSTEMD_UNITS = ("anpr-engine.service", "anpr-display.service", "anpr-kiosk.service")


def _cmd_camera_list() -> int:
    backend = get_platform_backend()
    cams = backend.list_cameras()
    if not cams:
        sys.stdout.write("No local cameras detected.\n")
        return 0
    for cam in cams:
        note = " [WARNING: Continuity Camera / iPhone]" if cam.is_continuity_camera else ""
        sys.stdout.write(f"[{cam.index}] {cam.name} ({cam.backend}){note}\n")
    return 0


def _cmd_display_list() -> int:
    backend = get_platform_backend()
    displays = backend.list_displays()
    for disp in displays:
        pri = " [PRIMARY]" if disp.is_primary else ""
        sys.stdout.write(f"[{disp.index}] {disp.name} {disp.resolution}{pri}\n")
    return 0


def _cmd_display_url(config_path: Path | None) -> int:
    cfg = load_config(config_path)
    sys.stdout.write(f"Local display: http://127.0.0.1:{cfg.display.port}/display\n")
    if cfg.display.remote_enabled:
        ip = get_lan_ip()
        tok = cfg.display.remote_token.get_secret_value() if cfg.display.remote_token else ""
        suffix = f"?token={tok}" if tok else ""
        sys.stdout.write(f"Phone/LAN URL: http://{ip}:{cfg.display.port}/display{suffix}\n")
    else:
        sys.stdout.write("Phone/LAN URL: disabled (set display.remote_enabled=true and display.remote_token)\n")
    return 0


def _cmd_display_test(config_path: Path | None, output: str) -> int:
    cfg = load_config(config_path)
    url = f"http://127.0.0.1:{cfg.display.port}/display?demo=detected"
    screen = int(output) if output.isdigit() else 0
    opened = get_platform_backend().open_display_browser(url, fullscreen=True, screen_index=screen)
    sys.stdout.write(f"Display test pattern target={output} url={url} launched={opened}\n")
    return 0


def _cmd_display_set(
    config_path: Path | None,
    output: str,
    resolution: str | None,
    rotation: str | None,
    position: str | None,
) -> int:
    target_cfg = config_path or Path("config.yaml")
    data = yaml.safe_load(target_cfg.read_text(encoding="utf-8")) if target_cfg.is_file() else {}
    if not isinstance(data, dict):
        data = {}
    disp = data.setdefault("display", {})
    disp["output"] = output
    if resolution is not None:
        disp["resolution"] = resolution
    if rotation is not None:
        disp["rotation"] = rotation
    if position is not None:
        disp["position"] = position
    target_cfg.write_text(yaml.safe_dump(data, sort_keys=False), encoding="utf-8")
    sys.stdout.write(f"Updated display.output={output} in {target_cfg}\n")
    return 0


def _cmd_systemd_action(action: str) -> int:
    return get_platform_backend().service_action(action)


def _cmd_logs(lines: int) -> int:
    return get_platform_backend().tail_logs(lines)


def _cmd_status(config_path: Path | None) -> int:
    cfg = load_config(config_path)
    health_path = cfg.resolved_health_file()
    health_data: dict[str, object] = {}
    if health_path.is_file():
        health_data = json.loads(health_path.read_text(encoding="utf-8"))
    out_dir = cfg.storage.output_dir if cfg.storage.output_dir.exists() else Path(".")
    disk = psutil.disk_usage(str(out_dir))
    mem = psutil.virtual_memory()
    summary = {
        "platform": get_platform_backend().name,
        "camera_id": cfg.camera.camera_id,
        "display_url": f"http://{cfg.display.host}:{cfg.display.port}/display",
        "cpu_pct": psutil.cpu_percent(interval=0.1),
        "ram_used_pct": mem.percent,
        "disk_free_gb": round(disk.free / (1024**3), 2),
        "health": health_data or "not_running",
    }
    sys.stdout.write(json.dumps(summary, indent=2) + "\n")
    return 0


def export_diagnostics(
    config_path: Path | None,
    out_path: Path,
    include_plates: bool = False,
) -> Path:
    """Create a redacted diagnostics .tar.gz bundle (excludes plates/images by default)."""
    cfg = load_config(config_path)
    out_path.parent.mkdir(parents=True, exist_ok=True)
    with tarfile.open(out_path, "w:gz") as tf:
        cfg_bytes = json.dumps(cfg.safe_dump(), indent=2).encode("utf-8")
        ti = tarfile.TarInfo(name="config_redacted.json")
        ti.size = len(cfg_bytes)
        tf.addfile(ti, io.BytesIO(cfg_bytes))

        health_path = cfg.resolved_health_file()
        if health_path.is_file():
            tf.add(health_path, arcname="health.json")

        sys_info = {
            "platform": get_platform_backend().name,
            "ts_utc": datetime.now(timezone.utc).isoformat(),
            "cpu_count": os.cpu_count(),
            "mem_total_gb": round(psutil.virtual_memory().total / (1024**3), 2),
        }
        sys_bytes = json.dumps(sys_info, indent=2).encode("utf-8")
        ti2 = tarfile.TarInfo(name="system.json")
        ti2.size = len(sys_bytes)
        tf.addfile(ti2, io.BytesIO(sys_bytes))

        if include_plates:
            jsonl = cfg.resolved_jsonl_path()
            if jsonl.is_file():
                tf.add(jsonl, arcname="events.jsonl")
    return out_path


def hash_admin_password(password: str) -> dict[str, str]:
    """Hash an admin password with PBKDF2-HMAC-SHA256 and a random 16-byte salt."""
    if len(password) < 8:
        raise ValueError("Admin password must be at least 8 characters")
    salt = secrets.token_hex(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt.encode("utf-8"), 200_000).hex()
    return {"algorithm": "pbkdf2_sha256", "iterations": "200000", "salt": salt, "hash": digest}


def run_first_run_wizard(
    config_path: Path | None,
    auth_path: Path,
    password_override: str | None = None,
) -> int:
    """Interactive first-run setup: verify camera, choose display, set admin password, print URLs."""
    cfg = load_config(config_path)
    backend = get_platform_backend()
    cams = backend.list_cameras()
    displays = backend.list_displays()
    sys.stdout.write(f"Detected {len(cams)} camera(s) and {len(displays)} display(s).\n")

    if password_override is not None:
        pw = password_override
    else:
        pw1 = getpass.getpass("Set admin password (min 8 chars): ")
        pw2 = getpass.getpass("Confirm admin password: ")
        if pw1 != pw2:
            sys.stderr.write("Passwords do not match.\n")
            return 1
        pw = pw1

    auth_record = hash_admin_password(pw)
    auth_path.parent.mkdir(parents=True, exist_ok=True)
    auth_path.write_text(json.dumps(auth_record, indent=2), encoding="utf-8")
    get_platform_backend().secure_file(auth_path)

    sys.stdout.write(
        f"Admin password saved to {auth_path}\n"
        f"Display URL: http://{cfg.display.host}:{cfg.display.port}/display\n"
        f"Engine Health: http://{cfg.supervisor.http_health_host}:{cfg.supervisor.http_health_port}/health\n"
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    """CLI entrypoint for anpr-ctl."""
    parser = argparse.ArgumentParser(prog="anpr-ctl", description="ANPR product control & diagnostics CLI.")
    parser.add_argument("--config", type=Path, default=None, help="Path to YAML config file")
    sub = parser.add_subparsers(dest="group", required=True)

    cam_p = sub.add_parser("camera", help="Camera discovery commands")
    cam_sub = cam_p.add_subparsers(dest="action", required=True)
    cam_sub.add_parser("list", help="List available local cameras")

    disp_p = sub.add_parser("display", help="Display output commands")
    disp_sub = disp_p.add_subparsers(dest="action", required=True)
    disp_sub.add_parser("list", help="List connected monitors")
    disp_sub.add_parser("url", help="Show local and LAN phone display URLs")
    dtest = disp_sub.add_parser("test", help="Show test pattern on chosen output")
    dtest.add_argument("output", nargs="?", default="auto")
    dset = disp_sub.add_parser("set", help="Persist display output settings to config.yaml")
    dset.add_argument("output")
    dset.add_argument("--resolution", default=None)
    dset.add_argument("--rotation", choices=["normal", "left", "right", "inverted"], default=None)
    dset.add_argument("--position", choices=["extend", "mirror"], default=None)

    for act in ("start", "stop", "restart"):
        sub.add_parser(act, help=f"{act.title()} ANPR services")

    svc_p = sub.add_parser("service", help="Manage ANPR OS services (systemd / launchd / Windows)")
    svc_sub = svc_p.add_subparsers(dest="action", required=True)
    for act in ("install", "uninstall", "start", "stop", "restart", "status"):
        svc_sub.add_parser(act, help=f"{act.title()} ANPR service")

    logs_p = sub.add_parser("logs", help="Show ANPR systemd journal logs")
    logs_p.add_argument("--lines", type=int, default=100)

    sub.add_parser("status", help="Show engine, display, and disk status")
    sub.add_parser("self-check", help="Run model, camera, and sink self-test")

    diag_p = sub.add_parser("export-diagnostics", help="Export redacted diagnostics .tar.gz bundle")
    diag_p.add_argument("--out", type=Path, default=Path("anpr_diagnostics.tar.gz"))
    diag_p.add_argument("--include-plates", action="store_true", help="Opt-in to include events.jsonl")

    wiz_p = sub.add_parser("wizard", help="Run first-time setup wizard")
    wiz_p.add_argument("--auth-file", type=Path, default=None)

    diag_f = sub.add_parser("diagnose", help="Run Phase 0 stage-by-stage failure diagnosis on a folder")
    diag_f.add_argument("folder", type=Path, help="Folder of images/videos to diagnose")
    diag_f.add_argument("--out", type=Path, default=None, help="Output report directory")

    assets_p = sub.add_parser("assets", help="Verify official/dev-only branding assets")
    assets_sub = assets_p.add_subparsers(dest="action", required=True)
    av_p = assets_sub.add_parser("verify", help="Verify assets.lock.json hashes, SVGs, and official-only policy")
    av_p.add_argument(
        "--allow-dev-assets",
        action="store_true",
        help="Allow dev-only assets even if require_official is true",
    )

    args = parser.parse_args(argv)
    if args.group == "camera" and args.action == "list":
        return _cmd_camera_list()
    if args.group == "display" and args.action == "list":
        return _cmd_display_list()
    if args.group == "display" and args.action == "url":
        return _cmd_display_url(args.config)
    if args.group == "display" and args.action == "test":
        return _cmd_display_test(args.config, args.output)
    if args.group == "display" and args.action == "set":
        return _cmd_display_set(args.config, args.output, args.resolution, args.rotation, args.position)
    if args.group in ("start", "stop", "restart"):
        return _cmd_systemd_action(args.group)
    if args.group == "service":
        return _cmd_systemd_action(args.action)
    if args.group == "logs":
        return _cmd_logs(args.lines)
    if args.group == "status":
        return _cmd_status(args.config)
    if args.group == "self-check":
        return run_self_test(load_config(args.config))
    if args.group == "export-diagnostics":
        bundle = export_diagnostics(args.config, args.out, include_plates=args.include_plates)
        sys.stdout.write(f"Exported diagnostics to {bundle}\n")
        return 0
    if args.group == "wizard":
        auth_target = args.auth_file or get_platform_backend().paths().auth_file
        return run_first_run_wizard(args.config, auth_target)
    if args.group == "diagnose":
        summary = diagnose_folder(args.folder, load_config(args.config), out_dir=args.out)
        sys.stdout.write(json.dumps(summary, indent=2) + "\n")
        return 0
    if args.group == "assets" and args.action == "verify":
        from anpr_core.assets_verify import verify_assets

        cfg = load_config(args.config)
        require_official = cfg.branding.require_official and not args.allow_dev_assets
        res = verify_assets(
            Path.cwd(),
            lock_file=cfg.branding.assets_lock_file,
            branding_file=cfg.display.branding_file,
            require_official=require_official,
        )
        payload = {
            "ok": res.ok,
            "require_official": require_official,
            "errors": res.errors,
            "warnings": res.warnings,
            "summary": res.summary,
        }
        sys.stdout.write(json.dumps(payload, indent=2) + "\n")
        return 0 if res.ok else 1
    return 2


if __name__ == "__main__":
    raise SystemExit(main())
