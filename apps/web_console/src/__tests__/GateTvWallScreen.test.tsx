import "@testing-library/jest-dom/vitest";
import { act, cleanup, render, screen, waitFor } from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import type { GateWallLiveEvent, GateWallStateSnapshotResponse } from "../api/types";
import { GateTvWallScreen } from "../pages/GateTvWallScreen";

class MockWebSocket {
  static instances: MockWebSocket[] = [];
  readonly url: string;
  readyState = 0;
  onopen: ((ev: Event) => void) | null = null;
  onmessage: ((ev: MessageEvent) => void) | null = null;
  onerror: ((ev: Event) => void) | null = null;
  onclose: ((ev: CloseEvent) => void) | null = null;

  constructor(url: string) {
    this.url = url;
    MockWebSocket.instances.push(this);
  }

  emitOpen() {
    this.readyState = 1;
    this.onopen?.(new Event("open"));
  }

  emitEvent(payload: GateWallLiveEvent) {
    this.onmessage?.(
      new MessageEvent("message", { data: JSON.stringify(payload) })
    );
  }

  close() {
    this.readyState = 3;
  }
}

afterEach(() => {
  cleanup();
  MockWebSocket.instances = [];
  vi.restoreAllMocks();
});

describe("GateTvWallScreen (55-inch HDMI-2 Smart TV Kiosk)", () => {
  it("renders GREEN/YELLOW/RED 5-certificate matrix, military arrow plate, and BA check callout", async () => {
    const initialSnapshot: GateWallStateSnapshotResponse = {
      gate_id: "G2_MAIN",
      updated_at: "2026-12-06T08:00:00Z",
      latest_vehicle_banner: null,
      latest_personnel_banner: null,
      recent_events: [],
    };

    const fetchMock = vi.fn().mockResolvedValue({
      ok: true,
      status: 200,
      json: async () => initialSnapshot,
    });
    vi.stubGlobal("fetch", fetchMock);
    vi.stubGlobal("WebSocket", MockWebSocket);

    render(
      <GateTvWallScreen
        gateId="G2_MAIN"
        initialKioskToken="afsk1.testpayload.testsig"
      />
    );

    await waitFor(() => {
      expect(fetchMock).toHaveBeenCalledWith(
        "/api/v1/command/gates/G2_MAIN/wall-state",
        expect.objectContaining({
          headers: expect.objectContaining({
            Authorization: "Bearer afsk1.testpayload.testsig",
          }),
        })
      );
    });

    const ws = MockWebSocket.instances[0];
    expect(ws).toBeDefined();
    expect(ws?.url).toContain("/ws/gates/G2_MAIN/wall?token=afsk1.testpayload.testsig");

    act(() => {
      ws?.emitOpen();
    });
    expect(screen.getByText("LINK ONLINE")).toBeInTheDocument();

    // 1. TN38BZ4512 YELLOW with 12-day INSURANCE badge
    act(() => {
      ws?.emitEvent({
        event_id: "11111111-1111-4111-8111-111111111111",
        event_kind: "VEHICLE_ANPR_DECISION",
        gate_id: "G2_MAIN",
        emitted_at: "2026-12-06T08:05:00Z",
        personnel_banner: null,
        watchdog_alert: null,
        vehicle_banner: {
          gate_id: "G2_MAIN",
          scanned_at: "2026-12-06T08:05:00Z",
          plate_display: "TN38BZ4512",
          plate_format: "CIVILIAN_HSRP",
          alert_tier: "YELLOW",
          primary_reason: "INSURANCE_EXPIRING_SOON",
          headline_banner:
            "YELLOW EXPIRY WARNING — TN38BZ4512 (INSURANCE_EXPIRING_SOON)",
          owner_summary: "Sqn Ldr Arjun Nair (28491-F)",
          vehicle_pass_code: "28491-F.C1",
          movement_decision: "ACCEPTED_IN",
          resulting_presence: "INSIDE",
          sentry_halt_required: false,
          ba_check_prompt_required: false,
          certificate_badges: [
            {
              doc_kind: "RC",
              document_number: "RC-01",
              expiry_date: "2028-01-01",
              days_remaining: 391,
              is_exempt: false,
              tier: "GREEN",
            },
            {
              doc_kind: "DL",
              document_number: "DL-01",
              expiry_date: "2028-01-01",
              days_remaining: 391,
              is_exempt: false,
              tier: "GREEN",
            },
            {
              doc_kind: "INSURANCE",
              document_number: "INS-01",
              expiry_date: "2026-12-18",
              days_remaining: 12,
              is_exempt: false,
              tier: "YELLOW",
            },
            {
              doc_kind: "PUC",
              document_number: "PUC-01",
              expiry_date: "2027-06-01",
              days_remaining: 177,
              is_exempt: false,
              tier: "GREEN",
            },
            {
              doc_kind: "STATION_PERMIT",
              document_number: "28491-F.C1",
              expiry_date: "2027-12-01",
              days_remaining: 360,
              is_exempt: false,
              tier: "GREEN",
            },
          ],
        },
      });
    });

    expect(screen.getByTestId("tv-plate-display")).toHaveTextContent(
      "TN38BZ4512"
    );
    expect(
      screen.getByText("YELLOW — EXPIRY / DUPLICATE ADVISORY")
    ).toBeInTheDocument();
    expect(screen.getByTestId("cert-card-RC")).toBeInTheDocument();
    expect(screen.getByTestId("cert-card-DL")).toBeInTheDocument();
    expect(screen.getByTestId("cert-card-INSURANCE")).toHaveTextContent(
      "12d remaining"
    );
    expect(screen.getByTestId("cert-card-PUC")).toBeInTheDocument();
    expect(screen.getByTestId("cert-card-STATION_PERMIT")).toBeInTheDocument();

    // 2. Military Broad Arrow ↑22D123456A GREEN
    act(() => {
      ws?.emitEvent({
        event_id: "22222222-2222-4222-8222-222222222222",
        event_kind: "VEHICLE_ANPR_DECISION",
        gate_id: "G2_MAIN",
        emitted_at: "2026-12-06T08:06:00Z",
        personnel_banner: null,
        watchdog_alert: null,
        vehicle_banner: {
          gate_id: "G2_MAIN",
          scanned_at: "2026-12-06T08:06:00Z",
          plate_display: "↑22D123456A",
          plate_format: "MILITARY_BROAD_ARROW",
          alert_tier: "GREEN",
          primary_reason: "COMPLIANT",
          headline_banner: "GREEN ALLOW — ↑22D123456A (ACCEPTED_IN)",
          owner_summary: "43 WING MT POOL (MT-1001)",
          vehicle_pass_code: "MT-1001.C1",
          movement_decision: "ACCEPTED_IN",
          resulting_presence: "INSIDE",
          sentry_halt_required: false,
          ba_check_prompt_required: false,
          certificate_badges: [
            {
              doc_kind: "RC",
              document_number: "MIL-RC",
              expiry_date: "2028-05-01",
              days_remaining: 512,
              is_exempt: false,
              tier: "GREEN",
            },
            {
              doc_kind: "DL",
              document_number: "MIL-DL",
              expiry_date: "2028-05-01",
              days_remaining: 512,
              is_exempt: false,
              tier: "GREEN",
            },
            {
              doc_kind: "INSURANCE",
              document_number: null,
              expiry_date: null,
              days_remaining: null,
              is_exempt: true,
              tier: "GREEN",
            },
            {
              doc_kind: "PUC",
              document_number: null,
              expiry_date: null,
              days_remaining: null,
              is_exempt: true,
              tier: "GREEN",
            },
            {
              doc_kind: "STATION_PERMIT",
              document_number: "MT-1001.C1",
              expiry_date: "2027-12-01",
              days_remaining: 360,
              is_exempt: false,
              tier: "GREEN",
            },
          ],
        },
      });
    });

    expect(screen.getByTestId("tv-plate-display")).toHaveTextContent(
      "↑22D123456A"
    );
    expect(screen.getByText("GREEN — CLEAR TO PROCEED")).toBeInTheDocument();
    expect(screen.getByTestId("cert-card-PUC")).toHaveTextContent(
      "MILITARY EXEMPT"
    );

    // 3. Expired RED HALT
    act(() => {
      ws?.emitEvent({
        event_id: "33333333-3333-4333-8333-333333333333",
        event_kind: "VEHICLE_ANPR_DECISION",
        gate_id: "G2_MAIN",
        emitted_at: "2026-12-06T08:07:00Z",
        personnel_banner: null,
        watchdog_alert: null,
        vehicle_banner: {
          gate_id: "G2_MAIN",
          scanned_at: "2026-12-06T08:07:00Z",
          plate_display: "TN38ZZ9999",
          plate_format: "CIVILIAN_HSRP",
          alert_tier: "RED",
          primary_reason: "RC_EXPIRED",
          headline_banner: "RED HALT AT GATE — TN38ZZ9999 (RC_EXPIRED)",
          owner_summary: "Contractor Fleet (MES-101)",
          vehicle_pass_code: "MES-101.C1",
          movement_decision: "DENIED_EXPIRED",
          resulting_presence: "OUTSIDE",
          sentry_halt_required: true,
          ba_check_prompt_required: false,
          certificate_badges: [
            {
              doc_kind: "RC",
              document_number: "RC-OLD",
              expiry_date: "2026-11-01",
              days_remaining: -35,
              is_exempt: false,
              tier: "RED",
            },
            {
              doc_kind: "DL",
              document_number: "DL-02",
              expiry_date: "2027-08-01",
              days_remaining: 238,
              is_exempt: false,
              tier: "GREEN",
            },
            {
              doc_kind: "INSURANCE",
              document_number: "INS-02",
              expiry_date: "2027-08-01",
              days_remaining: 238,
              is_exempt: false,
              tier: "GREEN",
            },
            {
              doc_kind: "PUC",
              document_number: "PUC-02",
              expiry_date: "2027-08-01",
              days_remaining: 238,
              is_exempt: false,
              tier: "GREEN",
            },
            {
              doc_kind: "STATION_PERMIT",
              document_number: "MES-101.C1",
              expiry_date: "2027-08-01",
              days_remaining: 238,
              is_exempt: false,
              tier: "GREEN",
            },
          ],
        },
      });
    });

    expect(
      screen.getByText("RED — HALT — SENTRY CHECK REQUIRED")
    ).toBeInTheDocument();
    expect(screen.getByText("SENTRY HALT MANDATORY")).toBeInTheDocument();
    expect(screen.getByTestId("cert-card-RC")).toHaveTextContent(
      "EXPIRED (35d ago)"
    );

    // 4. PERSONNEL_PUNCH with [BA CHECK REQUIRED]
    act(() => {
      ws?.emitEvent({
        event_id: "44444444-4444-4444-8444-444444444444",
        event_kind: "PERSONNEL_PUNCH",
        gate_id: "G2_MAIN",
        emitted_at: "2026-12-06T08:08:00Z",
        vehicle_banner: null,
        watchdog_alert: null,
        personnel_banner: {
          gate_id: "G2_MAIN",
          device_display_name: "Main Gate - Car Lane 1",
          display_pass_code: "MES-201",
          full_name: "RAMESH KUMAR",
          rank_or_title: "Technician",
          category: "MES_WORKER",
          unit_or_org: "MES SULUR",
          decision: "ACCEPTED_IN",
          resulting_presence: "INSIDE",
          alert_tier: "GREEN",
          headline_text:
            "GREEN ACCEPTED_IN — MES-201 (RAMESH KUMAR) [BA CHECK REQUIRED]",
          ba_check_prompt_required: true,
          event_time: "2026-12-06T08:08:00Z",
        },
      });
    });

    expect(screen.getByText(/Technician\s+RAMESH KUMAR/)).toBeInTheDocument();
    expect(screen.getAllByText(/RAMESH KUMAR/).length).toBeGreaterThanOrEqual(1);
    expect(
      screen.getByText(/\[BA CHECK REQUIRED\] — SENTRY BREATHALYZER/)
    ).toBeInTheDocument();
  });
});
