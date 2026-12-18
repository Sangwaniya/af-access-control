"""Build a double-clickable macOS .app bundle (dist/ANPR.app) for testing on Mac."""

from __future__ import annotations

import argparse
import os
import plistlib
import stat
from pathlib import Path


def build_mac_app(repo_root: Path, out_dir: Path) -> Path:
    """Create dist/ANPR.app with Info.plist (NSCameraUsageDescription) and launcher."""
    app_path = out_dir / "ANPR.app"
    contents = app_path / "Contents"
    macos_dir = contents / "MacOS"
    resources_dir = contents / "Resources"
    macos_dir.mkdir(parents=True, exist_ok=True)
    resources_dir.mkdir(parents=True, exist_ok=True)

    plist_data = {
        "CFBundleName": "ANPR",
        "CFBundleDisplayName": "ANPR Gate Monitor",
        "CFBundleIdentifier": "com.anpr.macapp",
        "CFBundleVersion": "1.0.0",
        "CFBundleShortVersionString": "1.0.0",
        "CFBundlePackageType": "APPL",
        "CFBundleExecutable": "ANPR",
        "NSHighResolutionCapable": True,
        "NSCameraUsageDescription": "ANPR Gate Monitor requires camera access to detect vehicle number plates.",
    }
    with (contents / "Info.plist").open("wb") as handle:
        plistlib.dump(plist_data, handle)

    venv_py = (repo_root / ".venv" / "bin" / "python").resolve()
    cfg_abs = (repo_root / "config.yaml").resolve()
    launcher = macos_dir / "ANPR"
    log_file = '$HOME/Library/Logs/ANPR-MacApp.log'
    launcher.write_text(
        "#!/bin/zsh\n"
        f'cd "{repo_root.resolve()}" || exit 1\n'
        'mkdir -p "$HOME/Library/Logs"\n'
        f'exec "{venv_py}" -m anpr_core.mac_app --config "{cfg_abs}" >>"{log_file}" 2>&1\n',
        encoding="utf-8",
    )
    os.chmod(launcher, os.stat(launcher).st_mode | stat.S_IXUSR | stat.S_IXGRP | stat.S_IXOTH)
    return app_path


def main() -> int:
    """CLI entrypoint for building dist/ANPR.app."""
    parser = argparse.ArgumentParser(description="Build macOS ANPR.app bundle.")
    parser.add_argument("--repo-root", type=Path, default=Path("."))
    parser.add_argument("--out-dir", type=Path, default=Path("dist"))
    args = parser.parse_args()
    app = build_mac_app(args.repo_root, args.out_dir)
    print(f"Built {app}")  # noqa: T201
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
