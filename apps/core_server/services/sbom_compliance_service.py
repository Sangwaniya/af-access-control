"""Offline CycloneDX 1.5 SBOM & cryptographic compliance report generator."""

from __future__ import annotations

import hashlib
import importlib.metadata
import json
import re
from datetime import UTC, datetime
from pathlib import Path
from uuid import uuid4

from sqlalchemy.ext.asyncio import AsyncSession

from core_server.config import Settings
from core_server.security.release_signer import (
    default_dev_ed25519_keypair,
    public_key_fingerprint_sha256,
)
from core_server.services.audit_service import AuditService
from shared_contracts.schemas import (
    CycloneDxSbomResponse,
    SbomComponentItem,
    SbomSecurityPosture,
)

_HTTP_URL_RE = re.compile(r"https?://[^\s\"'`<>)]{0,100}")
_ALLOWED_STATIC_LIB_URL_PREFIXES = (
    "http://www.w3.org/",
    "https://react.dev/errors/",
)


class SbomComplianceService:
    """Produces offline CycloneDX 1.5 JSON SBOM exports from local packages & ui_dist."""

    def __init__(
        self,
        *,
        settings: Settings,
        audit_service: AuditService,
        repo_root: Path | None = None,
    ) -> None:
        self._settings = settings
        self._audit_service = audit_service
        self._repo_root = repo_root or Path(__file__).resolve().parents[3]

    def _collect_python_components(self) -> list[SbomComponentItem]:
        seen: dict[str, SbomComponentItem] = {}
        for dist in importlib.metadata.distributions():
            name = (dist.metadata.get("Name") or dist.name or "").strip()
            version = (dist.version or "").strip()
            if not name or not version:
                continue
            key = name.lower()
            if key not in seen:
                seen[key] = SbomComponentItem(
                    type="library",
                    name=name,
                    version=version,
                    ecosystem="pypi",
                    purl=f"pkg:pypi/{key}@{version}",
                )
        return [seen[k] for k in sorted(seen)]

    def _collect_npm_components(self) -> list[SbomComponentItem]:
        pkg_json = self._repo_root / "apps" / "web_console" / "package.json"
        if not pkg_json.is_file():
            return []
        try:
            raw = json.loads(pkg_json.read_text(encoding="utf-8"))
        except Exception:
            return []

        items: list[SbomComponentItem] = []
        for section in ("dependencies", "devDependencies"):
            deps = raw.get(section)
            if isinstance(deps, dict):
                for pkg_name in sorted(deps):
                    ver = str(deps[pkg_name]).strip()
                    items.append(
                        SbomComponentItem(
                            type="library",
                            name=str(pkg_name),
                            version=ver,
                            ecosystem="npm",
                            purl=f"pkg:npm/{pkg_name}@{ver.lstrip('^~')}",
                        )
                    )
        return items

    def _collect_ui_dist_digests(self) -> tuple[dict[str, str], int, list[SbomComponentItem]]:
        ui_dist = self._repo_root / "apps" / "core_server" / "ui_dist"
        if not ui_dist.is_dir():
            return {}, 0, []

        digests: dict[str, str] = {}
        extra_components: list[SbomComponentItem] = []
        external_url_count = 0

        for file_path in sorted(ui_dist.rglob("*")):
            if not file_path.is_file():
                continue
            rel = file_path.relative_to(ui_dist).as_posix()
            raw_bytes = file_path.read_bytes()
            sha_hex = hashlib.sha256(raw_bytes).hexdigest()
            digests[rel] = sha_hex
            if file_path.suffix.lower() in {".js", ".css", ".html"}:
                text_content = raw_bytes.decode("utf-8", errors="ignore")
                for url in _HTTP_URL_RE.findall(text_content):
                    if not url.startswith(_ALLOWED_STATIC_LIB_URL_PREFIXES):
                        external_url_count += 1
                extra_components.append(
                    SbomComponentItem(
                        type="application",
                        name=f"ui_dist/{rel}",
                        version=self._settings.APP_VERSION,
                        ecosystem="station-artifact",
                        sha256=sha_hex,
                    )
                )
        return digests, external_url_count, extra_components

    async def generate_sbom(
        self,
        session: AsyncSession,
        *,
        active_software_version: str,
    ) -> CycloneDxSbomResponse:
        """Assemble a complete offline CycloneDX 1.5 SBOM with audit & crypto verification."""
        audit_check = await self._audit_service.verify_chain(session)
        pubkey_b64 = self._settings.RELEASE_ED25519_PUBKEY_B64
        if not pubkey_b64:
            _, pubkey_b64 = default_dev_ed25519_keypair()
        fingerprint = public_key_fingerprint_sha256(pubkey_b64)

        py_components = self._collect_python_components()
        npm_components = self._collect_npm_components()
        ui_digests, external_count, ui_components = self._collect_ui_dist_digests()

        return CycloneDxSbomResponse(
            bomFormat="CycloneDX",
            specVersion="1.5",
            serialNumber=f"urn:uuid:{uuid4()}",
            version=1,
            generated_at=datetime.now(UTC),
            station_code=self._settings.STATION_CODE,
            active_software_version=active_software_version,
            components=[*py_components, *npm_components, *ui_components],
            ui_bundle_digests=ui_digests,
            security_posture=SbomSecurityPosture(
                air_gapped_mode=True,
                audit_chain_valid=audit_check.valid,
                audit_chain_entries_checked=audit_check.checked_count,
                pinned_pubkey_fingerprint_sha256=fingerprint,
                external_cdn_count=external_count,
            ),
        )
