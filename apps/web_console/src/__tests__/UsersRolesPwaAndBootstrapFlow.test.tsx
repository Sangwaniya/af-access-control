import { fireEvent, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  ApproverBiometricStatusResponse,
  DeviceResponse,
  GateAccessWindowResponse,
  IdentityDetailResponse,
  OperatorDetailResponse,
  OperatorMeResponse,
  StationPolicyPayload,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { EnrollmentAndQrRenewTab } from "../pages/EnrollmentAndQrRenewTab";
import { LoginScreen } from "../pages/LoginScreen";
import { UsersAndRolesTab } from "../pages/UsersAndRolesTab";

const ADMIN_ME: OperatorMeResponse = {
  operator_id: "op-admin-1",
  service_no: "ADMIN-01",
  rank: "Wg Cdr",
  full_name: "Station Master Admin",
  role: "MASTER_ADMIN",
  can_approve_passes: true,
  effective_capabilities: [
    "ENROLL_MASTER_PERSONNEL",
    "ENROLL_DEPENDENT_AND_DOMESTIC",
    "ENROLL_CONTRACTOR_AND_SCHOOL",
    "ISSUE_VISITOR_PASS",
    "REGISTER_AND_UPDATE_VEHICLE",
    "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET",
    "RUN_WATCHDOG_AND_ACK_ALERTS",
    "EXPORT_EVACUATION_AND_DAILY_REPORTS",
  ],
};

const SAMPLE_DESK_DEVICES: DeviceResponse[] = [
  {
    id: "dev-1",
    serial_number: "PASS-FRT-01",
    display_name: "Pass Section Counter 1",
    gate_id: "PASS_SECTION",
    lane_type: "PASS_COUNTER",
    operational_mode: "PASS_GATE_ENROLL_IN",
    dock_state: "OUTDOOR_MOUNTED",
    duplicate_cooldown_sec: 60,
    mac_address: "00:11:22:33:44:55",
    last_known_ip: "192.168.137.201",
    is_enabled: true,
    last_seen_at: "2026-12-11T10:00:00Z",
    attlog_stamp: "0",
    operlog_stamp: "0",
    created_at: "2026-12-06T00:00:00Z",
    updated_at: "2026-12-11T10:00:00Z",
  },
];

const SAMPLE_WINDOWS: GateAccessWindowResponse[] = [
  {
    id: "win-1",
    window_code: "ALL-DAY",
    adms_timezone_id: 1,
    display_name: "24x7 All Gates",
    start_time_ist: "00:00:00",
    end_time_ist: "23:59:00",
    allowed_weekdays: [0, 1, 2, 3, 4, 5, 6],
    allowed_gate_ids: ["G2_MAIN", "G5_TECH"],
    is_active: true,
    updated_by_service_no: "ADMIN-01",
    updated_at: "2026-12-06T00:00:00Z",
    adms_command_preview: "TIMEZONE 1",
  },
];

const SAMPLE_POLICY: StationPolicyPayload = {
  school_student_biometric_required: true,
  visitor_escort_zones: ["TECHNICAL_RED"],
  provisional_pv_allowed: true,
  provisional_pv_grace_days: 30,
  veteran_fast_track_enabled: true,
  veteran_fast_track_gates: ["G2_MAIN"],
  max_validity_days_by_category: {
    IAF_SERVING: 1827,
    MES_WORKER: 180,
  },
  default_duplicate_cooldown_sec: 60,
  category_cooldown_overrides: {},
  vehicle_yellow_warning_days: 30,
  vehicle_include_month_end_horizon: true,
  late_exit_action_mode: "ALLOW_WITH_ALERT",
  watchdog_shift_grace_minutes: 30,
  watchdog_max_outsider_hours: 14,
  watchdog_max_vehicle_hours: 18,
  custom_field_definitions: [],
};

describe("UsersRolesPwaAndBootstrapFlow", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("shows Admin ID+Password bootstrap before FRT bio exists, and locks it out once enrolled", async () => {
    let bioStatus: ApproverBiometricStatusResponse = {
      enrolled_officer_count: 0,
      enrolled_service_nos: [],
      bootstrap_password_allowed: true,
    };
    let confirmedTicket = "";

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/operators")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      if (url === "/api/v1/devices") {
        return new Response(JSON.stringify(SAMPLE_DESK_DEVICES), { status: 200 });
      }
      if (url === "/api/v1/auth/approver-biometric-status") {
        return new Response(JSON.stringify(bioStatus), { status: 200 });
      }
      if (url === "/api/v1/auth/approver-tickets/bootstrap-password" && method === "POST") {
        return new Response(
          JSON.stringify({
            ticket: "apv1.bootstrap-ticket.sig",
            expires_at: "2026-12-12T10:01:00Z",
            ttl_sec: 60,
            action: "PASS_APPROVAL",
            approver_stamp: {
              approver_identity_id: "op-admin-1",
              approver_service_no: "ADMIN-01",
              approver_rank: "Wg Cdr",
              approver_full_name: "Station Master Admin",
              verify_method: "FACE",
              device_serial: "BOOTSTRAP-PASSWORD",
              device_display_name: "Admin ID+Password Bootstrap",
              approved_at: "2026-12-12T10:00:00Z",
            },
          }),
          { status: 200 }
        );
      }
      if (url.includes("/latest-approver-ticket")) {
        return new Response(JSON.stringify({ serial_number: "PASS-FRT-01", available: false, ticket: null, approver_stamp: null, expires_in_sec: 0 }), { status: 200 });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const { rerender } = render(
      <ConsoleProviders mode="dark">
        <BiometricApproverModal
          isOpen
          actionLabel="Issue New Pass"
          expectedAction="PASS_APPROVAL"
          operatorRole="DATA_FEEDER"
          token="clerk-jwt"
          onConfirm={(ticket) => {
            confirmedTicket = ticket;
          }}
          onCancel={() => {}}
        />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(
        screen.getByText(/First-Time Setup Approval \(Admin \/ Verifier Password\)/i)
      ).toBeInTheDocument();
    });
    expect(screen.queryByRole("button", { name: /Mint Live Approver Stamp/i })).not.toBeInTheDocument();

    fireEvent.change(screen.getByLabelText(/Admin \/ Verifier Password/i), {
      target: { value: "Sulur@43Wing" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Verify ID & Password & Authorize/i })
    );

    await waitFor(() => {
      expect(confirmedTicket).toBe("apv1.bootstrap-ticket.sig");
    });

    // Once an officer enrolls FRT bio -> ID+password bootstrap disappears cleanly
    bioStatus = {
      enrolled_officer_count: 1,
      enrolled_service_nos: ["ADMIN-01"],
      bootstrap_password_allowed: false,
    };

    rerender(
      <ConsoleProviders mode="dark">
        <BiometricApproverModal
          isOpen={false}
          actionLabel="Issue New Pass"
          expectedAction="PASS_APPROVAL"
          operatorRole="MASTER_ADMIN"
          token="admin-jwt"
          onConfirm={() => {}}
          onCancel={() => {}}
        />
      </ConsoleProviders>
    );
    rerender(
      <ConsoleProviders mode="dark">
        <BiometricApproverModal
          isOpen
          actionLabel="Issue New Pass"
          expectedAction="PASS_APPROVAL"
          operatorRole="MASTER_ADMIN"
          token="admin-jwt"
          onConfirm={() => {}}
          onCancel={() => {}}
        />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(
        screen.getByText(/FRT lock active \(1 enrolled officer\)/i)
      ).toBeInTheDocument();
    });
    expect(screen.queryByLabelText(/Admin \/ Verifier Password/i)).not.toBeInTheDocument();
    expect(screen.queryByRole("button", { name: /Mint Live Approver Stamp/i })).not.toBeInTheDocument();
  });

  it("manages operators, roles, and pass area access / time validity in UsersAndRolesTab", async () => {
    const operators: OperatorDetailResponse[] = [
      {
        id: "op-clerk-1",
        service_no: "CLERK-01",
        rank: "Cpl",
        full_name: "RAVI KUMAR",
        role: "DATA_FEEDER",
        can_approve_passes: false,
        device_pin: null,
        is_active: true,
        face_enrolled: false,
        fingerprint_enrolled: false,
        biometric_count: 0,
        credentials: [],
        created_at: "2026-12-07T08:00:00Z",
      },
    ];
    const passHolders: IdentityDetailResponse[] = [
      {
        id: "id-mes-1",
        display_pass_code: "MES-0001",
        device_pin: 100105,
        enrollment_module: "CONTRACTOR_INSTITUTIONAL",
        category: "MES_WORKER",
        full_name: "GANESH ELECTRICIAN",
        rank_or_title: "Technician",
        unit_or_org: "MES",
        trade_or_branch: null,
        service_or_emp_no: "MES-0001",
        residency_type: "OUTSIDE_CIVIL",
        quarter_or_address: "Sulur",
        phone: "9894011223",
        rfid_card_no: null,
        is_govt_employee: false,
        pv_status: "VERIFIED",
        pv_reference_no: null,
        pv_valid_until: null,
        gov_id_verified_offline: false,
        gov_id_type: null,
        valid_from: "2026-12-10",
        valid_until: "2027-06-10",
        status: "ACTIVE",
        presence_state: "OUTSIDE",
        last_accepted_punch_at: null,
        last_gate_id: null,
        last_device_serial: null,
        enrolled_at_device_serial: "PASS-FRT-01",
        enrolled_at_device_name: "Pass Section Counter 1",
        custom_metadata: {},
        approval_lineage: {
          created_approval: {
            approver_identity_id: "op-admin-1",
            approver_service_no: "ADMIN-01",
            approver_rank: "Wg Cdr",
            approver_full_name: "Station Master Admin",
            verify_method: "FACE",
            device_serial: "PASS-FRT-01",
            device_display_name: "Pass Section Counter 1",
            approved_at: "2026-12-10T09:00:00Z",
          },
          last_renewal_approval: null,
          sponsor_service_no: null,
          sponsor_full_name: null,
          active_sponsors: [],
        },
        gate_permissions: [
          {
            id: "gp-1",
            identity_id: "id-mes-1",
            gate_id: "G2_MAIN",
            window_code: "ALL-DAY",
            is_allowed: true,
            updated_by_service_no: "ADMIN-01",
            updated_at: "2026-12-10T09:00:00Z",
          },
        ],
        school_links: [],
        created_at: "2026-12-10T09:00:00Z",
        updated_at: "2026-12-10T09:00:00Z",
      },
    ];

    let patchCalled = false;
    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url === "/api/v1/operators" && method === "GET") {
        return new Response(JSON.stringify(operators), { status: 200 });
      }
      if (url === "/api/v1/operators/op-clerk-1" && method === "PATCH") {
        patchCalled = true;
        return new Response(
          JSON.stringify({ ...operators[0], role: "PASS_AUTHORIZER", can_approve_passes: true }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/identities")) {
        return new Response(JSON.stringify(passHolders), { status: 200 });
      }
      if (url.includes("/api/v1/policies/roles/")) {
        return new Response(JSON.stringify({ role: "DATA_FEEDER", grants: [] }), { status: 200 });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="dark">
        <UsersAndRolesTab
          me={ADMIN_ME}
          token="admin-jwt"
          windows={SAMPLE_WINDOWS}
          devices={SAMPLE_DESK_DEVICES}
          refreshSignal={0}
          onInspectEntity={() => {}}
          onDataChanged={() => {}}
          onWindowsChanged={() => {}}
        />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(screen.getByText(/RAVI KUMAR/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Edit User \/ Role/i }));
    await waitFor(() => {
      expect(screen.getByText(/Edit User: CLERK-01/i)).toBeInTheDocument();
    });

    fireEvent.click(screen.getByRole("button", { name: /Save User Changes/i }));
    await waitFor(() => {
      expect(patchCalled).toBe(true);
    });

    // Switch to Pass Holders: Area Access, Validity & Shifts tab
    fireEvent.click(
      screen.getByRole("radio", { name: /Area Access, Validity & Shifts/i })
    );
    await waitFor(() => {
      expect(screen.getByText(/GANESH ELECTRICIAN/i)).toBeInTheDocument();
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Edit Gates, Shifts & Validity/i })
    );
    await waitFor(() => {
      expect(
        screen.getByText(/Edit Access, Shifts & Validity — MES-0001/i)
      ).toBeInTheDocument();
    });
  });

  it("enrolls contractor firm cleanly without manual permit ID and keeps explicit Install App buttons out of UI", async () => {
    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/access-windows")) {
        return new Response(JSON.stringify(SAMPLE_WINDOWS), { status: 200 });
      }
      if (url.includes("/api/v1/devices")) {
        return new Response(JSON.stringify(SAMPLE_DESK_DEVICES), { status: 200 });
      }
      if (url.includes("/api/v1/identities")) {
        return new Response(JSON.stringify([]), { status: 200 });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="dark">
        <LoginScreen onLoginSuccess={() => {}} />
        <EnrollmentAndQrRenewTab
          me={ADMIN_ME}
          token="admin-jwt"
          activePolicy={SAMPLE_POLICY}
        />
      </ConsoleProviders>
    );

    expect(
      screen.queryByRole("button", { name: /Install App/i })
    ).not.toBeInTheDocument();

    fireEvent.click(screen.getByRole("checkbox", { name: /Contractors & Shops/i }));
    fireEvent.click(
      screen.getByRole("button", {
        name: /\+ Create New Contractor \/ Agency \/ Shop Master Instead/i,
      })
    );
    expect(screen.queryByLabelText(/Contractor \/ Permit No/i)).not.toBeInTheDocument();
    fireEvent.change(screen.getByLabelText(/Full Legal Name/i), {
      target: { value: "CONTRACTOR NO MANUAL ID" },
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Next: Sponsor & Gate Matrix/i })
    );

    await waitFor(() => {
      expect(
        screen.getByText(/Gate & Shift-Window Permission Matrix/i)
      ).toBeInTheDocument();
    });
  });
});
