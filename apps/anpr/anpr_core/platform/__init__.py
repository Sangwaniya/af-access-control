"""Platform backend selector: lazy-loads OS-specific backends only on their OS."""

from __future__ import annotations

import os
import sys

from anpr_core.platform.base import (
    CameraDevice,
    DisplayOutput,
    PlatformBackend,
    PlatformPaths,
    PlatformServices,
    ServiceStatus,
)

__all__ = [
    "CameraDevice",
    "DisplayOutput",
    "PlatformBackend",
    "PlatformPaths",
    "PlatformServices",
    "ServiceStatus",
    "get_platform_backend",
]


def get_platform_backend() -> PlatformServices:
    """Return the active OS backend without importing OS-incompatible modules."""
    if os.environ.get("ANPR_PLATFORM") == "mock":
        from anpr_core.platform.mock import MockPlatformBackend

        return MockPlatformBackend()
    if sys.platform == "darwin":
        from anpr_core.platform.macos import MacOSBackend

        return MacOSBackend()
    if sys.platform == "win32":
        from anpr_core.platform.windows import WindowsBackend

        return WindowsBackend()
    from anpr_core.platform.linux import LinuxBackend

    return LinuxBackend()
