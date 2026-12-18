import { fireEvent, render, screen, waitFor, within } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type {
  OperatorMeResponse,
  RecentFrtPunchItem,
} from "../api/types";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { BaMachineTab } from "../pages/BaMachineTab";

const ADMIN_ME: OperatorMeResponse = {
  operator_id: "op-admin-1",
  service_no: "CMD-ADMIN-1",
  full_name: "Wg Cdr Admin",
  rank: "Wg Cdr",
  role: "MASTER_ADMIN",
  can_approve_passes: true,
  effective_capabilities: ["ISSUE_VISITOR_PASS", "RUN_WATCHDOG_AND_ACK_ALERTS"],
};

function makePunch(idx: number): RecentFrtPunchItem {
  const num = idx + 1;
  return {
    tx_id: `tx-g2-${num}`,
    event_time: `2026-12-13T17:${String(59 - idx).padStart(2, "0")}:00Z`,
    gate_id: "G2_MAIN",
    device_serial: "AUTO-MAC-74A235B001E1",
    device_display_name: "Main gate frt1",
    device_pin: 2000 + num,
    identity_id: `11111111-1111-4111-8111-${String(num).padStart(12, "0")}`,
    display_pass_code: `IAF-20${String(num).padStart(2, "0")}`,
    full_name: `Punch User ${num}`,
    rank_or_title: "Sgt",
    category: "IAF_SERVING",
    decision: "ACCEPTED_IN",
    resulting_presence: "INSIDE",
    employee_id: String(2000 + num),
  };
}

describe("BaGatePunchPopupFlow", () => {
  afterEach(() => {
    vi.restoreAllMocks();
  });

  it("auto-opens gate BA pop-up on USB connect, fetches more than recent 10, pushes to SC806, and proceeds to BA check", async () => {
    const allPunches = Array.from({ length: 12 }, (_, idx) => makePunch(idx));
    const requestedUrls: string[] = [];
    const pushSpy = vi.fn();
    const armSpy = vi.fn();
    const captureSpy = vi.fn();

    const fetchMock = vi.fn(
      async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        requestedUrls.push(`${method} ${url}`);

        if (url.includes("/api/v1/visitors/ba-checks")) {
          return new Response(
            JSON.stringify({
              total_count: 0,
              positive_count: 0,
              refused_count: 0,
              pass_count: 0,
              auto_suspended_count: 0,
              known_analyzer_serials: ["12345678"],
              gate_breakdown: [],
              checks: [],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/v1/visitors/passes")) {
          return new Response("[]", { status: 200 });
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
              ba_first_time_setup_required: true,
              ba_gate_id: "G2_MAIN",
              ba_punch_direction: "IN",
              ba_device_serials: [],
              ba_disconnect_grace_sec: 300,
              anpr_enabled: false,
              anpr_cameras: [],
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/v1/edge/hardware/ba/status")) {
          return new Response(
            JSON.stringify({
              enabled: true,
              state: "CONNECTED_READY",
              device_serial: "12345678",
              device_model: "SC806",
              battery_level: 95,
              usb_powered: true,
              ac_powered: false,
              clock_offset_sec: 0,
              last_reading_at: null,
              detail: "USB ADB device ready",
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/v1/edge/hardware/ba/recent-punches")) {
          const parsed = new URL(url, "http://localhost");
          const limit = Number(parsed.searchParams.get("limit") ?? "10");
          const offset = Number(parsed.searchParams.get("offset") ?? "0");
          const gate = parsed.searchParams.get("gate_id") ?? "G2_MAIN";
          const slice = allPunches.slice(offset, offset + limit);
          return new Response(
            JSON.stringify({
              items: slice,
              server_time_utc: "2026-12-13T18:00:00Z",
              gate_id: gate,
              limit,
              offset,
              total_count: allPunches.length,
              has_more: offset + slice.length < allPunches.length,
            }),
            { status: 200 }
          );
        }
        if (
          url.includes("/api/v1/edge/hardware/ba/push-roster") &&
          method === "POST"
        ) {
          pushSpy(JSON.parse(String(init?.body ?? "{}")));
          return new Response(
            JSON.stringify({
              pushed: true,
              gate_id: "G2_MAIN",
              workstation_code: "WKS-G2-MAIN",
              device_serial: "12345678",
              device_state: "CONNECTED_READY",
              pushed_count: 10,
              total_count: 12,
              has_more: true,
            }),
            { status: 200 }
          );
        }
        if (url.includes("/api/v1/edge/hardware/ba/arm") && method === "POST") {
          armSpy(JSON.parse(String(init?.body ?? "{}")));
          return new Response(
            JSON.stringify({
              armed: true,
              session_uid: "BS-1",
              speech_text: "SC806 armed for Sgt Punch User 1",
            }),
            { status: 200 }
          );
        }
        if (
          url.includes("/api/v1/edge/hardware/ba/capture-and-submit") &&
          method === "POST"
        ) {
          captureSpy(JSON.parse(String(init?.body ?? "{}")));
          return new Response(
            JSON.stringify({
              id: "ba-123",
              checked_at: "2026-12-13T18:01:00Z",
              gate_id: "G2_MAIN",
              device_serial: "WKS-G2-MAIN",
              analyzer_serial_no: "12345678",
              subject_identity_id: allPunches[0]!.identity_id,
              subject_visitor_pass_id: null,
              bac_mg_per_100ml: 0.0,
              result: "PASS_ZERO_BAC",
              auto_suspended_access: false,
              conducted_by_service_no: "CMD-ADMIN-1",
              notes: "Captured via gate BA popup",
              subject_new_status: "ACTIVE",
              subject_status_reason: null,
            }),
            { status: 201 }
          );
        }
        if (
          url.includes("/api/v1/devices") ||
          url.includes("/api/v1/edge/hardware/ba/devices")
        ) {
          return new Response("[]", { status: 200 });
        }
        return new Response("{}", { status: 200 });
      }
    );
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders>
        <BaMachineTab
          me={ADMIN_ME}
          token="test-token"
          refreshSignal={0}
          onInspectEntity={vi.fn()}
        />
      </ConsoleProviders>
    );

    const dialog = await screen.findByRole("dialog");
    expect(dialog).toBeTruthy();

    await within(dialog).findByText(/Punch User 1\b/);
    expect(
      requestedUrls.some(
        (u) =>
          u.includes("/api/v1/edge/hardware/ba/recent-punches") &&
          u.includes("gate_id=G2_MAIN") &&
          u.includes("limit=10")
      )
    ).toBe(true);

    // Fetch More (+10) loads users 11 and 12
    const fetchMoreBtn = await within(dialog).findByRole("button", {
      name: /Fetch More \(\+10\)/i,
    });
    await waitFor(() => {
      expect((fetchMoreBtn as HTMLButtonElement).disabled).toBe(false);
    });
    fireEvent.click(fetchMoreBtn);

    await within(dialog).findByText(/Punch User 12/);

    // Push & Open on SC806
    const pushBtn = within(dialog).getByRole("button", {
      name: /Push & Open on SC806/i,
    });
    fireEvent.click(pushBtn);
    await waitFor(() => {
      expect(pushSpy).toHaveBeenCalledTimes(1);
    });

    // Select & Proceed to BA Check -> Capture Reading
    const selectBtns = within(dialog).getAllByRole("button", {
      name: /Select & Proceed to BA/i,
    });
    fireEvent.click(selectBtns[0]!);
    await waitFor(() => {
      expect(armSpy).toHaveBeenCalledTimes(1);
    });

    const captureBtn = await within(dialog).findByRole("button", {
      name: /Capture Blow Reading from SC806/i,
    });
    fireEvent.click(captureBtn);
    await waitFor(() => {
      expect(captureSpy).toHaveBeenCalledTimes(1);
      expect(within(dialog).getAllByText(/0\.00 mg\/100mL/).length).toBeGreaterThan(0);
    });
  });
});
