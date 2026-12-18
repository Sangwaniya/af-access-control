"""Reproducible .deb package builder (works on both Linux and macOS without dpkg-deb)."""

from __future__ import annotations

import argparse
import gzip
import io
import os
import shutil
import tarfile
import time
from pathlib import Path

POSTINST = """#!/bin/sh
set -e
if ! getent group anpr >/dev/null 2>&1; then
    groupadd --system anpr
fi
if ! id -u anpr >/dev/null 2>&1; then
    useradd --system --gid anpr --home-dir /var/lib/anpr --shell /usr/sbin/nologin anpr
fi
usermod -aG video anpr || true
mkdir -p /var/lib/anpr /var/log/anpr /etc/anpr/conf.d
chown -R anpr:anpr /var/lib/anpr /var/log/anpr /opt/anpr
chmod 750 /var/lib/anpr /var/log/anpr /etc/anpr
if command -v udevadm >/dev/null 2>&1; then
    udevadm control --reload-rules || true
    udevadm trigger || true
fi
if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload || true
    systemctl enable anpr-engine.service anpr-display.service anpr-kiosk.service || true
fi
exit 0
"""

PRERM = """#!/bin/sh
set -e
if [ "$1" = "remove" ] && command -v systemctl >/dev/null 2>&1; then
    systemctl stop anpr-kiosk.service anpr-display.service anpr-engine.service || true
    systemctl disable anpr-kiosk.service anpr-display.service anpr-engine.service || true
fi
exit 0
"""

POSTRM = """#!/bin/sh
set -e
if [ "$1" = "purge" ]; then
    rm -rf /var/lib/anpr /var/log/anpr /etc/anpr
fi
if command -v systemctl >/dev/null 2>&1; then
    systemctl daemon-reload || true
fi
exit 0
"""


def _ar_entry(name: str, payload: bytes, mtime: int) -> bytes:
    header = (
        f"{name:<16}"
        f"{mtime:<12}"
        f"{0:<6}"
        f"{0:<6}"
        f"{'100644':<8}"
        f"{len(payload):<10}"
        "`\n"
    ).encode("ascii")
    padded = payload + (b"\n" if len(payload) % 2 == 1 else b"")
    return header + padded


def _make_tar_gz(root_dir: Path, extra_files: dict[str, tuple[bytes, int]] | None = None) -> bytes:
    buf = io.BytesIO()
    with gzip.GzipFile(fileobj=buf, mode="wb", mtime=0) as gz:
        with tarfile.open(fileobj=gz, mode="w") as tf:
            if root_dir.exists():
                for item in sorted(root_dir.rglob("*")):
                    rel = "./" + item.relative_to(root_dir).as_posix()
                    tf.add(item, arcname=rel, recursive=False)
            if extra_files:
                for arcname, (content, mode) in extra_files.items():
                    ti = tarfile.TarInfo(name=arcname)
                    ti.size = len(content)
                    ti.mode = mode
                    ti.mtime = 0
                    tf.addfile(ti, io.BytesIO(content))
    return buf.getvalue()


def build_deb(
    repo_root: Path,
    out_dir: Path,
    version: str = "1.0.0",
    arch: str = "amd64",
    allow_dev_assets: bool = False,
) -> Path:
    """Assemble a Debian .deb package installing to /opt/anpr, /etc/anpr, /var/lib/anpr."""
    if not allow_dev_assets and (repo_root / "assets.lock.json").is_file():
        from anpr_core.assets_verify import verify_assets
        from anpr_core.config import load_config

        cfg_path = repo_root / "config.yaml"
        cfg = load_config(cfg_path if cfg_path.is_file() else None)
        if cfg.branding.require_official:
            res = verify_assets(
                repo_root,
                lock_file=repo_root / cfg.branding.assets_lock_file,
                branding_file=repo_root / cfg.display.branding_file,
                require_official=True,
            )
            if not res.ok:
                raise RuntimeError("Asset verification failed for production build: " + "; ".join(res.errors))
    out_dir.mkdir(parents=True, exist_ok=True)
    stage = out_dir / "_deb_stage"
    if stage.exists():
        shutil.rmtree(stage)
    data_root = stage / "data"
    opt_anpr = data_root / "opt" / "anpr"
    etc_anpr = data_root / "etc" / "anpr"
    systemd_dir = data_root / "lib" / "systemd" / "system"
    udev_dir = data_root / "etc" / "udev" / "rules.d"
    bin_dir = data_root / "usr" / "local" / "bin"

    for d in (opt_anpr, etc_anpr / "conf.d", systemd_dir, udev_dir, bin_dir):
        d.mkdir(parents=True, exist_ok=True)

    for fname in ("anpr.py", "anpr_ctl.py", "requirements.txt", "README.md", "branding.yaml", "assets.lock.json"):
        src = repo_root / fname
        if src.is_file():
            shutil.copy2(src, opt_anpr / fname)

    for folder in ("branding", "theme"):
        src_dir = repo_root / folder
        if src_dir.is_dir():
            shutil.copytree(src_dir, opt_anpr / folder)

    shutil.copytree(
        repo_root / "anpr_core",
        opt_anpr / "anpr_core",
        ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
    )
    if (repo_root / "models_cache").is_dir():
        shutil.copytree(repo_root / "models_cache", opt_anpr / "models_cache")

    cfg_src = repo_root / "config.yaml"
    if cfg_src.is_file():
        shutil.copy2(cfg_src, etc_anpr / "config.yaml")

    for unit in ("anpr-engine.service", "anpr-display.service", "anpr-kiosk.service"):
        shutil.copy2(repo_root / "deploy" / "systemd" / unit, systemd_dir / unit)
    shutil.copy2(repo_root / "deploy" / "udev" / "99-anpr-camera.rules", udev_dir / "99-anpr-camera.rules")

    ctl_wrapper = bin_dir / "anpr-ctl"
    ctl_wrapper.write_text(
        '#!/bin/sh\nexec /opt/anpr/.venv/bin/python /opt/anpr/anpr_ctl.py "$@"\n',
        encoding="utf-8",
    )
    os.chmod(ctl_wrapper, 0o755)

    control_txt = (
        f"Package: anpr\n"
        f"Version: {version}\n"
        f"Section: video\n"
        f"Priority: optional\n"
        f"Architecture: {arch}\n"
        f"Maintainer: ANPR Engineering <ops@example.invalid>\n"
        f"Depends: python3 (>= 3.10), python3-venv\n"
        f"Description: Offline 24/7 ANPR engine, read-only display server, and kiosk\n"
    ).encode()
    conffiles_txt = b"/etc/anpr/config.yaml\n"

    control_tar = _make_tar_gz(
        Path("/nonexistent"),
        extra_files={
            "./control": (control_txt, 0o644),
            "./conffiles": (conffiles_txt, 0o644),
            "./postinst": (POSTINST.encode("utf-8"), 0o755),
            "./prerm": (PRERM.encode("utf-8"), 0o755),
            "./postrm": (POSTRM.encode("utf-8"), 0o755),
        },
    )
    data_tar = _make_tar_gz(data_root)

    deb_path = out_dir / f"anpr_{version}_{arch}.deb"
    mtime = int(time.time())
    ar_bytes = (
        b"!<arch>\n"
        + _ar_entry("debian-binary", b"2.0\n", mtime)
        + _ar_entry("control.tar.gz", control_tar, mtime)
        + _ar_entry("data.tar.gz", data_tar, mtime)
    )
    deb_path.write_bytes(ar_bytes)
    shutil.rmtree(stage)
    return deb_path


def main() -> int:
    """CLI entrypoint for building the .deb package."""
    parser = argparse.ArgumentParser(description="Build ANPR .deb package.")
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--out-dir", type=Path, default=Path("dist"))
    parser.add_argument("--version", type=str, default="1.0.0")
    parser.add_argument("--arch", type=str, default="amd64")
    parser.add_argument("--allow-dev-assets", action="store_true", help="Allow dev-only assets in .deb build")
    args = parser.parse_args()
    deb = build_deb(
        args.repo_root,
        args.out_dir,
        version=args.version,
        arch=args.arch,
        allow_dev_assets=args.allow_dev_assets,
    )
    print(f"Built {deb} ({deb.stat().st_size} bytes)")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
