import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { App } from "../App";
import { setStoredOperatorToken } from "../api/client";
import type {
  ActiveGovernanceBootstrapResponse,
  ApprovalLineageSummary,
  OperatorMeResponse,
} from "../api/types";
import { ApprovalLineageCard } from "../components/ApprovalLineageCard";
import { BiometricApproverModal } from "../components/BiometricApproverModal";

afterEach(() => {
  cleanup();
  window.sessionStorage.clear();
  window.localStorage.clear();
  window.history.pushState({}, "", "/");
  vi.restoreAllMocks();
});

function buildBootstrap(
  extraGrants: Partial<ActiveGovernanceBootstrapResponse> = {}
): ActiveGovernanceBootstrapResponse {
  return {
    active_policy: {
      version_no: 1,
      policy_id: "00000000-0000-4000-8000-000000000001",
      is_active: true,
      change_summary: "Initial default station operational policy (v1)",
      created_by_service_no: "SYSTEM_BOOTSTRAP",
      approver_stamp: null,
      created_at: "2026-12-06T00:00:00Z",
      policy_payload: {
        school_student_biometric_required: false,
        visitor_escort_zones: ["TECHNICAL_RED"],
        provisional_pv_allowed: true,
        provisional_pv_grace_days: 30,
        veteran_fast_track_enabled: true,
        veteran_fast_track_gates: ["G6_WELFARE", "G2_MAIN"],
        default_duplicate_cooldown_sec: 60,
        category_cooldown_overrides: {},
        max_validity_days_by_category: { IAF_SERVING: 1827 },
        vehicle_yellow_warning_days: 30,
        vehicle_include_month_end_horizon: true,
        late_exit_action_mode: "ALLOW_WITH_ALERT",
        watchdog_shift_grace_minutes: 15,
        watchdog_max_outsider_hours: 14,
        watchdog_max_vehicle_hours: 16,
        custom_field_definitions: [],
      },
    },
    gate_capabilities: [
      {
        gate_id: "G2_MAIN",
        posture_level: "LEVEL_3_STANDARD",
        biometric_face_enabled: true,
        biometric_finger_enabled: true,
        rfid_card_enabled: true,
        anpr_enforcement_enabled: true,
        block_yellow_vehicles: false,
        tv_wall_broadcast_enabled: true,
        time_window_check_enabled: true,
        random_ba_check_pct: 0,
        degraded_reason: null,
        auto_restore_at: null,
        is_auto_restored: false,
        updated_by_service_no: "SYSTEM_BOOTSTRAP",
        approver_stamp: null,
        updated_at: "2026-12-06T00:00:00Z",
      },
    ],
    custom_rules: [],
    role_capability_grants: [],
    role_capability_matrix: {},
    ...extraGrants,
  };
}

describe("ApprovalLineageCard, Role-Gated Workspaces & BiometricApproverModal", () => {
  it("renders original creator, last renewing approver, and multi-house sponsors", () => {
    const lineage: ApprovalLineageSummary = {
      created_approval: {
        approver_identity_id: "11111111-1111-4111-8111-111111111111",
        approver_service_no: "28491-F",
        approver_rank: "Sqn Ldr",
        approver_full_name: "A. KRISHNAN",
        verify_method: "FACE",
        device_serial: "ESSL-SULUR-001",
        device_display_name: "Pass Gate Counter 1",
        approved_at: "2026-01-10T09:15:00Z",
      },
      last_renewal_approval: {
        approver_identity_id: "22222222-2222-4222-8222-222222222222",
        approver_service_no: "CMD-ADMIN",
        approver_rank: "Gp Capt",
        approver_full_name: "V. SUBRAMANIAN",
        verify_method: "FINGERPRINT",
        device_serial: "ESSL-SULUR-002",
        device_display_name: "Pass Section Admin Desk",
        approved_at: "2026-12-01T11:30:00Z",
      },
      sponsor_service_no: "29001-A",
      sponsor_full_name: "MEERA NAIR",
      active_sponsors: [
        {
          link_id: "33333333-3333-4333-8333-333333333333",
          sponsor_identity_id: "44444444-4444-4444-8444-444444444444",
          sponsor_display_pass_code: "29001-A",
          sponsor_service_or_emp_no: "29001-A",
          sponsor_full_name: "MEERA NAIR",
          sponsor_rank_or_title: "Wg Cdr",
          sponsor_type: "AF_PERSONNEL",
          relationship_label: "HOUSEKEEPING",
          quarter_no: "P-12/A",
          is_primary_sponsor: true,
          is_active: true,
          linked_at: "2026-01-10T09:15:00Z",
        },
        {
          link_id: "55555555-5555-4555-8555-555555555555",
          sponsor_identity_id: "66666666-6666-4666-8666-666666666666",
          sponsor_display_pass_code: "29002-B",
          sponsor_service_or_emp_no: "29002-B",
          sponsor_full_name: "R. VENKAT",
          sponsor_rank_or_title: "Flt Lt",
          sponsor_type: "AF_PERSONNEL",
          relationship_label: "COOK",
          quarter_no: "P-14/B",
          is_primary_sponsor: false,
          is_active: true,
          linked_at: "2026-03-01T09:15:00Z",
        },
      ],
    };

    render(<ApprovalLineageCard lineage={lineage} qrVersion={3} />);

    expect(screen.getByText(/Sqn Ldr A\. KRISHNAN/)).toBeInTheDocument();
    expect(screen.getByText(/Gp Capt V\. SUBRAMANIAN/)).toBeInTheDocument();
    expect(screen.getByText("FACE")).toBeInTheDocument();
    expect(screen.getByText("FINGERPRINT")).toBeInTheDocument();
    expect(screen.getByText(/Qtr: P-12\/A/)).toBeInTheDocument();
    expect(screen.getByText(/Qtr: P-14\/B/)).toBeInTheDocument();
    expect(screen.getByText("PRIMARY")).toBeInTheDocument();
    expect(screen.getByText("QR Slip v3")).toBeInTheDocument();
  });

  it("hides Enrollment, Devices, and Policy Studio from GATE_SENTRY while rendering full Studio for MASTER_ADMIN", async () => {
    const sentryMe: OperatorMeResponse = {
      operator_id: "aaaa1111-1111-4111-8111-111111111111",
      service_no: "SENTRY-01",
      rank: "Sgt",
      full_name: "MANOJ KUMAR",
      role: "GATE_SENTRY",
      can_approve_passes: false,
      effective_capabilities: [
        "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET",
        "RUN_WATCHDOG_AND_ACK_ALERTS",
      ],
    };

    const mockFetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/v1/auth/me")) {
        return { ok: true, status: 200, json: async () => sentryMe };
      }
      if (url.startsWith("/api/v1/policies/active")) {
        return { ok: true, status: 200, json: async () => buildBootstrap() };
      }
      if (url.startsWith("/api/v1/command/presence-summary")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            as_of_utc: "2026-12-06T08:00:00Z",
            total_identities_inside: 5,
            quarter_residents_inside: 3,
            outside_workers_inside: 2,
            by_category_inside: {},
            active_visitors_inside: 1,
            visitors_by_zone: {},
            vehicles_inside: 2,
            open_watchdog_alerts: 0,
            critical_watchdog_alerts: 0,
          }),
        };
      }
      if (url.startsWith("/api/v1/command/reports/daily-summary")) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            report_date_ist: "2026-12-06",
            total_accepted_in: 5,
            total_accepted_out: 2,
            total_duplicate_ignored: 0,
            total_denied: 0,
            unique_personnel_seen: 5,
            unit_breakdown: [],
          }),
        };
      }
      return { ok: true, status: 200, json: async () => [] };
    });
    vi.stubGlobal("fetch", mockFetch);

    setStoredOperatorToken("afs1.sentry.token");
    window.history.pushState({}, "", "/app/command");
    render(<App />);

    await waitFor(() => {
      expect(screen.getAllByText("Station Live Command").length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.getByText("Visitors, 200-RFID & BA Check")).toBeInTheDocument();
    expect(screen.getByText("Vehicles & ANPR")).toBeInTheDocument();
    expect(
      screen.queryByText("Pass Section & Enrollment")
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText("38-FRT Devices & Queues")
    ).not.toBeInTheDocument();
    expect(screen.queryByText("Policy & Rule Studio")).not.toBeInTheDocument();
    expect(screen.queryByText("AFS SULUR • 43 WING")).not.toBeInTheDocument();
    expect(screen.queryByText("AIR-GAPPED LOCAL")).not.toBeInTheDocument();
    expect(screen.queryByText("SHA-256 Ledger: Restricted")).not.toBeInTheDocument();

    cleanup();

    const adminMe: OperatorMeResponse = {
      operator_id: "bbbb2222-2222-4222-8222-222222222222",
      service_no: "CMD-ADMIN",
      rank: "Gp Capt",
      full_name: "STATION COMMANDER",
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

    const adminFetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.startsWith("/api/v1/auth/me")) {
        return { ok: true, status: 200, json: async () => adminMe };
      }
      if (url.startsWith("/api/v1/policies/active")) {
        return { ok: true, status: 200, json: async () => buildBootstrap() };
      }
      if (url.startsWith("/api/v1/policies/versions")) {
        return {
          ok: true,
          status: 200,
          json: async () => [buildBootstrap().active_policy],
        };
      }
      return { ok: true, status: 200, json: async () => [] };
    });
    vi.stubGlobal("fetch", adminFetch);

    setStoredOperatorToken("afs1.admin.token");
    window.history.pushState({}, "", "/app/policy");
    render(<App />);

    await waitFor(() => {
      expect(screen.getAllByText("Policy & Rule Studio").length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.getByText("Pass Section & Enrollment")).toBeInTheDocument();
    const searchBtn = screen.getByRole("button", {
      name: /Search Pass \/ Plate \/ Visitor/i,
    });
    expect(searchBtn.querySelector("svg")).not.toBeNull();
    expect(searchBtn.textContent ?? "").not.toMatch(/^searchSearch/i);
    expect(screen.queryByText("AFS SULUR • 43 WING")).not.toBeInTheDocument();
    expect(screen.queryByText("Policy v1")).not.toBeInTheDocument();
    expect(
      screen.getByText(/Station Policy Governance Studio/)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/1-Click Tarang Shakti Emergency Gate/)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/Role Sub-Capability Permission Matrix/)
    ).toBeInTheDocument();

    // Verify Lite Mode toggle switches data-theme and persists in localStorage
    expect(document.documentElement.dataset.theme).toBe("dark");
    fireEvent.click(screen.getByRole("button", { name: /Lite Mode/i }));
    await waitFor(() => {
      expect(document.documentElement.dataset.theme).toBe("light");
      expect(window.localStorage.getItem("afs_sulur_color_mode")).toBe("light");
    });
    fireEvent.click(screen.getByRole("button", { name: /Dark Mode/i }));
    await waitFor(() => {
      expect(document.documentElement.dataset.theme).toBe("dark");
      expect(window.localStorage.getItem("afs_sulur_color_mode")).toBe("dark");
    });
  }, 15000);

  it("polls desk FRT latest-approver-ticket and attaches X-Approver-Biometric-Ticket on confirm", async () => {
    const onConfirm = vi.fn(async (ticket: string) => {
      await fetch("/api/v1/policies/active", {
        method: "PUT",
        headers: {
          "X-Approver-Biometric-Ticket": ticket,
        },
      });
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url === "/api/v1/devices") {
        return {
          ok: true,
          status: 200,
          json: async () => [
            {
              id: "1",
              serial_number: "ESSL-SULUR-001",
              mac_address: "02:43:53:00:00:01",
              display_name: "Pass Gate Counter 1",
              gate_id: "PASS_SECTION",
              lane_type: "PASS_COUNTER",
              operational_mode: "PASS_GATE_ENROLL_IN",
              dock_state: "OUTDOOR_MOUNTED",
              duplicate_cooldown_sec: 60,
              last_known_ip: "10.43.10.1",
              last_seen_at: null,
              attlog_stamp: "0",
              operlog_stamp: "0",
              is_enabled: true,
              created_at: "2026-12-06T00:00:00Z",
              updated_at: "2026-12-06T00:00:00Z",
            },
          ],
        };
      }
      if (
        url ===
        "/api/v1/adms/desks/ESSL-SULUR-001/latest-approver-ticket"
      ) {
        return {
          ok: true,
          status: 200,
          json: async () => ({
            serial_number: "ESSL-SULUR-001",
            available: true,
            ticket: "apv1.live_desk_payload.sig",
            expires_in_sec: 54,
            approver_stamp: {
              approver_identity_id: "11111111-1111-4111-8111-111111111111",
              approver_service_no: "AUTH-01",
              approver_rank: "Sqn Ldr",
              approver_full_name: "A. KRISHNAN",
              verify_method: "FACE",
              device_serial: "ESSL-SULUR-001",
              device_display_name: "Pass Gate Counter 1",
              approved_at: "2026-12-06T08:10:00Z",
            },
          }),
        };
      }
      return { ok: true, status: 200, json: async () => ({ ok: true }) };
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <BiometricApproverModal
        isOpen={true}
        actionLabel="Publish Station Policy v2"
        expectedAction="POLICY_GOVERNANCE_MUTATION"
        operatorRole="MASTER_ADMIN"
        token="afs1.admin.token"
        onConfirm={onConfirm}
        onCancel={() => undefined}
      />
    );

    await waitFor(() => {
      expect(screen.getByText(/Sqn Ldr A\. KRISHNAN/)).toBeInTheDocument();
    });
    expect(screen.getByText(/Expires in 54s/)).toBeInTheDocument();

    fireEvent.click(screen.getByRole("button", { name: "Confirm & Execute" }));

    await waitFor(() => {
      expect(onConfirm).toHaveBeenCalledWith(
        "apv1.live_desk_payload.sig",
        expect.objectContaining({ approver_service_no: "AUTH-01" })
      );
    });
    expect(fetchMock).toHaveBeenCalledWith(
      "/api/v1/policies/active",
      expect.objectContaining({
        headers: expect.objectContaining({
          "X-Approver-Biometric-Ticket": "apv1.live_desk_payload.sig",
        }),
      })
    );
  });
});
