import { z } from "zod";
import { humanLabel } from "../i18n/labels";

export type Verdict = "ALLOWED" | "DENIED" | "REVIEW" | "UNKNOWN" | "ERROR";
export type DocumentKind = "RC" | "LICENCE" | "INSURANCE" | "PUC" | "PERMIT";

export interface ReasonItem {
  code: string;
  text: string;
}

export interface VehicleDocument {
  kind: DocumentKind;
  validTo: string;
  daysRemaining?: number;
  status: "VALID" | "EXPIRING" | "EXPIRED" | "EXEMPT";
}

export interface LookupResult {
  plate: string;
  verdict: Verdict;
  reasons: ReasonItem[];
  vehicle?: { make: string; model: string; colour: string; type: string };
  owner?: { name: string; rankOrDesignation: string; id: string; unit: string };
  pass?: { id: string; validFrom: string; validTo: string };
  documents: VehicleDocument[];
  presence?: "INSIDE" | "OUTSIDE";
  gateId?: string;
  gateName?: string;
  gateDirection?: "ENTRY" | "EXIT";
  entryTime?: string;
  exitTime?: string;
  checkedAt: string;
  source: "api" | "cache" | "local";
}

export const CertificateStatusSchema = z.object({
  doc_kind: z.string(),
  document_number: z.string().nullable().optional(),
  expiry_date: z.string().nullable().optional(),
  days_remaining: z.number().nullable().optional(),
  is_exempt: z.boolean().optional(),
  tier: z.string().optional(),
});

export const RawRegistryResponseSchema = z.object({
  id: z.string().optional(),
  vehicle_pass_code: z.string().nullable().optional(),
  plate_number_normalized: z.string(),
  plate_format: z.string().nullable().optional(),
  owner_display_pass_code: z.string().nullable().optional(),
  owner_service_or_emp_no: z.string().nullable().optional(),
  owner_full_name: z.string().nullable().optional(),
  owner_rank_or_title: z.string().nullable().optional(),
  owner_status: z.string().nullable().optional(),
  vehicle_category: z.string().nullable().optional(),
  make_model: z.string().nullable().optional(),
  color: z.string().nullable().optional(),
  station_permit_no: z.string().nullable().optional(),
  permit_valid_from: z.string().nullable().optional(),
  permit_valid_until: z.string().nullable().optional(),
  status: z.string().nullable().optional(),
  status_reason: z.string().nullable().optional(),
  is_blacklisted: z.boolean().optional(),
  blacklist_reason: z.string().nullable().optional(),
  presence_state: z.string().nullable().optional(),
  compliance_report: z
    .object({
      alert_tier: z.string().optional(),
      primary_reason: z.string().optional(),
      sentry_halt_required: z.boolean().optional(),
      certificate_statuses: z.array(CertificateStatusSchema).optional(),
    })
    .nullable()
    .optional(),
});

export type RawRegistryResponse = z.infer<typeof RawRegistryResponseSchema>;

export function formatCategoryLabel(raw: string | null | undefined): string {
  return humanLabel(raw, "Vehicle");
}

function mapDocKind(rawKind: string): DocumentKind {
  const k = rawKind.toUpperCase();
  if (k === "DL" || k === "LICENCE") return "LICENCE";
  if (k === "INSURANCE") return "INSURANCE";
  if (k === "PUC") return "PUC";
  if (k === "STATION_PERMIT" || k === "PERMIT") return "PERMIT";
  return "RC";
}

function mapDocStatus(tier: string | undefined, isExempt: boolean | undefined, days: number | null | undefined): VehicleDocument["status"] {
  if (isExempt) return "EXEMPT";
  const t = (tier ?? "").toUpperCase();
  if (t === "RED" || (typeof days === "number" && days < 0)) return "EXPIRED";
  if (t === "AMBER" || t === "YELLOW" || (typeof days === "number" && days <= 30)) return "EXPIRING";
  return "VALID";
}

export function adaptRegistryResponse(raw: RawRegistryResponse, checkedAt: string): LookupResult {
  const makeModel = (raw.make_model ?? "").trim();
  const [make = "", ...rest] = makeModel ? makeModel.split(" ") : [];
  const model = rest.join(" ");

  const docs: VehicleDocument[] = (raw.compliance_report?.certificate_statuses ?? []).map((c) => ({
    kind: mapDocKind(c.doc_kind),
    validTo: c.expiry_date ?? "",
    daysRemaining: typeof c.days_remaining === "number" ? c.days_remaining : undefined,
    status: mapDocStatus(c.tier, c.is_exempt, c.days_remaining),
  }));

  const reasons: ReasonItem[] = [];
  let verdict: Verdict = "ALLOWED";
  let source: LookupResult["source"] = "api";

  if (raw.is_blacklisted) {
    verdict = "DENIED";
    reasons.push({ code: "BLACKLISTED", text: raw.blacklist_reason || "Vehicle is blacklisted" });
  } else if (raw.compliance_report?.sentry_halt_required) {
    verdict = "DENIED";
    reasons.push({
      code: raw.compliance_report.primary_reason || "HALT",
      text: raw.compliance_report.primary_reason || "Mandatory compliance halt required",
    });
  } else if (raw.status && raw.status.toUpperCase() !== "ACTIVE") {
    verdict = "DENIED";
    reasons.push({ code: "INACTIVE", text: raw.status_reason || `Vehicle status is ${raw.status}` });
  } else if (raw.compliance_report?.alert_tier) {
    const tier = raw.compliance_report.alert_tier.toUpperCase();
    if (tier === "RED") {
      verdict = "DENIED";
      reasons.push({ code: "COMPLIANCE_RED", text: raw.compliance_report.primary_reason || "Document expired" });
    } else if (tier === "AMBER" || tier === "YELLOW") {
      verdict = "REVIEW";
      reasons.push({ code: "EXPIRING_SOON", text: raw.compliance_report.primary_reason || "Document expiring soon" });
    } else {
      verdict = "ALLOWED";
      reasons.push({ code: "COMPLIANT", text: humanLabel("COMPLIANT") });
    }
  } else {
    // No explicit API verdict: derive from local document expiry rules
    source = "local";
    const expired = docs.find((d) => d.status === "EXPIRED");
    if (expired) {
      verdict = "DENIED";
      reasons.push({ code: "LOCAL_EXPIRED", text: `${expired.kind} expired on ${expired.validTo} (Decided by local rules)` });
    } else {
      verdict = "ALLOWED";
      reasons.push({ code: "LOCAL_VALID", text: "Decided by local rules" });
    }
  }

  return {
    plate: raw.plate_number_normalized,
    verdict,
    reasons,
    vehicle: makeModel || raw.color || raw.vehicle_category
      ? { make, model, colour: raw.color ?? "", type: formatCategoryLabel(raw.vehicle_category) }
      : undefined,
    owner: raw.owner_full_name
      ? {
          name: raw.owner_full_name,
          rankOrDesignation: raw.owner_rank_or_title ?? "",
          id: raw.owner_service_or_emp_no ?? "",
          unit: raw.owner_display_pass_code ?? "",
        }
      : undefined,
    pass: raw.station_permit_no || raw.vehicle_pass_code
      ? {
          id: raw.station_permit_no || raw.vehicle_pass_code || "",
          validFrom: raw.permit_valid_from ?? "",
          validTo: raw.permit_valid_until ?? "",
        }
      : undefined,
    documents: docs,
    presence: raw.presence_state === "INSIDE" || raw.presence_state === "OUTSIDE" ? raw.presence_state : undefined,
    checkedAt,
    source,
  };
}

export function isValidIndianPlateFormat(plate: string): boolean {
  const clean = plate.toUpperCase().replace(/[^A-Z0-9]/g, "");
  return (
    /^[A-Z]{2}\d{1,2}[A-Z]{1,3}\d{1,4}$/.test(clean) ||
    /^\d{2}BH\d{4}[A-Z]{1,2}$/.test(clean)
  );
}
