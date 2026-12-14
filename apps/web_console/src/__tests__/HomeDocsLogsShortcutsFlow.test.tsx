import "@testing-library/jest-dom/vitest";
import {
  act,
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import App from "../App";
import type {
  DeviceResponse,
  NavigationShortcutResponse,
  OperatorLoginResponse,
  OperatorMeResponse,
  PendingAdmsDeviceResponse,
  ServerDiscoveryInfoResponse,
  SystemLogsPageResponse,
  WorkstationNodeResponse,
} from "../api/types";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { StationDocsPage } from "../pages/StationDocsPage";
import { StationLogsPage } from "../pages/StationLogsPage";
import { WorkstationHomePage } from "../pages/WorkstationHomePage";

const ADMIN_ME: OperatorMeResponse = {
  operator_id: "00000000-0000-4000-8000-000000000001",
  service_no: "ADMIN-01",
  rank: "WG CDR",
  full_name: "Station Master Admin",
  role: "MASTER_ADMIN",
  can_approve_passes: true,
  effective_capabilities: [],
};

const DATA_FEEDER_ME: OperatorMeResponse = {
  operator_id: "00000000-0000-4000-8000-000000000002",
  service_no: "FEED-01",
  rank: "LAC",
  full_name: "Pass Clerk",
  role: "DATA_FEEDER",
  can_approve_passes: false,
  effective_capabilities: [],
};

const DISCOVERY_PAYLOAD: ServerDiscoveryInfoResponse = {
  station_code: "AFSSULUR",
  version: "0.8.5",
  air_gapped_mode: true,
  mdns_hostnames: ["trident.local", "biometric.local", "afs-sulur.local"],
  lan_ipv4_addresses: ["10.97.81.2"],
  http_port: 80,
  https_port: 443,
  ca_cert_available: true,
  breathcapsule_apk_available: true,
  shortcuts: [
    {
      slug: "biometric",
      label: "Biometric Command Console",
      target_url: "/app/command",
      description: "Primary access control dashboard",
      is_system_default: true,
    },
  ],
  server_time_ist: "2026-12-14 23:00:00 IST",
};

afterEach(() => {
  cleanup();
  window.localStorage.clear();
  window.sessionStorage.clear();
  window.history.replaceState(null, "", "/");
  vi.restoreAllMocks();
});

describe("HomeDocsLogsShortcutsFlow", () => {
  it("renders public PWA/CA/script downloads on /home before login, unlocks wizard + shortcuts after inline sign-in", async () => {
    const upsertCalls: Array<Record<string, unknown>> = [];
    const deleteCalls: string[] = [];
    const approveCalls: Array<{ serial: string; body: Record<string, unknown> }> = [];
    const edgeProfileUpdates: Array<Record<string, unknown>> = [];
    const promptSpy = vi.fn().mockResolvedValue(undefined);

    const shortcutsList: NavigationShortcutResponse[] = [
      {
        id: "sc-1",
        slug: "biometric",
        label: "Biometric Command Console",
        target_url: "/app/command",
        description: "Primary command center",
        is_system_default: true,
        is_active: true,
        updated_by_service_no: "SYSTEM",
        created_at: "2026-12-14T10:00:00Z",
        updated_at: "2026-12-14T10:00:00Z",
      },
      {
        id: "sc-2",
        slug: "gate2",
        label: "Main Gate Kiosk",
        target_url: "/wall/G2_MAIN",
        description: "Dedicated gate shortcut",
        is_system_default: false,
        is_active: true,
        updated_by_service_no: "ADMIN-01",
        created_at: "2026-12-14T11:00:00Z",
        updated_at: "2026-12-14T11:00:00Z",
      },
    ];

    const pendingFrts: PendingAdmsDeviceResponse[] = [
      {
        id: "p-1",
        serial_number: "FRT-NEW-777",
        mac_address: "AA:BB:CC:DD:EE:77",
        last_known_ip: "192.168.137.207",
        first_seen_at: "2026-12-14T10:00:00Z",
        last_seen_at: "2026-12-14T10:05:00Z",
        seen_count: 2,
        rejected_reason: "UNREGISTERED DEVICE",
      },
    ];

    const registeredDevices: DeviceResponse[] = [
      {
        id: "d-1",
        serial_number: "HHB5262900024",
        mac_address: "30:56:0F:DB:96:01",
        display_name: "Main Gate FRT 1",
        gate_id: "G2_MAIN",
        lane_type: "PEDESTRIAN",
        operational_mode: "BIDIRECTIONAL_GATE",
        dock_state: "OUTDOOR_MOUNTED",
        duplicate_cooldown_sec: 60,
        last_known_ip: "192.168.137.201",
        last_seen_at: "2026-12-14T10:05:00Z",
        attlog_stamp: "1",
        operlog_stamp: "1",
        is_enabled: true,
        created_at: "2026-12-14T10:00:00Z",
        updated_at: "2026-12-14T10:05:00Z",
      },
    ];

    const workstations: WorkstationNodeResponse[] = [
      {
        id: "w-1",
        workstation_code: "WKS-G2-MAIN",
        display_name: "Main Gate Workstation",
        assigned_gate_id: "G2_MAIN",
        lan_ip_address: "10.97.81.21",
        workstation_role: "MAIN_GATE_WORKSTATION",
        is_enabled: true,
        is_hot_standby: false,
        operating_mode: "ONLINE_SYNCED",
        software_version: "0.8.5",
        outbox_pending_count: 0,
        last_heartbeat_at: "2026-12-14T10:05:00Z",
      },
    ];

    let activeToken: string | null = null;
    let activeMe: OperatorMeResponse | null = null;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/api/v1/system/discovery-info")) {
        return new Response(JSON.stringify(DISCOVERY_PAYLOAD), { status: 200 });
      }
      if (url.includes("/api/v1/auth/login") && method === "POST") {
        activeToken = "operator-jwt-home";
        activeMe = ADMIN_ME;
        return new Response(
          JSON.stringify({
            access_token: activeToken,
            token_type: "bearer",
            expires_in_sec: 3600,
            operator: ADMIN_ME,
          }),
          { status: 200 }
        );
      }
      if (
        url.match(/\/api\/v1\/devices\/pending\/[^/]+\/approve/) &&
        method === "POST"
      ) {
        const serial = decodeURIComponent(
          url.split("/api/v1/devices/pending/")[1]!.split("/")[0]!
        );
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        approveCalls.push({ serial, body });
        return new Response(
          JSON.stringify({
            ...registeredDevices[0],
            id: "d-new",
            serial_number: serial,
            display_name: body.display_name,
            gate_id: body.gate_id,
          }),
          { status: 201 }
        );
      }
      if (url.endsWith("/api/v1/devices/pending")) {
        return new Response(JSON.stringify(pendingFrts), { status: 200 });
      }
      if (url.endsWith("/api/v1/edge-sync/nodes")) {
        return new Response(JSON.stringify(workstations), { status: 200 });
      }
      if (url.endsWith("/api/v1/devices")) {
        return new Response(JSON.stringify(registeredDevices), { status: 200 });
      }
      if (url.includes("/api/v1/edge-sync/nodes/WKS-G2-MAIN") && method === "PATCH") {
        return new Response(JSON.stringify(workstations[0]), { status: 200 });
      }
      if (url.includes("/api/v1/shortcuts") && method === "GET") {
        return new Response(JSON.stringify(shortcutsList), { status: 200 });
      }
      if (url.includes("/api/v1/shortcuts") && method === "PUT") {
        const payload = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        upsertCalls.push(payload);
        const created: NavigationShortcutResponse = {
          id: "sc-3",
          slug: String(payload.slug ?? "tarmac"),
          label: String(payload.label ?? "Tarmac Gate"),
          target_url: String(payload.target_url ?? "/wall/G4_TARMAC"),
          description: (payload.description as string | null) ?? null,
          is_system_default: false,
          is_active: Boolean(payload.is_active ?? true),
          updated_by_service_no: "ADMIN-01",
          created_at: "2026-12-14T11:30:00Z",
          updated_at: "2026-12-14T11:30:00Z",
        };
        shortcutsList.push(created);
        return new Response(JSON.stringify(created), { status: 200 });
      }
      if (url.match(/\/api\/v1\/shortcuts\/gate2$/) && method === "DELETE") {
        deleteCalls.push("gate2");
        return new Response(
          JSON.stringify({ slug: "gate2", deleted: true }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/edge/hardware/capabilities")) {
        return new Response(
          JSON.stringify({
            workstation_code: "WKS-G2-MAIN",
            assigned_gate_id: "G2_MAIN",
            operating_mode: "ONLINE_SYNCED",
            qr_reader_enabled: true,
            qr_serial_device_path: null,
            adb_ba_enabled: true,
            adb_ba_status: "CONNECTED_READY",
            adb_device_serial: "12345678",
            adb_device_model: "SC806",
            anpr_enabled: false,
            anpr_cameras: [],
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/edge/setup/profile") && method === "GET") {
        return new Response(
          JSON.stringify({
            workstation_code: "WKS-G2-MAIN",
            assigned_gate_id: "G2_MAIN",
            ba_gate_id: "G2_MAIN",
            ba_device_serials: [],
            core_server_url: "https://trident.local",
            discovered_via: "mdns",
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/edge/setup/profile") && method === "PUT") {
        const body = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        edgeProfileUpdates.push(body);
        return new Response(
          JSON.stringify({
            workstation_code: body.workstation_code ?? "WKS-G2-MAIN",
            assigned_gate_id: body.assigned_gate_id ?? "G2_MAIN",
            ba_gate_id: body.ba_gate_id ?? "G2_MAIN",
            ba_device_serials: body.ba_device_serials ?? [],
            core_server_url: body.core_server_url ?? "https://trident.local",
            discovered_via: "manual_override",
          }),
          { status: 200 }
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    const onLoginSuccess = vi.fn((loginResp: OperatorLoginResponse) => {
      activeToken = loginResp.access_token;
      activeMe = {
        operator_id: loginResp.operator.id,
        service_no: loginResp.operator.service_no,
        rank: loginResp.operator.rank,
        full_name: loginResp.operator.full_name,
        role: loginResp.operator.role,
        can_approve_passes: loginResp.operator.can_approve_passes,
        effective_capabilities: [],
      };
    });

    const view = render(
      <ConsoleProviders mode="light">
        <WorkstationHomePage
          me={activeMe}
          token={activeToken}
          onLoginSuccess={onLoginSuccess}
          onNavigatePath={vi.fn()}
          onLogout={vi.fn()}
          colorMode="light"
          onToggleColorMode={vi.fn()}
        />
      </ConsoleProviders>
    );

    // Public LAN cards visible BEFORE login
    expect(
      await screen.findByText(/Download PWA App & Local Trust/i)
    ).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Download Local Root CA/i })).toBeInTheDocument();
    expect(screen.getByRole("button", { name: /Download BA Companion APK/i })).toBeInTheDocument();
    expect(
      screen.getByRole("button", {
        name: /Download Windows Shortcut Script \(\.ps1\)/i,
      })
    ).toBeInTheDocument();
    expect(screen.getByText(/Sign In to Configure Gate & FRTs/i)).toBeInTheDocument();

    // Simulate beforeinstallprompt -> PWA install prompt triggers
    await act(async () => {
      const ev = new Event("beforeinstallprompt") as Event & {
        prompt: () => Promise<void>;
        userChoice: Promise<{ outcome: "accepted" | "dismissed" }>;
      };
      ev.prompt = promptSpy;
      ev.userChoice = Promise.resolve({ outcome: "accepted" });
      window.dispatchEvent(ev);
    });
    const installBtn = await screen.findByRole("button", {
      name: /Install Trident PWA App/i,
    });
    fireEvent.click(installBtn);
    await waitFor(() => {
      expect(promptSpy).toHaveBeenCalledTimes(1);
    });

    // Inline login inside /home
    fireEvent.change(screen.getByLabelText(/Operator Service Number/i), {
      target: { value: "ADMIN-01" },
    });
    fireEvent.change(screen.getByLabelText(/^Password/i), {
      target: { value: "Admin@2026!" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Sign In & Start Setup/i }));

    await waitFor(() => {
      expect(onLoginSuccess).toHaveBeenCalledTimes(1);
    });

    // Re-render with signed-in props as App.tsx does on loginSuccess
    view.rerender(
      <ConsoleProviders mode="light">
        <WorkstationHomePage
          me={ADMIN_ME}
          token="operator-jwt-home"
          onLoginSuccess={onLoginSuccess}
          onNavigatePath={vi.fn()}
          onLogout={vi.fn()}
          colorMode="light"
          onToggleColorMode={vi.fn()}
        />
      </ConsoleProviders>
    );

    // Wizard unlocked + Editable Shortcuts Studio visible
    await screen.findByText(/1\. Which Gate & Workstation are you setting up\?/i);
    await screen.findByText(/Edge Linked: WKS-G2-MAIN/i);
    expect(screen.getByText(/Editable Local-Only Shortcuts/i)).toBeInTheDocument();

    // Step 1 -> Step 2 (FRT Terminals)
    fireEvent.click(
      screen.getByRole("button", { name: /Next: Select FRT Terminals/i })
    );
    await screen.findByText(/2\. Which FRT terminal\(s\) belong to/i);

    // Select quarantined new FRT-NEW-777
    const frtCheckbox = await screen.findByRole("checkbox", {
      name: /FRT-NEW-777/i,
    });
    fireEvent.click(frtCheckbox);

    // Step 2 -> Step 3 -> Apply
    fireEvent.click(screen.getByRole("button", { name: /Next: Review & Apply/i }));
    await screen.findByText(/3\. Review & Apply Workstation Profile/i);
    fireEvent.click(
      screen.getByRole("button", { name: /Apply Workstation & FRT Setup/i })
    );

    await waitFor(() => {
      expect(approveCalls).toHaveLength(1);
      expect(approveCalls[0]?.serial).toBe("FRT-NEW-777");
      expect(edgeProfileUpdates).toHaveLength(1);
    });
    expect(await screen.findByText(/Workstation setup complete/i)).toBeInTheDocument();

    // Create a custom local-only shortcut and delete gate2 (biometric cannot be deleted)
    fireEvent.change(screen.getByLabelText(/Shortcut Path/i), {
      target: { value: "tarmac" },
    });
    fireEvent.change(screen.getByLabelText(/Display Label/i), {
      target: { value: "Tarmac Gate Wall" },
    });
    fireEvent.change(screen.getByLabelText(/Local Redirect Target/i), {
      target: { value: "/wall/G4_TARMAC" },
    });
    fireEvent.click(screen.getByRole("button", { name: /Save Shortcut/i }));

    await waitFor(() => {
      expect(upsertCalls).toHaveLength(1);
      expect(upsertCalls[0]?.slug).toBe("tarmac");
      expect(upsertCalls[0]?.target_url).toBe("/wall/G4_TARMAC");
    });

    const tarmacBadgeOrText = await screen.findByText("/tarmac");
    expect(tarmacBadgeOrText).toBeInTheDocument();

    // Only non-default shortcuts (/gate2 and newly created /tarmac) show Delete; /biometric does not
    const deleteButtons = screen.getAllByRole("button", { name: /^Delete$/i });
    expect(deleteButtons).toHaveLength(2);
    fireEvent.click(deleteButtons[0]!);
    await waitFor(() => {
      expect(deleteCalls).toEqual(["gate2"]);
    });
  });

  it("renders offline /docs manual and filters sections by search keyword", () => {
    render(
      <ConsoleProviders mode="light">
        <StationDocsPage
          isAuthenticated={false}
          onNavigatePath={vi.fn()}
          colorMode="light"
          onToggleColorMode={vi.fn()}
        />
      </ConsoleProviders>
    );

    expect(
      screen.getByText(/Trident Station Documentation & Field Help \(\/docs\)/i)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/1\. Zero-IP LAN Access & mDNS Discovery/i)
    ).toBeInTheDocument();
    expect(
      screen.getByText(/2\. Editable Local-Only Shortcuts/i)
    ).toBeInTheDocument();

    const searchInput = screen.getByLabelText(/Search Station Documentation/i);
    fireEvent.change(searchInput, { target: { value: "43430" } });
    expect(
      screen.getByText(/1\. Zero-IP LAN Access & mDNS Discovery/i)
    ).toBeInTheDocument();
    expect(
      screen.queryByText(/2\. Editable Local-Only Shortcuts/i)
    ).not.toBeInTheDocument();

    fireEvent.change(searchInput, { target: { value: "zzzz-no-match-999" } });
    expect(
      screen.getByText(/No Matching Documentation Sections/i)
    ).toBeInTheDocument();
  });

  it("gates /logs behind authentication in App and displays combined Core + Edge logs once signed in", async () => {
    window.history.replaceState(null, "", "/logs");
    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("{}", { status: 404 }))
    );

    render(
      <ConsoleProviders mode="light">
        <App />
      </ConsoleProviders>
    );

    // Unauthenticated visitor at /logs is shown LoginScreen with redirect notice
    expect(
      await screen.findByText(
        /Sign in with an authorized account to open Station Audit & Live System Logs \(\/logs\)/i
      )
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Sign In to Station Console/i })
    ).toBeInTheDocument();

    cleanup();
    vi.restoreAllMocks();

    const coreLogs: SystemLogsPageResponse = {
      source: "CORE_SERVER",
      entries: [
        {
          seq: 1,
          source: "CORE_SERVER",
          timestamp: "2026-12-14 23:05:00 IST",
          level: "INFO",
          logger: "core.discovery",
          event: "lan_beacon_replied",
          fields: { peer_ip: "10.97.81.45" },
        },
      ],
      total_buffered: 1,
      journal_included: false,
    };
    const edgeLogs: SystemLogsPageResponse = {
      source: "EDGE_AGENT",
      entries: [
        {
          seq: 2,
          source: "EDGE_AGENT",
          timestamp: "2026-12-14 23:06:00 IST",
          level: "WARNING",
          logger: "edge.sync",
          event: "core_discovery_switchover",
          fields: { active_url: "http://10.97.81.2:8000" },
        },
      ],
      total_buffered: 1,
      journal_included: false,
    };

    const logsFetch = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.includes("/api/v1/edge/hardware/capabilities")) {
        return new Response(
          JSON.stringify({
            workstation_code: "WKS-G2-MAIN",
            assigned_gate_id: "G2_MAIN",
            operating_mode: "ONLINE_SYNCED",
            qr_reader_enabled: true,
            qr_serial_device_path: null,
            adb_ba_enabled: true,
            adb_ba_status: "CONNECTED_READY",
            adb_device_serial: null,
            adb_device_model: null,
            anpr_enabled: false,
            anpr_cameras: [],
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/audit/system-logs")) {
        return new Response(JSON.stringify(coreLogs), { status: 200 });
      }
      if (url.includes("/api/v1/edge/system-logs")) {
        return new Response(JSON.stringify(edgeLogs), { status: 200 });
      }
      if (url.includes("/api/v1/audit/transactions")) {
        return new Response("[]", { status: 200 });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", logsFetch);

    render(
      <ConsoleProviders mode="light">
        <StationLogsPage
          me={ADMIN_ME}
          token="operator-jwt-logs"
          onNavigatePath={vi.fn()}
          onLogout={vi.fn()}
          colorMode="light"
          onToggleColorMode={vi.fn()}
        />
      </ConsoleProviders>
    );

    expect(await screen.findByText(/lan_beacon_replied/i)).toBeInTheDocument();
    expect(
      await screen.findByText(/core_discovery_switchover/i)
    ).toBeInTheDocument();

    // Role check for DATA_FEEDER (forbidden from /logs)
    cleanup();
    render(
      <ConsoleProviders mode="light">
        <StationLogsPage
          me={DATA_FEEDER_ME}
          token="feeder-jwt"
          onNavigatePath={vi.fn()}
          onLogout={vi.fn()}
          colorMode="light"
          onToggleColorMode={vi.fn()}
        />
      </ConsoleProviders>
    );
    expect(
      screen.getByText(/Insufficient Clearance for Station Logs/i)
    ).toBeInTheDocument();
  });
});
