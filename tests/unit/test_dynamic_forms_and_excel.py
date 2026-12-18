"""Unit & API tests for Dynamic Form Builder Studio, encrypted fields, & Excel .xlsx I/O."""

from __future__ import annotations

import base64
import importlib.util
import io
import zipfile
from collections.abc import AsyncIterator, Callable
from datetime import date, timedelta
from pathlib import Path
from typing import Any
from uuid import UUID
from xml.sax.saxutils import escape

import httpx
import pytest
from alembic.migration import MigrationContext
from alembic.operations import Operations
from sqlalchemy import create_engine, inspect, select

import core_server.models  # noqa: F401
from core_server.config import Settings
from core_server.db import Base, InfraManager
from core_server.main import create_app
from core_server.models.adms_queue import DeviceCommandQueue
from core_server.models.device import DeviceRecord
from core_server.models.form_template import FormFieldAttachment
from core_server.models.operator import SystemOperator
from core_server.services.excel_service import (
    ExcelFormatError,
    coerce_excel_cell_value,
    parse_excel_rows_for_template,
)
from shared_contracts.enums import (
    DeviceOperationalMode,
    EnrollmentModule,
    FormFieldInputType,
    FormFieldSource,
    FormTargetScope,
    LaneType,
    ResidencyType,
    SecurityZone,
    StationCategory,
    SystemRole,
    VehicleCategory,
    VerificationMethod,
)
from shared_contracts.schemas import (
    APPROVER_ACTION_PASS,
    FormFieldConfig,
    FormFieldOption,
    FormSectionConfig,
    FormTemplateResponse,
)


@pytest.fixture
async def forms_env(
    tmp_path: Path,
    fast_password_hasher: Callable[[str], str],
) -> AsyncIterator[tuple[httpx.AsyncClient, InfraManager]]:
    """Boot Core Server with MASTER_ADMIN, PASS_AUTHORIZER, DATA_FEEDER, and Pass Gate desk."""
    db_path = tmp_path / "dynamic_forms.db"
    settings = Settings(
        APP_ENV="test",
        DATABASE_URL=f"sqlite+aiosqlite:///{db_path.as_posix()}",
    )
    infra = InfraManager(settings)
    async with infra.engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)

    async with infra.session_factory() as session:
        session.add_all(
            [
                SystemOperator(
                    service_no="CMD-ADMIN",
                    rank="Gp Capt",
                    full_name="STATION SUPER ADMIN",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=fast_password_hasher("CmdAdmin!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="AUTH-01",
                    rank="Sqn Ldr",
                    full_name="SQUADRON AUTHORIZER",
                    role=SystemRole.PASS_AUTHORIZER,
                    password_hash=fast_password_hasher("Authorizer!123"),
                    can_approve_passes=True,
                    is_active=True,
                ),
                SystemOperator(
                    service_no="CLERK-01",
                    rank="Sgt",
                    full_name="PASS CLERK ONE",
                    role=SystemRole.DATA_FEEDER,
                    password_hash=fast_password_hasher("Clerk!1234"),
                    can_approve_passes=False,
                    is_active=True,
                ),
            ]
        )
        session.add_all(
            [
                DeviceRecord(
                    serial_number="ESSL-SULUR-001",
                    mac_address="02:43:53:00:00:01",
                    display_name="Pass Gate Counter 1",
                    gate_id="PASS_SECTION",
                    lane_type=LaneType.PASS_COUNTER,
                    operational_mode=DeviceOperationalMode.PASS_GATE_ENROLL_IN,
                    is_enabled=True,
                ),
                DeviceRecord(
                    serial_number="ESSL-SULUR-003",
                    mac_address="02:43:53:00:00:03",
                    display_name="Main Gate Lane 1",
                    gate_id="G2_MAIN",
                    lane_type=LaneType.FOUR_WHEELER,
                    operational_mode=DeviceOperationalMode.BIDIRECTIONAL_GATE,
                    is_enabled=True,
                ),
            ]
        )
        await session.commit()

    app = create_app(settings=settings, infra=infra)
    transport = httpx.ASGITransport(app=app)
    try:
        async with httpx.AsyncClient(transport=transport, base_url="http://testserver") as client:
            yield (client, infra)
    finally:
        await infra.close()


async def _login(client: httpx.AsyncClient, service_no: str, secret: str) -> dict[str, str]:
    resp = await client.post(
        "/api/v1/auth/login",
        json={"service_no": service_no, "password": secret},
    )
    assert resp.status_code == 200
    return {"Authorization": f"Bearer {resp.json()['access_token']}"}


async def _mint_ticket(client: httpx.AsyncClient, headers: dict[str, str]) -> str:
    resp = await client.post(
        "/api/v1/auth/approver-tickets",
        headers=headers,
        json={
            "device_serial": "ESSL-SULUR-001",
            "verify_method": VerificationMethod.FACE.value,
            "action": APPROVER_ACTION_PASS,
        },
    )
    assert resp.status_code == 200
    return str(resp.json()["ticket"])


def _make_workbook_from_rows(
    headers: list[str],
    data_rows: list[dict[str, tuple[str, Any]]],
    *,
    include_shared_strings: bool = True,
) -> bytes:
    """Build a minimal OOXML .xlsx workbook supporting sharedStrings, booleans, & date serials."""
    shared_strings: list[str] = []
    ss_index: dict[str, int] = {}

    def _intern(text: str) -> int:
        if text not in ss_index:
            ss_index[text] = len(shared_strings)
            shared_strings.append(text)
        return ss_index[text]

    def _col_let(idx: int) -> str:
        chars: list[str] = []
        n = idx
        while n > 0:
            n, r = divmod(n - 1, 26)
            chars.append(chr(65 + r))
        return "".join(reversed(chars))

    xml_rows: list[str] = []
    hdr_cells: list[str] = []
    for c_idx, hdr in enumerate(headers, start=1):
        ref = f"{_col_let(c_idx)}1"
        if include_shared_strings:
            hdr_cells.append(f'<c r="{ref}" t="s"><v>{_intern(hdr)}</v></c>')
        else:
            hdr_cells.append(f'<c r="{ref}" t="inlineStr"><is><t>{escape(hdr)}</t></is></c>')
    xml_rows.append(f'<row r="1">{"".join(hdr_cells)}</row>')

    for r_idx, row_map in enumerate(data_rows, start=2):
        cells_xml: list[str] = []
        for c_idx, hdr in enumerate(headers, start=1):
            if hdr not in row_map:
                continue
            kind, val = row_map[hdr]
            ref = f"{_col_let(c_idx)}{r_idx}"
            if kind == "date_serial":
                cells_xml.append(f'<c r="{ref}" t="n" s="1"><v>{val}</v></c>')
            elif kind == "time_serial":
                cells_xml.append(f'<c r="{ref}" t="n" s="2"><v>{val}</v></c>')
            elif kind == "datetime_serial":
                cells_xml.append(f'<c r="{ref}" t="n" s="3"><v>{val}</v></c>')
            elif kind == "num":
                cells_xml.append(f'<c r="{ref}" t="n"><v>{val}</v></c>')
            elif kind == "bool":
                cells_xml.append(f'<c r="{ref}" t="b"><v>{"1" if val else "0"}</v></c>')
            elif include_shared_strings:
                cells_xml.append(f'<c r="{ref}" t="s"><v>{_intern(str(val))}</v></c>')
            else:
                cells_xml.append(
                    f'<c r="{ref}" t="inlineStr"><is><t>{escape(str(val))}</t></is></c>'
                )
        xml_rows.append(f'<row r="{r_idx}">{"".join(cells_xml)}</row>')

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/relationships">'
            '<sheets><sheet name="DataEntry" sheetId="1" r:id="rId1"/></sheets>'
            "</workbook>",
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/worksheet" Target="worksheets/sheet1.xml"/>'
            '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/'
            'relationships/styles" Target="styles.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<numFmts count="1">'
            '<numFmt numFmtId="164" formatCode="yyyy-mm-dd"/>'
            "</numFmts>"
            '<cellXfs count="4">'
            '<xf numFmtId="0"/>'
            '<xf numFmtId="14"/>'
            '<xf numFmtId="20"/>'
            '<xf numFmtId="22"/>'
            "</cellXfs>"
            "</styleSheet>",
        )
        if include_shared_strings:
            si_xml = "".join(f"<si><t>{escape(s)}</t></si>" for s in shared_strings)
            zf.writestr(
                "xl/sharedStrings.xml",
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f"{si_xml}</sst>",
            )
        zf.writestr(
            "xl/worksheets/sheet1.xml",
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            f"<sheetData>{''.join(xml_rows)}</sheetData>"
            "</worksheet>",
        )
    return buf.getvalue()


async def test_default_seeding_rbac_versioning_reset_and_custom_templates(
    forms_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify 8 auto-seeded templates, MASTER_ADMIN RBAC, cloning, versioning, & core locks."""
    client, _infra = forms_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    auth_hdrs = await _login(client, "AUTH-01", "Authorizer!123")
    clerk_hdrs = await _login(client, "CLERK-01", "Clerk!1234")

    # 1. Listing seeds all 8 FormTargetScope templates automatically
    r_list = await client.get("/api/v1/forms/templates", headers=clerk_hdrs)
    assert r_list.status_code == 200, r_list.text
    templates = r_list.json()
    assert len(templates) == len(FormTargetScope)
    keys = {t["template_key"] for t in templates}
    assert keys == {scope.value for scope in FormTargetScope}
    assert all(t["is_builtin_default"] is True and t["version_no"] == 1 for t in templates)

    # Filtered fetch & 404 check
    r_veh_only = await client.get(
        "/api/v1/forms/templates",
        headers=clerk_hdrs,
        params={"base_target": FormTargetScope.VEHICLE_ENROLLMENT.value, "active_only": True},
    )
    assert r_veh_only.status_code == 200
    assert len(r_veh_only.json()) == 1
    assert (
        await client.get("/api/v1/forms/templates/NO_SUCH_TEMPLATE", headers=clerk_hdrs)
    ).status_code == 404

    # 2. Non-MASTER_ADMIN blocked from template mutations & version history
    custom_create_body = {
        "template_key": "CUSTOM_VIP_PASS",
        "base_target": FormTargetScope.PASS_MASTER_PERSONNEL.value,
        "title": "VIP Aircrew Form",
        "form_type_label": "Pass Enrollment — VIP Flight Crew",
        "description": "Flight crew extra fields",
        "default_station_category": StationCategory.IAF_SERVING.value,
        "change_summary": "Create VIP crew template",
    }
    assert (
        await client.post("/api/v1/forms/templates", headers=auth_hdrs, json=custom_create_body)
    ).status_code == 403
    assert (
        await client.post("/api/v1/forms/templates", headers=clerk_hdrs, json=custom_create_body)
    ).status_code == 403
    assert (
        await client.put(
            "/api/v1/forms/templates/PASS_MASTER_PERSONNEL",
            headers=auth_hdrs,
            json={"title": "Unauthorized Rename", "change_summary": "nope"},
        )
    ).status_code == 403
    assert (
        await client.get(
            "/api/v1/forms/templates/PASS_MASTER_PERSONNEL/versions",
            headers=auth_hdrs,
        )
    ).status_code == 403

    # 3. MASTER_ADMIN clones & creates a custom pass template, duplicate -> 409
    r_create = await client.post(
        "/api/v1/forms/templates",
        headers=admin_hdrs,
        json=custom_create_body,
    )
    assert r_create.status_code == 201, r_create.text
    created_tpl = r_create.json()
    assert created_tpl["is_builtin_default"] is False
    assert created_tpl["template_key"] == "CUSTOM_VIP_PASS"
    assert (
        await client.post("/api/v1/forms/templates", headers=admin_hdrs, json=custom_create_body)
    ).status_code == 409

    # 4. Deleting built-in default template is forbidden (409), resetting works
    assert (
        await client.delete("/api/v1/forms/templates/PASS_MASTER_PERSONNEL", headers=admin_hdrs)
    ).status_code == 409

    # 5. Core-locked field guard rejects removing/hiding/unrequiring full_name or service_or_emp_no
    bad_schema = dict(created_tpl["schema_payload"])
    bad_fields = [dict(f) for f in bad_schema["fields"]]
    for f in bad_fields:
        if f["field_key"] == "service_or_emp_no":
            f["is_required"] = False
    r_bad_opt = await client.put(
        "/api/v1/forms/templates/CUSTOM_VIP_PASS",
        headers=admin_hdrs,
        json={
            "schema_payload": {"sections": bad_schema["sections"], "fields": bad_fields},
            "change_summary": "Attempt to relax core lock",
        },
    )
    assert r_bad_opt.status_code == 422

    # Removing core field completely -> 422
    no_full_name = [f for f in bad_fields if f["field_key"] != "full_name"]
    r_bad_rm = await client.put(
        "/api/v1/forms/templates/CUSTOM_VIP_PASS",
        headers=admin_hdrs,
        json={
            "schema_payload": {"sections": bad_schema["sections"], "fields": no_full_name},
            "change_summary": "Attempt to drop core full_name",
        },
    )
    assert r_bad_rm.status_code == 422

    # 6. Update built-in template + rearrange sections/fields + reset + delete custom
    r_upd = await client.put(
        "/api/v1/forms/templates/CUSTOM_VIP_PASS",
        headers=admin_hdrs,
        json={
            "title": "VIP Aircrew & Escort Pass",
            "change_summary": "Renamed VIP template",
        },
    )
    assert r_upd.status_code == 200
    assert r_upd.json()["version_no"] == 2

    r_vers = await client.get(
        "/api/v1/forms/templates/CUSTOM_VIP_PASS/versions",
        headers=admin_hdrs,
    )
    assert r_vers.status_code == 200
    assert [v["version_no"] for v in r_vers.json()] == [2, 1]

    r_reset = await client.post(
        "/api/v1/forms/templates/CUSTOM_VIP_PASS/reset",
        headers=admin_hdrs,
    )
    assert r_reset.status_code == 200
    assert r_reset.json()["version_no"] == 3

    r_del = await client.delete("/api/v1/forms/templates/CUSTOM_VIP_PASS", headers=admin_hdrs)
    assert r_del.status_code == 200
    assert r_del.json()["deleted"] is True
    assert (
        await client.get("/api/v1/forms/templates/CUSTOM_VIP_PASS", headers=admin_hdrs)
    ).status_code == 404


async def test_all_13_field_types_encrypted_attachments_and_submission_validation(
    forms_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Test customizing all 13 input types, hiding optional fields, DPDP-23, & encrypted media."""
    client, infra = forms_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    clerk_hdrs = await _login(client, "CLERK-01", "Clerk!1234")
    auth_hdrs = await _login(client, "AUTH-01", "Authorizer!123")

    base_tpl = (
        await client.get("/api/v1/forms/templates/PASS_MASTER_PERSONNEL", headers=admin_hdrs)
    ).json()
    sections = list(base_tpl["schema_payload"]["sections"])
    sections.append(
        {
            "section_id": "airfield_clearance",
            "title": "Airfield Safety & Medical Briefing",
            "description": "Custom Super Admin configured section",
            "order": 2,
        }
    )
    fields = list(base_tpl["schema_payload"]["fields"])
    # Hide non-locked optional field `rfid_card_no` and rename `phone` to mandatory `Mobile Phone`
    for f in fields:
        if f["field_key"] == "rfid_card_no":
            f["is_visible"] = False
        elif f["field_key"] == "phone":
            f["label"] = "Mobile Phone"
            f["is_required"] = True

    all_custom_defs: list[dict[str, Any]] = [
        {
            "field_key": "short_note",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Short Remarks",
            "field_type": FormFieldInputType.TEXT.value,
            "section_id": "airfield_clearance",
            "order": 0,
            "is_required": True,
            "is_visible": True,
            "max_length": 80,
        },
        {
            "field_key": "blood_alpha",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Medical Officer Name",
            "field_type": FormFieldInputType.ALPHABETIC.value,
            "section_id": "airfield_clearance",
            "order": 1,
            "is_required": True,
            "is_visible": True,
        },
        {
            "field_key": "clearance_code",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Clearance Badge Code",
            "field_type": FormFieldInputType.ALPHANUMERIC.value,
            "section_id": "airfield_clearance",
            "order": 2,
            "is_required": True,
            "is_visible": True,
            "regex_pattern": r"CLR-[0-9]{3}",
        },
        {
            "field_key": "escort_count",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Escort Slots",
            "field_type": FormFieldInputType.NUMBER_INT.value,
            "section_id": "airfield_clearance",
            "order": 3,
            "is_required": True,
            "is_visible": True,
            "min_value": 1,
            "max_value": 10,
        },
        {
            "field_key": "vision_score",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Vision Index",
            "field_type": FormFieldInputType.NUMBER_DECIMAL.value,
            "section_id": "airfield_clearance",
            "order": 4,
            "is_required": True,
            "is_visible": True,
            "min_value": 0.5,
            "max_value": 2.0,
        },
        {
            "field_key": "briefing_date",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Briefing Date",
            "field_type": FormFieldInputType.DATE.value,
            "section_id": "airfield_clearance",
            "order": 5,
            "is_required": True,
            "is_visible": True,
        },
        {
            "field_key": "reporting_time",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Reporting Time",
            "field_type": FormFieldInputType.TIME.value,
            "section_id": "airfield_clearance",
            "order": 6,
            "is_required": True,
            "is_visible": True,
        },
        {
            "field_key": "ramp_induction_at",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Ramp Induction Slot",
            "field_type": FormFieldInputType.DATETIME.value,
            "section_id": "airfield_clearance",
            "order": 7,
            "is_required": True,
            "is_visible": True,
        },
        {
            "field_key": "ice_phone",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Emergency Contact Phone",
            "field_type": FormFieldInputType.PHONE.value,
            "section_id": "airfield_clearance",
            "order": 8,
            "is_required": True,
            "is_visible": True,
        },
        {
            "field_key": "fod_briefed",
            "source": FormFieldSource.CUSTOM.value,
            "label": "FOD Briefed",
            "field_type": FormFieldInputType.BOOLEAN.value,
            "section_id": "airfield_clearance",
            "order": 9,
            "is_required": True,
            "is_visible": True,
        },
        {
            "field_key": "flight_line_zone",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Flight Line Zone",
            "field_type": FormFieldInputType.DROPDOWN.value,
            "section_id": "airfield_clearance",
            "order": 10,
            "is_required": True,
            "is_visible": True,
            "options": [
                {"value": "APRON_A", "label": "Apron A"},
                {"value": "HANGAR_B", "label": "Hangar B"},
            ],
        },
        {
            "field_key": "clearance_pdf",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Signed Safety Order (PDF)",
            "field_type": FormFieldInputType.FILE_UPLOAD.value,
            "section_id": "airfield_clearance",
            "order": 11,
            "is_required": True,
            "is_visible": True,
        },
        {
            "field_key": "doc_camera_photo",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Live Camera Scan",
            "field_type": FormFieldInputType.CAMERA_CAPTURE.value,
            "section_id": "airfield_clearance",
            "order": 12,
            "is_required": True,
            "is_visible": True,
        },
    ]
    fields.extend(all_custom_defs)

    r_pub = await client.put(
        "/api/v1/forms/templates/PASS_MASTER_PERSONNEL",
        headers=admin_hdrs,
        json={
            "schema_payload": {"sections": sections, "fields": fields},
            "change_summary": "Add Airfield Clearance section with all 13 input types",
        },
    )
    assert r_pub.status_code == 200, r_pub.text

    # Upload encrypted FILE_UPLOAD and CAMERA_CAPTURE attachments
    raw_pdf = b"%PDF-1.4 AFS Sulur Safety Clearance Order Binary Payload"
    raw_jpg = b"\xff\xd8\xff\xe0\x00\x10JFIF camera scan binary payload"
    r_att_pdf = await client.post(
        "/api/v1/forms/attachments",
        headers=clerk_hdrs,
        json={
            "target_scope": FormTargetScope.PASS_MASTER_PERSONNEL.value,
            "field_key": "clearance_pdf",
            "capture_source": "FILE_UPLOAD",
            "original_filename": "safety_order.pdf",
            "mime_type": "application/pdf",
            "content_b64": base64.b64encode(raw_pdf).decode("ascii"),
        },
    )
    assert r_att_pdf.status_code == 201, r_att_pdf.text
    att_pdf = r_att_pdf.json()

    r_att_cam = await client.post(
        "/api/v1/forms/attachments",
        headers=clerk_hdrs,
        json={
            "target_scope": FormTargetScope.PASS_MASTER_PERSONNEL.value,
            "field_key": "doc_camera_photo",
            "capture_source": "CAMERA_CAPTURE",
            "original_filename": "cam_scan.jpg",
            "mime_type": "image/jpeg",
            "content_b64": base64.b64encode(raw_jpg).decode("ascii"),
        },
    )
    assert r_att_cam.status_code == 201, r_att_cam.text
    att_cam = r_att_cam.json()

    # Verify DB ciphertext is encrypted and does NOT contain raw plaintext
    async with infra.session_factory() as session:
        stored_pdf = await session.scalar(
            select(FormFieldAttachment).where(FormFieldAttachment.id == UUID(att_pdf["id"]))
        )
        assert stored_pdf is not None
        assert base64.b64encode(raw_pdf).decode("ascii") not in stored_pdf.content_encrypted

    today = date.today()
    valid_meta: dict[str, Any] = {
        "short_note": "Night flying currency cleared",
        "blood_alpha": "Surg Cdr A Nair",
        "clearance_code": "CLR-402",
        "escort_count": 3,
        "vision_score": 1.25,
        "briefing_date": today.isoformat(),
        "reporting_time": "08:30",
        "ramp_induction_at": f"{today.isoformat()}T09:00",
        "ice_phone": "+91 9894012345",
        "fod_briefed": True,
        "flight_line_zone": "APRON_A",
        "clearance_pdf": {"attachment_id": att_pdf["id"]},
        "doc_camera_photo": att_cam["id"],
    }
    base_enroll = {
        "enrollment_module": EnrollmentModule.MASTER_PERSONNEL.value,
        "category": StationCategory.IAF_SERVING.value,
        "full_name": "WG CDR R K MENON",
        "service_or_emp_no": "IAF-44901",
        "residency_type": ResidencyType.INSIDE_QUARTER.value,
        "phone": "9894012345",
        "valid_from": today.isoformat(),
        "valid_until": (today + timedelta(days=365)).isoformat(),
        "gate_permissions": [
            {"gate_id": "G2_MAIN", "window_code": None, "is_allowed": True},
        ],
        "form_template_key": "PASS_MASTER_PERSONNEL",
        "custom_metadata": valid_meta,
    }

    # Typed rejection checks (DPDP-23, invalid alphabetic, wrong template target)
    t_bad1 = await _mint_ticket(client, auth_hdrs)
    r_dpdp = await client.post(
        "/api/v1/identities",
        headers={**auth_hdrs, "X-Approver-Biometric-Ticket": t_bad1},
        json={
            **base_enroll,
            "custom_metadata": {**valid_meta, "aadhaar_number": "123456789012"},
        },
    )
    assert r_dpdp.status_code == 422

    t_bad2 = await _mint_ticket(client, auth_hdrs)
    r_alpha = await client.post(
        "/api/v1/identities",
        headers={**auth_hdrs, "X-Approver-Biometric-Ticket": t_bad2},
        json={
            **base_enroll,
            "custom_metadata": {**valid_meta, "blood_alpha": "Dr 123 Bad"},
        },
    )
    assert r_alpha.status_code == 422

    t_bad3 = await _mint_ticket(client, auth_hdrs)
    r_mismatch = await client.post(
        "/api/v1/identities",
        headers={**auth_hdrs, "X-Approver-Biometric-Ticket": t_bad3},
        json={**base_enroll, "form_template_key": "VEHICLE_ENROLLMENT"},
    )
    assert r_mismatch.status_code == 422

    # Valid submission succeeds and binds encrypted attachments
    t_ok = await _mint_ticket(client, auth_hdrs)
    r_ok = await client.post(
        "/api/v1/identities",
        headers={**auth_hdrs, "X-Approver-Biometric-Ticket": t_ok},
        json=base_enroll,
    )
    assert r_ok.status_code == 201, r_ok.text
    created = r_ok.json()
    assert created["form_template_key"] == "PASS_MASTER_PERSONNEL"
    assert created["custom_metadata"]["clearance_pdf"]["attachment_id"] == att_pdf["id"]

    # Entity attachment listing & decrypted download match exact original bytes
    r_entity_atts = await client.get(
        f"/api/v1/forms/attachments/entity/{created['id']}",
        headers=clerk_hdrs,
    )
    assert r_entity_atts.status_code == 200
    assert len(r_entity_atts.json()) == 2

    r_dl_pdf = await client.get(
        f"/api/v1/forms/attachments/{att_pdf['id']}/content",
        headers=clerk_hdrs,
    )
    assert r_dl_pdf.status_code == 200
    assert r_dl_pdf.content == raw_pdf

    r_dl_cam = await client.get(
        f"/api/v1/forms/attachments/{att_cam['id']}/content",
        headers=clerk_hdrs,
    )
    assert r_dl_cam.status_code == 200
    assert r_dl_cam.content == raw_jpg

    # Tampering SHA-256 checksum on attachment fails integrity check cleanly with 422
    async with infra.session_factory() as session:
        tamper_row = await session.scalar(
            select(FormFieldAttachment).where(FormFieldAttachment.id == UUID(att_pdf["id"]))
        )
        assert tamper_row is not None
        tamper_row.payload_sha256 = "0" * 64
        await session.commit()
    assert (
        await client.get(
            f"/api/v1/forms/attachments/{att_pdf['id']}/content",
            headers=clerk_hdrs,
        )
    ).status_code == 422

    # Exercise remaining typed validation errors cleanly (422)
    invalid_meta_cases: list[dict[str, Any]] = [
        {"short_note": "x" * 120},
        {"clearance_code": "BAD@CODE!"},
        {"clearance_code": "WRONG-999"},
        {"escort_count": "not-an-int"},
        {"escort_count": 0},
        {"escort_count": 99},
        {"vision_score": "not-dec"},
        {"vision_score": 0.1},
        {"vision_score": 5.0},
        {"briefing_date": "not-a-date"},
        {"reporting_time": "25:99"},
        {"ramp_induction_at": "invalid-dt"},
        {"ice_phone": "123"},
        {"fod_briefed": "yes"},
        {"flight_line_zone": "BAD_ZONE"},
        {"clearance_pdf": "not-a-uuid"},
        {"clearance_pdf": "00000000-0000-0000-0000-000000000000"},
    ]
    for idx, patch_meta in enumerate(invalid_meta_cases):
        t_case = await _mint_ticket(client, auth_hdrs)
        merged = {**valid_meta, **patch_meta}
        r_case = await client.post(
            "/api/v1/identities",
            headers={**auth_hdrs, "X-Approver-Biometric-Ticket": t_case},
            json={
                **base_enroll,
                "service_or_emp_no": f"IAF-45{idx:03d}",
                "custom_metadata": merged,
            },
        )
        assert r_case.status_code == 422, f"Expected 422 for {patch_meta}, got {r_case.status_code}"

    # Verify Vehicle, Visitor, & Operator custom fields + template keys persist end-to-end
    r_veh_tpl = await client.get("/api/v1/forms/templates/VEHICLE_ENROLLMENT", headers=admin_hdrs)
    veh_schema = r_veh_tpl.json()["schema_payload"]
    veh_schema["fields"].append(
        {
            "field_key": "bay_slot_time",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Allocated Bay Time",
            "field_type": FormFieldInputType.TIME.value,
            "section_id": "vehicle_identity",
            "order": 9,
            "is_required": True,
            "is_visible": True,
        }
    )
    assert (
        await client.put(
            "/api/v1/forms/templates/VEHICLE_ENROLLMENT",
            headers=admin_hdrs,
            json={"schema_payload": veh_schema, "change_summary": "Add vehicle TIME custom field"},
        )
    ).status_code == 200
    t_veh = await _mint_ticket(client, auth_hdrs)
    r_veh_ok = await client.post(
        "/api/v1/vehicles",
        headers={**clerk_hdrs, "X-Approver-Biometric-Ticket": t_veh},
        json={
            "owner_identity_id": created["id"],
            "plate_number": "TN37AB1001",
            "vehicle_category": VehicleCategory.FOUR_WHEELER.value,
            "make_model": "Tata Safari",
            "color": "Black",
            "permit_valid_from": today.isoformat(),
            "permit_valid_until": (today + timedelta(days=365)).isoformat(),
            "form_template_key": "VEHICLE_ENROLLMENT",
            "custom_metadata": {"bay_slot_time": "08:45"},
        },
    )
    assert r_veh_ok.status_code == 201, r_veh_ok.text
    assert r_veh_ok.json()["form_template_key"] == "VEHICLE_ENROLLMENT"

    t_vis = await _mint_ticket(client, auth_hdrs)
    r_vis_ok = await client.post(
        "/api/v1/visitors/passes",
        headers={**clerk_hdrs, "X-Approver-Biometric-Ticket": t_vis},
        json={
            "visitor_full_name": "DR R NATARAJAN",
            "visitor_phone": "9842212345",
            "assigned_zone": SecurityZone.DOMESTIC_GREEN.value,
            "host_identity_id": created["id"],
            "host_quarter_or_unit": "43 WING HQ",
            "purpose_of_visit": "Station inspection",
            "checked_in_gate_id": "G2_MAIN",
            "form_template_key": "VISITOR_PASS",
            "custom_metadata": {"badge_note": "Cleared"},
        },
    )
    assert r_vis_ok.status_code == 201, r_vis_ok.text
    assert r_vis_ok.json()["form_template_key"] == "VISITOR_PASS"

    r_op_ok = await client.post(
        "/api/v1/operators",
        headers=admin_hdrs,
        json={
            "service_no": "CUSTOM-OP-1",
            "rank": "Sgt",
            "full_name": "P KUMAR",
            "role": SystemRole.DATA_FEEDER.value,
            "password": "CustomOp!123",
            "form_template_key": "OPERATOR_REGISTRATION",
            "custom_metadata": {"section_code": "PASS-A"},
        },
    )
    assert r_op_ok.status_code == 201, r_op_ok.text
    assert r_op_ok.json()["form_template_key"] == "OPERATOR_REGISTRATION"
    assert r_op_ok.json()["custom_metadata"]["section_code"] == "PASS-A"


async def test_excel_template_bulk_import_partial_errors_and_export_all_scopes(
    forms_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify Excel template download, bulk import (all 4 scopes), & export."""
    client, infra = forms_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    clerk_hdrs = await _login(client, "CLERK-01", "Clerk!1234")
    auth_hdrs = await _login(client, "AUTH-01", "Authorizer!123")

    # 1. Add custom ALPHABETIC, NUMBER_INT, DATE, DROPDOWN, BOOLEAN, and FILE_UPLOAD fields on Pass
    base_pass = (
        await client.get("/api/v1/forms/templates/PASS_MASTER_PERSONNEL", headers=admin_hdrs)
    ).json()
    pass_fields = [
        *base_pass["schema_payload"]["fields"],
        {
            "field_key": "blood_group_code",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Blood Group",
            "field_type": FormFieldInputType.DROPDOWN.value,
            "section_id": "identity_details",
            "order": 11,
            "is_required": True,
            "is_visible": True,
            "options": [
                {"value": "O_POS", "label": "O+"},
                {"value": "A_POS", "label": "A+"},
            ],
        },
        {
            "field_key": "medical_officer",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Medical Officer",
            "field_type": FormFieldInputType.ALPHABETIC.value,
            "section_id": "identity_details",
            "order": 12,
            "is_required": False,
            "is_visible": True,
        },
        {
            "field_key": "clearance_level",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Clearance Level",
            "field_type": FormFieldInputType.NUMBER_INT.value,
            "section_id": "identity_details",
            "order": 13,
            "is_required": False,
            "is_visible": True,
            "min_value": 1,
            "max_value": 5,
        },
        {
            "field_key": "hidden_photo_scan",
            "source": FormFieldSource.CUSTOM.value,
            "label": "Photo Scan",
            "field_type": FormFieldInputType.CAMERA_CAPTURE.value,
            "section_id": "verification_docs",
            "order": 4,
            "is_required": True,
            "is_visible": True,
        },
    ]
    r_upd_pass = await client.put(
        "/api/v1/forms/templates/PASS_MASTER_PERSONNEL",
        headers=admin_hdrs,
        json={
            "schema_payload": {
                "sections": base_pass["schema_payload"]["sections"],
                "fields": pass_fields,
            },
            "change_summary": "Add Excel-importable custom fields and binary scan field",
        },
    )
    assert r_upd_pass.status_code == 200
    pass_tpl = FormTemplateResponse.model_validate(r_upd_pass.json())

    # 2. Download prefilled .xlsx template & verify OOXML contents + dropdowns
    r_xlsx_tpl = await client.get(
        "/api/v1/forms/templates/PASS_MASTER_PERSONNEL/excel-template",
        headers=clerk_hdrs,
    )
    assert r_xlsx_tpl.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_xlsx_tpl.content), mode="r") as zf:
        assert "xl/sharedStrings.xml" in zf.namelist()
        sst_xml = zf.read("xl/sharedStrings.xml").decode("utf-8")
        sheet1_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        options_xml = zf.read("xl/worksheets/sheet3.xml").decode("utf-8")
        assert "Blood Group *" in sst_xml
        assert "Photo Scan" not in sst_xml
        assert "dataValidations" in sheet1_xml
        assert "_Options!" in sheet1_xml
        assert "O+" in sst_xml
        assert "O_POS" not in options_xml or "O+" in sst_xml
    prefilled_rows = parse_excel_rows_for_template(r_xlsx_tpl.content, template=pass_tpl)
    assert len(prefilled_rows) == 1
    assert prefilled_rows[0][0] == 2
    assert prefilled_rows[0][1]["blood_group_code"] in {"O_POS", "A_POS"}

    # 3. Bulk import PASS_MASTER_PERSONNEL with Excel serial date, 2 valid rows & 1 invalid row
    today = date.today()
    today_serial = (today - date(1899, 12, 30)).days
    until_serial = today_serial + 365
    pass_headers = [
        "Station Category *",
        "Full Legal Name *",
        "Service / Employee No *",
        "Contact Phone",
        "Valid From *",
        "Valid Until *",
        "Offline Govt / Service ID Visually Checked",
        "Blood Group *",
        "Medical Officer",
        "Clearance Level",
    ]
    pass_wb = _make_workbook_from_rows(
        pass_headers,
        [
            {
                "Station Category *": ("str", "IAF_SERVING"),
                "Full Legal Name *": ("str", "FLT LT ARJUN VERMA"),
                "Service / Employee No *": ("str", "IAF-90001"),
                "Contact Phone": ("str", "9876543210"),
                "Valid From *": ("date_serial", today_serial),
                "Valid Until *": ("date_serial", until_serial),
                "Offline Govt / Service ID Visually Checked": ("bool", True),
                "Blood Group *": ("str", "O_POS"),
                "Medical Officer": ("str", "Dr Priya"),
                "Clearance Level": ("num", 3),
            },
            {
                # Invalid row: non-alphabetic Medical Officer + empty Service No!
                "Station Category *": ("str", "IAF_SERVING"),
                "Full Legal Name *": ("str", "BAD ROW PERSON"),
                "Service / Employee No *": ("str", ""),
                "Valid From *": ("date_serial", today_serial),
                "Valid Until *": ("date_serial", until_serial),
                "Blood Group *": ("str", "O_POS"),
                "Medical Officer": ("str", "12345"),
            },
            {
                "Station Category *": ("str", "DEFENCE_CIVILIAN"),
                "Full Legal Name *": ("str", "R SUBRAMANIAN"),
                "Service / Employee No *": ("str", "CIV-90002"),
                "Valid From *": ("str", today.isoformat()),
                "Valid Until *": ("str", (today + timedelta(days=180)).isoformat()),
                "Blood Group *": ("str", "A_POS"),
                "Clearance Level": ("num", 2),
            },
        ],
    )
    r_imp_pass = await client.post(
        "/api/v1/forms/templates/PASS_MASTER_PERSONNEL/excel-import",
        headers=admin_hdrs,
        json={
            "filename": "pass_import.xlsx",
            "content_b64": base64.b64encode(pass_wb).decode("ascii"),
        },
    )
    assert r_imp_pass.status_code == 200, r_imp_pass.text
    imp_pass = r_imp_pass.json()
    assert imp_pass["total_rows"] == 3
    assert imp_pass["created_count"] == 2, str(imp_pass["rows"])
    assert imp_pass["error_count"] == 1, str(imp_pass["rows"])
    assert [r["status"] for r in imp_pass["rows"]] == ["CREATED", "ERROR", "CREATED"]
    sponsor_id = imp_pass["rows"][0]["entity_id"]

    # Verify ADMS sync queued for imported active pass holders (FRT deferred)
    async with infra.session_factory() as session:
        cmds = (await session.execute(select(DeviceCommandQueue))).scalars().all()
        assert len(cmds) >= 2

    # 4. Vehicle bulk import (referencing owner via Service No IAF-90001 + 1 bad plate row)
    veh_headers = [
        "Owner / Sponsor Identity *",
        "Registration Plate Number *",
        "Vehicle Category *",
        "Make & Model *",
        "Vehicle Color *",
        "Permit Valid From *",
        "Permit Valid Until *",
    ]
    veh_wb = _make_workbook_from_rows(
        veh_headers,
        [
            {
                "Owner / Sponsor Identity *": ("str", "IAF-90001"),
                "Registration Plate Number *": ("str", "TN37AF7788"),
                "Vehicle Category *": ("str", VehicleCategory.FOUR_WHEELER.value),
                "Make & Model *": ("str", "Maruti Brezza"),
                "Vehicle Color *": ("str", "White"),
                "Permit Valid From *": ("date_serial", today_serial),
                "Permit Valid Until *": ("date_serial", until_serial),
            },
            {
                "Owner / Sponsor Identity *": ("str", "UNKNOWN-ID"),
                "Registration Plate Number *": ("str", "BADPLATE"),
                "Vehicle Category *": ("str", VehicleCategory.TWO_WHEELER.value),
                "Make & Model *": ("str", "Honda Activa"),
                "Vehicle Color *": ("str", "Grey"),
                "Permit Valid From *": ("date_serial", today_serial),
                "Permit Valid Until *": ("date_serial", until_serial),
            },
        ],
    )
    r_imp_veh = await client.post(
        "/api/v1/forms/templates/VEHICLE_ENROLLMENT/excel-import",
        headers={
            **clerk_hdrs,
            "Content-Type": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        },
        content=veh_wb,
    )
    assert r_imp_veh.status_code == 200, r_imp_veh.text
    imp_veh = r_imp_veh.json()
    assert imp_veh["created_count"] == 1, imp_veh
    assert imp_veh["error_count"] == 1, imp_veh
    assert imp_veh["rows"][0]["identifier"] == "TN37AF7788"

    # 5. Visitor bulk import (seed RFID not strictly needed when card # is omitted -> Paper Slip)
    vis_headers = [
        "Visitor Full Name *",
        "Security Zone *",
        "Station Host Identity *",
        "Host Quarter / Unit *",
        "Purpose of Visit *",
        "Check-In Gate *",
    ]
    vis_wb = _make_workbook_from_rows(
        vis_headers,
        [
            {
                "Visitor Full Name *": ("str", "MR KUMARAN S"),
                "Security Zone *": ("str", SecurityZone.DOMESTIC_GREEN.value),
                "Station Host Identity *": ("str", str(sponsor_id)),
                "Host Quarter / Unit *": ("str", "Qtr 22-A"),
                "Purpose of Visit *": ("str", "Family visit"),
                "Check-In Gate *": ("str", "G2_MAIN"),
            },
            {
                "Visitor Full Name *": ("str", "ESCORT MISSING VISITOR"),
                "Security Zone *": ("str", SecurityZone.TECHNICAL_RED.value),
                "Station Host Identity *": ("str", "IAF-90001"),
                "Host Quarter / Unit *": ("str", "43 Wing Ops"),
                "Purpose of Visit *": ("str", "Radar check"),
                "Check-In Gate *": ("str", "G5_TECH"),
            },
        ],
    )
    r_imp_vis = await client.post(
        "/api/v1/forms/templates/VISITOR_PASS/excel-import",
        headers=clerk_hdrs,
        json={
            "filename": "visitor_import.xlsx",
            "content_b64": base64.b64encode(vis_wb).decode("ascii"),
        },
    )
    assert r_imp_vis.status_code == 200, r_imp_vis.text
    imp_vis = r_imp_vis.json()
    assert imp_vis["created_count"] == 1, imp_vis
    assert imp_vis["error_count"] == 1, imp_vis

    # 6. Operator bulk import (clerk blocked 403, MASTER_ADMIN succeeds & persists)
    op_headers = [
        "Service / User ID *",
        "Rank / Designation *",
        "Full Name *",
        "Station Access Role *",
        "Initial Login Password *",
        "Authorized to Approve Passes (Biometric Seal)",
        "Allocate Pass Desk FRT PIN",
    ]
    op_wb = _make_workbook_from_rows(
        op_headers,
        [
            {
                "Service / User ID *": ("str", "BULK-VERIFIER-1"),
                "Rank / Designation *": ("str", "Flt Lt"),
                "Full Name *": ("str", "A SHARMA"),
                "Station Access Role *": ("str", SystemRole.PASS_AUTHORIZER.value),
                "Initial Login Password *": ("str", "Verifier!999"),
                "Authorized to Approve Passes (Biometric Seal)": ("bool", True),
                "Allocate Pass Desk FRT PIN": ("bool", True),
            },
            {
                # Duplicate service_no CMD-ADMIN -> ERROR row
                "Service / User ID *": ("str", "CMD-ADMIN"),
                "Rank / Designation *": ("str", "Gp Capt"),
                "Full Name *": ("str", "DUP"),
                "Station Access Role *": ("str", SystemRole.MASTER_ADMIN.value),
                "Initial Login Password *": ("str", "DupPass!123"),
            },
        ],
    )
    assert (
        await client.post(
            "/api/v1/forms/templates/OPERATOR_REGISTRATION/excel-import",
            headers=clerk_hdrs,
            json={
                "filename": "operators_import.xlsx",
                "content_b64": base64.b64encode(op_wb).decode("ascii"),
            },
        )
    ).status_code == 403

    r_imp_op = await client.post(
        "/api/v1/forms/templates/OPERATOR_REGISTRATION/excel-import",
        headers=admin_hdrs,
        json={
            "filename": "operators_import.xlsx",
            "content_b64": base64.b64encode(op_wb).decode("ascii"),
        },
    )
    assert r_imp_op.status_code == 200, r_imp_op.text
    assert r_imp_op.json()["created_count"] == 1, r_imp_op.json()
    assert r_imp_op.json()["error_count"] == 1, r_imp_op.json()

    # 7. Export .xlsx across all 4 scopes (verify RBAC on OPERATOR_REGISTRATION & re-parseability)
    assert (
        await client.get(
            "/api/v1/forms/templates/OPERATOR_REGISTRATION/export.xlsx",
            headers=clerk_hdrs,
        )
    ).status_code == 403

    for key in (
        "PASS_MASTER_PERSONNEL",
        "VEHICLE_ENROLLMENT",
        "VISITOR_PASS",
        "OPERATOR_REGISTRATION",
    ):
        r_exp = await client.get(f"/api/v1/forms/templates/{key}/export.xlsx", headers=admin_hdrs)
        assert r_exp.status_code == 200
        assert len(r_exp.content) > 500
        tpl_obj = FormTemplateResponse.model_validate(
            (await client.get(f"/api/v1/forms/templates/{key}", headers=admin_hdrs)).json()
        )
        parsed_back = parse_excel_rows_for_template(r_exp.content, template=tpl_obj)
        assert len(parsed_back) >= 1

    # Confirm parsed_back for PASS_MASTER_PERSONNEL preserved custom field value!
    r_exp_pass = await client.get(
        "/api/v1/forms/templates/PASS_MASTER_PERSONNEL/export.xlsx",
        headers=admin_hdrs,
    )
    parsed_pass_rows = parse_excel_rows_for_template(r_exp_pass.content, template=pass_tpl)
    assert any(row[1].get("blood_group_code") == "O_POS" for row in parsed_pass_rows)

    # 8. Bulk import across Family Dependent, Domestic, Contractor, & School/Veteran scopes
    fam_wb = _make_workbook_from_rows(
        [
            "Linked Employee Sponsor *",
            "Relationship with Selected Employee *",
            "Full Legal Name *",
            "Valid From *",
            "Valid Until *",
        ],
        [
            {
                "Linked Employee Sponsor *": ("str", "IAF-90001"),
                "Relationship with Selected Employee *": ("str", "SPOUSE"),
                "Full Legal Name *": ("str", "MEERA VERMA"),
                "Valid From *": ("str", today.isoformat()),
                "Valid Until *": ("str", (today + timedelta(days=365)).isoformat()),
            }
        ],
    )
    r_imp_fam = await client.post(
        "/api/v1/forms/templates/PASS_DEPENDENT_FAMILY/excel-import",
        headers=admin_hdrs,
        json={"filename": "family.xlsx", "content_b64": base64.b64encode(fam_wb).decode("ascii")},
    )
    assert r_imp_fam.status_code == 200 and r_imp_fam.json()["created_count"] == 1

    dom_wb = _make_workbook_from_rows(
        [
            "Primary Sponsor *",
            "Full Legal Name *",
            "Valid From *",
            "Valid Until *",
        ],
        [
            {
                "Primary Sponsor *": ("str", "IAF-90001"),
                "Full Legal Name *": ("str", "LAKSHMI DEVI"),
                "Valid From *": ("str", today.isoformat()),
                "Valid Until *": ("str", (today + timedelta(days=180)).isoformat()),
            }
        ],
    )
    r_imp_dom = await client.post(
        "/api/v1/forms/templates/PASS_DOMESTIC_AND_GUEST/excel-import",
        headers=admin_hdrs,
        json={
            "filename": "domestic.xlsx",
            "content_b64": base64.b64encode(dom_wb).decode("ascii"),
        },
    )
    assert r_imp_dom.status_code == 200 and r_imp_dom.json()["created_count"] == 1

    ctr_wb = _make_workbook_from_rows(
        [
            "Station Category *",
            "Full Legal Name *",
            "Valid From *",
            "Valid Until *",
            "Firm / Organization Name",
        ],
        [
            {
                "Station Category *": ("str", StationCategory.MES_WORKER.value),
                "Full Legal Name *": ("str", "S KANNAN"),
                "Valid From *": ("str", today.isoformat()),
                "Valid Until *": ("str", (today + timedelta(days=120)).isoformat()),
                "Firm / Organization Name": ("str", "MES BUILDERS"),
            }
        ],
    )
    r_imp_ctr = await client.post(
        "/api/v1/forms/templates/PASS_CONTRACTOR_INSTITUTIONAL/excel-import",
        headers=admin_hdrs,
        json={
            "filename": "contractor.xlsx",
            "content_b64": base64.b64encode(ctr_wb).decode("ascii"),
        },
    )
    assert r_imp_ctr.status_code == 200 and r_imp_ctr.json()["created_count"] == 1

    sch_wb = _make_workbook_from_rows(
        [
            "Station Category *",
            "Full Legal Name *",
            "School Code",
            "Student Roll Number",
            "Dormant Student Profile (Guardian Pass Only)",
            "ECHS / PPO Card Number",
            "Valid From *",
            "Valid Until *",
        ],
        [
            {
                "Station Category *": ("str", StationCategory.SCHOOL_GUARDIAN_STUDENT.value),
                "Full Legal Name *": ("str", "AARAV SHARMA"),
                "School Code": ("str", "KVS-SULUR"),
                "Student Roll Number": ("str", "STD-804"),
                "Dormant Student Profile (Guardian Pass Only)": ("bool", True),
                "Valid From *": ("str", today.isoformat()),
                "Valid Until *": ("str", (today + timedelta(days=365)).isoformat()),
            },
            {
                "Station Category *": ("str", StationCategory.SCHOOL_GUARDIAN_STUDENT.value),
                "Full Legal Name *": ("str", "MEERA SHARMA"),
                "School Code": ("str", "KVS-SULUR"),
                "Student Roll Number": ("str", "STD-804"),
                "Dormant Student Profile (Guardian Pass Only)": ("bool", False),
                "Valid From *": ("str", today.isoformat()),
                "Valid Until *": ("str", (today + timedelta(days=365)).isoformat()),
            },
            {
                "Station Category *": ("str", StationCategory.EX_SERVICEMAN.value),
                "Full Legal Name *": ("str", "HAV RAMESH KUMAR"),
                "ECHS / PPO Card Number": ("str", "ECHS-SUL-9001"),
                "Valid From *": ("str", today.isoformat()),
                "Valid Until *": ("str", (today + timedelta(days=365)).isoformat()),
            },
        ],
    )
    r_imp_sch = await client.post(
        "/api/v1/forms/templates/PASS_SCHOOL_AND_VETERAN/excel-import",
        headers=admin_hdrs,
        json={"filename": "school.xlsx", "content_b64": base64.b64encode(sch_wb).decode("ascii")},
    )
    assert r_imp_sch.status_code == 200 and r_imp_sch.json()["created_count"] == 3

    # Also test Excel TIME & DATETIME serial decoding via _make_workbook_from_rows
    dt_tpl = FormTemplateResponse.model_validate(
        {
            "id": "00000000-0000-0000-0000-000000000002",
            "template_key": "PASS_MASTER_PERSONNEL",
            "base_target": FormTargetScope.PASS_MASTER_PERSONNEL.value,
            "is_builtin_default": True,
            "title": "Test Time Serial",
            "form_type_label": "Time Test",
            "description": None,
            "default_station_category": StationCategory.IAF_SERVING.value,
            "is_active": True,
            "version_no": 1,
            "schema_payload": {
                "sections": [FormSectionConfig(section_id="s1", title="Sec", order=0)],
                "fields": [
                    FormFieldConfig(
                        field_key="slot_t",
                        source=FormFieldSource.CUSTOM,
                        label="Slot Time",
                        field_type=FormFieldInputType.TIME,
                        section_id="s1",
                        order=0,
                    ),
                    FormFieldConfig(
                        field_key="slot_dt",
                        source=FormFieldSource.CUSTOM,
                        label="Slot DateTime",
                        field_type=FormFieldInputType.DATETIME,
                        section_id="s1",
                        order=1,
                    ),
                ],
            },
            "updated_by_service_no": "ADMIN",
            "created_at": "2026-12-01T00:00:00Z",
            "updated_at": "2026-12-01T00:00:00Z",
        }
    )
    serial_wb = _make_workbook_from_rows(
        ["Slot Time", "Slot DateTime"],
        [
            {
                "Slot Time": ("time_serial", 0.5),
                "Slot DateTime": ("datetime_serial", float(today_serial) + 0.375),
            }
        ],
    )
    parsed_serial = parse_excel_rows_for_template(serial_wb, template=dt_tpl)
    assert parsed_serial[0][1]["slot_t"] == "12:00"
    assert parsed_serial[0][1]["slot_dt"].endswith("T09:00")

    # Suppress unused variable warning for auth_hdrs
    assert "Authorization" in auth_hdrs


def test_excel_parser_security_bounds_and_cell_coercion() -> None:
    """Test DTD XML rejection, corrupt zip handling, & strongly-typed Excel coercion helpers."""
    dummy_tpl = FormTemplateResponse.model_validate(
        {
            "id": "00000000-0000-0000-0000-000000000001",
            "template_key": "VEHICLE_ENROLLMENT",
            "base_target": FormTargetScope.VEHICLE_ENROLLMENT.value,
            "is_builtin_default": True,
            "title": "Vehicles",
            "form_type_label": "Vehicle Form",
            "description": None,
            "default_station_category": None,
            "is_active": True,
            "version_no": 1,
            "schema_payload": {
                "sections": [FormSectionConfig(section_id="s1", title="Sec", order=0)],
                "fields": [
                    FormFieldConfig(
                        field_key="plate_number",
                        source=FormFieldSource.BUILTIN,
                        label="Plate",
                        field_type=FormFieldInputType.TEXT,
                        section_id="s1",
                        order=0,
                        is_required=True,
                        is_core_locked=True,
                    )
                ],
            },
            "updated_by_service_no": "ADMIN",
            "created_at": "2026-12-01T00:00:00Z",
            "updated_at": "2026-12-01T00:00:00Z",
        }
    )

    with pytest.raises(ExcelFormatError):
        parse_excel_rows_for_template(b"", template=dummy_tpl)

    with pytest.raises(ExcelFormatError):
        parse_excel_rows_for_template(b"not-a-zip-file", template=dummy_tpl)

    # XML DTD / XXE payload inside xl/workbook.xml must fail deterministically
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("xl/workbook.xml", '<?xml version="1.0"?><!DOCTYPE foo><workbook/>')
        zf.writestr("xl/_rels/workbook.xml.rels", "<Relationships/>")
    with pytest.raises(ExcelFormatError):
        parse_excel_rows_for_template(buf.getvalue(), template=dummy_tpl)

    # Coercion helpers
    int_fld = FormFieldConfig(
        field_key="cnt",
        source=FormFieldSource.CUSTOM,
        label="Count",
        field_type=FormFieldInputType.NUMBER_INT,
        section_id="s1",
        order=0,
    )
    dec_fld = FormFieldConfig(
        field_key="wt",
        source=FormFieldSource.CUSTOM,
        label="Weight",
        field_type=FormFieldInputType.NUMBER_DECIMAL,
        section_id="s1",
        order=1,
    )
    bool_fld = FormFieldConfig(
        field_key="ok",
        source=FormFieldSource.CUSTOM,
        label="OK",
        field_type=FormFieldInputType.BOOLEAN,
        section_id="s1",
        order=2,
        options=[FormFieldOption(value="Y", label="Y")],
    )
    assert coerce_excel_cell_value(int_fld, "4.0") == 4
    assert coerce_excel_cell_value(dec_fld, "12.5") == 12.5
    assert coerce_excel_cell_value(bool_fld, "yes") is True
    assert coerce_excel_cell_value(bool_fld, "0") is False
    with pytest.raises(ValueError):
        coerce_excel_cell_value(int_fld, "4.5")
    with pytest.raises(ValueError):
        coerce_excel_cell_value(bool_fld, "maybe")


def test_alembic_0014_dynamic_forms_upgrade_and_downgrade(tmp_path: Path) -> None:
    """Verify Alembic 0001..0014 upgrade and 0014 downgrade/re-upgrade on SQLite."""
    versions_dir = Path(__file__).resolve().parents[2] / "alembic" / "versions"
    filenames = (
        "0001_vault_devices_logs_audit.py",
        "0002_identities_hierarchy_and_permissions.py",
        "0003_lifecycle_reasons_and_qr_version.py",
        "0004_biometrics_visitors_rfid_ba.py",
        "0005_vehicles_documents_and_anpr_logs.py",
        "0006_adms_command_queue.py",
        "0007_security_watchdog_alerts.py",
        "0008_dynamic_policies_capabilities_and_rules.py",
        "0009_workstation_nodes_and_edge_sync.py",
        "0010_ha_backups_and_standby_telemetry.py",
        "0011_remap_g1_pass_section_verifier_and_docs.py",
        "0012_software_releases_and_rollouts.py",
        "0013_device_mac_onboarding_and_workstation_roles.py",
        "0014_dynamic_form_templates_and_attachments.py",
    )
    modules: list[Any] = []
    for idx, fname in enumerate(filenames, start=1):
        spec = importlib.util.spec_from_file_location(f"m{idx:04d}_forms", versions_dir / fname)
        assert spec is not None and spec.loader is not None
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        modules.append(mod)

    engine = create_engine(f"sqlite:///{(tmp_path / 'alembic_0014.db').as_posix()}")
    try:
        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                for mod in modules:
                    mod.upgrade()

        insp = inspect(engine)
        tables = set(insp.get_table_names())
        assert (
            set(Base.metadata.tables.keys())
            - {
                "pass_card_templates",
                "station_unit_catalog",
                "station_sponsor_type_catalog",
            }
        ).issubset(tables)
        assert {
            "dynamic_form_templates",
            "dynamic_form_template_versions",
            "form_field_attachments",
        }.issubset(tables)
        assert "form_template_key" in {c["name"] for c in insp.get_columns("identities")}
        assert "form_template_key" in {c["name"] for c in insp.get_columns("vehicles")}
        assert "form_template_key" in {c["name"] for c in insp.get_columns("visitor_passes")}
        assert "form_template_key" in {c["name"] for c in insp.get_columns("system_operators")}

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].downgrade()
        assert "dynamic_form_templates" not in set(inspect(engine).get_table_names())

        with engine.begin() as conn:
            ctx = MigrationContext.configure(conn)
            with Operations.context(ctx):
                modules[-1].upgrade()
        assert "form_field_attachments" in set(inspect(engine).get_table_names())
    finally:
        engine.dispose()


async def test_local_config_export_restore_and_long_excel_dropdown_import(
    forms_env: tuple[httpx.AsyncClient, InfraManager],
) -> None:
    """Verify local JSON backup/restore endpoints, >255 char Excel dropdowns & label import."""
    client, _infra = forms_env
    admin_hdrs = await _login(client, "CMD-ADMIN", "CmdAdmin!123")
    clerk_hdrs = await _login(client, "CLERK-01", "Clerk!1234")

    # 1. Create a template with a Text->Dropdown field carrying >250 chars of choices
    base_pass = (
        await client.get("/api/v1/forms/templates/PASS_MASTER_PERSONNEL", headers=admin_hdrs)
    ).json()
    long_options = [
        {"value": f"SQUADRON_{idx:02d}", "label": f"Flight Squadron Option {idx:02d}"}
        for idx in range(1, 26)
    ]
    assert sum(len(o["value"]) + 1 for o in long_options) > 250

    patched_fields = []
    for fld in base_pass["schema_payload"]["fields"]:
        if fld["field_key"] == "unit_or_org":
            fld = {
                **fld,
                "field_type": FormFieldInputType.DROPDOWN.value,
                "options": long_options,
                "default_value": "SQUADRON_01",
            }
        patched_fields.append(fld)

    r_create = await client.post(
        "/api/v1/forms/templates",
        headers=admin_hdrs,
        json={
            "template_key": "SQUADRON_AIRCREW_V2",
            "base_target": FormTargetScope.PASS_MASTER_PERSONNEL.value,
            "title": "Squadron Aircrew Special Pass",
            "form_type_label": "Squadron Custom Pass",
            "schema_payload": {
                "sections": base_pass["schema_payload"]["sections"],
                "fields": patched_fields,
            },
        },
    )
    assert r_create.status_code == 201, r_create.text

    # 2. Verify Excel template includes long dropdown via _Options sheet & non-blocking entry
    r_xlsx = await client.get(
        "/api/v1/forms/templates/SQUADRON_AIRCREW_V2/excel-template",
        headers=clerk_hdrs,
    )
    assert r_xlsx.status_code == 200
    with zipfile.ZipFile(io.BytesIO(r_xlsx.content), mode="r") as zf:
        sheet1_xml = zf.read("xl/worksheets/sheet1.xml").decode("utf-8")
        sst_xml = zf.read("xl/sharedStrings.xml").decode("utf-8")
        assert "_Options!" in sheet1_xml
        assert 'errorStyle="information"' in sheet1_xml
        assert "Flight Squadron Option 17" in sst_xml

    # 3. Verify bulk import accepts human dropdown labels like "IAF Serving Personnel"
    today = date.today()
    wb_labels = _make_workbook_from_rows(
        [
            "Station Category *",
            "Full Legal Name *",
            "Service / Employee No *",
            "Unit / Squadron / Organization",
            "Valid From *",
            "Valid Until *",
        ],
        [
            {
                "Station Category *": ("str", "IAF Serving Personnel"),
                "Full Legal Name *": ("str", "WG CDR KARTHIK"),
                "Service / Employee No *": ("str", "IAF-88401"),
                "Unit / Squadron / Organization": ("str", "Flight Squadron Option 12"),
                "Valid From *": ("str", today.isoformat()),
                "Valid Until *": ("str", (today + timedelta(days=90)).isoformat()),
            }
        ],
    )
    r_imp = await client.post(
        "/api/v1/forms/templates/SQUADRON_AIRCREW_V2/excel-import",
        headers=admin_hdrs,
        json={
            "filename": "label_import.xlsx",
            "content_b64": base64.b64encode(wb_labels).decode("ascii"),
        },
    )
    assert r_imp.status_code == 200, r_imp.text
    assert r_imp.json()["created_count"] == 1

    # 4. Clerk cannot export/restore config (MASTER_ADMIN only)
    r_clerk_exp = await client.get("/api/v1/forms/config-export", headers=clerk_hdrs)
    assert r_clerk_exp.status_code == 403

    # 5. Export full bundle as MASTER_ADMIN, delete custom template, then restore from JSON backup
    r_exp = await client.get("/api/v1/forms/config-export", headers=admin_hdrs)
    assert r_exp.status_code == 200
    bundle = r_exp.json()
    assert bundle["bundle_format"] == "AFS_SULUR_FORM_CONFIG_V1"
    exported_keys = {t["template_key"] for t in bundle["templates"]}
    assert "SQUADRON_AIRCREW_V2" in exported_keys

    r_del = await client.delete(
        "/api/v1/forms/templates/SQUADRON_AIRCREW_V2",
        headers=admin_hdrs,
    )
    assert r_del.status_code == 200

    r_rest = await client.post(
        "/api/v1/forms/config-restore",
        headers=admin_hdrs,
        json={
            "bundle_format": "AFS_SULUR_FORM_CONFIG_V1",
            "templates": [
                t for t in bundle["templates"] if t["template_key"] == "SQUADRON_AIRCREW_V2"
            ],
            "change_summary": "Restore squadron pass after cleanup",
        },
    )
    assert r_rest.status_code == 200, r_rest.text
    rest_data = r_rest.json()
    assert rest_data["restored_count"] == 1
    assert rest_data["created_count"] == 1
    assert "SQUADRON_AIRCREW_V2" in rest_data["restored_keys"]

    r_get_restored = await client.get(
        "/api/v1/forms/templates/SQUADRON_AIRCREW_V2",
        headers=admin_hdrs,
    )
    assert r_get_restored.status_code == 200
    assert r_get_restored.json()["title"] == "Squadron Aircrew Special Pass"
