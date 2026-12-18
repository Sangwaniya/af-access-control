"""Phase 1 tests: enforce OS-isolation lint rule and verify platform backends."""

from __future__ import annotations

import ast
from pathlib import Path

from anpr_core.platform import get_platform_backend
from anpr_core.platform.base import PlatformServices
from anpr_core.platform.linux import LinuxBackend
from anpr_core.platform.macos import MacOSBackend
from anpr_core.platform.mock import MockPlatformBackend
from anpr_core.platform.windows import WindowsBackend

_FORBIDDEN_MODULES = {"fcntl", "pwd", "grp", "termios", "winreg", "msvcrt", "win32serviceutil"}


def test_no_os_checks_or_os_imports_outside_platform_layer() -> None:
    """Enforce that sys.platform, os.name, and OS-only imports live exclusively in anpr_core/platform/."""
    roots = [Path("anpr.py"), Path("anpr_ctl.py"), *sorted(Path("anpr_core").rglob("*.py"))]
    violations: list[str] = []

    for py_file in roots:
        if Path("anpr_core/platform") in py_file.parents:
            continue
        tree = ast.parse(py_file.read_text(encoding="utf-8"), filename=str(py_file))
        for node in ast.walk(tree):
            if isinstance(node, ast.Import):
                for alias in node.names:
                    if alias.name.split(".")[0] in _FORBIDDEN_MODULES:
                        violations.append(f"{py_file}:{node.lineno}: forbidden import {alias.name}")
            elif isinstance(node, ast.ImportFrom) and node.module:
                if node.module.split(".")[0] in _FORBIDDEN_MODULES:
                    violations.append(f"{py_file}:{node.lineno}: forbidden import {node.module}")
            elif isinstance(node, ast.Attribute):
                if isinstance(node.value, ast.Name):
                    if node.value.id == "sys" and node.attr == "platform":
                        violations.append(f"{py_file}:{node.lineno}: sys.platform outside platform/")
                    elif node.value.id == "os" and node.attr == "name":
                        violations.append(f"{py_file}:{node.lineno}: os.name outside platform/")

    assert not violations, "OS-isolation violations:\n" + "\n".join(violations)


def test_mock_and_all_backends_satisfy_protocol(tmp_path: Path, monkeypatch) -> None:  # type: ignore[no-untyped-def]
    mock_backend = MockPlatformBackend(tmp_path)
    assert mock_backend.name == "mock"
    assert mock_backend.service_action("status") == 0
    assert mock_backend.inhibit_sleep(True)
    assert mock_backend.configure_firewall(8790, allow_lan=True)
    assert mock_backend.paths().auth_file == tmp_path / "etc" / "auth.json"
    assert len(mock_backend.list_cameras()) == 2
    assert len(mock_backend.list_displays()) == 2

    monkeypatch.setenv("ANPR_PLATFORM", "mock")
    selected = get_platform_backend()
    assert selected.name == "mock"

    for backend in (mock_backend, LinuxBackend(), MacOSBackend(), WindowsBackend()):
        p = backend.paths()
        assert p.config_dir and p.data_dir and p.log_dir and p.auth_file
        assert isinstance(backend.name, str)
        assert hasattr(backend, "list_cameras")
        assert hasattr(backend, "list_displays")
        assert hasattr(backend, "service_action")
        assert hasattr(backend, "inhibit_sleep")
        assert hasattr(backend, "configure_firewall")
        assert isinstance(backend, object)
        _: PlatformServices = backend
