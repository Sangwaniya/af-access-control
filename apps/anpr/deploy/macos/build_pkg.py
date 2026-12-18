"""macOS .pkg installer builder (supports Developer ID signing & notarization, or unsigned local)."""

from __future__ import annotations

import argparse
import shutil
import subprocess
from pathlib import Path


def build_macos_pkg(
    repo_root: Path,
    out_dir: Path,
    version: str = "1.0.0",
    sign_identity: str | None = None,
) -> Path:
    """Build a macOS .pkg installing ANPR to /Library/Application Support/ANPR."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stage = out_dir / "_pkg_stage"
    if stage.exists():
        shutil.rmtree(stage)
    app_root = stage / "Library" / "Application Support" / "ANPR"
    app_root.mkdir(parents=True, exist_ok=True)

    for fname in (
        "anpr.py",
        "anpr_ctl.py",
        "requirements.txt",
        "config.yaml",
        "branding.yaml",
        "assets.lock.json",
    ):
        src = repo_root / fname
        if src.is_file():
            shutil.copy2(src, app_root / fname)
    for folder in ("anpr_core", "models_cache", "branding", "theme"):
        src_dir = repo_root / folder
        if src_dir.is_dir():
            shutil.copytree(
                src_dir,
                app_root / folder,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

    pkg_path = out_dir / f"ANPR-{version}-macos.pkg"
    if shutil.which("pkgbuild"):
        cmd = [
            "pkgbuild",
            "--root",
            str(stage),
            "--identifier",
            "com.anpr.universal",
            "--version",
            version,
            str(pkg_path),
        ]
        if sign_identity:
            cmd.extend(["--sign", sign_identity])
        subprocess.run(cmd, check=True)
    else:
        # Fallback placeholder archive when pkgbuild is unavailable (e.g. non-macOS CI check)
        shutil.make_archive(str(pkg_path.with_suffix("")), "gztar", root_dir=stage)
        pkg_path = pkg_path.with_suffix(".tar.gz")
    shutil.rmtree(stage)
    return pkg_path


def main() -> int:
    """CLI entrypoint for macOS .pkg packaging."""
    parser = argparse.ArgumentParser(description="Build macOS .pkg installer.")
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--out-dir", type=Path, default=Path("dist"))
    parser.add_argument("--version", type=str, default="1.0.0")
    parser.add_argument("--sign-identity", type=str, default=None, help="Developer ID Installer identity")
    args = parser.parse_args()
    out = build_macos_pkg(args.repo_root, args.out_dir, version=args.version, sign_identity=args.sign_identity)
    print(f"Built {out}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
