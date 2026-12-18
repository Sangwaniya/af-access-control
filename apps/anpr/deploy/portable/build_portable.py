"""Cross-OS portable bundle builder with SHA-256 checksums, SPDX SBOM, and license summary."""

from __future__ import annotations

import argparse
import hashlib
import json
import shutil
from datetime import datetime, timezone
from pathlib import Path


def build_portable_bundle(
    repo_root: Path,
    out_dir: Path,
    version: str = "1.0.0",
    fmt: str = "zip",
) -> Path:
    """Build portable ZIP/tar.gz bundle with checksums and minimal SPDX SBOM."""
    out_dir.mkdir(parents=True, exist_ok=True)
    stage = out_dir / "_portable_stage"
    if stage.exists():
        shutil.rmtree(stage)
    bundle_dir = stage / f"anpr-portable-{version}"
    bundle_dir.mkdir(parents=True, exist_ok=True)

    for fname in (
        "anpr.py",
        "anpr_ctl.py",
        "requirements.txt",
        "config.yaml",
        "branding.yaml",
        "assets.lock.json",
        "README.md",
        "ASSETS_MANIFEST.md",
    ):
        src = repo_root / fname
        if src.is_file():
            shutil.copy2(src, bundle_dir / fname)

    for folder in ("anpr_core", "models_cache", "branding", "theme"):
        src_dir = repo_root / folder
        if src_dir.is_dir():
            shutil.copytree(
                src_dir,
                bundle_dir / folder,
                ignore=shutil.ignore_patterns("__pycache__", "*.pyc"),
            )

    sbom = {
        "spdxVersion": "SPDX-2.3",
        "dataLicense": "CC0-1.0",
        "name": f"anpr-universal-{version}",
        "creationInfo": {"created": datetime.now(timezone.utc).isoformat()},
        "packages": [
            {"name": line.split("==")[0].strip(), "versionInfo": line.split("==")[1].strip()}
            for line in (repo_root / "requirements.txt").read_text(encoding="utf-8").splitlines()
            if "==" in line and not line.strip().startswith("#")
        ],
    }
    (bundle_dir / "sbom.spdx.json").write_text(json.dumps(sbom, indent=2), encoding="utf-8")

    archive_base = out_dir / f"anpr-portable-{version}"
    archive_path = Path(shutil.make_archive(str(archive_base), fmt, root_dir=stage))
    sha = hashlib.sha256(archive_path.read_bytes()).hexdigest()
    (out_dir / f"{archive_path.name}.sha256").write_text(f"{sha}  {archive_path.name}\n", encoding="utf-8")
    shutil.rmtree(stage)
    return archive_path


def main() -> int:
    """CLI entrypoint for portable bundle creation."""
    parser = argparse.ArgumentParser(description="Build portable ANPR bundle.")
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--out-dir", type=Path, default=Path("dist"))
    parser.add_argument("--version", type=str, default="1.0.0")
    parser.add_argument("--format", choices=("zip", "gztar"), default="zip")
    args = parser.parse_args()
    out = build_portable_bundle(args.repo_root, args.out_dir, version=args.version, fmt=args.format)
    print(f"Built {out}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
