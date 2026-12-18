import { http, HttpResponse, delay } from "msw";

export type MockScenario =
  | "allowed"
  | "denied_expired_permit"
  | "unknown_404"
  | "slow_timeout"
  | "error_500"
  | "auth_401"
  | "invalid_json";

let activeScenario: MockScenario = "allowed";

export function setMockScenario(scenario: MockScenario): void {
  activeScenario = scenario;
}

export const TN37_ALLOWED_PAYLOAD = {
  id: "38a08d08-4626-4dbb-a040-1fb03abbf9da",
  vehicle_pass_code: "VEH-SLR-001",
  plate_number_normalized: "TN37DQ4318",
  plate_format: "CIVILIAN_HSRP",
  owner_service_or_emp_no: "31482-F",
  owner_display_pass_code: "AF-SUL-100001",
  owner_full_name: "Vikramaditya Menon",
  owner_rank_or_title: "Sqn Ldr",
  owner_status: "ACTIVE",
  vehicle_category: "FOUR_WHEELER",
  make_model: "Mahindra XUV700",
  color: "White",
  station_permit_no: "SLR-PRK-2026-018",
  permit_valid_from: "2026-11-15",
  permit_valid_until: "2027-11-15",
  status: "ACTIVE",
  is_blacklisted: false,
  blacklist_reason: null,
  presence_state: "INSIDE",
  compliance_report: {
    alert_tier: "GREEN",
    primary_reason: "COMPLIANT",
    sentry_halt_required: false,
    certificate_statuses: [
      { doc_kind: "RC", expiry_date: "2029-06-02", days_remaining: 900, is_exempt: false, tier: "GREEN" },
      { doc_kind: "DL", expiry_date: "2028-08-06", days_remaining: 600, is_exempt: false, tier: "GREEN" },
      { doc_kind: "INSURANCE", expiry_date: "2027-06-13", days_remaining: 180, is_exempt: false, tier: "GREEN" },
      { doc_kind: "PUC", expiry_date: "2027-04-14", days_remaining: 120, is_exempt: false, tier: "GREEN" },
      { doc_kind: "STATION_PERMIT", expiry_date: "2027-11-15", days_remaining: 335, is_exempt: false, tier: "GREEN" },
    ],
  },
};

export const registryMockHandlers = [
  http.get("*/api/v1/branding", () =>
    HttpResponse.json({ theme: "iaf", station_name: "Air Force Station Sulur", gate_name: "Main Gate" }),
  ),
  http.get("*/api/v1/vehicles/:plate", async ({ params }) => {
    const plate = String(params.plate || "").toUpperCase();
    if (activeScenario === "slow_timeout") {
      await delay(4000);
      return HttpResponse.json(TN37_ALLOWED_PAYLOAD);
    }
    if (activeScenario === "error_500") {
      return new HttpResponse("Internal Server Error", { status: 500 });
    }
    if (activeScenario === "auth_401") {
      return HttpResponse.json({ detail: "Token expired" }, { status: 401 });
    }
    if (activeScenario === "invalid_json") {
      return HttpResponse.json({ unexpected: true });
    }
    if (activeScenario === "unknown_404" || plate === "UNKNOWN404") {
      return HttpResponse.json({ detail: "Not found" }, { status: 404 });
    }
    if (activeScenario === "denied_expired_permit" || plate === "KA01EXP999") {
      return HttpResponse.json({
        ...TN37_ALLOWED_PAYLOAD,
        plate_number_normalized: plate,
        compliance_report: {
          alert_tier: "RED",
          primary_reason: "Station permit expired on 30 Nov 2026",
          sentry_halt_required: true,
          certificate_statuses: [
            { doc_kind: "RC", expiry_date: "2029-06-02", days_remaining: 900, tier: "GREEN" },
            { doc_kind: "STATION_PERMIT", expiry_date: "2026-11-30", days_remaining: -15, tier: "RED" },
          ],
        },
      });
    }
    return HttpResponse.json({ ...TN37_ALLOWED_PAYLOAD, plate_number_normalized: plate });
  }),
];
