"""Service managing editable local-only URL shortcuts (e.g. /biometric -> /app/command)."""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import uuid4

from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.navigation_shortcut import NavigationShortcut
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.services.audit_service import AuditService
from shared_contracts.schemas import (
    RESERVED_SHORTCUT_SLUGS,
    NavigationShortcutResponse,
    NavigationShortcutUpsertRequest,
    PublicShortcutSummary,
    normalize_shortcut_slug,
    validate_local_only_target_url,
)

DEFAULT_SHORTCUT_DEFINITIONS: tuple[dict[str, str], ...] = (
    {
        "slug": "biometric",
        "label": "Biometric Command Dashboard",
        "description": "Primary Trident access control & live gate command console",
        "target_url": "/app/command",
    },
)


class ShortcutNotFoundError(LookupError):
    """Raised when a requested navigation shortcut slug does not exist."""


class ShortcutConflictError(ValueError):
    """Raised when attempting an illegal mutation on a protected system shortcut."""


class ShortcutService:
    """CRUD and deterministic local-only resolution for custom /<shortcut> redirects."""

    def __init__(self, *, audit_service: AuditService) -> None:
        self._audit_service = audit_service

    async def ensure_defaults(self, session: AsyncSession) -> None:
        """Idempotently seed default /biometric shortcut if not yet present."""
        for spec in DEFAULT_SHORTCUT_DEFINITIONS:
            existing = (
                await session.execute(
                    select(NavigationShortcut)
                    .where(NavigationShortcut.slug == spec["slug"])
                    .limit(1)
                )
            ).scalar_one_or_none()
            if existing is not None:
                continue
            now_utc = datetime.now(UTC)
            session.add(
                NavigationShortcut(
                    id=uuid4(),
                    slug=spec["slug"],
                    label=spec["label"],
                    description=spec["description"],
                    target_url=spec["target_url"],
                    is_active=True,
                    is_system_default=True,
                    updated_by_service_no="SYSTEM",
                    created_at=now_utc,
                    updated_at=now_utc,
                )
            )
            try:
                await session.commit()
            except IntegrityError:
                await session.rollback()

    async def list_shortcuts(
        self,
        session: AsyncSession,
        *,
        active_only: bool = False,
    ) -> list[NavigationShortcutResponse]:
        """Return configured local navigation shortcuts ordered with system defaults first."""
        await self.ensure_defaults(session)
        stmt = select(NavigationShortcut)
        if active_only:
            stmt = stmt.where(NavigationShortcut.is_active.is_(True))
        stmt = stmt.order_by(
            NavigationShortcut.is_system_default.desc(),
            NavigationShortcut.slug.asc(),
        )
        rows = (await session.execute(stmt)).scalars().all()
        return [NavigationShortcutResponse.model_validate(row) for row in rows]

    async def list_public_summaries(self, session: AsyncSession) -> list[PublicShortcutSummary]:
        """Return non-sensitive active shortcuts for /home quick-launch display."""
        items = await self.list_shortcuts(session, active_only=True)
        return [
            PublicShortcutSummary(
                slug=item.slug,
                label=item.label,
                description=item.description,
                target_url=item.target_url,
                is_system_default=item.is_system_default,
            )
            for item in items
        ]

    async def resolve_active_target(
        self,
        session: AsyncSession,
        raw_slug: str,
    ) -> str | None:
        """Resolve an active shortcut slug to its validated local-only redirect target."""
        cleaned = raw_slug.strip().lstrip("/").rstrip("/").lower()
        if not cleaned or cleaned in RESERVED_SHORTCUT_SLUGS:
            return None
        try:
            slug = normalize_shortcut_slug(cleaned)
        except ValueError:
            return None

        await self.ensure_defaults(session)
        row = (
            await session.execute(
                select(NavigationShortcut)
                .where(
                    NavigationShortcut.slug == slug,
                    NavigationShortcut.is_active.is_(True),
                )
                .limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            return None
        return validate_local_only_target_url(row.target_url)

    async def upsert_shortcut(
        self,
        session: AsyncSession,
        *,
        payload: NavigationShortcutUpsertRequest,
        actor: OperatorPrincipal,
    ) -> NavigationShortcutResponse:
        """Create or update an editable local-only navigation shortcut with audit entry."""
        await self.ensure_defaults(session)
        existing = (
            await session.execute(
                select(NavigationShortcut).where(NavigationShortcut.slug == payload.slug).limit(1)
            )
        ).scalar_one_or_none()
        now_utc = datetime.now(UTC)

        if existing is None:
            row = NavigationShortcut(
                id=uuid4(),
                slug=payload.slug,
                label=payload.label,
                description=payload.description,
                target_url=payload.target_url,
                is_active=payload.is_active,
                is_system_default=False,
                updated_by_service_no=actor.service_no,
                created_at=now_utc,
                updated_at=now_utc,
            )
            session.add(row)
            before_state = None
            action_type = "NAVIGATION_SHORTCUT_CREATED"
        else:
            before_state = {
                "slug": existing.slug,
                "label": existing.label,
                "description": existing.description,
                "target_url": existing.target_url,
                "is_active": existing.is_active,
            }
            existing.label = payload.label
            existing.description = payload.description
            existing.target_url = payload.target_url
            existing.is_active = payload.is_active
            existing.updated_by_service_no = actor.service_no
            existing.updated_at = now_utc
            row = existing
            action_type = "NAVIGATION_SHORTCUT_UPDATED"

        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type=action_type,
            target_type="navigation_shortcuts",
            target_id=row.slug,
            before_state=before_state,
            after_state={
                "slug": row.slug,
                "label": row.label,
                "description": row.description,
                "target_url": row.target_url,
                "is_active": row.is_active,
            },
            recorded_at=now_utc,
        )
        await session.commit()
        return NavigationShortcutResponse.model_validate(row)

    async def delete_shortcut(
        self,
        session: AsyncSession,
        *,
        raw_slug: str,
        actor: OperatorPrincipal,
    ) -> dict[str, object]:
        """Delete a custom shortcut (system defaults like /biometric remain editable instead)."""
        slug = normalize_shortcut_slug(raw_slug)
        await self.ensure_defaults(session)
        row = (
            await session.execute(
                select(NavigationShortcut).where(NavigationShortcut.slug == slug).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise ShortcutNotFoundError(f"Shortcut '/{slug}' not found")
        if row.is_system_default:
            raise ShortcutConflictError(
                f"Default shortcut '/{slug}' cannot be deleted; "
                "edit its target URL or disable it instead"
            )

        before_state = {
            "slug": row.slug,
            "label": row.label,
            "target_url": row.target_url,
            "is_active": row.is_active,
        }
        await session.delete(row)
        await self._audit_service.record_event(
            session,
            actor_id=actor.id,
            actor_service_no=actor.service_no,
            actor_role=actor.role.value,
            action_type="NAVIGATION_SHORTCUT_DELETED",
            target_type="navigation_shortcuts",
            target_id=slug,
            before_state=before_state,
        )
        await session.commit()
        return {"slug": slug, "deleted": True}
