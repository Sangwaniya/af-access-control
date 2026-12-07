import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import { Theme } from "@astryxdesign/core/theme";
import type {
  OperatorMeResponse,
  RfidCardResponse,
  VisitorPassResponse,
} from "../api/types";
import { defaultThemeSlug, themes } from "../astryx-themes";
import { VisitorRfidAndBaTab } from "../pages/VisitorRfidAndBaTab";

const SENTRY_ME: OperatorMeResponse = {
  operator_id: "op-sentry-1",
  service_no: "IAF-44001",
  full_name: "Sgt V. Karthik",
  rank: "Sgt",
  role: "GATE_SENTRY",
  can_approve_passes: false,
  effective_capabilities: ["ISSUE_VISITOR_PASS"],
};

const SAMPLE_CARDS: RfidCardResponse[] = [
  {
    card_number: 1,
    card_label: "001",
    hardware_rfid_uid: "RFID-001",
    color_batch: "PINK_DOMESTIC",
    allowed_zone: "DOMESTIC_GREEN",
    status: "AVAILABLE",
    current_visitor_pass_id: null,
    updated_at: "2026-12-06T08:00:00Z",
  },
  {
    card_number: 2,
    card_label: "002",
    hardware_rfid_uid: "RFID-002",
    color_batch: "PINK_DOMESTIC",
    allowed_zone: "DOMESTIC_GREEN",
    status: "ISSUED",
    current_visitor_pass_id: "vp-existing-1",
    updated_at: "2026-12-06T08:00:00Z",
  },
  {
    card_number: 121,
    card_label: "121",
    hardware_rfid_uid: "RFID-121",
    color_batch: "AMBER_SCHOOL",
    allowed_zone: "SCHOOL_AMBER",
    status: "AVAILABLE",
    current_visitor_pass_id: null,
    updated_at: "2026-12-06T08:00:00Z",
  },
  {
    card_number: 161,
    card_label: "161",
    hardware_rfid_uid: "RFID-161",
    color_batch: "RED_TECHNICAL",
    allowed_zone: "TECHNICAL_RED",
    status: "AVAILABLE",
    current_visitor_pass_id: null,
    updated_at: "2026-12-06T08:00:00Z",
  },
];

const ISSUED_VISITOR_PASS: VisitorPassResponse = {
  id: "vp-issued-161",
  pass_number: "VP-2026-0161",
  visitor_full_name: "Rohan Sharma",
  visitor_phone: "9876543210",
  locality_summary: "Coimbatore, Tamil Nadu",
  id_verification_source: "OFFLINE_QR_SCAN",
  id_redaction_status: "[Aadhaar Redacted]",
  has_visitor_photo: false,
  assigned_zone: "TECHNICAL_RED",
  granular_subzones: ["COE"],
  host_identity_id: "11111111-1111-4111-8111-111111111111",
  host_display_pass_code: "IAF-31892",
  host_service_or_emp_no: "IAF-31892",
  host_full_name: "Sqn Ldr Arjun Rao",
  host_rank_or_title: "Sqn Ldr",
  host_quarter_or_unit: "Qtr 14-B",
  escort_identity_id: "22222222-2222-4222-8222-222222222222",
  escort_display_pass_code: "IAF-44001",
  escort_service_or_emp_no: "IAF-44001",
  escort_full_name: "Sgt V. Karthik",
  escort_rank_or_title: "Sgt",
  rfid_card_number: 161,
  rfid_card_label: "161",
  rfid_card_color_batch: "RED_TECHNICAL",
  purpose_of_visit: "Avionics Inspection",
  checked_in_gate_id: "G1_PASS",
  valid_from: "2026-12-06T09:00:00Z",
  valid_until: "2026-12-06T18:00:00Z",
  checked_out_at: null,
  checked_out_gate_id: null,
  status: "CHECKED_IN_ACTIVE",
  approval_lineage: {
    created_approval: {
      approver_identity_id: "33333333-3333-4333-8333-333333333333",
      approver_service_no: "IAF-20001",
      approver_rank: "Wg Cdr",
      approver_full_name: "R. Menon",
      verify_method: "FACE",
      device_serial: "ESSL-SULUR-001",
      device_display_name: "Pass Gate Desk 01",
      approved_at: "2026-12-06T09:00:00Z",
    },
    last_renewal_approval: null,
    sponsor_service_no: "IAF-31892",
    sponsor_full_name: "Sqn Ldr Arjun Rao",
    active_sponsors: [],
  },
  printable_pass_summary: {
    pass_number: "VP-2026-0161",
    visitor_full_name: "Rohan Sharma",
    assigned_zone: "TECHNICAL_RED",
    granular_subzones: ["COE"],
    host_summary: "Sqn Ldr Arjun Rao (IAF-31892)",
    escort_summary: "Sgt V. Karthik (IAF-44001)",
    rfid_card_label: "161",
    valid_from_ist: "06 Dec 2026 14:30 IST",
    valid_until_ist: "06 Dec 2026 23:30 IST",
    id_redaction_status: "[Aadhaar Redacted]",
    approved_by: "Wg Cdr R. Menon (FACE)",
  },
  created_at: "2026-12-06T09:00:00Z",
  updated_at: "2026-12-06T09:00:00Z",
};

describe("VisitorRfidGridAndPrint", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("enforces DPDP offline QR redaction, zone RFID filtering, Technical Red escort guard, and printable pass", async () => {
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();

        if (url.includes("/api/v1/visitors/rfid-cards")) {
          return new Response(JSON.stringify(SAMPLE_CARDS), { status: 200 });
        }
        if (url.includes("/api/v1/visitors/passes") && method === "GET") {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.includes("/api/v1/devices")) {
          return new Response(
            JSON.stringify([
              {
                id: "dev-desk-1",
                serial_number: "ESSL-SULUR-001",
                mac_address: null,
                display_name: "Pass Gate Desk 01",
                gate_id: "G1_PASS",
                lane_type: "PEDESTRIAN",
                operational_mode: "ENROLLMENT_DESK",
                dock_state: "OUTDOOR_MOUNTED",
                duplicate_cooldown_sec: 60,
                last_known_ip: "10.43.1.10",
                last_seen_at: "2026-12-06T09:00:00Z",
                attlog_stamp: "0",
                operlog_stamp: "0",
                is_enabled: true,
                created_at: "2026-12-06T00:00:00Z",
                updated_at: "2026-12-06T09:00:00Z",
              },
            ]),
            { status: 200 }
          );
        }
        if (url.includes("/api/v1/visitors/parse-offline-qr")) {
          return new Response(
            JSON.stringify({
              full_name: "Rohan Sharma",
              year_of_birth: 1994,
              gender: "M",
              locality_city_state: "Coimbatore, Tamil Nadu",
              embedded_photo_b64: null,
              id_redaction_marker: "[Aadhaar Redacted]",
              verified_offline_qr: true,
            }),
            { status: 200 }
          );
        }
        if (url.includes("/latest-approver-ticket")) {
          return new Response(
            JSON.stringify({
              serial_number: "ESSL-SULUR-001",
              available: true,
              ticket: "BIO-VISITOR-161",
              expires_in_sec: 45,
              approver_stamp: {
                approver_identity_id: "33333333-3333-4333-8333-333333333333",
                approver_service_no: "IAF-20001",
                approver_rank: "Wg Cdr",
                approver_full_name: "R. Menon",
                verify_method: "FACE",
                device_serial: "ESSL-SULUR-001",
                device_display_name: "Pass Gate Desk 01",
                gate_id: "G1_PASS",
                approved_at: "2026-12-06T09:00:00Z",
              },
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/v1/visitors/passes") && method === "POST") {
          return new Response(JSON.stringify(ISSUED_VISITOR_PASS), {
            status: 200,
          });
        }
        return new Response("{}", { status: 200 });
      }
    );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <Theme theme={themes[defaultThemeSlug]} mode="dark">
        <VisitorRfidAndBaTab
          me={SENTRY_ME}
          token="sentry-jwt"
          activePolicy={null}
        />
      </Theme>
    );

    // Wait for RFID pool to load in Domestic Green default mode
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: /RFID Card 001/i })
      ).toBeInTheDocument();
    });
    expect(
      screen.getByRole("button", { name: /RFID Card 002/i })
    ).toBeDisabled();

    // Decode offline QR -> shows [Aadhaar Redacted] & populates Visitor Full Name
    fireEvent.change(
      screen.getByLabelText(/Offline Govt QR \/ Secure QR Payload/i),
      { target: { value: "MOCK-OFFLINE-QR-BYTES" } }
    );
    fireEvent.click(screen.getByRole("button", { name: /Decode QR in RAM/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/QR Verified · \[Aadhaar Redacted\]/i)
      ).toBeInTheDocument();
    });

    // Switch to Technical Zone (Red) -> shows Mandatory Escort alert and Red RFID card 161
    fireEvent.click(
      screen.getByRole("radio", {
        name: /Technical Zone \(Red — Escort Mandatory\)/i,
      })
    );

    await waitFor(() => {
      expect(
        screen.getByText(/Mandatory Escort Enforcement Active/i)
      ).toBeInTheDocument();
      expect(
        screen.getByRole("button", { name: /RFID Card 161/i })
      ).toBeInTheDocument();
    });

    // Fill host without escort -> button remains aria-disabled
    fireEvent.change(screen.getByLabelText(/^Host Identity UUID/i), {
      target: { value: "11111111-1111-4111-8111-111111111111" },
    });
    fireEvent.change(screen.getByLabelText(/Host Quarter or Unit/i), {
      target: { value: "Qtr 14-B" },
    });

    const issueBtn = screen.getByRole("button", {
      name: /Issue Visitor Pass \(Biometric Seal\)/i,
    });
    expect(issueBtn).toHaveAttribute("aria-disabled", "true");

    // Link Escort & select Red card 161
    fireEvent.change(
      screen.getByLabelText(/^Mandatory Authorised Escort Identity UUID/i),
      { target: { value: "22222222-2222-4222-8222-222222222222" } }
    );
    const tile161 = screen.getByRole("button", { name: /RFID Card 161/i });
    fireEvent.click(tile161);
    expect(tile161).toHaveAttribute("aria-selected", "true");
    expect(issueBtn).not.toHaveAttribute("aria-disabled", "true");

    fireEvent.click(issueBtn);

    // Enter Authorizer Biometric Ticket in modal for Gate Sentry desk flow
    await waitFor(() => {
      expect(
        screen.getByLabelText(/Approver Ticket Override/i)
      ).toBeInTheDocument();
    });
    const confirmBtn = screen.getByRole("button", { name: /Confirm & Execute/i });
    expect(confirmBtn).toHaveAttribute("aria-disabled", "true");

    fireEvent.change(screen.getByLabelText(/Approver Ticket Override/i), {
      target: { value: "BIO-VISITOR-161" },
    });
    expect(confirmBtn).not.toHaveAttribute("aria-disabled", "true");
    fireEvent.click(confirmBtn);

    // Assert printable visitor gate pass card is displayed
    await waitFor(() => {
      const printable = screen.getByTestId("printable-visitor-pass");
      expect(printable).toHaveTextContent("VP-2026-0161");
      expect(printable).toHaveTextContent("Rohan Sharma");
      expect(printable).toHaveTextContent("[Aadhaar Redacted]");
      expect(
        screen.getByRole("button", { name: /Print Visitor Pass/i })
      ).toBeInTheDocument();
    });
  });
});
