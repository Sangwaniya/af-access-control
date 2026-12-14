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
  LivingInTrackerResponse,
  OperatorDetailResponse,
  OperatorMeResponse,
  PassCardTemplateResponse,
} from "../api/types";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { Time24Input } from "../components/Time24Input";
import { CommandDashboardTab } from "../pages/CommandDashboardTab";
import { PassCardStudioTab } from "../pages/PassCardStudioTab";
import { UsersAndRolesTab } from "../pages/UsersAndRolesTab";

const MASTER_ADMIN_ME: OperatorMeResponse = {
  operator_id: "op-admin-1",
  service_no: "IAF-10001",
  full_name: "Gp Capt A. Menon",
  rank: "Gp Capt",
  role: "MASTER_ADMIN",
  can_approve_passes: true,
  effective_capabilities: [],
};

const DATA_FEEDER_ME: OperatorMeResponse = {
  operator_id: "op-feeder-1",
  service_no: "FEEDER-01",
  full_name: "Sgt Pass Clerk",
  rank: "Sgt",
  role: "DATA_FEEDER",
  can_approve_passes: false,
  effective_capabilities: [
    "ISSUE_VISITOR_PASS",
    "REGISTER_AND_UPDATE_VEHICLE",
  ],
};

const SAMPLE_STUDIO_TPL: PassCardTemplateResponse = {
  id: "tpl-pass-1",
  template_key: "STATION_PERSONNEL_DEFAULT",
  title: "Station Personnel Card",
  target_category: "IAF_SERVING",
  description: "Built-in front/back pass layout",
  is_builtin_default: true,
  is_active: true,
  version_no: 1,
  layout_config: {
    card_width_mm: 85.6,
    card_height_mm: 54.0,
    front_bg_color: "#ffffff",
    front_accent_color: "#1e3a8a",
    back_bg_color: "#f8fafc",
    back_accent_color: "#0f172a",
    front_bg_image_b64: null,
    back_bg_image_b64: null,
    header_title: "AIR FORCE STATION SULUR — SECURITY PASS",
    header_subtitle: "STATION PERSONNEL",
    back_terms: ["Property of AFS Sulur", "Return on posting out"],
    fields: [
      {
        field_key: "pass_number",
        label: "Pass Number",
        side: "FRONT",
        x_pct: 32,
        y_pct: 24,
        width_pct: null,
        height_pct: null,
        font_size_px: 12,
        font_weight: "700",
        color: "#0f172a",
        text_align: "left",
        show_label: true,
        is_visible: true,
      },
      {
        field_key: "remarks",
        label: "Remarks",
        side: "BACK",
        x_pct: 8,
        y_pct: 70,
        width_pct: null,
        height_pct: null,
        font_size_px: 10,
        font_weight: "400",
        color: "#334155",
        text_align: "left",
        show_label: true,
        is_visible: true,
      },
    ],
  },
  updated_by_service_no: "IAF-10001",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};

const SAMPLE_LIVING_IN: LivingInTrackerResponse = {
  as_of_utc: "2026-12-13T16:30:00Z",
  cutoff_time_ist: "22:00",
  total_living_in: 12,
  inside_count: 10,
  outside_count: 2,
  overdue_outside_count: 1,
  on_leave_outside_count: 0,
  items: [
    {
      identity_id: "id-cpl-1",
      display_pass_code: "CPL-90123",
      service_or_emp_no: "CPL-90123",
      rank_or_title: "Cpl",
      full_name: "Arjun Dass",
      unit_or_org: "43 WING OPS",
      quarter_or_address: "Airmen Barrack B-12",
      phone: "9842200111",
      presence_state: "OUTSIDE",
      last_accepted_punch_at: "2026-12-13T12:00:00Z",
      last_gate_id: "G2_MAIN",
      minutes_outside: 270,
      is_overdue_outside: true,
      is_on_leave_ignored: false,
      leave_ignored_from: null,
      leave_ignored_until: null,
      leave_reason: null,
    },
  ],
};

function stubCanvasForJsdom() {
  const noop = vi.fn();
  const mockCtx = {
    clearRect: noop,
    fillRect: noop,
    strokeRect: noop,
    fillText: noop,
    beginPath: noop,
    moveTo: noop,
    lineTo: noop,
    stroke: noop,
    save: noop,
    restore: noop,
    drawImage: noop,
    measureText: (txt: string) => ({ width: txt.length * 6 }),
    font: "",
    fillStyle: "",
    strokeStyle: "",
    lineWidth: 1,
    textAlign: "left",
    textBaseline: "top",
    globalAlpha: 1,
  } as unknown as CanvasRenderingContext2D;

  vi.spyOn(HTMLCanvasElement.prototype, "getContext").mockImplementation(
    () => mockCtx
  );
  vi.spyOn(HTMLCanvasElement.prototype, "toDataURL").mockReturnValue(
    "data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAA"
  );
}

describe("WalkthroughAndPassStudio", () => {
  beforeEach(() => {
    window.localStorage.clear();
    stubCanvasForJsdom();
  });

  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
    vi.unstubAllGlobals();
  });

  it("enforces MASTER_ADMIN lock on Pass Card Studio and edits, saves & previews A4 sheet", async () => {
    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.includes("/api/v1/pass-cards/templates") && method === "GET") {
          return new Response(JSON.stringify([SAMPLE_STUDIO_TPL]), {
            status: 200,
          });
        }
        if (url.includes("/api/v1/pass-cards/templates/") && method === "PUT") {
          return new Response(
            JSON.stringify({ ...SAMPLE_STUDIO_TPL, version_no: 2 }),
            { status: 200 }
          );
        }
        return new Response(JSON.stringify({}), { status: 200 });
      }
    );
    vi.stubGlobal("fetch", fetchMock);

    // Non-MASTER_ADMIN sees access restricted banner
    const { unmount } = render(
      <ConsoleProviders>
        <PassCardStudioTab me={DATA_FEEDER_ME} token="tok-feeder" />
      </ConsoleProviders>
    );
    expect(await screen.findByText("Master Admin Access Required")).toBeTruthy();
    unmount();

    // MASTER_ADMIN can edit fields, save layout, and open A4 preview dialog
    render(
      <ConsoleProviders>
        <PassCardStudioTab me={MASTER_ADMIN_ME} token="tok-admin" />
      </ConsoleProviders>
    );

    expect(
      await screen.findByText("Pass Card Builder Studio (Super Admin Only)")
    ).toBeTruthy();

    expect(
      await screen.findByText("Live Card Canvas Preview")
    ).toBeTruthy();

    const saveBtn = await screen.findByRole("button", {
      name: "Save Pass Card Layout",
    });
    fireEvent.click(saveBtn);

    await waitFor(() => {
      const putCall = fetchMock.mock.calls.find(
        ([u, i]) =>
          String(u).includes("/api/v1/pass-cards/templates/STATION_PERSONNEL_DEFAULT") &&
          (i?.method ?? "GET").toUpperCase() === "PUT"
      );
      expect(putCall).toBeDefined();
    });

    fireEvent.click(
      screen.getByRole("button", { name: "A4 Print Sheet Preview" })
    );
    expect(await screen.findByRole("dialog")).toBeTruthy();
  });

  it("renders Living-In KPI card, holiday/check-in tracker modal, and clickable KPI drilldown", async () => {
    class MockWebSocket {
      onopen: (() => void) | null = null;
      onmessage: ((ev: MessageEvent) => void) | null = null;
      close() {}
    }
    vi.stubGlobal("WebSocket", MockWebSocket as unknown as typeof WebSocket);
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:mock-export");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.includes("/api/v1/command/presence-summary")) {
          return new Response(
            JSON.stringify({
              as_of_utc: "2026-12-13T16:30:00Z",
              total_identities_inside: 48,
              quarter_residents_inside: 30,
              outside_workers_inside: 18,
              active_visitors_inside: 4,
              visitors_by_zone: { DOMESTIC_GREEN: 4 },
              vehicles_inside: 7,
              by_category_inside: { IAF_SERVING: 30 },
              open_watchdog_alerts: 0,
              critical_watchdog_alerts: 0,
              living_in_total: 12,
              living_in_inside: 10,
              living_in_outside: 2,
              living_in_overdue_outside: 1,
              living_in_on_leave_outside: 0,
              living_in_cutoff_time_ist: "22:00",
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/v1/command/living-in/cutoff") && method === "PUT") {
          return new Response(JSON.stringify({ cutoff_time_ist: "22:00" }), {
            status: 200,
          });
        }
        if (url.includes("/api/v1/command/living-in") && method === "GET") {
          return new Response(JSON.stringify(SAMPLE_LIVING_IN), { status: 200 });
        }
        if (url.includes("/api/v1/command/kpi-drilldown")) {
          return new Response(
            JSON.stringify({
              box_key: "TOTAL_IDENTITIES_INSIDE",
              title: "All Personnel Inside Base",
              total_count: 1,
              items: [],
              living_in_items: [],
              alerts: [],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/v1/command/reports/daily-summary")) {
          return new Response(
            JSON.stringify({
              report_date_ist: "2026-12-13",
              total_accepted_in: 48,
              total_accepted_out: 10,
              total_denied: 0,
              total_duplicate_ignored: 0,
              unique_personnel_seen: 48,
              unit_breakdown: [],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/v1/command/reports/export")) {
          return new Response(new Blob(["%PDF-1.4\n"], { type: "application/pdf" }), {
            status: 200,
          });
        }
        if (
          url.includes("/api/v1/command/entered-not-exited") ||
          url.includes("/api/v1/command/watchdog/alerts") ||
          url.includes("/api/v1/command/reports/search") ||
          url.includes("/api/v1/forms/units")
        ) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        return new Response(JSON.stringify({}), { status: 200 });
      }
    );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders>
        <CommandDashboardTab
          me={MASTER_ADMIN_ME}
          token="tok-admin"
          manualCheckoutRequiresTicket={false}
          onInspectEntity={vi.fn()}
        />
      </ConsoleProviders>
    );

    expect(await screen.findByText("LIVING IN (CPL & BELOW)")).toBeTruthy();

    // Click Living-In KPI box directly to open tracker popup & trigger cutoff update
    fireEvent.click(
      screen.getByRole("button", {
        name: /Living In Cpl and Below tracker and book out details/i,
      })
    );
    expect(
      await screen.findByText(
        "Living In (Cpl & Below) — Out-of-Station & Holiday Tracker"
      )
    ).toBeTruthy();
    expect(screen.getByText(/Arjun Dass/i)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: "Update Cutoff" }));
    await waitFor(() => {
      const cutCall = fetchMock.mock.calls.find(
        ([u, i]) =>
          String(u).includes("/api/v1/command/living-in/cutoff") &&
          (i?.method ?? "GET").toUpperCase() === "PUT"
      );
      expect(cutCall).toBeDefined();
    });

    fireEvent.click(screen.getByRole("button", { name: "Check In" }));
    await waitFor(() => {
      const manCall = fetchMock.mock.calls.find(
        ([u, i]) =>
          String(u).includes("/manual-presence") &&
          (i?.method ?? "GET").toUpperCase() === "POST"
      );
      expect(manCall).toBeDefined();
    });

    // Close Living-In dialog & click Total Inside Base KPI box directly
    const closeBtns = screen.getAllByRole("button", { name: "Close" });
    fireEvent.click(closeBtns[closeBtns.length - 1]!);
    fireEvent.click(
      await screen.findByRole("button", { name: /Total Inside Base details/i })
    );
    expect(await screen.findByText("All Personnel Inside Base (1)")).toBeTruthy();
  });

  it("renders Standby Device Super Admin (Pri=14) and hides manual UUID toggle in DB picker", async () => {
    const emptyOps: OperatorDetailResponse[] = [];
    const emptyWin: GateAccessWindowResponse[] = [];
    const emptyDevs: DeviceResponse[] = [];
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.includes("/api/v1/operators")) {
          return new Response(JSON.stringify(emptyOps), { status: 200 });
        }
        if (url.includes("/api/v1/identities")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        return new Response(JSON.stringify([]), { status: 200 });
      })
    );

    render(
      <ConsoleProviders>
        <UsersAndRolesTab
          me={MASTER_ADMIN_ME}
          token="tok-admin"
          windows={emptyWin}
          devices={emptyDevs}
          refreshSignal={0}
          onInspectEntity={vi.fn()}
          onDataChanged={vi.fn()}
          onWindowsChanged={vi.fn()}
        />
      </ConsoleProviders>
    );

    const addBtn = await screen.findByRole("button", {
      name: "Add User / Officer",
    });
    fireEvent.click(addBtn);

    const stbySwitch = await screen.findByRole("switch", {
      name: /Standby Device Super Admin/i,
    });
    fireEvent.click(stbySwitch);
    expect(
      await screen.findByText("Standby Super Admin Expiry (Optional)")
    ).toBeTruthy();
    expect(screen.queryByText(/Enter UUID/i)).toBeNull();
  });

  it("enforces strict 24H time format in Time24Input", () => {
    const handleChange = vi.fn();
    render(
      <ConsoleProviders>
        <Time24Input
          label="Valid Until Time"
          value="18:30:00"
          onChange={handleChange}
        />
      </ConsoleProviders>
    );
    expect(screen.getByText("Valid Until Time")).toBeTruthy();
    expect(screen.queryByText(/AM|PM/i)).toBeNull();
  });
});
