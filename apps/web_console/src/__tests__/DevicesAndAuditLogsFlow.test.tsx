import "@testing-library/jest-dom/vitest";
import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { getPermittedTabs } from "../App";
import type {
  AuditLedgerPageResponse,
  DeviceResponse,
  OperatorMeResponse,
  PendingAdmsDeviceResponse,
  WorkstationNodeResponse,
} from "../api/types";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { AuditLogsTab } from "../pages/AuditLogsTab";
import { DevicesAndQueuesTab } from "../pages/DevicesAndQueuesTab";
import { LoginScreen } from "../pages/LoginScreen";

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  window.sessionStorage.clear();
  vi.restoreAllMocks();
});

const ADMIN_ME: OperatorMeResponse = {
  operator_id: "00000000-0000-4000-8000-000000000001",
  service_no: "ADMIN-01",
  rank: "WG CDR",
  full_name: "Station Master Admin",
  role: "MASTER_ADMIN",
  can_approve_passes: true,
  effective_capabilities: [],
};

describe("DevicesAndAuditLogsFlow", () => {
  it("removes 55-inch Smart TV Kiosk controls from LoginScreen", () => {
    render(
      <ConsoleProviders mode="light">
        <LoginScreen onLoginSuccess={vi.fn()} />
      </ConsoleProviders>
    );

    expect(
      screen.getByRole("button", { name: /Sign In to Station Console/i })
    ).toBeInTheDocument();
    expect(screen.queryByText(/55" HDMI-2 Smart TV Kiosk/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/WALL_KIOSK Token/i)).not.toBeInTheDocument();
    expect(screen.queryByText(/Open Gate TV Wall/i)).not.toBeInTheDocument();
  });

  it("shows Audit Logs sidebar tab strictly to MASTER_ADMIN only", () => {
    const adminTabs = getPermittedTabs(ADMIN_ME).map((t) => t.id);
    expect(adminTabs).toContain("audit");
    expect(adminTabs).toContain("devices");

    for (const role of [
      "PASS_AUTHORIZER",
      "DATA_FEEDER",
      "GATE_SENTRY",
      "COMMAND_VIEWER",
    ] as const) {
      const tabs = getPermittedTabs({ ...ADMIN_ME, role }).map((t) => t.id);
      expect(tabs).not.toContain("audit");
    }
  });

  it("renders pending FRTs, PASS_SECTION devices, sync hold badge, and 4-role workstations", async () => {
    const pendingRows: PendingAdmsDeviceResponse[] = [
      {
        id: "11111111-1111-4111-8111-111111111111",
        serial_number: "FRT-NEW-202",
        mac_address: "AA:BB:CC:DD:EE:02",
        last_known_ip: "192.168.137.202",
        first_seen_at: "2026-12-12T01:00:00Z",
        last_seen_at: "2026-12-12T01:05:00Z",
        seen_count: 3,
        rejected_reason: "UNREGISTERED DEVICE",
      },
    ];
    const devices: DeviceResponse[] = [
      {
        id: "22222222-2222-4222-8222-222222222222",
        serial_number: "HHB5262900024",
        mac_address: "30:56:0F:DB:96:01",
        display_name: "Pass Section Counter 1",
        gate_id: "PASS_SECTION",
        lane_type: "PASS_COUNTER",
        operational_mode: "PASS_GATE_ENROLL_IN",
        dock_state: "OUTDOOR_MOUNTED",
        duplicate_cooldown_sec: 60,
        last_known_ip: "192.168.137.201",
        last_seen_at: "2026-12-12T01:05:00Z",
        attlog_stamp: "1",
        operlog_stamp: "1",
        is_enabled: true,
        sync_pending_gate_purge: true,
        created_at: "2026-12-12T00:00:00Z",
        updated_at: "2026-12-12T00:00:00Z",
      },
    ];
    const workstations: WorkstationNodeResponse[] = [
      {
        id: "33333333-3333-4333-8333-333333333333",
        workstation_code: "WKS-G2-MAIN",
        display_name: "Main Gate Ubuntu Workstation",
        assigned_gate_id: "G2_MAIN",
        lan_ip_address: "192.168.137.20",
        mac_address: "30:56:0F:DB:96:1E",
        workstation_role: "MAIN_GATE_WORKSTATION",
        is_enabled: true,
        is_hot_standby: true,
        operating_mode: "ONLINE_SYNCED",
        software_version: "1.0.0",
        outbox_pending_count: 0,
        last_heartbeat_at: "2026-12-12T01:05:00Z",
      },
    ];

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.endsWith("/api/v1/devices/pending")) {
        return new Response(JSON.stringify(pendingRows), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/devices")) {
        return new Response(JSON.stringify(devices), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/edge-sync/nodes")) {
        return new Response(JSON.stringify(workstations), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      if (url.endsWith("/api/v1/adms/queues")) {
        return new Response(JSON.stringify([]), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("[]", { status: 200 });
    });

    render(
      <ConsoleProviders mode="light">
        <DevicesAndQueuesTab me={ADMIN_ME} token="tok-admin" />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(screen.getByText(/Pending Hardware Approvals \(1\)/i)).toBeInTheDocument();
    });
    expect(screen.getByText("FRT-NEW-202")).toBeInTheDocument();
    expect(screen.getByText("Pass Section Counter 1")).toBeInTheDocument();
    expect(screen.getByText("SYNC PENDING — PUNCHES HELD")).toBeInTheDocument();
    expect(screen.getByText("Main Gate Ubuntu Workstation")).toBeInTheDocument();
    expect(screen.getAllByText("Main Gate Workstation").length).toBeGreaterThanOrEqual(1);
    expect(
      screen.queryByText(/55" HDMI-2 Gate Smart TV Kiosk Provisioning/i)
    ).not.toBeInTheDocument();
  });

  it("renders admin-only AuditLogsTab with login filters and details dialog", async () => {
    const ledgerPage: AuditLedgerPageResponse = {
      items: [
        {
          id: "44444444-4444-4444-8444-444444444444",
          seq_no: 42,
          created_at: "2026-12-12T01:10:00Z",
          actor_type: "MASTER_ADMIN",
          actor_id: "ADMIN-01",
          action_type: "OPERATOR_LOGIN_FAILED",
          target_type: "system_operators",
          target_id: "ADMIN-01",
          before_state: null,
          after_state: { reason: "INVALID_PASSWORD", client_ip: "192.168.137.1" },
          approver_stamp: null,
          entry_hash: "abcdef0123456789abcdef0123456789",
        },
      ],
      total_count: 1,
      limit: 25,
      offset: 0,
    };

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      if (url.includes("/api/v1/audit/ledger")) {
        return new Response(JSON.stringify(ledgerPage), {
          status: 200,
          headers: { "Content-Type": "application/json" },
        });
      }
      return new Response("[]", { status: 200 });
    });

    render(
      <ConsoleProviders mode="light">
        <AuditLogsTab me={ADMIN_ME} token="tok-admin" />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(screen.getByText("OPERATOR_LOGIN_FAILED")).toBeInTheDocument();
    });
    fireEvent.click(screen.getByRole("button", { name: "Details" }));
    await waitFor(() => {
      expect(screen.getByText(/Audit Entry #42/i)).toBeInTheDocument();
    });
    expect(screen.getAllByText(/INVALID_PASSWORD/).length).toBeGreaterThanOrEqual(2);
  });
});
