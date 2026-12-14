"""100% air-gapped OOXML (.xlsx) template generator, records exporter, and safe parser."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Mapping, Sequence
from datetime import UTC, date, datetime, time, timedelta
from typing import Any
from xml.parsers import expat
from xml.sax.saxutils import escape
from zoneinfo import ZoneInfo

from shared_contracts.enums import FormFieldInputType, FormTargetScope
from shared_contracts.schemas import (
    FormFieldConfig,
    FormTemplateResponse,
    IdentityDetailResponse,
    OperatorDetailResponse,
    VehicleDetailResponse,
    VisitorPassResponse,
)

_IST_TZ = ZoneInfo("Asia/Kolkata")
_MAX_XLSX_UPLOAD_BYTES = 5_242_880
_MAX_XML_MEMBER_BYTES = 10_485_760
_MAX_TOTAL_UNZIPPED_BYTES = 26_214_400
_EXCEL_EPOCH = date(1899, 12, 30)
_BUILTIN_DATE_FMT_IDS = frozenset({14, 15, 16, 17, 22})
_BUILTIN_TIME_FMT_IDS = frozenset({18, 19, 20, 21, 45, 46, 47})
_TEMPLATE_FORMATTED_ROWS = 25
_TEMPLATE_VALIDATION_MAX_ROW = 500


class ExcelFormatError(ValueError):
    """Raised when an uploaded .xlsx file is malformed, unsafe, or missing worksheet data."""


def _col_letter(col_idx_1based: int) -> str:
    """Convert 1-based column index into Excel column letters (1 -> A, 27 -> AA)."""
    if col_idx_1based < 1:
        raise ValueError("Column index must be >= 1")
    chars: list[str] = []
    num = col_idx_1based
    while num > 0:
        num, rem = divmod(num - 1, 26)
        chars.append(chr(65 + rem))
    return "".join(reversed(chars))


def _col_index_from_ref(cell_ref: str) -> int:
    """Parse column index (1-based) from an Excel cell reference like 'AB12'."""
    idx = 0
    for ch in cell_ref:
        if "A" <= ch <= "Z":
            idx = idx * 26 + (ord(ch) - 64)
        elif "a" <= ch <= "z":
            idx = idx * 26 + (ord(ch.upper()) - 64)
        else:
            break
    return idx if idx >= 1 else 1


def _row_num_from_ref(cell_ref: str) -> int | None:
    digits = "".join(ch for ch in cell_ref if ch.isdigit())
    return int(digits) if digits else None


def _ordered_excel_fields(template: FormTemplateResponse) -> list[FormFieldConfig]:
    """Return active visible fields ordered by section/field (excluding binary media)."""
    section_order = {
        sec.section_id: (sec.order, idx) for idx, sec in enumerate(template.schema_payload.sections)
    }
    visible = [
        fld
        for fld in template.schema_payload.fields
        if fld.is_visible
        and fld.field_type
        not in {FormFieldInputType.FILE_UPLOAD, FormFieldInputType.CAMERA_CAPTURE}
    ]
    visible.sort(
        key=lambda f: (
            section_order.get(f.section_id, (9999, 9999)),
            f.order,
            f.field_key,
        )
    )
    return visible


class _SharedStringTable:
    """Deduplicated ECMA-376 xl/sharedStrings.xml builder."""

    def __init__(self) -> None:
        self._index_by_text: dict[str, int] = {}
        self._items: list[str] = []
        self.total_refs = 0

    def intern(self, text: str) -> int:
        self.total_refs += 1
        existing = self._index_by_text.get(text)
        if existing is not None:
            return existing
        idx = len(self._items)
        self._items.append(text)
        self._index_by_text[text] = idx
        return idx

    def to_xml(self) -> str:
        items_xml: list[str] = []
        for item in self._items:
            safe = escape(item)
            preserve = ' xml:space="preserve"' if safe != safe.strip() else ""
            items_xml.append(f"<si><t{preserve}>{safe}</t></si>")
        return (
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<sst xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            f'count="{self.total_refs}" uniqueCount="{len(self._items)}">'
            f"{''.join(items_xml)}</sst>"
        )


def _xml_shared_cell(
    col: int,
    row: int,
    text: str,
    *,
    sst: _SharedStringTable,
    style: int = 0,
) -> str:
    ref = f"{_col_letter(col)}{row}"
    sst_idx = sst.intern(text)
    return f'<c r="{ref}" t="s" s="{style}"><v>{sst_idx}</v></c>'


def _xml_empty_styled_cell(col: int, row: int, *, style: int = 0) -> str:
    ref = f"{_col_letter(col)}{row}"
    return f'<c r="{ref}" s="{style}"/>'


def _xml_num_cell(col: int, row: int, value: int | float, *, style: int = 0) -> str:
    ref = f"{_col_letter(col)}{row}"
    return f'<c r="{ref}" t="n" s="{style}"><v>{value}</v></c>'


def _build_sheet_xml(
    rows: Sequence[Sequence[tuple[str | int | float | bool | None, int]]],
    *,
    sst: _SharedStringTable,
    col_widths: Sequence[int],
    freeze_header: bool = True,
    is_active_sheet: bool = False,
    validations: Sequence[tuple[int, str, str]] = (),
    empty_styled_rows: tuple[int, int, int] | None = None,
) -> str:
    max_cols = max(
        len(col_widths),
        max((len(r) for r in rows), default=1),
        1,
    )
    last_row_num = max(
        len(rows),
        empty_styled_rows[1] if empty_styled_rows is not None else 1,
        1,
    )
    last_col_letter = _col_letter(max_cols)
    selected_attr = ' tabSelected="1"' if is_active_sheet else ""

    lines: list[str] = [
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>',
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">',
        f'<dimension ref="A1:{last_col_letter}{last_row_num}"/>',
    ]
    if freeze_header:
        lines.append(
            f'<sheetViews><sheetView{selected_attr} workbookViewId="0">'
            '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
            "</sheetView></sheetViews>"
        )
    elif is_active_sheet:
        lines.append(f'<sheetViews><sheetView{selected_attr} workbookViewId="0"/></sheetViews>')

    lines.append('<sheetFormatPr defaultRowHeight="18"/>')

    if col_widths:
        lines.append("<cols>")
        for idx, width in enumerate(col_widths, start=1):
            w = max(14, min(56, width))
            lines.append(f'<col min="{idx}" max="{idx}" width="{w}" customWidth="1"/>')
        lines.append("</cols>")

    lines.append("<sheetData>")
    for r_idx, row in enumerate(rows, start=1):
        row_attrs = ' ht="24" customHeight="1"' if r_idx == 1 else ' ht="20" customHeight="1"'
        lines.append(f'<row r="{r_idx}"{row_attrs}>')
        for c_idx, (val, style) in enumerate(row, start=1):
            if val is None:
                if style != 0:
                    lines.append(_xml_empty_styled_cell(c_idx, r_idx, style=style))
                continue
            if isinstance(val, bool):
                lines.append(
                    _xml_shared_cell(
                        c_idx,
                        r_idx,
                        "TRUE" if val else "FALSE",
                        sst=sst,
                        style=style,
                    )
                )
            elif isinstance(val, (int, float)):
                lines.append(_xml_num_cell(c_idx, r_idx, val, style=style))
            else:
                lines.append(_xml_shared_cell(c_idx, r_idx, str(val), sst=sst, style=style))
        lines.append("</row>")

    if empty_styled_rows is not None:
        start_empty, end_empty, col_count = empty_styled_rows
        for r_idx in range(max(len(rows) + 1, start_empty), end_empty + 1):
            lines.append(f'<row r="{r_idx}" ht="19" customHeight="1">')
            for c_idx in range(1, col_count + 1):
                lines.append(_xml_empty_styled_cell(c_idx, r_idx, style=0))
            lines.append("</row>")

    lines.append("</sheetData>")

    if validations:
        lines.append(f'<dataValidations count="{len(validations)}">')
        for col_idx, formula, prompt_title in validations:
            col_l = _col_letter(col_idx)
            safe_formula = escape(formula)
            safe_title = escape(prompt_title[:32])
            lines.append(
                "".join(
                    (
                        '<dataValidation type="list" allowBlank="1" showDropDown="0" ',
                        'showInputMessage="1" showErrorMessage="0" errorStyle="information" ',
                        f'promptTitle="{safe_title}" ',
                        'prompt="Choose an option or enter value" ',
                        f'sqref="{col_l}2:{col_l}{_TEMPLATE_VALIDATION_MAX_ROW}">',
                        f"<formula1>{safe_formula}</formula1></dataValidation>",
                    )
                )
            )
        lines.append("</dataValidations>")

    lines.append("</worksheet>")
    return "".join(lines)


def _package_xlsx(
    sheets: Sequence[tuple[str, str, bool]],
    *,
    sst: _SharedStringTable,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, mode="w", compression=zipfile.ZIP_DEFLATED) as zf:
        content_overrides = "".join(
            f'<Override PartName="/xl/worksheets/sheet{idx}.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            for idx in range(1, len(sheets) + 1)
        )
        zf.writestr(
            "[Content_Types].xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
            '<Default Extension="rels" '
            'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
            '<Default Extension="xml" ContentType="application/xml"/>'
            '<Override PartName="/xl/workbook.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
            '<Override PartName="/xl/styles.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
            '<Override PartName="/xl/sharedStrings.xml" '
            'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sharedStrings+xml"/>'
            f"{content_overrides}"
            "</Types>",
        )
        zf.writestr(
            "_rels/.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/'
            'officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
            "</Relationships>",
        )
        zf.writestr(
            "xl/styles.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
            '<fonts count="3">'
            '<font><sz val="11"/><color rgb="FF0F172A"/><name val="Calibri"/></font>'
            '<font><b/><sz val="11"/><color rgb="FF0F172A"/><name val="Calibri"/></font>'
            '<font><i/><sz val="10"/><color rgb="FF1E293B"/><name val="Calibri"/></font>'
            "</fonts>"
            '<fills count="4">'
            '<fill><patternFill patternType="none"/></fill>'
            '<fill><patternFill patternType="gray125"/></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFDBEAFE"/></patternFill></fill>'
            '<fill><patternFill patternType="solid"><fgColor rgb="FFF1F5F9"/></patternFill></fill>'
            "</fills>"
            '<borders count="3">'
            "<border><left/><right/><top/><bottom/><diagonal/></border>"
            '<border><left style="thin"><color rgb="FFCBD5E1"/></left>'
            '<right style="thin"><color rgb="FFCBD5E1"/></right>'
            '<top style="thin"><color rgb="FFCBD5E1"/></top>'
            '<bottom style="thin"><color rgb="FFCBD5E1"/></bottom><diagonal/></border>'
            '<border><left style="thin"><color rgb="FF94A3B8"/></left>'
            '<right style="thin"><color rgb="FF94A3B8"/></right>'
            '<top style="thin"><color rgb="FF94A3B8"/></top>'
            '<bottom style="medium"><color rgb="FF1E3A5F"/></bottom><diagonal/></border>'
            "</borders>"
            '<cellStyleXfs count="1">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
            '<cellXfs count="3">'
            '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" '
            'applyFont="1" applyBorder="1"><alignment vertical="center"/></xf>'
            '<xf numFmtId="0" fontId="1" fillId="2" borderId="2" xfId="0" '
            'applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
            '<alignment vertical="center" wrapText="1"/></xf>'
            '<xf numFmtId="0" fontId="2" fillId="3" borderId="1" xfId="0" '
            'applyFont="1" applyFill="1" applyBorder="1"><alignment vertical="center"/></xf>'
            "</cellXfs>"
            '<cellStyles count="1">'
            '<cellStyle name="Normal" xfId="0" builtinId="0"/></cellStyles>'
            '<dxfs count="0"/>'
            '<tableStyles count="0" defaultTableStyle="TableStyleMedium2" '
            'defaultPivotStyle="PivotStyleLight16"/>'
            "</styleSheet>",
        )
        zf.writestr("xl/sharedStrings.xml", sst.to_xml())
        sheet_tags = "".join(
            f'<sheet name="{escape(name[:31])}" sheetId="{idx}" '
            f'{"state=\"hidden\" " if hidden else ""}r:id="rId{idx}"/>'
            for idx, (name, _, hidden) in enumerate(sheets, start=1)
        )
        zf.writestr(
            "xl/workbook.xml",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
            'xmlns:r="http://schemas.openxmlformats.org/officeDocument/relationships">'
            '<bookViews><workbookView xWindow="0" yWindow="0" '
            'windowWidth="24000" windowHeight="12000" activeTab="0"/></bookViews>'
            f"<sheets>{sheet_tags}</sheets>"
            "</workbook>",
        )
        styles_rel_id = len(sheets) + 1
        sst_rel_id = len(sheets) + 2
        rel_tags = (
            "".join(
                f'<Relationship Id="rId{idx}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                'relationships/worksheet" '
                f'Target="worksheets/sheet{idx}.xml"/>'
                for idx in range(1, len(sheets) + 1)
            )
            + (
                f'<Relationship Id="rId{styles_rel_id}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
                'Target="styles.xml"/>'
            )
            + (
                f'<Relationship Id="rId{sst_rel_id}" '
                'Type="http://schemas.openxmlformats.org/officeDocument/2006/'
                'relationships/sharedStrings" '
                'Target="sharedStrings.xml"/>'
            )
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
            '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
            f"{rel_tags}"
            "</Relationships>",
        )
        for idx, (_, sheet_xml, _) in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{idx}.xml", sheet_xml)
    return buf.getvalue()


_SAMPLE_DEFAULTS_BY_KEY: dict[str, str | int] = {
    "full_name": "SAMPLE FULL NAME",
    "visitor_full_name": "SAMPLE VISITOR NAME",
    "service_or_emp_no": "IAF-10001",
    "service_no": "OP-10001",
    "rank_or_title": "Sqn Ldr",
    "rank": "Sqn Ldr",
    "unit_or_org": "43 WING",
    "trade_or_branch": "Ops",
    "quarter_or_address": "Qtr 14-B",
    "quarter_no": "14-B",
    "phone": "9876543210",
    "visitor_phone": "9876543210",
    "locality_summary": "Sulur, Coimbatore",
    "host_quarter_or_unit": "Qtr 14-B",
    "purpose_of_visit": "Official Visit",
    "gov_id_type": "Station ID",
    "password": "ChangeMe!123",
    "owner_identity_id": "IAF-10001",
    "sponsor_identity_id": "IAF-10001",
    "host_identity_id": "IAF-10001",
    "plate_number": "TN37AF0001",
    "make_model": "Maruti Swift",
    "color": "White",
    "rc_number": "TN37AF0001",
    "dl_number": "TN37-202600001",
    "dl_holder_name": "SAMPLE DRIVER",
    "insurance_policy_no": "POL-2026-0001",
    "insurance_provider": "New India Assurance",
    "puc_number": "PUC-2026-0001",
    "granular_subzones": "COE,COM",
    "rfid_card_number": 101,
    "school_code": "KV-SULUR",
    "student_roll": "2026-001",
    "student_class_section": "Class 9-A",
}


def _prefilled_cell_for_field(
    fld: FormFieldConfig,
    *,
    today_ist: date,
) -> str | int | float | bool | None:
    ftype = fld.field_type
    if fld.default_value is not None:
        if ftype is FormFieldInputType.BOOLEAN:
            return "TRUE" if bool(fld.default_value) else "FALSE"
        if ftype is FormFieldInputType.DROPDOWN:
            match = next((o for o in fld.options if o.value == str(fld.default_value)), None)
            return match.label if match is not None else str(fld.default_value)
        return fld.default_value

    if ftype is FormFieldInputType.DROPDOWN and fld.options:
        return fld.options[0].label
    if ftype is FormFieldInputType.BOOLEAN:
        return "TRUE" if fld.field_key == "gov_id_verified_offline" else "FALSE"
    if ftype is FormFieldInputType.DATE:
        if fld.field_key in {"valid_from", "permit_valid_from"}:
            return today_ist.isoformat()
        return (today_ist + timedelta(days=365)).isoformat()
    if ftype is FormFieldInputType.TIME:
        if "from" in fld.field_key:
            return "00:00"
        if "until" in fld.field_key:
            return "23:59"
        return "09:00"
    if ftype is FormFieldInputType.DATETIME:
        return f"{today_ist.isoformat()}T09:00"
    if ftype is FormFieldInputType.NUMBER_INT:
        return int(fld.min_value) if fld.min_value is not None else 1
    if ftype is FormFieldInputType.NUMBER_DECIMAL:
        return round(float(fld.min_value), 2) if fld.min_value is not None else 10.0
    if ftype is FormFieldInputType.PHONE:
        return "9876543210"
    if fld.field_key in _SAMPLE_DEFAULTS_BY_KEY:
        return _SAMPLE_DEFAULTS_BY_KEY[fld.field_key]
    if ftype is FormFieldInputType.ALPHANUMERIC:
        return "SAMPLE-01"
    if ftype is FormFieldInputType.ALPHABETIC:
        return "Sample Entry"
    return "Sample Value"


def _dropdown_choices_for_field(fld: FormFieldConfig) -> list[str]:
    if fld.field_type is FormFieldInputType.BOOLEAN:
        return ["TRUE", "FALSE"]
    if fld.field_type is FormFieldInputType.DROPDOWN and fld.options:
        seen: set[str] = set()
        out: list[str] = []
        for opt in fld.options:
            lbl = opt.label.strip() or opt.value
            if lbl and lbl not in seen:
                seen.add(lbl)
                out.append(lbl)
        return out
    return []


def _format_hint_for_field(fld: FormFieldConfig) -> str:
    if fld.field_key in {
        "sponsor_identity_id",
        "owner_identity_id",
        "host_identity_id",
        "escort_identity_id",
        "parent_contractor_id",
    }:
        return "Service No, Pass Code (e.g. 28491-F), or Identity UUID"
    if fld.field_type is FormFieldInputType.DATE:
        return "YYYY-MM-DD (e.g. 2026-12-31)"
    if fld.field_type is FormFieldInputType.TIME:
        return "HH:MM (24-hr, e.g. 09:30)"
    if fld.field_type is FormFieldInputType.DATETIME:
        return "YYYY-MM-DDTHH:MM"
    if fld.field_type is FormFieldInputType.ALPHABETIC:
        return "Alphabetic letters & spaces only"
    if fld.field_type is FormFieldInputType.ALPHANUMERIC:
        return "Letters, numbers, - / _ . only"
    if fld.field_type is FormFieldInputType.NUMBER_INT:
        return "Whole integer"
    if fld.field_type is FormFieldInputType.NUMBER_DECIMAL:
        return "Numeric / decimal"
    if fld.field_type is FormFieldInputType.PHONE:
        return "7-15 digit phone number"
    if fld.field_type is FormFieldInputType.BOOLEAN:
        return "TRUE or FALSE"
    if fld.field_type is FormFieldInputType.DROPDOWN and fld.options:
        vals = ", ".join(f"{opt.label} ({opt.value})" for opt in fld.options)
        return f"Pick or enter: {vals}"
    return "Text"


def build_excel_template_bytes(template: FormTemplateResponse) -> bytes:
    """Generate a ready-to-fill .xlsx workbook with headers, prefilled defaults, and dropdowns."""
    fields = _ordered_excel_fields(template)
    sections_by_id = {s.section_id: s.title for s in template.schema_payload.sections}
    today_ist = datetime.now(UTC).astimezone(_IST_TZ).date()
    sst = _SharedStringTable()

    header_row: list[tuple[str | int | float | bool | None, int]] = [
        (f"{fld.label} *" if fld.is_required else fld.label, 1) for fld in fields
    ]
    prefill_row: list[tuple[str | int | float | bool | None, int]] = [
        (_prefilled_cell_for_field(fld, today_ist=today_ist), 2) for fld in fields
    ]

    col_widths: list[int] = []
    for fld, (hdr_label, _), (pre_val, _) in zip(fields, header_row, prefill_row, strict=True):
        w = max(len(str(hdr_label)) + 5, len(str(pre_val or "")) + 4, 20)
        if fld.field_type is FormFieldInputType.DROPDOWN:
            max_opt = max((len(o.label) for o in fld.options), default=16)
            w = max(w, min(max_opt + 5, 42))
        col_widths.append(w)

    option_columns: list[tuple[str, list[str]]] = []
    validations: list[tuple[int, str, str]] = []
    for col_idx, fld in enumerate(fields, start=1):
        choices = _dropdown_choices_for_field(fld)
        if not choices:
            continue
        opt_col_idx = len(option_columns) + 1
        option_columns.append((fld.label, choices))
        opt_col_l = _col_letter(opt_col_idx)
        end_opt_row = 1 + len(choices)
        formula = f"_Options!${opt_col_l}$2:${opt_col_l}${end_opt_row}"
        validations.append((col_idx, formula, fld.label))

    sheet1_xml = _build_sheet_xml(
        [header_row, prefill_row],
        sst=sst,
        col_widths=col_widths,
        freeze_header=True,
        is_active_sheet=True,
        validations=validations,
        empty_styled_rows=(3, _TEMPLATE_FORMATTED_ROWS, len(fields)),
    )

    guide_rows: list[list[tuple[str | int | float | bool | None, int]]] = [
        [
            ("Form Title", 1),
            ("Template Key", 1),
            ("Form Type", 1),
            ("Base Target", 1),
            ("Version", 1),
        ],
        [
            (template.title, 0),
            (template.template_key, 0),
            (template.form_type_label, 0),
            (template.base_target.value, 0),
            (template.version_no, 0),
        ],
        [
            (
                "How to fill Data_Entry: Row 1 has column headers (* = required). "
                "Row 2 is prefilled with sample defaults — edit or keep Row 2 and add "
                "new rows starting Row 3 using the in-cell dropdown arrows.",
                2,
            ),
        ],
        [
            ("Column", 1),
            ("Field Key", 1),
            ("Section", 1),
            ("Field Label", 1),
            ("Input Type", 1),
            ("Mandatory", 1),
            ("Format / Dropdown Choices", 1),
        ],
    ]
    for col_idx, fld in enumerate(fields, start=1):
        guide_rows.append(
            [
                (_col_letter(col_idx), 0),
                (fld.field_key, 0),
                (sections_by_id.get(fld.section_id, fld.section_id), 0),
                (fld.label, 0),
                (fld.field_type.value, 0),
                ("YES" if fld.is_required else "NO", 0),
                (_format_hint_for_field(fld), 0),
            ]
        )

    sheet2_xml = _build_sheet_xml(
        guide_rows,
        sst=sst,
        col_widths=[16, 26, 26, 28, 18, 14, 52],
        freeze_header=False,
    )

    max_opt_rows = max((len(vals) for _, vals in option_columns), default=0)
    opt_rows: list[list[tuple[str | int | float | bool | None, int]]] = []
    if option_columns:
        opt_rows.append([(hdr, 1) for hdr, _ in option_columns])
        for row_offset in range(max_opt_rows):
            opt_rows.append(
                [
                    (vals[row_offset] if row_offset < len(vals) else None, 0)
                    for _, vals in option_columns
                ]
            )
    else:
        opt_rows.append([("No dropdown options", 1)])
    sheet3_xml = _build_sheet_xml(
        opt_rows,
        sst=sst,
        col_widths=[max(18, min(36, len(hdr) + 4)) for hdr, _ in option_columns] or [22],
        freeze_header=True,
    )

    map_rows: list[list[tuple[str | int | float | bool | None, int]]] = [
        [("col_index", 1), ("field_key", 1), ("label", 1)]
    ]
    for col_idx, fld in enumerate(fields, start=1):
        map_rows.append([(col_idx, 0), (fld.field_key, 0), (fld.label, 0)])
    sheet4_xml = _build_sheet_xml(
        map_rows,
        sst=sst,
        col_widths=[14, 28, 30],
        freeze_header=True,
    )

    return _package_xlsx(
        [
            ("Data_Entry", sheet1_xml, False),
            ("Field_Guide", sheet2_xml, False),
            ("_Options", sheet3_xml, True),
            ("_FieldMap", sheet4_xml, True),
        ],
        sst=sst,
    )


def _extract_identity_row_value(rec: IdentityDetailResponse, field_key: str) -> Any:
    primary_sponsor = (
        rec.approval_lineage.active_sponsors[0] if rec.approval_lineage.active_sponsors else None
    )
    mapping: dict[str, Any] = {
        "category": rec.category.value,
        "full_name": rec.full_name,
        "service_or_emp_no": rec.service_or_emp_no,
        "rank_or_title": rec.rank_or_title,
        "unit_or_org": rec.unit_or_org,
        "trade_or_branch": rec.trade_or_branch,
        "residency_type": str(rec.residency_type),
        "quarter_or_address": rec.quarter_or_address,
        "phone": rec.phone,
        "father_name": rec.father_name,
        "gender": rec.gender,
        "id_card_number_masked": rec.id_card_number_masked,
        "date_of_birth": rec.date_of_birth.isoformat() if rec.date_of_birth else None,
        "height_cm": rec.height_cm,
        "eye_color": rec.eye_color,
        "hair_color": rec.hair_color,
        "visible_identification_mark": rec.visible_identification_mark,
        "work_type": rec.work_type,
        "work_place": rec.work_place,
        "purpose_or_place": rec.purpose_or_place,
        "valid_from": rec.valid_from.isoformat(),
        "valid_from_time": rec.valid_from_time,
        "valid_until": rec.valid_until.isoformat(),
        "valid_until_time": rec.valid_until_time,
        "rfid_card_no": rec.rfid_card_no,
        "gov_id_verified_offline": rec.gov_id_verified_offline,
        "gov_id_type": rec.gov_id_type,
        "pv_status": rec.pv_status.value,
        "pv_reference_no": rec.pv_reference_no,
        "pv_reference_date": rec.pv_reference_date.isoformat() if rec.pv_reference_date else None,
        "pv_valid_until": rec.pv_valid_until.isoformat() if rec.pv_valid_until else None,
        "is_govt_employee": rec.is_govt_employee,
        "sponsor_identity_id": (
            primary_sponsor.sponsor_display_pass_code
            if primary_sponsor is not None
            else rec.approval_lineage.sponsor_service_no
        ),
        "relationship_label": primary_sponsor.relationship_label if primary_sponsor else None,
        "quarter_no": primary_sponsor.quarter_no if primary_sponsor else None,
        "sponsor_type": primary_sponsor.sponsor_type.value if primary_sponsor else None,
    }
    if field_key in mapping:
        return mapping[field_key]
    raw_custom = rec.custom_metadata.get(field_key)
    if isinstance(raw_custom, Mapping) and "filename" in raw_custom:
        return str(raw_custom.get("filename"))
    return raw_custom


def _extract_vehicle_row_value(rec: VehicleDetailResponse, field_key: str) -> Any:
    exempt_set = set(rec.exempt_documents)
    mapping: dict[str, Any] = {
        "owner_identity_id": rec.owner_display_pass_code,
        "plate_number": rec.plate_number_normalized,
        "plate_format": rec.plate_format.value,
        "vehicle_category": rec.vehicle_category.value,
        "make_model": rec.make_model,
        "color": rec.color,
        "rfid_tag_uid": rec.rfid_tag_uid,
        "rc_number": rec.rc_number,
        "rc_expiry": rec.rc_expiry.isoformat() if rec.rc_expiry else None,
        "dl_number": rec.dl_number,
        "dl_holder_name": rec.dl_holder_name,
        "dl_expiry": rec.dl_expiry.isoformat() if rec.dl_expiry else None,
        "insurance_policy_no": rec.insurance_policy_no,
        "insurance_provider": rec.insurance_provider,
        "insurance_expiry": rec.insurance_expiry.isoformat() if rec.insurance_expiry else None,
        "puc_number": rec.puc_number,
        "puc_expiry": rec.puc_expiry.isoformat() if rec.puc_expiry else None,
        "exempt_puc": "PUC" in exempt_set,
        "exempt_insurance": "INSURANCE" in exempt_set,
        "permit_valid_from": rec.permit_valid_from.isoformat(),
        "permit_valid_from_time": rec.permit_valid_from_time,
        "permit_valid_until": rec.permit_valid_until.isoformat(),
        "permit_valid_until_time": rec.permit_valid_until_time,
    }
    if field_key in mapping:
        return mapping[field_key]
    return rec.custom_metadata.get(field_key)


def _extract_visitor_row_value(rec: VisitorPassResponse, field_key: str) -> Any:
    mapping: dict[str, Any] = {
        "visitor_full_name": rec.visitor_full_name,
        "visitor_phone": rec.visitor_phone,
        "locality_summary": rec.locality_summary,
        "visitor_gender": rec.visitor_gender,
        "permanent_address": rec.permanent_address,
        "id_card_number_masked": rec.id_card_number_masked,
        "visit_kind": rec.visit_kind,
        "place_of_visit": rec.place_of_visit,
        "rc_dl_verified": rec.rc_dl_verified,
        "nationality": rec.nationality,
        "remarks": rec.remarks,
        "assigned_zone": rec.assigned_zone.value,
        "granular_subzones": ",".join(rec.granular_subzones),
        "host_identity_id": rec.host_display_pass_code,
        "host_quarter_or_unit": rec.host_quarter_or_unit,
        "escort_identity_id": rec.escort_display_pass_code,
        "purpose_of_visit": rec.purpose_of_visit,
        "checked_in_gate_id": rec.checked_in_gate_id,
        "rfid_card_number": rec.rfid_card_number,
        "valid_from_time": rec.valid_from_time,
        "valid_until_time": rec.valid_until_time,
    }
    if field_key in mapping:
        return mapping[field_key]
    return rec.custom_metadata.get(field_key)


def _extract_operator_row_value(rec: OperatorDetailResponse, field_key: str) -> Any:
    mapping: dict[str, Any] = {
        "service_no": rec.service_no,
        "rank": rec.rank,
        "full_name": rec.full_name,
        "role": rec.role.value,
        "password": "[PROTECTED]",
        "can_approve_passes": rec.can_approve_passes,
        "enroll_on_frt": rec.device_pin is not None,
    }
    if field_key in mapping:
        return mapping[field_key]
    return rec.custom_metadata.get(field_key)


def build_records_export_bytes(
    template: FormTemplateResponse,
    records: Sequence[
        IdentityDetailResponse
        | VehicleDetailResponse
        | VisitorPassResponse
        | OperatorDetailResponse
    ],
) -> bytes:
    """Export existing records aligned with the form template's configured columns."""
    fields = _ordered_excel_fields(template)
    extra_cols = [("System Code", 1), ("Current Status", 1)]
    header_row: list[tuple[str | int | float | bool | None, int]] = [
        *extra_cols,
        *[(fld.label, 1) for fld in fields],
    ]
    rows: list[list[tuple[str | int | float | bool | None, int]]] = [header_row]

    for rec in records:
        if isinstance(rec, IdentityDetailResponse):
            row_prefix: list[tuple[str | int | float | bool | None, int]] = [
                (rec.display_pass_code, 0),
                (rec.status.value, 0),
            ]
            vals = [(_extract_identity_row_value(rec, fld.field_key), 0) for fld in fields]
        elif isinstance(rec, VehicleDetailResponse):
            row_prefix = [(rec.vehicle_pass_code, 0), (rec.status.value, 0)]
            vals = [(_extract_vehicle_row_value(rec, fld.field_key), 0) for fld in fields]
        elif isinstance(rec, VisitorPassResponse):
            row_prefix = [(rec.pass_number, 0), (rec.status.value, 0)]
            vals = [(_extract_visitor_row_value(rec, fld.field_key), 0) for fld in fields]
        else:
            row_prefix = [(rec.service_no, 0), ("ACTIVE" if rec.is_active else "INACTIVE", 0)]
            vals = [(_extract_operator_row_value(rec, fld.field_key), 0) for fld in fields]
        rows.append([*row_prefix, *vals])

    widths = [20, 16, *[max(len(fld.label) + 4, 18) for fld in fields]]
    sst = _SharedStringTable()
    sheet_xml = _build_sheet_xml(
        rows,
        sst=sst,
        col_widths=widths,
        freeze_header=True,
        is_active_sheet=True,
    )
    return _package_xlsx([("Records_Export", sheet_xml, False)], sst=sst)


def _run_safe_xml_parser(
    xml_bytes: bytes,
    *,
    on_start: Any,
    on_end: Any,
    on_char: Any,
) -> None:
    if len(xml_bytes) > _MAX_XML_MEMBER_BYTES:
        raise ExcelFormatError("Worksheet XML exceeds safe size limit")
    parser = expat.ParserCreate("UTF-8")

    def _reject_dtd(*_args: Any, **_kwargs: Any) -> None:
        raise ExcelFormatError("XML DTD/ENTITY declarations are forbidden")

    parser.StartDoctypeDeclHandler = _reject_dtd
    parser.EntityDeclHandler = _reject_dtd
    parser.UnparsedEntityDeclHandler = _reject_dtd
    parser.ExternalEntityRefHandler = lambda *_a: 0
    parser.StartElementHandler = on_start
    parser.EndElementHandler = on_end
    parser.CharacterDataHandler = on_char
    try:
        parser.Parse(xml_bytes, True)
    except expat.ExpatError as exc:
        raise ExcelFormatError(f"Invalid .xlsx XML payload: {exc}") from exc


def _parse_shared_strings(xml_bytes: bytes) -> list[str]:
    strings: list[str] = []
    in_si = False
    in_t = False
    buf: list[str] = []

    def _start(name: str, _attrs: dict[str, str]) -> None:
        nonlocal in_si, in_t
        local = name.split(":")[-1]
        if local == "si":
            in_si = True
            buf.clear()
        elif local == "t" and in_si:
            in_t = True

    def _end(name: str) -> None:
        nonlocal in_si, in_t
        local = name.split(":")[-1]
        if local == "t":
            in_t = False
        elif local == "si":
            strings.append("".join(buf))
            in_si = False

    def _char(data: str) -> None:
        if in_t:
            buf.append(data)

    _run_safe_xml_parser(xml_bytes, on_start=_start, on_end=_end, on_char=_char)
    return strings


def _parse_style_date_kinds(xml_bytes: bytes) -> list[str | None]:
    """Return list indexed by cell `s` style index: 'DATE', 'TIME', 'DATETIME', or None."""
    custom_fmts: dict[int, str] = {}
    xf_kinds: list[str | None] = []
    in_cell_xfs = False

    def _classify_fmt(fmt_id: int, fmt_code: str | None) -> str | None:
        if fmt_id in _BUILTIN_DATE_FMT_IDS:
            return "DATETIME" if fmt_id == 22 else "DATE"
        if fmt_id in _BUILTIN_TIME_FMT_IDS:
            return "TIME"
        if not fmt_code:
            return None
        lower = fmt_code.lower()
        has_date = any(tok in lower for tok in ("yyyy", "yy", "dd"))
        has_time = any(tok in lower for tok in ("hh", "ss"))
        if has_date and has_time:
            return "DATETIME"
        if has_date:
            return "DATE"
        if has_time:
            return "TIME"
        return None

    def _start(name: str, attrs: dict[str, str]) -> None:
        nonlocal in_cell_xfs
        local = name.split(":")[-1]
        if local == "numFmt":
            nid_raw = attrs.get("numFmtId")
            code = attrs.get("formatCode")
            if nid_raw and nid_raw.isdigit() and code is not None:
                custom_fmts[int(nid_raw)] = code
        elif local == "cellXfs":
            in_cell_xfs = True
        elif local == "xf" and in_cell_xfs:
            nid_raw = attrs.get("numFmtId", "0")
            nid = int(nid_raw) if nid_raw.isdigit() else 0
            xf_kinds.append(_classify_fmt(nid, custom_fmts.get(nid)))

    def _end(name: str) -> None:
        nonlocal in_cell_xfs
        if name.split(":")[-1] == "cellXfs":
            in_cell_xfs = False

    _run_safe_xml_parser(xml_bytes, on_start=_start, on_end=_end, on_char=lambda _d: None)
    return xf_kinds


def _parse_workbook_sheets(
    wb_bytes: bytes,
    rels_bytes: bytes,
) -> list[tuple[str, str]]:
    rels: dict[str, str] = {}

    def _rel_start(name: str, attrs: dict[str, str]) -> None:
        if name.split(":")[-1] == "Relationship":
            rid = attrs.get("Id")
            target = attrs.get("Target")
            if rid and target:
                clean = target.lstrip("/")
                if not clean.startswith("xl/"):
                    clean = f"xl/{clean}"
                rels[rid] = clean

    _run_safe_xml_parser(
        rels_bytes, on_start=_rel_start, on_end=lambda _n: None, on_char=lambda _d: None
    )

    sheets: list[tuple[str, str]] = []

    def _wb_start(name: str, attrs: dict[str, str]) -> None:
        if name.split(":")[-1] == "sheet":
            sname = attrs.get("name", "Sheet")
            rid = attrs.get("r:id") or next(
                (v for k, v in attrs.items() if k.endswith(":id")),
                "",
            )
            if rid in rels:
                sheets.append((sname, rels[rid]))

    _run_safe_xml_parser(
        wb_bytes, on_start=_wb_start, on_end=lambda _n: None, on_char=lambda _d: None
    )
    return sheets


def _convert_excel_serial(serial_str: str, date_kind: str | None) -> str:
    try:
        num = float(serial_str)
    except ValueError:
        return serial_str
    if date_kind == "DATE":
        whole_days = round(num)
        return (_EXCEL_EPOCH + timedelta(days=whole_days)).isoformat()
    if date_kind == "TIME":
        frac = num % 1.0
        total_secs = round(frac * 86400) % 86400
        hh, rem = divmod(total_secs, 3600)
        mm, _ = divmod(rem, 60)
        return f"{hh:02d}:{mm:02d}"
    if date_kind == "DATETIME":
        whole_days = int(num)
        frac = num - whole_days
        dt = datetime.combine(_EXCEL_EPOCH + timedelta(days=whole_days), time(0, 0)) + timedelta(
            seconds=round(frac * 86400)
        )
        return dt.strftime("%Y-%m-%dT%H:%M")
    if num.is_integer():
        return str(int(num))
    return str(num)


def _parse_worksheet_rows(
    sheet_bytes: bytes,
    *,
    shared_strings: Sequence[str],
    xf_date_kinds: Sequence[str | None],
) -> list[tuple[int, dict[int, str]]]:
    rows: list[tuple[int, dict[int, str]]] = []
    cur_row_num = 0
    cur_cells: dict[int, str] = {}
    cur_col = 1
    cur_type = ""
    cur_style = 0
    in_v = False
    in_is = False
    in_t = False
    text_buf: list[str] = []

    def _start(name: str, attrs: dict[str, str]) -> None:
        nonlocal cur_row_num, cur_cells, cur_col, cur_type, cur_style, in_v, in_is, in_t
        local = name.split(":")[-1]
        if local == "row":
            r_attr = attrs.get("r")
            cur_row_num = int(r_attr) if r_attr and r_attr.isdigit() else (cur_row_num + 1)
            cur_cells = {}
        elif local == "c":
            ref = attrs.get("r", "")
            cur_col = _col_index_from_ref(ref) if ref else (len(cur_cells) + 1)
            row_from_ref = _row_num_from_ref(ref)
            if row_from_ref is not None:
                cur_row_num = row_from_ref
            cur_type = attrs.get("t", "n")
            s_attr = attrs.get("s", "0")
            cur_style = int(s_attr) if s_attr.isdigit() else 0
            text_buf.clear()
        elif local == "v":
            in_v = True
            text_buf.clear()
        elif local == "is":
            in_is = True
            text_buf.clear()
        elif local == "t" and in_is:
            in_t = True

    def _end(name: str) -> None:
        nonlocal in_v, in_is, in_t
        local = name.split(":")[-1]
        if local == "v":
            in_v = False
        elif local == "t" and in_is:
            in_t = False
        elif local == "is":
            in_is = False
        elif local == "c":
            raw_val = "".join(text_buf)
            resolved = ""
            if cur_type == "s":
                if raw_val.isdigit() and int(raw_val) < len(shared_strings):
                    resolved = shared_strings[int(raw_val)]
            elif cur_type == "b":
                resolved = "TRUE" if raw_val.strip() in {"1", "true", "TRUE"} else "FALSE"
            elif cur_type in {"inlineStr", "str", "e"}:
                resolved = raw_val
            else:
                if raw_val.strip():
                    date_kind = xf_date_kinds[cur_style] if cur_style < len(xf_date_kinds) else None
                    resolved = _convert_excel_serial(raw_val.strip(), date_kind)
            if resolved != "":
                cur_cells[cur_col] = resolved
        elif local == "row":
            if cur_cells:
                rows.append((cur_row_num, cur_cells))

    def _char(data: str) -> None:
        if in_v or in_t:
            text_buf.append(data)

    _run_safe_xml_parser(sheet_bytes, on_start=_start, on_end=_end, on_char=_char)
    return rows


def parse_excel_rows_for_template(
    raw_bytes: bytes,
    *,
    template: FormTemplateResponse,
) -> list[tuple[int, dict[str, str]]]:
    """Parse an uploaded .xlsx file into (excel_row_number, {field_key: raw_cell_str}) pairs."""
    if len(raw_bytes) == 0 or len(raw_bytes) > _MAX_XLSX_UPLOAD_BYTES:
        raise ExcelFormatError("Uploaded .xlsx file must be between 1 byte and 5 MB")

    try:
        zf = zipfile.ZipFile(io.BytesIO(raw_bytes), mode="r")
    except zipfile.BadZipFile as exc:
        raise ExcelFormatError("Uploaded file is not a valid .xlsx Excel workbook") from exc

    with zf:
        total_unzipped = sum(info.file_size for info in zf.infolist())
        if total_unzipped > _MAX_TOTAL_UNZIPPED_BYTES:
            raise ExcelFormatError("Expanded .xlsx archive exceeds safe memory limit")
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names or "xl/_rels/workbook.xml.rels" not in names:
            raise ExcelFormatError("Workbook missing xl/workbook.xml or relationships")

        shared_strings = (
            _parse_shared_strings(zf.read("xl/sharedStrings.xml"))
            if "xl/sharedStrings.xml" in names
            else []
        )
        xf_date_kinds = (
            _parse_style_date_kinds(zf.read("xl/styles.xml")) if "xl/styles.xml" in names else []
        )
        sheets = _parse_workbook_sheets(
            zf.read("xl/workbook.xml"),
            zf.read("xl/_rels/workbook.xml.rels"),
        )
        if not sheets:
            raise ExcelFormatError("Workbook contains no worksheets")

        primary_path = sheets[0][1]
        if primary_path not in names:
            raise ExcelFormatError(f"Primary worksheet {primary_path!r} missing from archive")
        data_rows = _parse_worksheet_rows(
            zf.read(primary_path),
            shared_strings=shared_strings,
            xf_date_kinds=xf_date_kinds,
        )
        if not data_rows:
            raise ExcelFormatError("Uploaded worksheet is empty (no header or data rows)")

        col_to_key: dict[int, str] = {}
        field_map_path = next((path for sname, path in sheets if sname == "_FieldMap"), None)
        if field_map_path and field_map_path in names:
            map_rows = _parse_worksheet_rows(
                zf.read(field_map_path),
                shared_strings=shared_strings,
                xf_date_kinds=xf_date_kinds,
            )
            for rnum, cells in map_rows:
                if rnum == 1:
                    continue
                c_idx_str = cells.get(1, "")
                fkey = cells.get(2, "").strip()
                if c_idx_str.isdigit() and fkey:
                    col_to_key[int(c_idx_str)] = fkey

        header_row_num, header_cells = data_rows[0]
        label_to_key: dict[str, str] = {}
        for fld in template.schema_payload.fields:
            label_to_key[fld.field_key.lower()] = fld.field_key
            clean_lbl = fld.label.strip().lower()
            label_to_key[clean_lbl] = fld.field_key
            label_to_key[f"{clean_lbl} *"] = fld.field_key

        resolved_col_map: dict[int, str] = {}
        for col_idx, header_text in header_cells.items():
            norm_hdr = header_text.strip().lower()
            matched = label_to_key.get(norm_hdr) or label_to_key.get(norm_hdr.rstrip("*").strip())
            if matched is not None:
                resolved_col_map[col_idx] = matched
            elif col_idx in col_to_key:
                resolved_col_map[col_idx] = col_to_key[col_idx]

        if not resolved_col_map:
            raise ExcelFormatError(
                "Could not match any Excel column headers to this form template. "
                "Please download the latest Excel template for this form and try again."
            )

        fields_by_key = {f.field_key: f for f in template.schema_payload.fields}
        parsed_rows: list[tuple[int, dict[str, str]]] = []
        for row_num, cells in data_rows:
            if row_num <= header_row_num:
                continue
            row_dict: dict[str, str] = {}
            for col_idx, fkey in resolved_col_map.items():
                if col_idx in cells:
                    val = cells[col_idx].strip()
                    if val != "":
                        fld_cfg = fields_by_key.get(fkey)
                        if fld_cfg is not None:
                            val = resolve_dropdown_option_value(fld_cfg, val)
                        row_dict[fkey] = val
            if row_dict:
                parsed_rows.append((row_num, row_dict))
        return parsed_rows


def resolve_dropdown_option_value(fld: FormFieldConfig, raw_text: str) -> str:
    """Resolve either an option's stored value or human label (case-insensitive) to value."""
    text = raw_text.strip()
    if fld.field_type is not FormFieldInputType.DROPDOWN or not fld.options:
        return text
    lower = text.lower()
    for opt in fld.options:
        if opt.value.strip().lower() == lower:
            return opt.value
    for opt in fld.options:
        if opt.label.strip().lower() == lower:
            return opt.value
    return text


def coerce_excel_cell_value(fld: FormFieldConfig, raw_text: str) -> Any:
    """Convert raw Excel cell string into the strongly-typed field value expected by APIs."""
    text = raw_text.strip()
    ftype = fld.field_type
    if ftype is FormFieldInputType.BOOLEAN:
        lower = text.lower()
        if lower in {"true", "yes", "1", "y"}:
            return True
        if lower in {"false", "no", "0", "n"}:
            return False
        raise ValueError(f"{fld.label!r} expects TRUE/FALSE, got {raw_text!r}")
    if ftype is FormFieldInputType.NUMBER_INT:
        try:
            float_val = float(text)
            if not float_val.is_integer():
                raise ValueError
            return int(float_val)
        except ValueError as exc:
            raise ValueError(f"{fld.label!r} expects a whole integer, got {raw_text!r}") from exc
    if ftype is FormFieldInputType.NUMBER_DECIMAL:
        try:
            return float(text)
        except ValueError as exc:
            raise ValueError(f"{fld.label!r} expects a decimal number, got {raw_text!r}") from exc
    if ftype is FormFieldInputType.DROPDOWN:
        return resolve_dropdown_option_value(fld, text)
    return text


def get_excel_filename_prefix(target: FormTargetScope, template_key: str) -> str:
    """Return a clean download filename prefix for template/export workbooks."""
    safe_key = "".join(
        ch if ch.isalnum() or ch in {"-", "_"} else "_" for ch in template_key.lower()
    )
    return f"afs_sulur_{target.value.lower()}_{safe_key}"
