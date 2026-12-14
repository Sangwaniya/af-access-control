"""Collision-free sequential 32-bit device_pin and hierarchical display_pass_code allocator."""

from __future__ import annotations

import asyncio
from collections.abc import Sequence

from sqlalchemy import select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.models.identity import MAX_ADMS_PIN, DevicePinAllocator, IdentityProfile
from core_server.models.operator import SystemOperator
from core_server.models.vehicle import VehicleRecord

_INITIAL_PIN_BASE = 100000
_OPERATOR_PIN_MIN = 90001
_OPERATOR_PIN_MAX = 99999
_VALID_SUFFIX_LETTERS = frozenset({"F", "S", "G", "W", "P"})


def _normalize_token(raw: str) -> str:
    cleaned = " ".join(raw.strip().upper().split())
    if not cleaned:
        raise ValueError("Pass code component must not be blank")
    return cleaned


def _escape_like(prefix: str) -> str:
    return prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


def _next_monotonic_child_code(
    existing_codes: Sequence[str],
    *,
    prefix: str,
    max_length: int,
) -> str:
    max_index = 0
    prefix_len = len(prefix)
    for existing in existing_codes:
        if not existing.startswith(prefix):
            continue
        tail = existing[prefix_len:]
        if tail.isdigit():
            max_index = max(max_index, int(tail))

    candidate = f"{prefix}{max_index + 1}"
    if len(candidate) > max_length:
        raise ValueError(f"Generated pass code exceeds {max_length}-character limit")
    return candidate


class DualIdAllocator:
    """Allocates monotonic 32-bit device_pin values and unique display_pass_code strings."""

    def __init__(self) -> None:
        self._pin_lock = asyncio.Lock()

    async def allocate_next_device_pin(self, session: AsyncSession) -> int:
        """Atomically allocate the next unique positive 32-bit hardware device_pin (>= 100001)."""
        async with self._pin_lock:
            stmt = (
                update(DevicePinAllocator)
                .where(DevicePinAllocator.singleton_id == 1)
                .values(last_allocated_pin=DevicePinAllocator.last_allocated_pin + 1)
                .returning(DevicePinAllocator.last_allocated_pin)
            )
            allocated = (await session.execute(stmt)).scalar_one_or_none()
            if allocated is None:
                try:
                    async with session.begin_nested():
                        session.add(
                            DevicePinAllocator(
                                singleton_id=1,
                                last_allocated_pin=_INITIAL_PIN_BASE + 1,
                            )
                        )
                        await session.flush()
                    allocated = _INITIAL_PIN_BASE + 1
                except IntegrityError:
                    allocated = (await session.execute(stmt)).scalar_one()

            if allocated < _INITIAL_PIN_BASE + 1 or allocated > MAX_ADMS_PIN:
                raise ValueError(f"Allocated device_pin {allocated} out of 32-bit ADMS range")
            return allocated

    async def allocate_next_operator_pin(self, session: AsyncSession) -> int:
        """Allocate a unique FRT terminal PIN (90001..99999) for a verifying officer."""
        async with self._pin_lock:
            op_pins = {
                int(p)
                for p in (
                    await session.execute(
                        select(SystemOperator.device_pin).where(
                            SystemOperator.device_pin.is_not(None)
                        )
                    )
                )
                .scalars()
                .all()
                if p is not None
            }
            id_pins = {
                int(p)
                for p in (
                    await session.execute(
                        select(IdentityProfile.device_pin).where(
                            IdentityProfile.device_pin.is_not(None)
                        )
                    )
                )
                .scalars()
                .all()
                if p is not None
            }
            used_pins = op_pins | id_pins
            for candidate in range(_OPERATOR_PIN_MIN, _OPERATOR_PIN_MAX + 1):
                if candidate not in used_pins:
                    return candidate
            raise ValueError("Exhausted operator desk FRT PIN allocation range")

    def build_master_pass_code(self, service_or_org_id: str) -> str:
        """Normalize authentic service or organizational ID for MASTER_PERSONNEL."""
        return _normalize_token(service_or_org_id)

    def build_contractor_top_pass_code(
        self,
        *,
        org_prefix: str | None,
        code: str,
    ) -> str:
        """Build top-level institutional or contractor display_pass_code."""
        norm_code = _normalize_token(code)
        if org_prefix is None:
            return norm_code
        norm_prefix = _normalize_token(org_prefix).rstrip("-")
        if norm_code.startswith(f"{norm_prefix}-"):
            return norm_code
        return f"{norm_prefix}-{norm_code}"

    def build_esm_pass_code(self, echs_or_ppo_no: str) -> str:
        """Build Ex-Serviceman display_pass_code prefixed with ESM-."""
        norm = _normalize_token(echs_or_ppo_no)
        return norm if norm.startswith("ESM-") else f"ESM-{norm}"

    async def allocate_prefixed_non_serving_code(
        self,
        session: AsyncSession,
        *,
        category: object,
        org_prefix: str | None = None,
    ) -> str:
        """Auto-generate a collision-free alphabetic-prefixed pass ID (e.g. MES-0001).

        Only serving IAF/Defence/Allied/DSC personnel supply their own service number; all
        other categories receive an auto-assigned ``<ALPHA>-NNNN`` code checked under
        ``_pin_lock`` against ``IdentityProfile`` and ``SystemOperator`` so collisions are
        impossible.
        """
        import re as _re

        from core_server.models.operator import SystemOperator
        from shared_contracts.enums import StationCategory

        prefix_map: dict[StationCategory, str] = {
            StationCategory.MES_WORKER: "MES",
            StationCategory.PARTNER_AGENCY: "AGN",
            StationCategory.COMMERCIAL_SHOP_MESS: "SHP",
            StationCategory.SERVICE_VISITOR: "SRV",
            StationCategory.EX_SERVICEMAN: "ESM",
            StationCategory.SCHOOL_GUARDIAN_STUDENT: "SCH",
            StationCategory.DOMESTIC_SERVANT: "DOM",
            StationCategory.DOMESTIC_SERVANT_FAMILY_GUEST: "DSG",
            StationCategory.QUARTER_GUEST: "GST",
            StationCategory.FAMILY_DEPENDENT: "DEP",
        }
        default_prefix = (
            prefix_map.get(category, "NSP") if isinstance(category, StationCategory) else "NSP"
        )
        prefix = default_prefix
        if org_prefix:
            cleaned = _re.sub(r"[^A-Z0-9]", "", _normalize_token(org_prefix))
            if cleaned and cleaned[0].isalpha() and len(cleaned) >= 2:
                prefix = cleaned[:8]
            elif cleaned:
                prefix = f"{default_prefix}{cleaned}"[:8]

        seq_pattern = _re.compile(rf"^{_re.escape(prefix)}-(\d+)(?:$|\.)")
        async with self._pin_lock:
            existing_rows = (
                await session.execute(
                    select(
                        IdentityProfile.display_pass_code,
                        IdentityProfile.service_or_emp_no,
                    ).where(
                        (IdentityProfile.display_pass_code.like(f"{prefix}-%"))
                        | (IdentityProfile.service_or_emp_no.like(f"{prefix}-%"))
                    )
                )
            ).all()
            op_rows = (
                (
                    await session.execute(
                        select(SystemOperator.service_no).where(
                            SystemOperator.service_no.like(f"{prefix}-%")
                        )
                    )
                )
                .scalars()
                .all()
            )

            used_codes: set[str] = set()
            max_seq = 0
            for pass_code, emp_no in existing_rows:
                for token in (pass_code, emp_no):
                    if not token:
                        continue
                    upper = token.upper()
                    used_codes.add(upper)
                    match = seq_pattern.match(upper)
                    if match:
                        max_seq = max(max_seq, int(match.group(1)))
            for op_no in op_rows:
                upper = op_no.upper()
                used_codes.add(upper)
                match = seq_pattern.match(upper)
                if match:
                    max_seq = max(max_seq, int(match.group(1)))

            seq = max_seq + 1
            while True:
                candidate = f"{prefix}-{seq:04d}"
                if candidate not in used_codes:
                    exists_identity = (
                        await session.execute(
                            select(IdentityProfile.id)
                            .where(
                                (IdentityProfile.display_pass_code == candidate)
                                | (IdentityProfile.service_or_emp_no == candidate)
                            )
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    exists_op = (
                        await session.execute(
                            select(SystemOperator.id)
                            .where(SystemOperator.service_no == candidate)
                            .limit(1)
                        )
                    ).scalar_one_or_none()
                    if exists_identity is None and exists_op is None:
                        return candidate
                seq += 1

    def build_school_student_pass_code(self, school_code: str, student_roll: str) -> str:
        """Build dormant school student display_pass_code SCH-{school_code}-{student_roll}."""
        return f"SCH-{_normalize_token(school_code)}-{_normalize_token(student_roll)}"

    async def allocate_child_pass_code(
        self,
        session: AsyncSession,
        *,
        parent_code: str,
        suffix_letter: str,
    ) -> str:
        """Atomically allocate next monotonic .{suffix_letter}{index} code without reuse."""
        letter = suffix_letter.strip().upper()
        if letter not in _VALID_SUFFIX_LETTERS:
            raise ValueError(f"Unsupported child suffix letter: {suffix_letter!r}")

        norm_parent = _normalize_token(parent_code)
        prefix = f"{norm_parent}.{letter}"
        escaped = _escape_like(prefix)

        stmt = select(IdentityProfile.display_pass_code).where(
            IdentityProfile.display_pass_code.like(f"{escaped}%", escape="\\")
        )
        existing_codes = (await session.execute(stmt)).scalars().all()
        return _next_monotonic_child_code(existing_codes, prefix=prefix, max_length=96)

    async def allocate_vehicle_pass_code(
        self,
        session: AsyncSession,
        *,
        owner_code: str,
    ) -> str:
        """Atomically allocate next monotonic .C{index} vehicle pass code without reuse."""
        norm_owner = _normalize_token(owner_code)
        prefix = f"{norm_owner}.C"
        escaped = _escape_like(prefix)

        stmt = select(VehicleRecord.vehicle_pass_code).where(
            VehicleRecord.vehicle_pass_code.like(f"{escaped}%", escape="\\")
        )
        existing_codes = (await session.execute(stmt)).scalars().all()
        return _next_monotonic_child_code(existing_codes, prefix=prefix, max_length=112)
