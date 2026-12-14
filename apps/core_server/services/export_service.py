"""Air-gapped pure-Python PDF, DOCX, and XLSX tabular report exporter."""

from __future__ import annotations

import io
import zipfile
from collections.abc import Sequence
from datetime import datetime
from typing import Any
from xml.sax.saxutils import escape

from core_server.services.excel_service import _build_sheet_xml, _package_xlsx, _SharedStringTable


def _clean_cell(val: Any, *, max_len: int = 80) -> str:
    if val is None:
        return ""
    if isinstance(val, datetime):
        return val.isoformat(timespec="seconds")
    text = str(val).replace("\r", " ").replace("\n", " ").strip()
    if len(text) > max_len:
        return text[: max_len - 3] + "..."
    return text


def _pdf_escape(text: str) -> str:
    ascii_safe = text.encode("latin-1", errors="replace").decode("latin-1")
    return ascii_safe.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")


def _compute_col_widths(
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
    *,
    usable_pt: float,
) -> list[float]:
    col_count = max(1, len(headers))
    raw_weights: list[float] = []
    for idx in range(col_count):
        max_chars = len(headers[idx])
        for row in rows[:80]:
            if idx < len(row):
                max_chars = max(max_chars, min(32, len(_clean_cell(row[idx], max_len=32))))
        raw_weights.append(float(max(8, min(34, max_chars + 2))))
    total = sum(raw_weights) or 1.0
    return [usable_pt * (w / total) for w in raw_weights]


def _truncate_for_pt(text: str, width_pt: float, char_pt: float = 4.3) -> str:
    max_chars = max(4, int((width_pt - 6.0) / char_pt))
    if len(text) <= max_chars:
        return text
    return text[: max(1, max_chars - 3)] + "..."


def build_tabular_pdf_bytes(
    *,
    title: str,
    subtitle: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
) -> bytes:
    """Build a valid A4-landscape multi-page PDF 1.4 tabular report using built-in Helvetica."""
    page_w = 841.89
    page_h = 595.28
    margin_x = 28.0
    usable_w = page_w - 2 * margin_x
    col_widths = _compute_col_widths(headers, rows, usable_pt=usable_w)

    row_height = 16.0
    header_y = page_h - 74.0
    rows_per_page = max(12, int((header_y - 38.0) / row_height) - 1)
    chunks: list[Sequence[Sequence[Any]]] = [
        rows[i : i + rows_per_page] for i in range(0, len(rows), rows_per_page)
    ] or [[]]

    page_streams: list[bytes] = []
    total_pages = len(chunks)
    for page_idx, chunk in enumerate(chunks, start=1):
        cmds: list[str] = []
        # Header banner
        cmds.append("0.06 0.14 0.30 rg")
        cmds.append(f"{margin_x:.1f} {page_h - 46.0:.1f} {usable_w:.1f} 26.0 re f")
        cmds.append("1 1 1 rg BT /F2 11 Tf")
        safe_title = _pdf_escape(_clean_cell(title, max_len=100))
        cmds.append(f"{margin_x + 8:.1f} {page_h - 36.0:.1f} Td ({safe_title}) Tj ET")
        cmds.append("0.30 0.35 0.42 rg BT /F1 8 Tf")
        safe_sub = _pdf_escape(_clean_cell(subtitle, max_len=140))
        cmds.append(f"{margin_x:.1f} {page_h - 58.0:.1f} Td ({safe_sub}) Tj ET")

        # Table header background
        cmds.append("0.91 0.94 0.98 rg")
        cmds.append(f"{margin_x:.1f} {header_y - 4.0:.1f} {usable_w:.1f} {row_height:.1f} re f")
        cmds.append("0.08 0.12 0.20 rg")
        cursor_x = margin_x
        for h_idx, h_text in enumerate(headers):
            w_pt = col_widths[h_idx]
            label = _truncate_for_pt(_clean_cell(h_text, max_len=40), w_pt, char_pt=4.5)
            esc_label = _pdf_escape(label)
            cmds.append(
                f"BT /F2 7.5 Tf {cursor_x + 3:.1f} {header_y + 1.0:.1f} Td ({esc_label}) Tj ET"
            )
            cursor_x += w_pt

        # Rows
        cur_y = header_y - row_height
        for r_idx, row in enumerate(chunk):
            if r_idx % 2 == 1:
                cmds.append("0.97 0.98 0.99 rg")
                cmds.append(
                    f"{margin_x:.1f} {cur_y - 4.0:.1f} {usable_w:.1f} {row_height:.1f} re f"
                )
            cmds.append("0.12 0.16 0.22 rg")
            cursor_x = margin_x
            for c_idx in range(len(headers)):
                w_pt = col_widths[c_idx]
                raw_val = row[c_idx] if c_idx < len(row) else ""
                cell = _truncate_for_pt(_clean_cell(raw_val, max_len=64), w_pt, char_pt=4.1)
                esc_cell = _pdf_escape(cell)
                cmds.append(
                    f"BT /F1 7.2 Tf {cursor_x + 3:.1f} {cur_y + 1.0:.1f} Td ({esc_cell}) Tj ET"
                )
                cursor_x += w_pt
            cmds.append("0.85 0.88 0.92 RG 0.4 w")
            line_y = f"{cur_y - 4.0:.1f}"
            cmds.append(f"{margin_x:.1f} {line_y} m {margin_x + usable_w:.1f} {line_y} l S")
            cur_y -= row_height

        # Footer page number
        cmds.append("0.45 0.50 0.58 rg BT /F1 7.5 Tf")
        footer = (
            f"AFS Sulur Access Control — Page {page_idx} of {total_pages} — Total Rows: {len(rows)}"
        )
        cmds.append(f"{margin_x:.1f} 18.0 Td ({_pdf_escape(footer)}) Tj ET")
        page_streams.append("\n".join(cmds).encode("latin-1", errors="replace"))

    # Assemble PDF objects
    objects: list[bytes] = []
    # 1: Catalog, 2: Pages, 3: F1 Helvetica, 4: F2 Helvetica-Bold
    font1_id = 3
    font2_id = 4
    first_page_obj = 5
    page_ids = [first_page_obj + idx * 2 for idx in range(len(page_streams))]

    objects.append(b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n")
    kids = " ".join(f"{pid} 0 R" for pid in page_ids)
    objects.append(
        f"2 0 obj\n<< /Type /Pages /Kids [{kids}] /Count {len(page_ids)} >>\nendobj\n".encode(
            "ascii"
        )
    )
    objects.append(b"3 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n")
    objects.append(
        b"4 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica-Bold >>\nendobj\n"
    )

    for idx, stream_bytes in enumerate(page_streams):
        p_id = page_ids[idx]
        c_id = p_id + 1
        objects.append(
            (
                f"{p_id} 0 obj\n<< /Type /Page /Parent 2 0 R "
                f"/MediaBox [0 0 {page_w:.2f} {page_h:.2f}] "
                f"/Resources << /Font << /F1 {font1_id} 0 R /F2 {font2_id} 0 R >> >> "
                f"/Contents {c_id} 0 R >>\nendobj\n"
            ).encode("ascii")
        )
        objects.append(
            f"{c_id} 0 obj\n<< /Length {len(stream_bytes)} >>\nstream\n".encode("ascii")
            + stream_bytes
            + b"\nendstream\nendobj\n"
        )

    out = io.BytesIO()
    out.write(b"%PDF-1.4\n%\xe2\xe3\xcf\xd3\n")
    offsets: list[int] = []
    for obj in objects:
        offsets.append(out.tell())
        out.write(obj)
    xref_pos = out.tell()
    out.write(f"xref\n0 {len(objects) + 1}\n".encode("ascii"))
    out.write(b"0000000000 65535 f \n")
    for off in offsets:
        out.write(f"{off:010d} 00000 n \n".encode("ascii"))
    out.write(
        (
            f"trailer\n<< /Size {len(objects) + 1} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n"
        ).encode("ascii")
    )
    return out.getvalue()


def build_tabular_docx_bytes(
    *,
    title: str,
    subtitle: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
) -> bytes:
    """Build a valid OOXML .docx landscape tabular report with zero external libraries."""
    content_types_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" '
        'ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/word/document.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.wordprocessingml.document.main+xml"/>'
        "</Types>"
    )
    rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="word/document.xml"/>'
        "</Relationships>"
    )
    doc_rels_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships"/>'
    )

    def _cell_xml(
        text: str, *, bold: bool = False, fill: str | None = None, color: str = "0F172A"
    ) -> str:
        shd = f'<w:shd w:val="clear" w:color="auto" w:fill="{fill}"/>' if fill else ""
        b_tag = "<w:b/>" if bold else ""
        return (
            f"<w:tc><w:tcPr>{shd}"
            '<w:tcMar><w:top w:w="70" w:type="dxa"/><w:bottom w:w="70" w:type="dxa"/>'
            '<w:left w:w="90" w:type="dxa"/><w:right w:w="90" w:type="dxa"/></w:tcMar>'
            f'</w:tcPr><w:p><w:r><w:rPr>{b_tag}<w:color w:val="{color}"/>'
            '<w:sz w:val="18"/></w:rPr>'
            f"<w:t>{escape(text)}</w:t></w:r></w:p></w:tc>"
        )

    header_cells = "".join(
        _cell_xml(_clean_cell(h, max_len=60), bold=True, fill="1E3A8A", color="FFFFFF")
        for h in headers
    )
    tbl_rows = [f"<w:tr><w:trPr><w:tblHeader/></w:trPr>{header_cells}</w:tr>"]
    for idx, row in enumerate(rows):
        fill = "F8FAFC" if idx % 2 == 1 else None
        cells = "".join(
            _cell_xml(_clean_cell(row[c] if c < len(row) else "", max_len=140), fill=fill)
            for c in range(len(headers))
        )
        tbl_rows.append(f"<w:tr>{cells}</w:tr>")

    doc_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main">'
        "<w:body>"
        '<w:p><w:r><w:rPr><w:b/><w:sz w:val="28"/><w:color w:val="0F172A"/></w:rPr>'
        f"<w:t>{escape(_clean_cell(title, max_len=160))}</w:t></w:r></w:p>"
        '<w:p><w:r><w:rPr><w:sz w:val="18"/><w:color w:val="475569"/></w:rPr>'
        f"<w:t>{escape(_clean_cell(subtitle, max_len=200))}</w:t></w:r></w:p>"
        "<w:tbl>"
        '<w:tblPr><w:tblW w:w="5000" w:type="pct"/>'
        "<w:tblBorders>"
        '<w:top w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:left w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:bottom w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:right w:val="single" w:sz="4" w:space="0" w:color="CBD5E1"/>'
        '<w:insideH w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        '<w:insideV w:val="single" w:sz="4" w:space="0" w:color="E2E8F0"/>'
        "</w:tblBorders></w:tblPr>" + "".join(tbl_rows) + "</w:tbl>"
        '<w:sectPr><w:pgSz w:w="16838" w:h="11906" w:orient="landscape"/>'
        '<w:pgMar w:top="720" w:right="720" w:bottom="720" w:left="720"/></w:sectPr>'
        "</w:body></w:document>"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types_xml)
        zf.writestr("_rels/.rels", rels_xml)
        zf.writestr("word/_rels/document.xml.rels", doc_rels_xml)
        zf.writestr("word/document.xml", doc_xml)
    return buf.getvalue()


def build_tabular_xlsx_bytes(
    *,
    sheet_name: str,
    headers: Sequence[str],
    rows: Sequence[Sequence[Any]],
) -> bytes:
    """Build an OOXML .xlsx worksheet from arbitrary table headers and rows."""
    sst = _SharedStringTable()
    grid: list[list[tuple[str | int | float | bool | None, int]]] = [
        [(str(h), 1) for h in headers],
        *[
            [(row[idx] if idx < len(row) else None, 0) for idx in range(len(headers))]
            for row in rows
        ],
    ]
    widths = [max(14, min(42, len(str(h)) + 6)) for h in headers]
    xml_data = _build_sheet_xml(
        grid,
        sst=sst,
        col_widths=widths,
        freeze_header=True,
        is_active_sheet=True,
    )
    safe_sheet = (
        "".join(ch if ch.isalnum() or ch == "_" else "_" for ch in sheet_name)[:28] or "Report"
    )
    return _package_xlsx([(safe_sheet, xml_data, False)], sst=sst)
