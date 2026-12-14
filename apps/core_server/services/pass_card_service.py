"""Service layer for Pass Card Builder Studio visual templates and defaults."""

from __future__ import annotations

from datetime import UTC, datetime
from typing import Any, Literal

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from core_server.logging_guard import scrub_value
from core_server.models.pass_card_template import PassCardTemplate
from core_server.security.auth_rbac import OperatorPrincipal
from core_server.services.audit_service import AuditService
from shared_contracts.schemas import (
    PassCardFieldPlacement,
    PassCardLayoutConfig,
    PassCardTemplateCreateRequest,
    PassCardTemplateResponse,
    PassCardTemplateUpdateRequest,
)


class PassCardNotFoundError(LookupError):
    """Raised when a requested PassCardTemplate key does not exist."""


class PassCardConflictError(ValueError):
    """Raised when creating a duplicate template key or deleting a built-in default."""


def _p(
    field_key: str,
    label: str,
    *,
    side: Literal["FRONT", "BACK"] = "FRONT",
    x_pct: float,
    y_pct: float,
    width_pct: float | None = None,
    height_pct: float | None = None,
    font_size_px: int = 11,
    font_weight: Literal["400", "600", "700", "800"] = "600",
    color: str = "#0f172a",
    text_align: Literal["left", "center", "right"] = "left",
    show_label: bool = True,
) -> PassCardFieldPlacement:
    return PassCardFieldPlacement(
        field_key=field_key,
        label=label,
        side=side,
        x_pct=x_pct,
        y_pct=y_pct,
        width_pct=width_pct,
        height_pct=height_pct,
        font_size_px=font_size_px,
        font_weight=font_weight,
        color=color,
        text_align=text_align,
        show_label=show_label,
        is_visible=True,
    )


_DEFAULT_TERMS = [
    "This pass is the property of Air Force Station Sulur and is non-transferable.",
    "Carrier must display pass visibly at all security checkpoints inside station.",
    "Valid only for permitted gates and time window printed on this credential.",
    "Loss/theft must be reported immediately to OIC Security / Pass Section.",
]


def _builtin_specs() -> list[tuple[str, str, str | None, str, PassCardLayoutConfig]]:
    return [
        (
            "STATION_PERSONNEL_DEFAULT",
            "Station Personnel (IAF / Defence Civilian)",
            None,
            "Standard horizontal CR-80 credential for serving IAF and Defence Civilian personnel.",
            PassCardLayoutConfig(
                card_width_mm=85.6,
                card_height_mm=54.0,
                front_bg_color="#ffffff",
                front_accent_color="#1e3a8a",
                back_bg_color="#f8fafc",
                back_accent_color="#0f172a",
                header_title="AIR FORCE STATION SULUR — SECURITY PASS",
                header_subtitle="STATION PERSONNEL ACCESS CREDENTIAL",
                back_terms=_DEFAULT_TERMS,
                fields=[
                    _p("photo", "Photograph", x_pct=4, y_pct=24, width_pct=24, height_pct=50),
                    _p(
                        "pass_number",
                        "Pass Number",
                        x_pct=31,
                        y_pct=24,
                        font_size_px=12,
                        font_weight="800",
                        color="#1e3a8a",
                    ),
                    _p(
                        "rank_or_title",
                        "Rank / Title",
                        x_pct=31,
                        y_pct=35,
                        font_size_px=11,
                        font_weight="700",
                    ),
                    _p(
                        "full_name",
                        "Full Name",
                        x_pct=31,
                        y_pct=45,
                        font_size_px=13,
                        font_weight="800",
                    ),
                    _p("service_or_emp_no", "Service / ID No", x_pct=31, y_pct=56, font_size_px=10),
                    _p("category_label", "Category", x_pct=31, y_pct=65, font_size_px=10),
                    _p("unit_or_org", "Unit / Squadron", x_pct=31, y_pct=74, font_size_px=10),
                    _p("residency_label", "Residency", x_pct=4, y_pct=79, font_size_px=9),
                    _p(
                        "valid_until",
                        "Valid Until",
                        x_pct=4,
                        y_pct=88,
                        font_size_px=10,
                        font_weight="700",
                    ),
                    _p(
                        "qr_code",
                        "QR Seal",
                        x_pct=75,
                        y_pct=60,
                        width_pct=21,
                        height_pct=35,
                        show_label=False,
                    ),
                    _p(
                        "permitted_gates",
                        "Permitted Gates",
                        side="BACK",
                        x_pct=5,
                        y_pct=18,
                        font_size_px=10,
                    ),
                    _p(
                        "access_window",
                        "Time Window (24H)",
                        side="BACK",
                        x_pct=5,
                        y_pct=29,
                        font_size_px=10,
                    ),
                    _p(
                        "phone_number",
                        "Contact No",
                        side="BACK",
                        x_pct=5,
                        y_pct=40,
                        font_size_px=10,
                    ),
                    _p(
                        "vehicle_reg_summary",
                        "Authorized Vehicles",
                        side="BACK",
                        x_pct=5,
                        y_pct=50,
                        font_size_px=10,
                    ),
                    _p(
                        "qr_code",
                        "QR Seal",
                        side="BACK",
                        x_pct=74,
                        y_pct=18,
                        width_pct=21,
                        height_pct=36,
                        show_label=False,
                    ),
                ],
            ),
        ),
        (
            "DOMESTIC_STAFF_DEFAULT",
            "Domestic Servant Pass (Walkthrough Format)",
            "DOMESTIC_SERVANT",
            (
                "Includes DOB, Height, Eye/Hair Color, "
                "Visible Identification Mark, PV Ref, and Employer."
            ),
            PassCardLayoutConfig(
                card_width_mm=95.0,
                card_height_mm=62.0,
                front_bg_color="#fffdf7",
                front_accent_color="#92400e",
                back_bg_color="#fafaf9",
                back_accent_color="#78350f",
                header_title="AIR FORCE STATION SULUR — DOMESTIC STAFF PASS",
                header_subtitle="HOUSEHOLD & DOMESTIC HELP CREDENTIAL",
                back_terms=_DEFAULT_TERMS,
                fields=[
                    _p("photo", "Photograph", x_pct=4, y_pct=22, width_pct=22, height_pct=46),
                    _p(
                        "pass_number",
                        "Pass Number",
                        x_pct=29,
                        y_pct=22,
                        font_size_px=12,
                        font_weight="800",
                        color="#92400e",
                    ),
                    _p("full_name", "Name", x_pct=29, y_pct=32, font_size_px=12, font_weight="800"),
                    _p(
                        "sponsor_name",
                        "Employed By",
                        x_pct=29,
                        y_pct=42,
                        font_size_px=10,
                        font_weight="700",
                    ),
                    _p(
                        "quarter_or_address",
                        "Quarter / Residency",
                        x_pct=29,
                        y_pct=51,
                        font_size_px=10,
                    ),
                    _p("date_of_birth", "Date of Birth", x_pct=29, y_pct=60, font_size_px=9),
                    _p("gender", "Gender", x_pct=62, y_pct=60, font_size_px=9),
                    _p("height_cm", "Height (cm)", x_pct=4, y_pct=72, font_size_px=9),
                    _p("eye_color", "Eye Color", x_pct=30, y_pct=72, font_size_px=9),
                    _p("hair_color", "Hair Color", x_pct=56, y_pct=72, font_size_px=9),
                    _p(
                        "visible_identification_mark",
                        "Identification Mark",
                        x_pct=4,
                        y_pct=81,
                        font_size_px=9,
                    ),
                    _p(
                        "valid_window_text",
                        "Validity / Time (24H)",
                        x_pct=4,
                        y_pct=90,
                        font_size_px=9,
                        font_weight="700",
                    ),
                    _p(
                        "qr_code",
                        "QR Seal",
                        x_pct=77,
                        y_pct=62,
                        width_pct=19,
                        height_pct=34,
                        show_label=False,
                    ),
                    _p(
                        "pv_reference_no",
                        "Police Verification Ref & Date",
                        side="BACK",
                        x_pct=5,
                        y_pct=18,
                        font_size_px=10,
                    ),
                    _p(
                        "phone_number",
                        "Contact Mobile",
                        side="BACK",
                        x_pct=5,
                        y_pct=29,
                        font_size_px=10,
                    ),
                    _p(
                        "permitted_gates",
                        "Permitted Gates",
                        side="BACK",
                        x_pct=5,
                        y_pct=39,
                        font_size_px=10,
                    ),
                    _p(
                        "vehicle_reg_summary",
                        "Vehicle Permission",
                        side="BACK",
                        x_pct=5,
                        y_pct=49,
                        font_size_px=10,
                    ),
                ],
            ),
        ),
        (
            "QUARTER_GUEST_DEFAULT",
            "Family Guest / Quarter Guest Pass",
            "DOMESTIC_SERVANT_FAMILY_GUEST",
            "Time-bounded family quarter guest pass with 24H entry/exit curfew window.",
            PassCardLayoutConfig(
                card_width_mm=85.6,
                card_height_mm=54.0,
                front_bg_color="#ffffff",
                front_accent_color="#0f766e",
                back_bg_color="#f8fafc",
                back_accent_color="#115e59",
                header_title="AIR FORCE STATION SULUR — QUARTER GUEST PASS",
                header_subtitle="TEMPORARY FAMILY GUEST AUTHORIZATION",
                back_terms=_DEFAULT_TERMS,
                fields=[
                    _p("photo", "Photograph", x_pct=4, y_pct=24, width_pct=23, height_pct=48),
                    _p(
                        "pass_number",
                        "Pass Number",
                        x_pct=30,
                        y_pct=24,
                        font_size_px=12,
                        font_weight="800",
                        color="#0f766e",
                    ),
                    _p(
                        "full_name",
                        "Guest Name",
                        x_pct=30,
                        y_pct=35,
                        font_size_px=12,
                        font_weight="800",
                    ),
                    _p("gender", "Gender", x_pct=30, y_pct=46, font_size_px=10),
                    _p(
                        "sponsor_name",
                        "Hosted By",
                        x_pct=30,
                        y_pct=56,
                        font_size_px=10,
                        font_weight="700",
                    ),
                    _p("quarter_or_address", "Quarter No", x_pct=30, y_pct=66, font_size_px=10),
                    _p(
                        "valid_window_text",
                        "Validity & 24H Window",
                        x_pct=4,
                        y_pct=81,
                        font_size_px=9,
                        font_weight="700",
                    ),
                    _p(
                        "qr_code",
                        "QR Seal",
                        x_pct=75,
                        y_pct=58,
                        width_pct=21,
                        height_pct=36,
                        show_label=False,
                    ),
                    _p(
                        "permitted_gates",
                        "Permitted Gates",
                        side="BACK",
                        x_pct=5,
                        y_pct=18,
                        font_size_px=10,
                    ),
                    _p(
                        "phone_number",
                        "Guest Contact",
                        side="BACK",
                        x_pct=5,
                        y_pct=30,
                        font_size_px=10,
                    ),
                    _p(
                        "vehicle_reg_summary",
                        "Vehicle Details",
                        side="BACK",
                        x_pct=5,
                        y_pct=42,
                        font_size_px=10,
                    ),
                ],
            ),
        ),
        (
            "CONTRACTOR_WORKER_DEFAULT",
            "MES / Contractor / Shop Worker Pass",
            "CONTRACTOR_WORKER",
            "Contractor & shop employee pass displaying Firm, Occupation, Work Place & 24H Shift.",
            PassCardLayoutConfig(
                card_width_mm=85.6,
                card_height_mm=54.0,
                front_bg_color="#ffffff",
                front_accent_color="#b45309",
                back_bg_color="#fffbeb",
                back_accent_color="#78350f",
                header_title="AIR FORCE STATION SULUR — CONTRACTOR / WORKER PASS",
                header_subtitle="MES / CIVIL WORKS / STATION SHOP CREDENTIAL",
                back_terms=_DEFAULT_TERMS,
                fields=[
                    _p("photo", "Photograph", x_pct=4, y_pct=24, width_pct=23, height_pct=48),
                    _p(
                        "pass_number",
                        "Pass Number",
                        x_pct=30,
                        y_pct=24,
                        font_size_px=12,
                        font_weight="800",
                        color="#b45309",
                    ),
                    _p(
                        "full_name",
                        "Worker Name",
                        x_pct=30,
                        y_pct=35,
                        font_size_px=12,
                        font_weight="800",
                    ),
                    _p(
                        "unit_or_org",
                        "Firm / Agency",
                        x_pct=30,
                        y_pct=45,
                        font_size_px=10,
                        font_weight="700",
                    ),
                    _p("work_type", "Occupation / Trade", x_pct=30, y_pct=55, font_size_px=10),
                    _p("work_place", "Place of Work", x_pct=30, y_pct=65, font_size_px=10),
                    _p(
                        "valid_window_text",
                        "Validity & 24H Window",
                        x_pct=4,
                        y_pct=81,
                        font_size_px=9,
                        font_weight="700",
                    ),
                    _p(
                        "qr_code",
                        "QR Seal",
                        x_pct=75,
                        y_pct=58,
                        width_pct=21,
                        height_pct=36,
                        show_label=False,
                    ),
                    _p(
                        "pv_reference_no",
                        "PV Ref & Date",
                        side="BACK",
                        x_pct=5,
                        y_pct=18,
                        font_size_px=10,
                    ),
                    _p(
                        "permitted_gates",
                        "Permitted Gates",
                        side="BACK",
                        x_pct=5,
                        y_pct=29,
                        font_size_px=10,
                    ),
                    _p(
                        "phone_number", "Mobile No", side="BACK", x_pct=5, y_pct=40, font_size_px=10
                    ),
                    _p(
                        "vehicle_reg_summary",
                        "Vehicle Permission",
                        side="BACK",
                        x_pct=5,
                        y_pct=50,
                        font_size_px=10,
                    ),
                ],
            ),
        ),
        (
            "KV_SCHOOL_DEFAULT",
            "Kendriya Vidyalaya Student / Parent Pass",
            "KV_STUDENT_PARENT",
            "KV School amber pass restricted strictly to G4_KV_SCHOOL.",
            PassCardLayoutConfig(
                card_width_mm=85.6,
                card_height_mm=54.0,
                front_bg_color="#fffbeb",
                front_accent_color="#d97706",
                back_bg_color="#ffffff",
                back_accent_color="#92400e",
                header_title="AIR FORCE STATION SULUR — KV SCHOOL PASS",
                header_subtitle="G4 KV SCHOOL GATE ONLY",
                back_terms=_DEFAULT_TERMS,
                fields=[
                    _p("photo", "Photograph", x_pct=4, y_pct=24, width_pct=23, height_pct=48),
                    _p(
                        "pass_number",
                        "Pass Number",
                        x_pct=30,
                        y_pct=24,
                        font_size_px=12,
                        font_weight="800",
                        color="#b45309",
                    ),
                    _p(
                        "full_name",
                        "Holder Name",
                        x_pct=30,
                        y_pct=35,
                        font_size_px=12,
                        font_weight="800",
                    ),
                    _p("sponsor_name", "Parent / Ward Link", x_pct=30, y_pct=46, font_size_px=10),
                    _p("unit_or_org", "School / Class", x_pct=30, y_pct=57, font_size_px=10),
                    _p(
                        "valid_until",
                        "Valid Until",
                        x_pct=30,
                        y_pct=69,
                        font_size_px=10,
                        font_weight="700",
                    ),
                    _p(
                        "qr_code",
                        "QR Seal",
                        x_pct=75,
                        y_pct=58,
                        width_pct=21,
                        height_pct=36,
                        show_label=False,
                    ),
                    _p(
                        "permitted_gates",
                        "Permitted Gates",
                        side="BACK",
                        x_pct=5,
                        y_pct=20,
                        font_size_px=10,
                    ),
                    _p(
                        "phone_number",
                        "Contact Mobile",
                        side="BACK",
                        x_pct=5,
                        y_pct=32,
                        font_size_px=10,
                    ),
                ],
            ),
        ),
        (
            "EX_SERVICEMAN_DEFAULT",
            "Ex-Serviceman (MI Room / Canteen / ECHS) Pass",
            "EX_SERVICEMAN",
            "Independent Ex-Serviceman & Veteran welfare facility pass.",
            PassCardLayoutConfig(
                card_width_mm=85.6,
                card_height_mm=54.0,
                front_bg_color="#ffffff",
                front_accent_color="#4338ca",
                back_bg_color="#f8fafc",
                back_accent_color="#312e81",
                header_title="AIR FORCE STATION SULUR — VETERAN / ESM PASS",
                header_subtitle="MI ROOM / CSD CANTEEN / ECHS ACCESS",
                back_terms=_DEFAULT_TERMS,
                fields=[
                    _p("photo", "Photograph", x_pct=4, y_pct=24, width_pct=23, height_pct=48),
                    _p(
                        "pass_number",
                        "Pass Number",
                        x_pct=30,
                        y_pct=24,
                        font_size_px=12,
                        font_weight="800",
                        color="#4338ca",
                    ),
                    _p(
                        "rank_or_title",
                        "Veteran Rank",
                        x_pct=30,
                        y_pct=35,
                        font_size_px=10,
                        font_weight="700",
                    ),
                    _p("full_name", "Name", x_pct=30, y_pct=45, font_size_px=12, font_weight="800"),
                    _p(
                        "service_or_emp_no",
                        "Service / ECHS No",
                        x_pct=30,
                        y_pct=55,
                        font_size_px=10,
                    ),
                    _p(
                        "purpose_or_place",
                        "Facility / Purpose",
                        x_pct=30,
                        y_pct=65,
                        font_size_px=10,
                    ),
                    _p(
                        "valid_window_text",
                        "Validity & 24H Window",
                        x_pct=4,
                        y_pct=81,
                        font_size_px=9,
                        font_weight="700",
                    ),
                    _p(
                        "qr_code",
                        "QR Seal",
                        x_pct=75,
                        y_pct=58,
                        width_pct=21,
                        height_pct=36,
                        show_label=False,
                    ),
                    _p(
                        "permitted_gates",
                        "Permitted Gates",
                        side="BACK",
                        x_pct=5,
                        y_pct=20,
                        font_size_px=10,
                    ),
                    _p(
                        "vehicle_reg_summary",
                        "Vehicle Details",
                        side="BACK",
                        x_pct=5,
                        y_pct=32,
                        font_size_px=10,
                    ),
                ],
            ),
        ),
        (
            "CASUAL_VISITOR_DEFAULT",
            "Casual / Service Visitor Temporary Slip",
            "CASUAL_VISITOR",
            "Same-day casual or service visitor pass with host details, RFID badge & 24H window.",
            PassCardLayoutConfig(
                card_width_mm=85.6,
                card_height_mm=54.0,
                front_bg_color="#ffffff",
                front_accent_color="#dc2626",
                back_bg_color="#fef2f2",
                back_accent_color="#991b1b",
                header_title="AIR FORCE STATION SULUR — VISITOR PASS",
                header_subtitle="ESCORTED TEMPORARY STATION ENTRY SLIP",
                back_terms=_DEFAULT_TERMS,
                fields=[
                    _p("photo", "Visitor Photo", x_pct=4, y_pct=24, width_pct=23, height_pct=48),
                    _p(
                        "pass_number",
                        "Pass Number",
                        x_pct=30,
                        y_pct=24,
                        font_size_px=12,
                        font_weight="800",
                        color="#dc2626",
                    ),
                    _p(
                        "full_name",
                        "Visitor Name",
                        x_pct=30,
                        y_pct=35,
                        font_size_px=12,
                        font_weight="800",
                    ),
                    _p(
                        "visit_kind",
                        "Visit Purpose",
                        x_pct=30,
                        y_pct=45,
                        font_size_px=10,
                        font_weight="700",
                    ),
                    _p("host_summary", "Sponsor / Host", x_pct=30, y_pct=55, font_size_px=10),
                    _p("place_of_visit", "Place of Visit", x_pct=30, y_pct=65, font_size_px=10),
                    _p(
                        "rfid_card_number",
                        "RFID Badge",
                        x_pct=4,
                        y_pct=76,
                        font_size_px=10,
                        font_weight="700",
                    ),
                    _p(
                        "valid_window_text",
                        "Time Window (24H)",
                        x_pct=4,
                        y_pct=87,
                        font_size_px=9,
                        font_weight="700",
                    ),
                    _p(
                        "phone_number", "Mobile No", side="BACK", x_pct=5, y_pct=20, font_size_px=10
                    ),
                    _p(
                        "permanent_address",
                        "Permanent Address",
                        side="BACK",
                        x_pct=5,
                        y_pct=32,
                        font_size_px=10,
                    ),
                    _p(
                        "vehicle_reg_summary",
                        "Vehicle Details",
                        side="BACK",
                        x_pct=5,
                        y_pct=46,
                        font_size_px=10,
                    ),
                ],
            ),
        ),
    ]


_BUILTIN_DEFAULT_MAP: dict[str, tuple[str, str | None, str, PassCardLayoutConfig]] = {
    key: (title, category, desc, config) for key, title, category, desc, config in _builtin_specs()
}


def _to_response(row: PassCardTemplate) -> PassCardTemplateResponse:
    raw_layout = dict(row.layout_json or {})
    if "card_width_mm" not in raw_layout:
        raw_layout["card_width_mm"] = row.card_width_mm
    if "card_height_mm" not in raw_layout:
        raw_layout["card_height_mm"] = row.card_height_mm
    if "front_bg_color" not in raw_layout:
        raw_layout["front_bg_color"] = row.background_color
    if "front_accent_color" not in raw_layout:
        raw_layout["front_accent_color"] = row.accent_color
    if row.front_bg_b64 is not None and not raw_layout.get("front_bg_image_b64"):
        raw_layout["front_bg_image_b64"] = row.front_bg_b64
    if row.back_bg_b64 is not None and not raw_layout.get("back_bg_image_b64"):
        raw_layout["back_bg_image_b64"] = row.back_bg_b64
    layout_config = PassCardLayoutConfig.model_validate(raw_layout)
    return PassCardTemplateResponse(
        id=row.id,
        template_key=row.template_key,
        title=row.name,
        target_category=row.target_category,
        description=row.description,
        is_builtin_default=bool(row.is_default),
        is_active=row.is_active,
        version_no=row.version_no,
        layout_config=layout_config,
        updated_by_service_no=row.updated_by_service_no,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


def _apply_layout_to_row(
    row: PassCardTemplate,
    *,
    layout_config: PassCardLayoutConfig,
    updated_by_service_no: str,
    now_utc: datetime,
) -> None:
    dumped = layout_config.model_dump(mode="json")
    row.card_width_mm = layout_config.card_width_mm
    row.card_height_mm = layout_config.card_height_mm
    row.accent_color = layout_config.front_accent_color
    row.background_color = layout_config.front_bg_color
    row.front_bg_b64 = layout_config.front_bg_image_b64
    row.back_bg_b64 = layout_config.back_bg_image_b64
    row.layout_json = dumped
    row.updated_by_service_no = updated_by_service_no
    row.updated_at = now_utc


class PassCardService:
    """Manages visual Pass Card Builder Studio templates and A4 print presets."""

    def __init__(self, *, audit_service: AuditService) -> None:
        self._audit_service = audit_service

    async def ensure_seeded_templates(self, session: AsyncSession) -> None:
        """Idempotently seed all 7 built-in category pass card templates."""
        existing_keys = set(
            (await session.execute(select(PassCardTemplate.template_key))).scalars().all()
        )
        now_utc = datetime.now(UTC)
        added = False
        for key, title, category, desc, config in _builtin_specs():
            if key in existing_keys:
                continue
            row = PassCardTemplate(
                template_key=key,
                name=title,
                target_category=category,
                description=desc,
                card_width_mm=config.card_width_mm,
                card_height_mm=config.card_height_mm,
                accent_color=config.front_accent_color,
                background_color=config.front_bg_color,
                front_bg_b64=config.front_bg_image_b64,
                back_bg_b64=config.back_bg_image_b64,
                layout_json=config.model_dump(mode="json"),
                is_default=True,
                is_active=True,
                version_no=1,
                updated_by_service_no="SYSTEM_SEED",
                created_at=now_utc,
                updated_at=now_utc,
            )
            session.add(row)
            added = True
        if added:
            await session.commit()

    async def list_templates(
        self,
        session: AsyncSession,
        *,
        include_inactive: bool = False,
    ) -> list[PassCardTemplateResponse]:
        """List all visual Pass Card Studio templates after ensuring defaults exist."""
        await self.ensure_seeded_templates(session)
        stmt = select(PassCardTemplate).order_by(
            PassCardTemplate.is_default.desc(),
            PassCardTemplate.template_key.asc(),
        )
        if not include_inactive:
            stmt = stmt.where(PassCardTemplate.is_active.is_(True))
        rows = (await session.execute(stmt)).scalars().all()
        return [_to_response(row) for row in rows]

    async def get_template(
        self,
        session: AsyncSession,
        template_key: str,
    ) -> PassCardTemplateResponse:
        """Fetch one Pass Card Studio template by key."""
        await self.ensure_seeded_templates(session)
        norm_key = template_key.strip().upper()
        row = (
            await session.execute(
                select(PassCardTemplate).where(PassCardTemplate.template_key == norm_key).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise PassCardNotFoundError(f"Pass card template {norm_key} not found")
        return _to_response(row)

    async def create_template(
        self,
        session: AsyncSession,
        *,
        payload: PassCardTemplateCreateRequest,
        principal: OperatorPrincipal,
    ) -> PassCardTemplateResponse:
        """Create a new custom visual Pass Card template (MASTER_ADMIN only)."""
        await self.ensure_seeded_templates(session)
        existing = (
            await session.execute(
                select(PassCardTemplate.id)
                .where(PassCardTemplate.template_key == payload.template_key)
                .limit(1)
            )
        ).scalar_one_or_none()
        if existing is not None:
            raise PassCardConflictError(f"Pass card template {payload.template_key} already exists")
        now_utc = datetime.now(UTC)
        row = PassCardTemplate(
            template_key=payload.template_key,
            name=payload.title,
            target_category=payload.target_category,
            description=payload.description,
            card_width_mm=payload.layout_config.card_width_mm,
            card_height_mm=payload.layout_config.card_height_mm,
            accent_color=payload.layout_config.front_accent_color,
            background_color=payload.layout_config.front_bg_color,
            front_bg_b64=payload.layout_config.front_bg_image_b64,
            back_bg_b64=payload.layout_config.back_bg_image_b64,
            layout_json=payload.layout_config.model_dump(mode="json"),
            is_default=False,
            is_active=True,
            version_no=1,
            updated_by_service_no=principal.service_no,
            created_at=now_utc,
            updated_at=now_utc,
        )
        session.add(row)
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="PASS_CARD_TEMPLATE_CREATED",
            target_type="pass_card_templates",
            target_id=row.template_key,
            after_state=scrub_value(
                {
                    "title": row.name,
                    "target_category": row.target_category,
                    "field_count": len(payload.layout_config.fields),
                }
            ),
        )
        await session.commit()
        return _to_response(row)

    async def update_template(
        self,
        session: AsyncSession,
        *,
        template_key: str,
        payload: PassCardTemplateUpdateRequest,
        principal: OperatorPrincipal,
    ) -> PassCardTemplateResponse:
        """Update layout, colors, background images, or fields on an existing pass card template."""
        await self.ensure_seeded_templates(session)
        norm_key = template_key.strip().upper()
        row = (
            await session.execute(
                select(PassCardTemplate).where(PassCardTemplate.template_key == norm_key).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise PassCardNotFoundError(f"Pass card template {norm_key} not found")

        now_utc = datetime.now(UTC)
        before_version = row.version_no
        if payload.title is not None:
            row.name = payload.title
        if "target_category" in payload.model_fields_set:
            row.target_category = payload.target_category
        if "description" in payload.model_fields_set:
            row.description = payload.description
        if payload.is_active is not None:
            row.is_active = payload.is_active
        if payload.layout_config is not None:
            _apply_layout_to_row(
                row,
                layout_config=payload.layout_config,
                updated_by_service_no=principal.service_no,
                now_utc=now_utc,
            )
        else:
            row.updated_by_service_no = principal.service_no
            row.updated_at = now_utc
        row.version_no = before_version + 1
        await session.flush()

        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="PASS_CARD_TEMPLATE_UPDATED",
            target_type="pass_card_templates",
            target_id=row.template_key,
            before_state={"version_no": before_version},
            after_state={
                "version_no": row.version_no,
                "title": row.name,
                "is_active": row.is_active,
            },
        )
        await session.commit()
        return _to_response(row)

    async def reset_builtin_template(
        self,
        session: AsyncSession,
        *,
        template_key: str,
        principal: OperatorPrincipal,
    ) -> PassCardTemplateResponse:
        """Restore a built-in Pass Card Studio template back to its default coordinates/colors."""
        await self.ensure_seeded_templates(session)
        norm_key = template_key.strip().upper()
        spec = _BUILTIN_DEFAULT_MAP.get(norm_key)
        if spec is None:
            raise PassCardNotFoundError(f"Built-in pass card template {norm_key} not found")

        row = (
            await session.execute(
                select(PassCardTemplate).where(PassCardTemplate.template_key == norm_key).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise PassCardNotFoundError(f"Pass card template {norm_key} not found")

        title, category, desc, default_cfg = spec
        now_utc = datetime.now(UTC)
        row.name = title
        row.target_category = category
        row.description = desc
        row.is_active = True
        _apply_layout_to_row(
            row,
            layout_config=default_cfg,
            updated_by_service_no=principal.service_no,
            now_utc=now_utc,
        )
        row.version_no += 1
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="PASS_CARD_TEMPLATE_RESET",
            target_type="pass_card_templates",
            target_id=row.template_key,
            after_state={"version_no": row.version_no},
        )
        await session.commit()
        return _to_response(row)

    async def delete_template(
        self,
        session: AsyncSession,
        *,
        template_key: str,
        principal: OperatorPrincipal,
    ) -> dict[str, Any]:
        """Delete a custom Pass Card Studio template (built-in defaults cannot be deleted)."""
        await self.ensure_seeded_templates(session)
        norm_key = template_key.strip().upper()
        row = (
            await session.execute(
                select(PassCardTemplate).where(PassCardTemplate.template_key == norm_key).limit(1)
            )
        ).scalar_one_or_none()
        if row is None:
            raise PassCardNotFoundError(f"Pass card template {norm_key} not found")
        if row.is_default or norm_key in _BUILTIN_DEFAULT_MAP:
            raise PassCardConflictError(
                f"Cannot delete built-in template {norm_key}; use reset instead"
            )
        await session.delete(row)
        await session.flush()
        await self._audit_service.record_event(
            session,
            actor_id=principal.id,
            actor_service_no=principal.service_no,
            actor_role=principal.role.value,
            action_type="PASS_CARD_TEMPLATE_DELETED",
            target_type="pass_card_templates",
            target_id=norm_key,
            after_state={"deleted": True},
        )
        await session.commit()
        return {"template_key": norm_key, "deleted": True}
