"""Provenance and integrity verification for official and dev-only branding assets."""

from __future__ import annotations

import hashlib
import json
import re
import struct
import xml.etree.ElementTree as ET
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import yaml

_EXTERNAL_REF_RE = re.compile(
    r"""(?:href|xlink:href|src)\s*=\s*["']\s*https?://|url\(\s*["']?\s*https?://""",
    re.IGNORECASE,
)
_SCRIPT_EVENT_RE = re.compile(r"""<\s*script\b|on(?:load|error|click|mouseover)\s*=|javascript:""", re.IGNORECASE)
_SVG_NUM_RE = re.compile(r"^\s*([0-9]+(?:\.[0-9]+)?)")


@dataclass
class AssetCheckResult:
    """Verification result for all branding assets."""

    ok: bool
    errors: list[str] = field(default_factory=list)
    warnings: list[str] = field(default_factory=list)
    summary: dict[str, dict[str, Any]] = field(default_factory=dict)


def compute_sha256(path: Path) -> str:
    """Compute lowercase SHA-256 hex digest of a file."""
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _parse_svg_dimensions(svg_text: str) -> tuple[float, float] | None:
    """Extract (width, height) from SVG root attributes or viewBox."""
    root = ET.fromstring(svg_text)
    w_match = _SVG_NUM_RE.match(root.attrib.get("width", ""))
    h_match = _SVG_NUM_RE.match(root.attrib.get("height", ""))
    if w_match and h_match:
        w, h = float(w_match.group(1)), float(h_match.group(1))
        if w > 0 and h > 0:
            return (w, h)
    vb = root.attrib.get("viewBox", "").strip()
    if vb:
        parts = re.split(r"[\s,]+", vb)
        if len(parts) == 4:
            w, h = float(parts[2]), float(parts[3])
            if w > 0 and h > 0:
                return (w, h)
    return None


def _parse_png_dimensions(data: bytes) -> tuple[int, int] | None:
    """Extract (width, height) from PNG IHDR chunk."""
    if len(data) < 24 or data[:8] != b"\x89PNG\r\n\x1a\n":
        return None
    w, h = struct.unpack(">II", data[16:24])
    return (w, h) if w > 0 and h > 0 else None


def verify_assets(
    repo_root: Path,
    lock_file: Path | None = None,
    branding_file: Path | None = None,
    require_official: bool = True,
) -> AssetCheckResult:
    """Verify asset existence, SHA-256, SVG safety, aspect ratio, and official-only rules."""
    lock_path = lock_file or (repo_root / "assets.lock.json")
    brand_path = branding_file or (repo_root / "branding.yaml")
    errors: list[str] = []
    warnings: list[str] = []
    summary: dict[str, dict[str, Any]] = {}

    if not lock_path.is_file():
        return AssetCheckResult(ok=False, errors=[f"Missing lockfile: {lock_path}"])

    try:
        lock_data = json.loads(lock_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        return AssetCheckResult(ok=False, errors=[f"Invalid assets.lock.json: {exc}"])

    assets = lock_data.get("assets", {})
    if not isinstance(assets, dict):
        return AssetCheckResult(ok=False, errors=["assets.lock.json missing 'assets' object"])

    active_logos: dict[str, str] = {}
    if brand_path.is_file():
        raw_brand = yaml.safe_load(brand_path.read_text(encoding="utf-8")) or {}
        if isinstance(raw_brand, dict) and isinstance(raw_brand.get("logos"), dict):
            active_logos = {
                str(k): str(v or "").strip() for k, v in raw_brand["logos"].items()
            }

    for key, entry in assets.items():
        if not isinstance(entry, dict):
            errors.append(f"Asset '{key}' has invalid lock entry")
            continue
        rel = entry.get("path")
        file_type = str(entry.get("file_type", "missing"))
        is_official = bool(entry.get("official", False))
        expected_sha = str(entry.get("sha256", "")).strip().lower()
        dims = entry.get("dimensions")
        is_referenced = bool(active_logos.get(key))

        if not rel or file_type == "missing":
            summary[key] = {"status": "missing", "official": False, "referenced": is_referenced}
            if require_official and is_referenced:
                errors.append(f"Referenced asset '{key}' is missing")
            continue

        asset_path = (repo_root / str(rel)).resolve()
        official_dir = (repo_root / "branding" / "official").resolve()
        if not asset_path.is_file():
            errors.append(f"Asset '{key}' file not found: {rel}")
            summary[key] = {"status": "not_found", "official": is_official, "referenced": is_referenced}
            continue

        if is_official and official_dir not in asset_path.parents:
            errors.append(f"Asset '{key}' is marked official:true but is not inside branding/official/: {rel}")

        if require_official and is_referenced and not is_official:
            errors.append(
                f"Production policy require_official=true rejects dev-only asset '{key}' ({rel})"
            )

        actual_sha = compute_sha256(asset_path)
        if not expected_sha or actual_sha != expected_sha:
            errors.append(
                f"SHA-256 mismatch for '{key}' ({rel}): expected {expected_sha or 'none'}, got {actual_sha}"
            )

        raw_bytes = asset_path.read_bytes()
        actual_dims: tuple[float, float] | None = None
        if asset_path.suffix.lower() == ".svg":
            svg_text = raw_bytes.decode("utf-8", errors="replace")
            if _SCRIPT_EVENT_RE.search(svg_text):
                errors.append(f"Unsafe script/event handler detected in SVG '{key}' ({rel})")
            if _EXTERNAL_REF_RE.search(svg_text):
                errors.append(f"External URL reference detected in SVG '{key}' ({rel})")
            try:
                actual_dims = _parse_svg_dimensions(svg_text)
            except ET.ParseError as exc:
                errors.append(f"Malformed SVG XML in '{key}' ({rel}): {exc}")
        elif asset_path.suffix.lower() == ".png":
            png_dims = _parse_png_dimensions(raw_bytes)
            if png_dims is None:
                errors.append(f"Invalid PNG header in '{key}' ({rel})")
            else:
                actual_dims = (float(png_dims[0]), float(png_dims[1]))

        if actual_dims and isinstance(dims, dict) and dims.get("width") and dims.get("height"):
            exp_ratio = float(dims["width"]) / float(dims["height"])
            act_ratio = actual_dims[0] / actual_dims[1]
            if abs(exp_ratio - act_ratio) > 0.02:
                errors.append(
                    f"Aspect ratio mismatch for '{key}': lock={exp_ratio:.4f}, actual={act_ratio:.4f}"
                )

        if not is_official:
            warnings.append(f"Asset '{key}' is dev-only (official: false): {rel}")

        summary[key] = {
            "status": "verified",
            "path": str(rel),
            "official": is_official,
            "sha256": actual_sha,
            "referenced": is_referenced,
        }

    return AssetCheckResult(ok=(len(errors) == 0), errors=errors, warnings=warnings, summary=summary)
