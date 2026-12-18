import type {
  IdentityDetailResponse,
  PassCardFieldPlacement,
  PassCardLayoutConfig,
  QrStickySlipResponse,
  VehicleDetailResponse,
  VisitorPassResponse,
} from "../api/types";
import {
  humanCategoryLabel,
  humanGateLabel,
  humanResidencyLabel,
} from "./humanLabels";

export interface PassCardRenderData {
  pass_number: string;
  full_name: string;
  rank_or_title: string;
  service_or_emp_no: string;
  category_label: string;
  residency_label: string;
  quarter_or_address: string;
  unit_or_org: string;
  sponsor_name: string;
  phone_number: string;
  date_of_birth: string;
  gender: string;
  height_cm: string;
  eye_color: string;
  hair_color: string;
  visible_identification_mark: string;
  work_type: string;
  work_place: string;
  purpose_or_place: string;
  pv_reference_no: string;
  valid_until: string;
  valid_window_text: string;
  access_window: string;
  permitted_gates: string;
  vehicle_reg_summary: string;
  visit_kind: string;
  host_summary: string;
  place_of_visit: string;
  rfid_card_number: string;
  permanent_address: string;
  remarks: string;
  [key: string]: string;
}

export const SAMPLE_PASS_CARD_DATA: PassCardRenderData = {
  pass_number: "SUL-DS-0042",
  full_name: "RAJESH KUMAR SHARMA",
  rank_or_title: "Staff",
  service_or_emp_no: "ID-88412",
  category_label: "Domestic Staff",
  residency_label: "Inside Station Quarters",
  quarter_or_address: "Qtr 42-B, Domestic Enclave",
  unit_or_org: "Trident Builders / Domestic",
  sponsor_name: "Wg Cdr A K Verma (741290-G)",
  phone_number: "9876543210",
  date_of_birth: "1992-08-15",
  gender: "Male",
  height_cm: "172",
  eye_color: "Dark Brown",
  hair_color: "Black",
  visible_identification_mark: "Mole on right cheek",
  work_type: "Mason / Helper",
  work_place: "SMQ Area & Domestic Block",
  purpose_or_place: "Household Work",
  pv_reference_no: "PV-CBE-2026-881 (2026-01-12)",
  valid_until: "2027-01-11",
  valid_window_text: "2026-01-12 06:00 -> 2027-01-11 20:00 IST",
  access_window: "06:00 - 20:00 IST (Mon-Sat)",
  permitted_gates: "G2 Main Gate, G1 Pass Section",
  vehicle_reg_summary: "TN37-AB-4412 (Two-Wheeler)",
  visit_kind: "CASUAL",
  host_summary: "Wg Cdr A K Verma",
  place_of_visit: "Qtr 42-B",
  rfid_card_number: "RFID-014",
  permanent_address: "Sulur Town, Coimbatore - 641402",
  remarks: "Cleared for daytime access",
};

export function identityToPassRenderData(
  identity: IdentityDetailResponse
): PassCardRenderData {
  const gates = identity.gate_permissions
    .filter((g) => g.is_allowed)
    .map((g) => humanGateLabel(g.gate_id))
    .join(", ");
  const pvRefText = identity.pv_reference_no
    ? identity.pv_reference_date
      ? `${identity.pv_reference_no} (${identity.pv_reference_date})`
      : identity.pv_reference_no
    : identity.pv_status;
  return {
    pass_number: identity.display_pass_code,
    full_name: identity.full_name,
    rank_or_title: identity.rank_or_title ?? "",
    service_or_emp_no: identity.service_or_emp_no ?? "",
    category_label: humanCategoryLabel(identity.category),
    residency_label: humanResidencyLabel(identity.residency_type),
    quarter_or_address: identity.quarter_or_address ?? "",
    unit_or_org: identity.unit_or_org ?? "",
    sponsor_name: identity.approval_lineage.sponsor_full_name
      ? `${identity.approval_lineage.sponsor_full_name} (${identity.approval_lineage.sponsor_service_no ?? "Linked"})`
      : "",
    phone_number: identity.phone ?? "",
    date_of_birth: identity.date_of_birth ?? "",
    gender: identity.gender ?? "",
    height_cm:
      identity.height_cm !== null && identity.height_cm !== undefined
        ? `${identity.height_cm} cm`
        : "",
    eye_color: identity.eye_color ?? "",
    hair_color: identity.hair_color ?? "",
    visible_identification_mark: identity.visible_identification_mark ?? "",
    work_type: identity.work_type ?? identity.trade_or_branch ?? "",
    work_place: identity.work_place ?? "",
    purpose_or_place: identity.purpose_or_place ?? "",
    pv_reference_no: pvRefText,
    valid_until: identity.valid_until,
    valid_window_text: `${identity.valid_from} ${(identity.valid_from_time ?? "00:00").slice(0, 5)} -> ${identity.valid_until} ${(identity.valid_until_time ?? "23:59").slice(0, 5)} IST`,
    access_window:
      identity.gate_permissions
        .filter((g) => g.is_allowed && g.window_code)
        .map((g) => g.window_code)
        .join(", ") || "24x7 Shift",
    permitted_gates: gates || "None",
    vehicle_reg_summary: "See Vehicle Registry",
    visit_kind: "",
    host_summary: identity.approval_lineage.sponsor_full_name ?? "",
    place_of_visit: identity.work_place ?? identity.purpose_or_place ?? "",
    rfid_card_number: identity.rfid_card_no ?? "",
    permanent_address: identity.quarter_or_address ?? "",
    remarks: "",
  };
}

export function visitorToPassRenderData(
  vp: VisitorPassResponse
): PassCardRenderData {
  return {
    ...SAMPLE_PASS_CARD_DATA,
    pass_number: vp.pass_number,
    full_name: vp.visitor_full_name,
    category_label: humanCategoryLabel(vp.assigned_zone),
    residency_label: vp.locality_summary ?? "",
    quarter_or_address: vp.host_quarter_or_unit,
    unit_or_org: vp.host_quarter_or_unit,
    sponsor_name: vp.printable_pass_summary.host_summary,
    phone_number: vp.visitor_phone ?? "",
    gender: vp.visitor_gender ?? "",
    purpose_or_place: vp.purpose_of_visit,
    valid_until: vp.valid_until.slice(0, 10),
    valid_window_text: `${vp.valid_from_time ?? "08:00"} -> ${vp.valid_until_time ?? "18:00"} IST`,
    access_window: `${vp.valid_from_time ?? "08:00"} - ${vp.valid_until_time ?? "18:00"} IST`,
    permitted_gates: vp.checked_in_gate_id,
    visit_kind: vp.visit_kind ?? "CASUAL",
    host_summary: vp.printable_pass_summary.host_summary,
    place_of_visit: vp.place_of_visit ?? vp.purpose_of_visit,
    rfid_card_number: vp.rfid_card_label ?? "None",
    permanent_address: vp.permanent_address ?? vp.locality_summary ?? "",
    remarks: vp.remarks ?? "",
  };
}

function loadImage(src: string): Promise<HTMLImageElement | null> {
  return new Promise((resolve) => {
    const img = new Image();
    img.onload = () => resolve(img);
    img.onerror = () => resolve(null);
    img.src = src;
  });
}

export async function renderPassCardCanvas(
  canvas: HTMLCanvasElement,
  params: {
    layout: PassCardLayoutConfig;
    side: "FRONT" | "BACK";
    data: PassCardRenderData;
    photoDataUrl?: string | null;
    qrDataUrl?: string | null;
    scalePxPerMm?: number;
    selectedFieldKey?: string | null;
  }
): Promise<void> {
  const {
    layout,
    side,
    data,
    photoDataUrl,
    qrDataUrl,
    scalePxPerMm = 7.5,
    selectedFieldKey = null,
  } = params;

  const widthPx = Math.max(240, Math.round(layout.card_width_mm * scalePxPerMm));
  const heightPx = Math.max(150, Math.round(layout.card_height_mm * scalePxPerMm));
  canvas.width = widthPx;
  canvas.height = heightPx;

  const ctx = canvas.getContext("2d");
  if (!ctx) return;

  const bgColor = side === "FRONT" ? layout.front_bg_color : layout.back_bg_color;
  const accentColor =
    side === "FRONT" ? layout.front_accent_color : layout.back_accent_color;
  const bgImageRaw =
    side === "FRONT" ? layout.front_bg_image_b64 : layout.back_bg_image_b64;

  ctx.fillStyle = bgColor || "#ffffff";
  ctx.fillRect(0, 0, widthPx, heightPx);

  if (bgImageRaw) {
    const bgSrc = bgImageRaw.startsWith("data:")
      ? bgImageRaw
      : `data:image/png;base64,${bgImageRaw}`;
    const bgImg = await loadImage(bgSrc);
    if (bgImg) {
      ctx.save();
      ctx.globalAlpha = 0.25;
      ctx.drawImage(bgImg, 0, 0, widthPx, heightPx);
      ctx.restore();
    }
  }

  // Header band
  const headerH = side === "FRONT" ? Math.round(heightPx * 0.19) : Math.round(heightPx * 0.13);
  ctx.fillStyle = accentColor || "#1e3a8a";
  ctx.fillRect(0, 0, widthPx, headerH);

  ctx.fillStyle = "#ffffff";
  ctx.textBaseline = "middle";
  ctx.font = `800 ${Math.max(10, Math.round(headerH * 0.34))}px sans-serif`;
  ctx.fillText(layout.header_title, 14, headerH * (side === "FRONT" ? 0.38 : 0.5), widthPx - 28);
  if (side === "FRONT" && layout.header_subtitle) {
    ctx.font = `600 ${Math.max(8, Math.round(headerH * 0.23))}px sans-serif`;
    ctx.fillStyle = "rgba(255,255,255,0.88)";
    ctx.fillText(layout.header_subtitle, 14, headerH * 0.75, widthPx - 28);
  }

  // Subtle card border
  ctx.strokeStyle = "#cbd5e1";
  ctx.lineWidth = 2;
  ctx.strokeRect(1, 1, widthPx - 2, heightPx - 2);

  const visibleFields: PassCardFieldPlacement[] = layout.fields.filter(
    (f) => f.side === side && f.is_visible
  );

  for (const field of visibleFields) {
    const x = Math.round((field.x_pct / 100) * widthPx);
    const y = Math.round((field.y_pct / 100) * heightPx);
    const isSelected = selectedFieldKey === field.field_key;

    if (field.field_key === "photo") {
      const w = Math.round(((field.width_pct ?? 22) / 100) * widthPx);
      const h = Math.round(((field.height_pct ?? 46) / 100) * heightPx);
      ctx.save();
      ctx.fillStyle = "#e2e8f0";
      ctx.fillRect(x, y, w, h);
      if (photoDataUrl) {
        const photoImg = await loadImage(photoDataUrl);
        if (photoImg) {
          ctx.drawImage(photoImg, x, y, w, h);
        }
      } else {
        ctx.fillStyle = "#475569";
        ctx.font = "600 11px sans-serif";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("PHOTO", x + w / 2, y + h / 2);
      }
      ctx.strokeStyle = isSelected ? "#2563eb" : "#94a3b8";
      ctx.lineWidth = isSelected ? 2 : 1;
      ctx.strokeRect(x, y, w, h);
      ctx.restore();
      continue;
    }

    if (field.field_key === "qr_code") {
      const w = Math.round(((field.width_pct ?? 20) / 100) * widthPx);
      const h = Math.round(((field.height_pct ?? 35) / 100) * heightPx);
      ctx.save();
      ctx.fillStyle = "#ffffff";
      ctx.fillRect(x, y, w, h);
      if (qrDataUrl) {
        const qrImg = await loadImage(qrDataUrl);
        if (qrImg) {
          ctx.drawImage(qrImg, x + 2, y + 2, w - 4, h - 4);
        }
      } else {
        ctx.fillStyle = "#334155";
        ctx.font = "700 10px monospace";
        ctx.textAlign = "center";
        ctx.textBaseline = "middle";
        ctx.fillText("QR", x + w / 2, y + h / 2);
      }
      ctx.strokeStyle = isSelected ? "#2563eb" : "#cbd5e1";
      ctx.lineWidth = isSelected ? 2 : 1;
      ctx.strokeRect(x, y, w, h);
      ctx.restore();
      continue;
    }

    const rawVal = data[field.field_key] ?? "";
    if (!rawVal && !field.show_label) continue;
    const text = field.show_label
      ? `${field.label}: ${rawVal || "—"}`
      : rawVal || field.label;

    const scaledFont = Math.max(9, Math.round(field.font_size_px * (scalePxPerMm / 5.5)));
    ctx.save();
    ctx.fillStyle = field.color || "#0f172a";
    ctx.font = `${field.font_weight || "600"} ${scaledFont}px sans-serif`;
    ctx.textAlign = field.text_align || "left";
    ctx.textBaseline = "top";
    const maxW = Math.max(60, widthPx - x - 12);
    ctx.fillText(text, x, y, maxW);
    if (isSelected) {
      const measured = ctx.measureText(text);
      ctx.strokeStyle = "#2563eb";
      ctx.lineWidth = 1.5;
      ctx.strokeRect(
        x - 3,
        y - 2,
        Math.min(maxW + 6, measured.width + 6),
        scaledFont + 6
      );
    }
    ctx.restore();
  }

  if (side === "BACK" && layout.back_terms.length > 0) {
    const startY = Math.round(heightPx * 0.62);
    ctx.fillStyle = "#334155";
    ctx.font = `700 ${Math.max(8, Math.round(heightPx * 0.032))}px sans-serif`;
    ctx.textBaseline = "top";
    ctx.textAlign = "left";
    ctx.fillText("TERMS & SECURITY INSTRUCTIONS:", 14, startY);
    ctx.font = `400 ${Math.max(7, Math.round(heightPx * 0.028))}px sans-serif`;
    const stepY = Math.round(heightPx * 0.058);
    layout.back_terms.slice(0, 5).forEach((term, idx) => {
      ctx.fillText(`• ${term}`, 14, startY + (idx + 1) * stepY, widthPx - 28);
    });
  }
}

export function canvasToPngBase64(canvas: HTMLCanvasElement): string {
  const dataUrl = canvas.toDataURL("image/png");
  const idx = dataUrl.indexOf(",");
  return idx >= 0 ? dataUrl.slice(idx + 1) : dataUrl;
}

export async function combineDataUrlsToA4PngBase64(
  dataUrls: Array<string | null | undefined>
): Promise<string> {
  const validUrls = dataUrls.filter((u): u is string => Boolean(u));
  const canvas = document.createElement("canvas");
  // Crisp ~150 DPI A4 sheet canvas (1240 x 1754)
  canvas.width = 1240;
  canvas.height = 1754;
  const ctx = canvas.getContext("2d");
  if (!ctx) {
    throw new Error("Canvas rendering unavailable in this browser");
  }
  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  const paddingX = 80;
  const paddingY = 80;
  const gapY = 56;
  const maxCardW = canvas.width - paddingX * 2;
  const slotCount = Math.max(1, validUrls.length);
  const maxCardH = Math.floor(
    (canvas.height - paddingY * 2 - gapY * (slotCount - 1)) / slotCount
  );

  let cursorY = paddingY;
  for (const url of validUrls) {
    const img = await loadImage(url);
    if (!img || !img.width || !img.height) continue;
    const scale = Math.min(maxCardW / img.width, maxCardH / img.height);
    const drawW = Math.round(img.width * scale);
    const drawH = Math.round(img.height * scale);
    const drawX = Math.round((canvas.width - drawW) / 2);
    ctx.drawImage(img, drawX, cursorY, drawW, drawH);
    cursorY += drawH + gapY;
  }
  return canvasToPngBase64(canvas);
}

function drawPassKvRow(
  ctx: CanvasRenderingContext2D,
  label: string,
  value: string,
  x: number,
  y: number,
  maxWidth: number
): number {
  ctx.fillStyle = "#475569";
  ctx.font = "700 18px sans-serif";
  ctx.fillText(label.toUpperCase(), x, y, maxWidth);
  ctx.fillStyle = "#0f172a";
  ctx.font = "600 22px sans-serif";
  ctx.fillText(value || "—", x, y + 24, maxWidth);
  return y + 58;
}

export async function renderStationSlipToPngBase64(params: {
  identity: IdentityDetailResponse;
  qrSlip: QrStickySlipResponse | null;
  photoDataUrl: string | null;
  qrDataUrl: string | null;
}): Promise<string> {
  const { identity, qrSlip, photoDataUrl, qrDataUrl } = params;
  const canvas = document.createElement("canvas");
  canvas.width = 1200;
  canvas.height = 820;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas rendering unavailable");

  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);

  ctx.strokeStyle = "#0f172a";
  ctx.lineWidth = 5;
  ctx.strokeRect(18, 18, canvas.width - 36, canvas.height - 36);

  ctx.fillStyle = "#0f172a";
  ctx.fillRect(18, 18, canvas.width - 36, 98);
  ctx.fillStyle = "#ffffff";
  ctx.textBaseline = "top";
  ctx.font = "800 30px sans-serif";
  ctx.fillText("AIR FORCE STATION SULUR (43 WING)", 42, 34);
  ctx.font = "600 19px sans-serif";
  ctx.fillStyle = "#cbd5e1";
  ctx.fillText("STATION SECURITY ACCESS PASS & QR STICKY-SLIP", 42, 74);

  ctx.fillStyle = "#22c55e";
  ctx.font = "700 22px monospace";
  ctx.textAlign = "right";
  ctx.fillText(`${identity.status} · ${identity.display_pass_code}`, canvas.width - 42, 52);
  ctx.textAlign = "left";

  // Left media column: photo + QR
  const leftX = 48;
  let mediaY = 144;
  if (photoDataUrl) {
    const photoImg = await loadImage(photoDataUrl);
    if (photoImg) {
      ctx.drawImage(photoImg, leftX + 34, mediaY, 172, 200);
      ctx.strokeStyle = "#94a3b8";
      ctx.lineWidth = 2;
      ctx.strokeRect(leftX + 34, mediaY, 172, 200);
      mediaY += 220;
    }
  }
  if (qrDataUrl) {
    const qrImg = await loadImage(qrDataUrl);
    if (qrImg) {
      ctx.drawImage(qrImg, leftX + 10, mediaY, 220, 220);
      mediaY += 234;
    }
  }
  ctx.fillStyle = "#0f172a";
  ctx.font = "700 18px monospace";
  ctx.fillText(
    identity.device_pin !== null
      ? `FRT PIN: ${identity.device_pin} · Slip v${qrSlip?.qr_slip_version ?? 1}`
      : "NO GATE PIN",
    leftX + 10,
    mediaY,
    240
  );

  // Right metadata column
  const col1X = 330;
  const col2X = 760;
  ctx.fillStyle = "#0f172a";
  ctx.font = "800 32px sans-serif";
  const displayName = `${identity.rank_or_title ? `${identity.rank_or_title} ` : ""}${identity.full_name}`;
  ctx.fillText(displayName, col1X, 142, canvas.width - col1X - 42);

  let y1 = 196;
  let y2 = 196;
  y1 = drawPassKvRow(ctx, "Category", humanCategoryLabel(identity.category), col1X, y1, 400);
  y2 = drawPassKvRow(ctx, "Pass Number", identity.display_pass_code, col2X, y2, 380);
  y1 = drawPassKvRow(
    ctx,
    "Residency",
    `${humanResidencyLabel(identity.residency_type)}${identity.quarter_or_address ? ` · ${identity.quarter_or_address}` : ""}`,
    col1X,
    y1,
    400
  );
  y2 = drawPassKvRow(
    ctx,
    "Service / Ref No",
    identity.service_or_emp_no ?? identity.unit_or_org ?? "—",
    col2X,
    y2,
    380
  );
  y1 = drawPassKvRow(
    ctx,
    "Validity Window (24H)",
    `${identity.valid_from} ${(identity.valid_from_time ?? "00:00").slice(0, 5)} -> ${identity.valid_until} ${(identity.valid_until_time ?? "23:59").slice(0, 5)} IST`,
    col1X,
    y1,
    400
  );
  y2 = drawPassKvRow(
    ctx,
    "PV Status / Ref",
    identity.pv_reference_no ?? identity.pv_status,
    col2X,
    y2,
    380
  );

  const permittedGates =
    identity.gate_permissions
      .filter((g) => g.is_allowed)
      .map((g) => `${humanGateLabel(g.gate_id)}${g.window_code ? ` (${g.window_code})` : ""}`)
      .join(", ") || "No physical gate access";
  const rowBottom = Math.max(y1, y2);
  drawPassKvRow(ctx, "Permitted Gates", permittedGates, col1X, rowBottom, canvas.width - col1X - 48);

  const approverLabel = `${identity.approval_lineage.created_approval.approver_rank} ${identity.approval_lineage.created_approval.approver_full_name}`;
  ctx.strokeStyle = "#94a3b8";
  ctx.lineWidth = 2;
  ctx.beginPath();
  ctx.moveTo(42, canvas.height - 76);
  ctx.lineTo(canvas.width - 42, canvas.height - 76);
  ctx.stroke();

  ctx.fillStyle = "#475569";
  ctx.font = "600 17px sans-serif";
  ctx.fillText(
    `Authorized By: ${approverLabel} (${identity.approval_lineage.created_approval.approved_at.slice(0, 10)})`,
    42,
    canvas.height - 58
  );
  ctx.textAlign = "right";
  ctx.fillText("DPDP-23 Compliant · Surrender at Pass Section on Expiry", canvas.width - 42, canvas.height - 58);
  ctx.textAlign = "left";

  return canvasToPngBase64(canvas);
}

export async function renderVisitorPassToPngBase64(params: {
  pass: VisitorPassResponse;
  photoDataUrl: string | null;
  zoneLabel: string;
  validFromText: string;
  validUntilText: string;
}): Promise<string> {
  const { pass, photoDataUrl, zoneLabel, validFromText, validUntilText } = params;
  const canvas = document.createElement("canvas");
  canvas.width = 1120;
  canvas.height = 760;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas rendering unavailable");

  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = "#0f172a";
  ctx.lineWidth = 4;
  ctx.strokeRect(18, 18, canvas.width - 36, canvas.height - 36);

  ctx.fillStyle = "#0f172a";
  ctx.fillRect(18, 18, canvas.width - 36, 86);
  ctx.fillStyle = "#ffffff";
  ctx.textBaseline = "top";
  ctx.font = "800 28px sans-serif";
  ctx.fillText("AFS SULUR · VISITOR GATE PASS", 42, 42);
  ctx.textAlign = "right";
  ctx.font = "700 26px monospace";
  ctx.fillText(pass.printable_pass_summary.pass_number, canvas.width - 42, 42);
  ctx.textAlign = "left";

  let textStartX = 46;
  if (photoDataUrl) {
    const img = await loadImage(photoDataUrl);
    if (img) {
      ctx.drawImage(img, 46, 134, 170, 200);
      ctx.strokeStyle = "#94a3b8";
      ctx.lineWidth = 2;
      ctx.strokeRect(46, 134, 170, 200);
      textStartX = 248;
    }
  }

  let y = 136;
  const maxW = canvas.width - textStartX - 46;
  y = drawPassKvRow(
    ctx,
    "Visitor",
    `${pass.printable_pass_summary.visitor_full_name}${pass.visitor_gender ? ` (${pass.visitor_gender})` : ""}`,
    textStartX,
    y,
    maxW
  );
  y = drawPassKvRow(
    ctx,
    "Visit / Place",
    `${pass.visit_kind ?? "CASUAL"}${pass.place_of_visit ? ` · ${pass.place_of_visit}` : ""}`,
    textStartX,
    y,
    maxW
  );
  y = drawPassKvRow(
    ctx,
    "Zone & Subzones",
    `${zoneLabel} (${pass.printable_pass_summary.granular_subzones.join(", ") || "General"})`,
    textStartX,
    y,
    maxW
  );
  y = drawPassKvRow(
    ctx,
    "RFID Card",
    pass.printable_pass_summary.rfid_card_label ?? "No RFID Card",
    textStartX,
    y,
    maxW
  );
  y = drawPassKvRow(
    ctx,
    "Host & Escort",
    `${pass.printable_pass_summary.host_summary}${pass.printable_pass_summary.escort_summary ? ` · Escort: ${pass.printable_pass_summary.escort_summary}` : ""}`,
    46,
    Math.max(y, 360),
    canvas.width - 92
  );
  y = drawPassKvRow(
    ctx,
    "Valid IST (24H)",
    `${validFromText} -> ${validUntilText}`,
    46,
    y,
    canvas.width - 92
  );
  drawPassKvRow(
    ctx,
    "DPDP-23 Verification & Seal",
    `${pass.printable_pass_summary.id_redaction_status} · Sealed By: ${pass.printable_pass_summary.approved_by}`,
    46,
    y,
    canvas.width - 92
  );

  return canvasToPngBase64(canvas);
}

export async function renderVehiclePermitToPngBase64(params: {
  vehicle: VehicleDetailResponse;
  permitWindowText: string;
}): Promise<string> {
  const { vehicle, permitWindowText } = params;
  const canvas = document.createElement("canvas");
  canvas.width = 1040;
  canvas.height = 640;
  const ctx = canvas.getContext("2d");
  if (!ctx) throw new Error("Canvas rendering unavailable");

  ctx.fillStyle = "#ffffff";
  ctx.fillRect(0, 0, canvas.width, canvas.height);
  ctx.strokeStyle = "#0f172a";
  ctx.lineWidth = 4;
  ctx.strokeRect(18, 18, canvas.width - 36, canvas.height - 36);

  ctx.fillStyle = "#0f172a";
  ctx.fillRect(18, 18, canvas.width - 36, 82);
  ctx.fillStyle = "#ffffff";
  ctx.textBaseline = "top";
  ctx.font = "800 26px sans-serif";
  ctx.fillText("AIR FORCE STATION SULUR — VEHICLE PERMIT", 42, 42);
  ctx.textAlign = "right";
  ctx.font = "700 24px monospace";
  ctx.fillText(vehicle.station_permit_no ?? vehicle.plate_number_normalized, canvas.width - 42, 44);
  ctx.textAlign = "left";

  let y = 132;
  const maxW = canvas.width - 92;
  y = drawPassKvRow(
    ctx,
    "Registration",
    `${vehicle.plate_number_normalized} (${vehicle.vehicle_category})`,
    46,
    y,
    maxW
  );
  y = drawPassKvRow(
    ctx,
    "Owner",
    `${vehicle.owner_rank_or_title ? `${vehicle.owner_rank_or_title} ` : ""}${vehicle.owner_full_name} (${vehicle.owner_display_pass_code})`,
    46,
    y,
    maxW
  );
  y = drawPassKvRow(ctx, "Make & Color", `${vehicle.make_model} · ${vehicle.color}`, 46, y, maxW);
  y = drawPassKvRow(ctx, "Permit Window (24H)", permitWindowText, 46, y, maxW);
  drawPassKvRow(
    ctx,
    "Compliance Tier & RFID",
    `Tier: ${vehicle.compliance_report.alert_tier} · RFID Tag: ${vehicle.rfid_tag_uid ?? "None"}`,
    46,
    y,
    maxW
  );

  return canvasToPngBase64(canvas);
}
