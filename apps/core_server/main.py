"""FastAPI application factory with offline security headers and lifecycle hooks."""

from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, HTTPException, Request, Response, status
from fastapi.responses import FileResponse, RedirectResponse
from fastapi.staticfiles import StaticFiles
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.api.access_windows import router as access_windows_router
from core_server.api.adms_admin import router as adms_admin_router
from core_server.api.audit import router as audit_router
from core_server.api.auth import router as auth_router
from core_server.api.biometrics import router as biometrics_router
from core_server.api.command import router as command_router
from core_server.api.devices import router as devices_router
from core_server.api.edge_sync import router as edge_sync_router
from core_server.api.forms import router as forms_router
from core_server.api.ha_cluster import router as ha_cluster_router
from core_server.api.health import router as health_router
from core_server.api.iclock import router as iclock_router
from core_server.api.identities import router as identities_router
from core_server.api.lifecycle import router as lifecycle_router
from core_server.api.operators import router as operators_router
from core_server.api.pass_cards import router as pass_cards_router
from core_server.api.policies import router as policies_router
from core_server.api.search import router as search_router
from core_server.api.shortcuts import router as shortcuts_router
from core_server.api.system_updates import router as system_updates_router
from core_server.api.vehicles import router as vehicles_router
from core_server.api.visitors import router as visitors_router
from core_server.api.ws_live import router as ws_live_router
from core_server.config import Settings, get_settings
from core_server.db import InfraManager, get_db_session
from core_server.logging_guard import configure_logging
from core_server.security.approver_stamp import ApproverTicketManager
from core_server.security.auth_rbac import TokenService
from core_server.security.crypto_vault import CryptoVault
from core_server.security.qr_slip_signer import QrSlipSigner
from core_server.services.adms_ingestion_service import AdmsIngestionService
from core_server.services.adms_sync_orchestrator import AdmsSyncOrchestrator
from core_server.services.audit_service import AuditService
from core_server.services.biometric_vault_service import BiometricVaultService
from core_server.services.boot_reconciler import BootReconciler
from core_server.services.command_watchdog_service import CommandWatchdogService
from core_server.services.dual_id_allocator import DualIdAllocator
from core_server.services.edge_sync_service import EdgeSyncService
from core_server.services.form_template_service import FormTemplateService
from core_server.services.ha_backup_service import HaBackupService
from core_server.services.identity_document_service import IdentityDocumentService
from core_server.services.identity_service import IdentityService
from core_server.services.lan_discovery import LanDiscoveryResponder
from core_server.services.lifecycle_service import LifecycleService
from core_server.services.live_event_bus import LiveEventBus
from core_server.services.pass_card_service import PassCardService
from core_server.services.policy_governance_service import PolicyGovernanceService
from core_server.services.sbom_compliance_service import SbomComplianceService
from core_server.services.search_service import SearchService
from core_server.services.shortcut_service import ShortcutService
from core_server.services.transaction_logger import TransactionLogger
from core_server.services.usb_update_service import UsbUpdateService
from core_server.services.vehicle_service import VehicleService
from core_server.services.visitor_service import VisitorService


def create_app(
    settings: Settings | None = None,
    infra: InfraManager | None = None,
) -> FastAPI:
    """Create and configure the AFS Sulur FastAPI application."""
    resolved_settings = settings or get_settings()
    configure_logging(resolved_settings)

    owns_infra = infra is None
    resolved_infra = infra or InfraManager(resolved_settings)

    vault = CryptoVault.from_settings(resolved_settings)
    token_service = TokenService.from_settings(resolved_settings)
    valkey_client = getattr(resolved_infra, "valkey", None)
    approver_manager = ApproverTicketManager.from_settings(
        resolved_settings,
        valkey=valkey_client,
    )
    audit_service = AuditService(vault)
    tx_logger = TransactionLogger(vault)
    dual_id_allocator = DualIdAllocator()
    live_event_bus = LiveEventBus()
    qr_signer = QrSlipSigner.from_settings(resolved_settings)
    biometric_vault_service = BiometricVaultService(
        vault=vault,
        audit_service=audit_service,
    )
    adms_sync_orchestrator = AdmsSyncOrchestrator(
        vault=vault,
        audit_service=audit_service,
        biometric_vault_service=biometric_vault_service,
    )
    policy_governance_service = PolicyGovernanceService(
        audit_service=audit_service,
        live_event_bus=live_event_bus,
        adms_orchestrator=adms_sync_orchestrator,
    )
    form_template_service = FormTemplateService(
        vault=vault,
        audit_service=audit_service,
    )
    identity_service = IdentityService(
        allocator=dual_id_allocator,
        audit_service=audit_service,
        tx_logger=tx_logger,
        policy_service=policy_governance_service,
        form_service=form_template_service,
    )
    vehicle_service = VehicleService(
        allocator=dual_id_allocator,
        audit_service=audit_service,
        live_event_bus=live_event_bus,
        policy_service=policy_governance_service,
        form_service=form_template_service,
    )
    lifecycle_service = LifecycleService(
        audit_service=audit_service,
        identity_service=identity_service,
        qr_signer=qr_signer,
        vehicle_service=vehicle_service,
        policy_service=policy_governance_service,
        sync_orchestrator=adms_sync_orchestrator,
    )
    visitor_service = VisitorService(
        vault=vault,
        audit_service=audit_service,
        tx_logger=tx_logger,
        policy_service=policy_governance_service,
        form_service=form_template_service,
        dual_id_allocator=dual_id_allocator,
        adms_orchestrator=adms_sync_orchestrator,
    )
    adms_ingestion_service = AdmsIngestionService(
        vault=vault,
        audit_service=audit_service,
        tx_logger=tx_logger,
        approver_manager=approver_manager,
        biometric_vault_service=biometric_vault_service,
        sync_orchestrator=adms_sync_orchestrator,
        live_event_bus=live_event_bus,
        policy_service=policy_governance_service,
    )
    command_watchdog_service = CommandWatchdogService(
        audit_service=audit_service,
        tx_logger=tx_logger,
        visitor_service=visitor_service,
        live_event_bus=live_event_bus,
        policy_service=policy_governance_service,
    )
    edge_sync_service = EdgeSyncService(
        token_service=token_service,
        audit_service=audit_service,
        tx_logger=tx_logger,
        policy_service=policy_governance_service,
        adms_orchestrator=adms_sync_orchestrator,
    )
    boot_reconciler = BootReconciler(
        lifecycle_service=lifecycle_service,
        audit_service=audit_service,
        adms_orchestrator=adms_sync_orchestrator,
    )
    ha_backup_service = HaBackupService(
        settings=resolved_settings,
        vault=vault,
        audit_service=audit_service,
    )
    identity_document_service = IdentityDocumentService(
        vault=vault,
        audit_service=audit_service,
    )
    usb_update_service = UsbUpdateService(
        settings=resolved_settings,
        ha_backup_service=ha_backup_service,
        audit_service=audit_service,
    )
    sbom_compliance_service = SbomComplianceService(
        settings=resolved_settings,
        audit_service=audit_service,
    )
    pass_card_service = PassCardService(audit_service=audit_service)
    search_service = SearchService(form_service=form_template_service)
    shortcut_service = ShortcutService(audit_service=audit_service)
    lan_discovery_responder = LanDiscoveryResponder(resolved_settings)

    @asynccontextmanager
    async def lifespan(application: FastAPI) -> AsyncIterator[None]:
        application.state.settings = resolved_settings
        application.state.infra = resolved_infra
        application.state.vault = vault
        application.state.token_service = token_service
        application.state.approver_manager = approver_manager
        application.state.audit_service = audit_service
        application.state.tx_logger = tx_logger
        application.state.dual_id_allocator = dual_id_allocator
        application.state.policy_governance_service = policy_governance_service
        application.state.form_template_service = form_template_service
        application.state.identity_service = identity_service
        application.state.live_event_bus = live_event_bus
        application.state.qr_signer = qr_signer
        application.state.lifecycle_service = lifecycle_service
        application.state.vehicle_service = vehicle_service
        application.state.biometric_vault_service = biometric_vault_service
        application.state.visitor_service = visitor_service
        application.state.adms_sync_orchestrator = adms_sync_orchestrator
        application.state.adms_ingestion_service = adms_ingestion_service
        application.state.command_watchdog_service = command_watchdog_service
        application.state.edge_sync_service = edge_sync_service
        application.state.boot_reconciler = boot_reconciler
        application.state.ha_backup_service = ha_backup_service
        application.state.identity_document_service = identity_document_service
        application.state.usb_update_service = usb_update_service
        application.state.sbom_compliance_service = sbom_compliance_service
        application.state.pass_card_service = pass_card_service
        application.state.search_service = search_service
        application.state.shortcut_service = shortcut_service
        application.state.lan_discovery_responder = lan_discovery_responder
        if resolved_settings.AUTO_BOOT_RECONCILE:
            async with resolved_infra.session_factory() as boot_session:
                await boot_reconciler.run_cold_boot_reconciliation(boot_session)
        if resolved_settings.LAN_DISCOVERY_ENABLED and resolved_settings.APP_ENV != "test":
            await lan_discovery_responder.start()
        try:
            yield
        finally:
            await lan_discovery_responder.stop()
            if owns_infra:
                await resolved_infra.close()

    application = FastAPI(
        title="AFS Sulur — Trident Access Management Core Server",
        version=resolved_settings.APP_VERSION,
        docs_url="/api/docs",
        redoc_url="/api/redoc",
        lifespan=lifespan,
    )
    application.state.settings = resolved_settings
    application.state.infra = resolved_infra
    application.state.vault = vault
    application.state.token_service = token_service
    application.state.approver_manager = approver_manager
    application.state.audit_service = audit_service
    application.state.tx_logger = tx_logger
    application.state.dual_id_allocator = dual_id_allocator
    application.state.policy_governance_service = policy_governance_service
    application.state.form_template_service = form_template_service
    application.state.identity_service = identity_service
    application.state.live_event_bus = live_event_bus
    application.state.qr_signer = qr_signer
    application.state.lifecycle_service = lifecycle_service
    application.state.vehicle_service = vehicle_service
    application.state.biometric_vault_service = biometric_vault_service
    application.state.visitor_service = visitor_service
    application.state.adms_sync_orchestrator = adms_sync_orchestrator
    application.state.adms_ingestion_service = adms_ingestion_service
    application.state.command_watchdog_service = command_watchdog_service
    application.state.edge_sync_service = edge_sync_service
    application.state.boot_reconciler = boot_reconciler
    application.state.ha_backup_service = ha_backup_service
    application.state.identity_document_service = identity_document_service
    application.state.usb_update_service = usb_update_service
    application.state.sbom_compliance_service = sbom_compliance_service
    application.state.pass_card_service = pass_card_service
    application.state.search_service = search_service
    application.state.shortcut_service = shortcut_service
    application.state.lan_discovery_responder = lan_discovery_responder

    _ui_csp = (
        "default-src 'self'; script-src 'self' 'wasm-unsafe-eval'; "
        "style-src 'self' 'unsafe-inline'; "
        "img-src 'self' data: blob:; font-src 'self'; "
        "connect-src 'self' data: blob: ws: wss:; "
        "manifest-src 'self'; worker-src 'self' blob:; "
        "frame-src 'self' blob: data:; object-src 'none'; frame-ancestors 'none'; base-uri 'self'"
    )

    @application.middleware("http")
    async def enforce_offline_security_headers(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        response = await call_next(request)
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["X-Frame-Options"] = "DENY"
        if request.url.path.startswith(("/api/", "/iclock/")):
            response.headers["Content-Security-Policy"] = "default-src 'self'"
        else:
            response.headers["Content-Security-Policy"] = _ui_csp
        return response

    application.include_router(health_router)
    application.include_router(auth_router)
    application.include_router(devices_router)
    application.include_router(access_windows_router)
    application.include_router(identities_router)
    application.include_router(operators_router)
    application.include_router(lifecycle_router)
    application.include_router(vehicles_router)
    application.include_router(biometrics_router)
    application.include_router(visitors_router)
    application.include_router(audit_router)
    application.include_router(iclock_router)
    application.include_router(adms_admin_router)
    application.include_router(command_router)
    application.include_router(policies_router)
    application.include_router(forms_router)
    application.include_router(pass_cards_router)
    application.include_router(search_router)
    application.include_router(shortcuts_router)
    application.include_router(edge_sync_router)
    application.include_router(ha_cluster_router)
    application.include_router(system_updates_router)
    application.include_router(ws_live_router)

    ui_dist_dir = Path(__file__).resolve().parent / "ui_dist"
    for url_prefix, subdir, mount_name in (
        ("/icons", "icons", "pwa-icons"),
        ("/images", "images", "ui-images"),
        ("/tesseract", "tesseract", "offline-ocr-assets"),
    ):
        static_subdir = ui_dist_dir / subdir
        if static_subdir.is_dir():
            application.mount(
                url_prefix,
                StaticFiles(directory=str(static_subdir)),
                name=mount_name,
            )

    manifest_file = ui_dist_dir / "manifest.webmanifest"
    if manifest_file.is_file():

        @application.get("/manifest.webmanifest", include_in_schema=False)
        async def serve_pwa_manifest() -> FileResponse:
            return FileResponse(
                manifest_file,
                media_type="application/manifest+json; charset=utf-8",
            )

    sw_file = ui_dist_dir / "sw.js"
    if sw_file.is_file():

        @application.get("/sw.js", include_in_schema=False)
        async def serve_pwa_service_worker() -> FileResponse:
            return FileResponse(
                sw_file,
                media_type="application/javascript; charset=utf-8",
                headers={"Service-Worker-Allowed": "/", "Cache-Control": "no-cache"},
            )

    index_html = ui_dist_dir / "index.html"
    if index_html.is_file():
        assets_dir = ui_dist_dir / "assets"
        if assets_dir.is_dir():
            application.mount(
                "/assets",
                StaticFiles(directory=str(assets_dir)),
                name="ui-assets",
            )

        @application.get("/", include_in_schema=False)
        @application.get("/login", include_in_schema=False)
        @application.get("/app", include_in_schema=False)
        @application.get("/home", include_in_schema=False)
        @application.get("/setup", include_in_schema=False)
        @application.get("/docs", include_in_schema=False)
        @application.get("/help", include_in_schema=False)
        @application.get("/logs", include_in_schema=False)
        async def serve_spa_root() -> FileResponse:
            return FileResponse(index_html, media_type="text/html; charset=utf-8")

        @application.get("/app/{full_path:path}", include_in_schema=False)
        async def serve_spa_app(full_path: str) -> FileResponse:
            del full_path
            return FileResponse(index_html, media_type="text/html; charset=utf-8")

        @application.get("/wall/{gate_id}", include_in_schema=False)
        async def serve_spa_wall(gate_id: str) -> FileResponse:
            del gate_id
            return FileResponse(index_html, media_type="text/html; charset=utf-8")

    @application.get("/{shortcut_slug}", include_in_schema=False)
    async def resolve_navigation_shortcut(
        shortcut_slug: str,
        session: Annotated[AsyncSession, Depends(get_db_session)],
    ) -> RedirectResponse:
        target = await shortcut_service.resolve_active_target(session, shortcut_slug)
        if target is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail=f"Shortcut '/{shortcut_slug}' not found",
            )
        return RedirectResponse(
            url=target,
            status_code=status.HTTP_307_TEMPORARY_REDIRECT,
            headers={"Cache-Control": "no-store"},
        )

    return application


app = create_app()
