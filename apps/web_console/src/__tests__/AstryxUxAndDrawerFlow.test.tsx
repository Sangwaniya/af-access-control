import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  DeviceResponse,
  GateAccessWindowResponse,
  IdentityDetailResponse,
  OperatorMeResponse,
  StationPolicyPayload,
} from "../api/types";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { EntityInspectorDrawer } from "../components/EntityInspectorDrawer";
import { EnrollmentAndQrRenewTab } from "../pages/EnrollmentAndQrRenewTab";
import { PolicyAndRuleStudioTab } from "../pages/PolicyAndRuleStudioTab";
import { CUSTOM_SHIFTS_STORAGE_KEY } from "../utils/shiftWindows";

const ADMIN_ME: OperatorMeResponse = {
  operator_id: "op-admin-1",
  service_no: "IAF-10001",
  full_name: "Wg Cdr R. Menon",
  rank: "Wg Cdr",
  role: "MASTER_ADMIN",
  can_approve_passes: true,
  effective_capabilities: [],
};

const SAMPLE_POLICY_PAYLOAD: StationPolicyPayload = {
  school_student_biometric_required: true,
  visitor_escort_zones: ["TECHNICAL_RED"],
  provisional_pv_allowed: true,
  provisional_pv_grace_days: 30,
  veteran_fast_track_enabled: true,
  veteran_fast_track_gates: ["G6_WELFARE"],
  default_duplicate_cooldown_sec: 60,
  category_cooldown_overrides: {},
  max_validity_days_by_category: { MES_WORKER: 180 },
  vehicle_yellow_warning_days: 30,
  vehicle_include_month_end_horizon: true,
  late_exit_action_mode: "ALLOW_WITH_ALERT",
  watchdog_shift_grace_minutes: 30,
  watchdog_max_outsider_hours: 14,
  watchdog_max_vehicle_hours: 18,
  custom_field_definitions: [],
};

const SAMPLE_WINDOWS: GateAccessWindowResponse[] = [
  {
    id: "win-1",
    window_code: "DAY_SHIFT",
    adms_timezone_id: 2,
    display_name: "Day Work Shift",
    start_time_ist: "06:00",
    end_time_ist: "19:00",
    allowed_weekdays: [0, 1, 2, 3, 4, 5],
    allowed_gate_ids: ["G1_TRICHY", "G2_MAIN"],
    is_active: true,
    updated_by_service_no: "IAF-10001",
    updated_at: "2026-12-06T00:00:00Z",
    adms_command_preview: "TIMEZONE 2",
  },
];

const SAMPLE_DEVICES: DeviceResponse[] = [
  {
    id: "dev-desk-1",
    serial_number: "ESSL-SULUR-001",
    mac_address: null,
    display_name: "Pass Gate Desk 01",
    gate_id: "PASS_SECTION",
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
];

const SAMPLE_IDENTITY: IdentityDetailResponse = {
  id: "id-contractor-1",
  device_pin: 100042,
  display_pass_code: "MES-8821.C1",
  enrollment_module: "CONTRACTOR_INSTITUTIONAL",
  category: "MES_WORKER",
  status: "ACTIVE",
  service_or_emp_no: "MES-8821",
  rank_or_title: "Technician",
  full_name: "S. Ramesh",
  unit_or_org: "MES SULUR",
  trade_or_branch: "Electrical",
  residency_type: "OUTSIDE_CIVIL",
  quarter_or_address: "Sulur Town",
  phone: "9894011223",
  rfid_card_no: null,
  is_govt_employee: false,
  pv_status: "VERIFIED",
  pv_reference_no: "CBE-2026-991",
  pv_valid_until: "2027-06-30",
  gov_id_verified_offline: true,
  gov_id_type: "Labour Permit",
  valid_from: "2026-12-01",
  valid_until: "2026-12-31",
  presence_state: "INSIDE",
  last_accepted_punch_at: "2026-12-06T08:15:00Z",
  last_gate_id: "G2_MAIN",
  last_device_serial: "ESSL-G2-IN-01",
  enrolled_at_device_serial: "ESSL-SULUR-001",
  enrolled_at_device_name: "Pass Gate Desk 01",
  custom_metadata: {},
  approval_lineage: {
    created_approval: {
      approver_identity_id: "op-admin-1",
      approver_service_no: "IAF-10001",
      approver_rank: "Wg Cdr",
      approver_full_name: "R. Menon",
      verify_method: "FACE",
      device_serial: "ESSL-SULUR-001",
      device_display_name: "Pass Gate Desk 01",
      approved_at: "2026-12-01T09:00:00Z",
    },
    last_renewal_approval: null,
    sponsor_service_no: "IAF-31892",
    sponsor_full_name: "A. Nair",
    active_sponsors: [
      {
        link_id: "link-1",
        sponsor_identity_id: "sp-1",
        sponsor_display_pass_code: "IAF-31892",
        sponsor_service_or_emp_no: "IAF-31892",
        sponsor_rank_or_title: "Sqn Ldr",
        sponsor_full_name: "A. Nair",
        sponsor_type: "LABOUR_SUPERVISOR",
        relationship_label: "CONTRACT_WORKER",
        quarter_no: "14-B",
        is_primary_sponsor: true,
        is_active: true,
        linked_at: "2026-12-01T09:00:00Z",
      },
    ],
  },
  gate_permissions: [
    {
      id: "gp-1",
      identity_id: "id-contractor-1",
      gate_id: "G2_MAIN",
      window_code: "DAY_SHIFT",
      is_allowed: true,
      updated_by_service_no: "IAF-10001",
      updated_at: "2026-12-01T09:00:00Z",
    },
  ],
  school_links: [],
  created_at: "2026-12-01T09:00:00Z",
  updated_at: "2026-12-06T08:15:00Z",
};

describe("AstryxUxAndDrawerFlow", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("guides enrollment across 3 steps and processes Fast Month-End QR Scanner renewals", async () => {
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();

        if (url.includes("/api/v1/access-windows")) {
          return new Response(JSON.stringify(SAMPLE_WINDOWS), { status: 200 });
        }
        if (url.includes("/api/v1/devices")) {
          return new Response(JSON.stringify(SAMPLE_DEVICES), { status: 200 });
        }
        if (url.includes("/api/v1/identities")) {
          return new Response(JSON.stringify([SAMPLE_IDENTITY]), {
            status: 200,
          });
        }
        if (url.includes("/api/v1/lifecycle/qr-slip/resolve")) {
          return new Response(JSON.stringify(SAMPLE_IDENTITY), { status: 200 });
        }
        if (url.includes("/latest-approver-ticket")) {
          return new Response(
            JSON.stringify({
              serial_number: "ESSL-SULUR-001",
              available: true,
              ticket: "BIO-QR-BATCH-1",
              expires_in_sec: 45,
              approver_stamp: SAMPLE_IDENTITY.approval_lineage.created_approval,
            }),
            { status: 200 }
          );
        }
        if (
          url.includes("/api/v1/lifecycle/batch-renew") &&
          method === "POST"
        ) {
          return new Response(
            JSON.stringify({
              renewed_count: 1,
              renewed_pass_codes: ["MES-8821.C1"],
              approver_stamp: SAMPLE_IDENTITY.approval_lineage.created_approval,
            }),
            { status: 200 }
          );
        }
        return new Response("{}", { status: 200 });
      }
    );
    vi.stubGlobal("fetch", fetchMock);

    const { container } = render(
      <ConsoleProviders mode="dark">
        <EnrollmentAndQrRenewTab
          me={ADMIN_ME}
          token="admin-jwt"
          activePolicy={SAMPLE_POLICY_PAYLOAD}
        />
      </ConsoleProviders>
    );

    // Station Personnel shows all fields by default
    expect(
      screen.getByRole("heading", { name: /Pass Section & Enrollment/i })
    ).toBeInTheDocument();
    expect(screen.getByLabelText(/Rank or Role Title/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Unit \/ Squadron \/ Organization/i)).toBeInTheDocument();
    expect(screen.getByLabelText(/Trade \/ Branch \/ Skill/i)).toBeInTheDocument();

    // Required fields show '*' marker (with hidden bullet separator) and no Required/Optional text
    expect(screen.queryByText(/^(Required|Optional)$/i)).not.toBeInTheDocument();
    const fieldLabelStars = Array.from(
      container.querySelectorAll(".astryx-field-label > span:not([dir])")
    ).map((el) => el.textContent?.trim() ?? "");
    expect(fieldLabelStars.some((txt) => txt.endsWith("*"))).toBe(true);
    expect(fieldLabelStars).not.toContain("Required");
    expect(fieldLabelStars).not.toContain("Optional");

    // Step 0 -> pick Contractors & Shops card and enter Full Name + Permit No
    fireEvent.click(
      screen.getByRole("checkbox", { name: /Contractors & Shops/i })
    );
    fireEvent.change(screen.getByLabelText(/Full Legal Name/i), {
      target: { value: "S. Ramesh" },
    });
    fireEvent.change(screen.getByLabelText(/Contractor \/ Permit No/i), {
      target: { value: "MES-8821" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Next: Sponsor & Gate Matrix/i })
    );

    // Step 1 -> Advance to Step 2
    await waitFor(() => {
      expect(
        screen.getByText(/Gate & Shift-Window Permission Matrix/i)
      ).toBeInTheDocument();
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Next: Review & Biometric Seal/i })
    );

    await waitFor(() => {
      expect(
        screen.getByRole("heading", { name: /Review & Authorizer Biometric Seal/i })
      ).toBeInTheDocument();
      expect(screen.getByText("S. Ramesh")).toBeInTheDocument();
    });

    // Switch to QR Scanner Mode -> scan QR slip & execute batch renew
    fireEvent.click(
      screen.getByRole("radio", { name: /QR Scanner Mode/i })
    );
    fireEvent.change(
      screen.getByLabelText(/Scan Signed QR Slip Token & Press Enter/i),
      { target: { value: "AFSSULUR:V1:TOKEN-8821" } }
    );
    fireEvent.click(
      screen.getByRole("button", { name: /Resolve & Queue Pass/i })
    );

    await waitFor(() => {
      expect(screen.getByText("MES-8821.C1")).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Biometric Batch Renew \(1 Passes\)/i })
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Verified: Wg Cdr R\. Menon/i)
      ).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /Confirm & Execute/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/Batch renewed 1 pass\(es\).*MES-8821\.C1/i)
      ).toBeInTheDocument();
    });
  }, 15000);

  it("renders EntityInspectorDrawer lineage and triggers FRT capture", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/documents")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url.includes("/enroll-status")) {
        return new Response(
          JSON.stringify({
            serial_number: "ESSL-SULUR-001",
            subject_id: "id-contractor-1",
            subject_kind: "IDENTITY",
            device_pin: 100042,
            face_enrolled: false,
            fingerprint_enrolled: false,
            captured_since_start: false,
            captured_kinds: [],
            queue_status: null,
            last_error: null,
            credentials: [],
          }),
          { status: 200 }
        );
      }
      if (url.includes("/trigger-enroll")) {
        return new Response(
          JSON.stringify({
            serial_number: "ESSL-SULUR-001",
            identity_id: "id-contractor-1",
            device_pin: 100042,
            bio_type: 9,
            slot_no: 0,
            queued_commands: 2,
            cmd_ids: [101, 102],
          }),
          { status: 200 }
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="dark">
        <EntityInspectorDrawer
          entity={{ kind: "IDENTITY", data: SAMPLE_IDENTITY }}
          me={ADMIN_ME}
          token="admin-jwt"
          windows={SAMPLE_WINDOWS}
          devices={SAMPLE_DEVICES}
          onClose={() => {}}
          onEntityUpdated={() => {}}
          onDataChanged={() => {}}
        />
      </ConsoleProviders>
    );

    expect(screen.getByText(/Technician S\. Ramesh/i)).toBeInTheDocument();
    expect(screen.getAllByText(/MES-8821\.C1/i).length).toBeGreaterThanOrEqual(1);
    expect(screen.getByText(/Qtr: 14-B/i)).toBeInTheDocument();

    fireEvent.click(
      screen.getByRole("button", { name: /Manage \/ Re-Register FRT Biometrics/i })
    );

    const scanBtn = await screen.findByRole("button", { name: /Scan Face \(60s\)/i });
    fireEvent.click(scanBtn);

    await waitFor(() => {
      expect(
        screen.getByText(/FRT ESSL-SULUR-001 activated for FACE scan \(60s window\)/i)
      ).toBeInTheDocument();
    });
  });

  it("displays plain-English IF -> THEN rule preview and guards Tarang Shakti with 2-step arming", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/policies/active")) {
        return new Response(
          JSON.stringify({
            version_no: 2,
            policy_id: "pol-2",
            is_active: true,
            change_summary: "Active station policy",
            policy_payload: SAMPLE_POLICY_PAYLOAD,
            created_by_service_no: "IAF-10001",
            approver_stamp: null,
            created_at: "2026-12-06T00:00:00Z",
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/policies/roles/")) {
        return new Response(
          JSON.stringify({ role: "GATE_SENTRY", grants: [] }),
          { status: 200 }
        );
      }
      return new Response(JSON.stringify([]), { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="dark">
        <PolicyAndRuleStudioTab me={ADMIN_ME} token="admin-jwt" />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(
        screen.getByText(
          /IF Any pass holder scans at Technical Gate \(G5\).*Require Mandatory Breathalyzer/i
        )
      ).toBeInTheDocument();
    });

    // Step 1/2 arms confirmation box instead of immediately opening Biometric Modal
    fireEvent.click(
      screen.getByRole("button", {
        name: /Arm Tarang Shakti Scramble \(Step 1\/2\)/i,
      })
    );
    expect(
      screen.getByText(/Confirm Emergency Surge Activation \(Step 2\/2\)/i)
    ).toBeInTheDocument();
  });

  it("provides rich shift presets and persists user-created custom shift timings locally", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/access-windows")) {
        return new Response(JSON.stringify(SAMPLE_WINDOWS), { status: 200 });
      }
      if (url.includes("/api/v1/devices")) {
        return new Response(JSON.stringify(SAMPLE_DEVICES), { status: 200 });
      }
      if (url.includes("/api/v1/identities")) {
        return new Response(JSON.stringify([SAMPLE_IDENTITY]), {
          status: 200,
        });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="dark">
        <EnrollmentAndQrRenewTab
          me={ADMIN_ME}
          token="admin-jwt"
          activePolicy={SAMPLE_POLICY_PAYLOAD}
        />
      </ConsoleProviders>
    );

    fireEvent.click(
      screen.getByRole("checkbox", { name: /Contractors & Shops/i })
    );
    fireEvent.change(screen.getByLabelText(/Full Legal Name/i), {
      target: { value: "Hangar Electrician" },
    });
    fireEvent.change(screen.getByLabelText(/Contractor \/ Permit No/i), {
      target: { value: "MES-9901" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Next: Sponsor & Gate Matrix/i })
    );

    await waitFor(() => {
      expect(
        screen.getByText(/Gate & Shift-Window Permission Matrix/i)
      ).toBeInTheDocument();
    });

    // Built-in presets appear alongside 24x7 Unbounded Shift
    const bulkShiftListbox = screen.getByRole("listbox", {
      name: /Apply Shift to All Permitted/i,
      hidden: true,
    });
    expect(bulkShiftListbox.textContent).toContain("Morning Watch (Shift A)");
    expect(bulkShiftListbox.textContent).toContain("Night Watch (Shift C)");

    // Open Custom Shift Manager and save a new local shift
    fireEvent.click(
      screen.getByRole("button", { name: /\+ New Custom Shift/i })
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Custom Shift Timings & Station Library/i)
      ).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: "09:00–18:00" }));
    fireEvent.change(screen.getByLabelText(/Shift Display Name/i), {
      target: { value: "Hangar Tech Shift" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Save Custom Shift Locally/i })
    );

    await waitFor(() => {
      expect(
        screen.getByText(/Saved custom shift "Hangar Tech Shift" \(09:00–18:00 IST\) locally/i)
      ).toBeInTheDocument();
    });

    const stored = window.localStorage.getItem(CUSTOM_SHIFTS_STORAGE_KEY);
    expect(stored).toContain("Hangar Tech Shift");

    fireEvent.click(screen.getByRole("button", { name: "Done" }));
    expect(
      screen.getByRole("listbox", {
        name: /Apply Shift to All Permitted/i,
        hidden: true,
      }).textContent
    ).toContain("Hangar Tech Shift (09:00–18:00 IST · Saved)");

    // Remount cleanly and verify custom shift stays available from localStorage
    cleanup();
    render(
      <ConsoleProviders mode="dark">
        <EnrollmentAndQrRenewTab
          me={ADMIN_ME}
          token="admin-jwt"
          activePolicy={SAMPLE_POLICY_PAYLOAD}
        />
      </ConsoleProviders>
    );

    fireEvent.click(
      screen.getByRole("checkbox", { name: /Contractors & Shops/i })
    );
    fireEvent.change(screen.getByLabelText(/Full Legal Name/i), {
      target: { value: "Hangar Technician Two" },
    });
    fireEvent.change(screen.getByLabelText(/Contractor \/ Permit No/i), {
      target: { value: "MES-9902" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Next: Sponsor & Gate Matrix/i })
    );

    await waitFor(() => {
      expect(
        screen.getByRole("listbox", {
          name: /Apply Shift to All Permitted/i,
          hidden: true,
        }).textContent
      ).toContain("Hangar Tech Shift (09:00–18:00 IST · Saved)");
    });
  });

  it("enrolls Family Dependents by linking Sponsor Employee first, hiding Rank/Unit/Trade, and auto-filling from Card/QR", async () => {
    const sponsorCandidate: IdentityDetailResponse = {
      ...SAMPLE_IDENTITY,
      id: "sponsor-11111",
      display_pass_code: "11111",
      service_or_emp_no: "11111",
      full_name: "Vikas Kumar",
      rank_or_title: "Sqn Ldr",
      unit_or_org: "43 WING OPS",
      category: "IAF_SERVING",
      enrollment_module: "MASTER_PERSONNEL",
      quarter_or_address: "Qtr 22-A",
    };

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/access-windows")) {
        return new Response(JSON.stringify(SAMPLE_WINDOWS), { status: 200 });
      }
      if (url.includes("/api/v1/devices")) {
        return new Response(JSON.stringify(SAMPLE_DEVICES), { status: 200 });
      }
      if (url.includes("/api/v1/identities")) {
        return new Response(JSON.stringify([sponsorCandidate]), { status: 200 });
      }
      if (url.includes("/api/v1/visitors/parse-offline-qr") && method === "POST") {
        return new Response(
          JSON.stringify({
            full_name: "Ananya Kumar",
            year_of_birth: 1995,
            gender: "F",
            locality_city_state: "Sulur, Coimbatore, Tamil Nadu",
            embedded_photo_b64: null,
            id_redaction_marker: "[Aadhaar Redacted]",
            verified_offline_qr: true,
          }),
          { status: 200 }
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="dark">
        <EnrollmentAndQrRenewTab
          me={ADMIN_ME}
          token="admin-jwt"
          activePolicy={SAMPLE_POLICY_PAYLOAD}
        />
      </ConsoleProviders>
    );

    // Switch to Family Dependents module
    fireEvent.click(
      screen.getByRole("checkbox", { name: /Family Dependents/i })
    );

    // Rank/Unit/Trade fields must be omitted for Family Dependents
    expect(screen.queryByLabelText(/Rank or Role Title/i)).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText(/Unit \/ Squadron \/ Organization/i)
    ).not.toBeInTheDocument();
    expect(
      screen.queryByLabelText(/Trade \/ Branch \/ Skill/i)
    ).not.toBeInTheDocument();

    // Sponsor Search appears FIRST and lets clerk find & select by ID No
    fireEvent.change(
      screen.getByLabelText(/Search Employee by ID No or Name/i),
      { target: { value: "11111" } }
    );
    fireEvent.click(screen.getByRole("button", { name: /^Search$/i }));

    await waitFor(() => {
      expect(screen.getByText(/Vikas Kumar/i)).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: /^Select$/i }));

    await waitFor(() => {
      expect(
        screen.getByText(/Linked Employee: Sqn Ldr Vikas Kumar \(11111\)/i)
      ).toBeInTheDocument();
    });

    // Open Fetch Details from Card / QR dialog and auto-fill Name & Permanent Address
    fireEvent.click(
      screen.getByRole("button", { name: /Fetch Details from Card \/ QR/i })
    );
    await waitFor(() => {
      expect(screen.getByText(/Air-Gapped Card \/ QR Reader Ready/i)).toBeInTheDocument();
    });
    fireEvent.change(screen.getByLabelText(/Card \/ Offline QR Payload/i), {
      target: { value: '{"name":"Ananya Kumar","loc":"Sulur, Coimbatore"}' },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Read Card \/ Decode QR/i })
    );
    await waitFor(() => {
      expect(screen.getByText(/Extracted Offline Demographics/i)).toBeInTheDocument();
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Apply to Pass Form/i })
    );

    await waitFor(() => {
      expect(screen.getByLabelText(/Full Legal Name/i)).toHaveValue(
        "Ananya Kumar"
      );
      expect(screen.getByLabelText(/Permanent Address/i)).toHaveValue(
        "Sulur, Coimbatore, Tamil Nadu"
      );
    });

    // Advance cleanly to Step 1 and Step 2 without re-asking Sponsor
    fireEvent.click(
      screen.getByRole("button", { name: /Next: Sponsor & Gate Matrix/i })
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Linked Sponsor: Sqn Ldr Vikas Kumar \(11111\) · Relationship: SPOUSE/i)
      ).toBeInTheDocument();
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Next: Review & Biometric Seal/i })
    );
    await waitFor(() => {
      expect(
        screen.getByRole("heading", { name: /Review & Authorizer Biometric Seal/i })
      ).toBeInTheDocument();
      expect(screen.getByText("Sulur, Coimbatore, Tamil Nadu")).toBeInTheDocument();
    });
  });
});
