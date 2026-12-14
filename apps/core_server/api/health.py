"""System health, zero-IP discovery info, CA cert, and local shortcut installer endpoints."""

from datetime import datetime
from pathlib import Path
from typing import Annotated, Literal, cast
from zoneinfo import ZoneInfo

from fastapi import APIRouter, Depends, HTTPException, Query, Request, Response, status
from fastapi.responses import FileResponse
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.config import Settings
from core_server.db import InfraManager, get_db_session
from core_server.services.lan_discovery import list_local_lan_ipv4s
from core_server.services.shortcut_service import ShortcutService
from shared_contracts.schemas import (
    ServerDiscoveryInfoResponse,
    validate_local_only_target_url,
)

router = APIRouter(prefix="/api/v1/system", tags=["system"])


def _resolve_ca_cert_path(settings: Settings) -> Path | None:
    candidates: list[Path] = []
    if settings.LOCAL_CA_CERT_PATH and settings.LOCAL_CA_CERT_PATH.strip():
        candidates.append(Path(settings.LOCAL_CA_CERT_PATH.strip()))
    candidates.extend(
        [
            Path("/etc/afs-sulur/afs-caddy-root.crt"),
            Path("/data/caddy/pki/authorities/local/root.crt"),
            Path("/var/lib/caddy/.local/share/caddy/pki/authorities/local/root.crt"),
            Path("/root/.local/share/caddy/pki/authorities/local/root.crt"),
        ]
    )
    for path in candidates:
        if path.is_file():
            return path
    return None


def _resolve_breathcapsule_apk_path() -> Path | None:
    apk_path = (
        Path(__file__).resolve().parents[2] / "edge_agent" / "assets" / "afs_breathcapsule.apk"
    )
    return apk_path if apk_path.is_file() else None


def _get_shortcut_service(request: Request) -> ShortcutService:
    return cast(ShortcutService, request.app.state.shortcut_service)


class SystemHealthResponse(BaseModel):
    """Structured health report for AFS Sulur Core Server."""

    station_code: str
    version: str
    air_gapped_mode: bool
    timezone: str
    postgres_connected: bool
    valkey_connected: bool
    server_time_ist: datetime


def get_settings_dep(request: Request) -> Settings:
    """Resolve Settings bound to FastAPI application state."""
    return cast(Settings, request.app.state.settings)


def get_infra_dep(request: Request) -> InfraManager:
    """Resolve InfraManager bound to FastAPI application state."""
    return cast(InfraManager, request.app.state.infra)


@router.get("/health", response_model=SystemHealthResponse)
async def system_health(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings_dep)],
    infra: Annotated[InfraManager, Depends(get_infra_dep)],
) -> SystemHealthResponse:
    """Return server identity, IST clock, and PostgreSQL/Valkey readiness."""
    status = await infra.check_health()
    usb_update_service = getattr(request.app.state, "usb_update_service", None)
    active_version = (
        str(getattr(usb_update_service, "current_version", settings.APP_VERSION))
        if usb_update_service is not None
        else settings.APP_VERSION
    )
    return SystemHealthResponse(
        station_code=settings.STATION_CODE,
        version=active_version,
        air_gapped_mode=True,
        timezone=settings.TIMEZONE,
        postgres_connected=status.postgres_connected,
        valkey_connected=status.valkey_connected,
        server_time_ist=datetime.now(ZoneInfo(settings.TIMEZONE)),
    )


@router.get("/discovery-info", response_model=ServerDiscoveryInfoResponse)
async def system_discovery_info(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings_dep)],
    session: Annotated[AsyncSession, Depends(get_db_session)],
    shortcut_service: Annotated[ShortcutService, Depends(_get_shortcut_service)],
) -> ServerDiscoveryInfoResponse:
    """Return zero-IP mDNS aliases, LAN IPs, CA/APK availability, and active shortcuts."""
    usb_update_service = getattr(request.app.state, "usb_update_service", None)
    active_version = (
        str(getattr(usb_update_service, "current_version", settings.APP_VERSION))
        if usb_update_service is not None
        else settings.APP_VERSION
    )
    shortcuts = await shortcut_service.list_public_summaries(session)
    return ServerDiscoveryInfoResponse(
        station_code=settings.STATION_CODE,
        version=active_version,
        air_gapped_mode=True,
        mdns_hostnames=list(settings.MDNS_HOSTNAMES),
        lan_ipv4_addresses=list_local_lan_ipv4s(),
        http_port=settings.CORE_HTTP_PORT,
        https_port=settings.CORE_HTTPS_PORT,
        ca_cert_available=_resolve_ca_cert_path(settings) is not None,
        breathcapsule_apk_available=_resolve_breathcapsule_apk_path() is not None,
        shortcuts=shortcuts,
        server_time_ist=datetime.now(ZoneInfo(settings.TIMEZONE)),
    )


@router.get("/ca-cert")
async def download_local_ca_cert(
    settings: Annotated[Settings, Depends(get_settings_dep)],
) -> FileResponse:
    """Download the local Caddy Root CA certificate so browsers trust LAN HTTPS & PWA."""
    cert_path = _resolve_ca_cert_path(settings)
    if cert_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=(
                "Local Caddy Root CA certificate was not found on this server host yet. "
                "Ensure Caddy HTTPS has initialized or set LOCAL_CA_CERT_PATH."
            ),
        )
    return FileResponse(
        cert_path,
        media_type="application/x-x509-ca-cert",
        filename="afs-sulur-root-ca.crt",
    )


@router.get("/downloads/breathcapsule.apk")
async def download_breathcapsule_apk() -> FileResponse:
    """Download the bundled Breathalyzer companion Android APK from the air-gapped server."""
    apk_path = _resolve_breathcapsule_apk_path()
    if apk_path is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Companion Breathalyzer APK is not bundled on this host",
        )
    return FileResponse(
        apk_path,
        media_type="application/vnd.android.package-archive",
        filename="afs_breathcapsule.apk",
    )


@router.get("/shortcut-installer")
async def download_shortcut_installer(
    request: Request,
    settings: Annotated[Settings, Depends(get_settings_dep)],
    platform: Literal["windows", "linux"] = "windows",
    base_url: Annotated[str | None, Query(max_length=256)] = None,
) -> Response:
    """Generate an offline zero-IP shortcut & CA-trust installer script for operator devices."""
    default_host = settings.MDNS_HOSTNAMES[0] if settings.MDNS_HOSTNAMES else "trident.local"
    resolved_base = f"https://{default_host}"
    if base_url and base_url.strip():
        candidate = validate_local_only_target_url(base_url)
        if candidate.startswith("/"):
            raise HTTPException(status_code=422, detail="base_url must include http:// or https://")
        resolved_base = candidate.rstrip("/")
    elif request.headers.get("host"):
        scheme = request.url.scheme if request.url.scheme in {"http", "https"} else "https"
        candidate_origin = f"{scheme}://{request.headers['host']}"
        try:
            resolved_base = validate_local_only_target_url(candidate_origin).rstrip("/")
        except ValueError:
            resolved_base = f"https://{default_host}"

    if platform == "windows":
        script = "\n".join(
            [
                "$ErrorActionPreference = 'Stop'",
                f"$BaseUrl = '{resolved_base}'",
                "$Desktop = [Environment]::GetFolderPath('Desktop')",
                "$CertOut = Join-Path $env:TEMP 'afs-sulur-root-ca.crt'",
                "try {",
                "  $cb = { $true }",
                "  [System.Net.ServicePointManager]::ServerCertificateValidationCallback = $cb",
                "  Invoke-WebRequest -Uri ($BaseUrl + '/api/v1/system/ca-cert') "
                "-OutFile $CertOut -UseBasicParsing",
                "  Import-Certificate -FilePath $CertOut "
                "-CertStoreLocation 'Cert:\\CurrentUser\\Root' | Out-Null",
                "  Write-Host 'Trusted AFS Sulur Root CA in CurrentUser\\Root.' "
                "-ForegroundColor Green",
                "} catch {",
                "  Write-Host 'CA download skipped (HTTP or CA unavailable).' "
                "-ForegroundColor Yellow",
                "}",
                "$Links = @(",
                "  @{ Name = 'Trident Biometric.url'; Path = '/biometric' },",
                "  @{ Name = 'Trident Workstation Home.url'; Path = '/home' },",
                "  @{ Name = 'Trident Docs.url'; Path = '/docs' },",
                "  @{ Name = 'Trident Logs.url'; Path = '/logs' }",
                ")",
                "foreach ($item in $Links) {",
                "  $urlFile = Join-Path $Desktop $item.Name",
                '  $body = "[InternetShortcut]`r`nURL=$($BaseUrl)$($item.Path)`r`n"',
                "  $body | Set-Content -Path $urlFile -Encoding ascii",
                "}",
                "Write-Host 'Created Trident Desktop shortcuts!' -ForegroundColor Cyan",
                "",
            ]
        )
        return Response(
            content=script,
            media_type="text/plain; charset=utf-8",
            headers={"Content-Disposition": 'attachment; filename="install-trident-shortcuts.ps1"'},
        )

    linux_script = "\n".join(
        [
            "#!/usr/bin/env bash",
            "set -euo pipefail",
            f"BASE_URL='{resolved_base}'",
            'mkdir -p "$HOME/Desktop" "$HOME/.local/share/applications"',
            'if curl -skf "$BASE_URL/api/v1/system/ca-cert" -o /tmp/afs-sulur-root-ca.crt; then',
            '  if command -v certutil >/dev/null 2>&1 && [ -d "$HOME/.pki/nssdb" ]; then',
            '    certutil -d "sql:$HOME/.pki/nssdb" -A -t "C,," '
            '-n "AFS-Sulur-Root-CA" -i /tmp/afs-sulur-root-ca.crt || true',
            "  fi",
            "fi",
            "make_entry() {",
            '  local fname="$1" title="$2" path="$3"',
            '  cat > "$HOME/Desktop/$fname" <<EOF',
            "[Desktop Entry]",
            "Type=Application",
            "Name=$title",
            "Exec=xdg-open ${BASE_URL}${path}",
            "Terminal=false",
            "EOF",
            '  chmod +x "$HOME/Desktop/$fname"',
            '  cp "$HOME/Desktop/$fname" "$HOME/.local/share/applications/$fname"',
            "}",
            "make_entry 'trident-biometric.desktop' 'Trident Biometric' '/biometric'",
            "make_entry 'trident-home.desktop' 'Trident Setup Home' '/home'",
            "make_entry 'trident-docs.desktop' 'Trident Docs' '/docs'",
            "make_entry 'trident-logs.desktop' 'Trident Logs' '/logs'",
            "echo 'Trident shortcuts installed on Desktop.'",
            "",
        ]
    )
    return Response(
        content=linux_script,
        media_type="text/x-shellscript; charset=utf-8",
        headers={"Content-Disposition": 'attachment; filename="install-trident-shortcuts.sh"'},
    )
