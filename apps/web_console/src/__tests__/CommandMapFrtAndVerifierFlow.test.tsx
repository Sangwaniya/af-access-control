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
  IdentityDocumentSummaryResponse,
  LivePresenceSummaryResponse,
  OperatorDetailResponse,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { PerimeterTopologyMap } from "../components/PerimeterTopologyMap";
import { SupportingDocsPanel } from "../components/SupportingDocsPanel";
import { TimedFrtCaptureDialog } from "../components/TimedFrtCaptureDialog";

const SAMPLE_DESK_DEVICES: DeviceResponse[] = [
  {
    id: "dev-pass-1",
    serial_number: "ESSL-SULUR-001",
    mac_address: null,
    display_name: "Pass Section Desk 01",
    gate_id: "PASS_SECTION",
    lane_type: "PASS_COUNTER",
    operational_mode: "ENROLLMENT_DESK",
    dock_state: "OUTDOOR_MOUNTED",
    duplicate_cooldown_sec: 60,
    last_known_ip: "10.43.1.10",
    last_seen_at: "2026-12-07T09:00:00Z",
    attlog_stamp: "0",
    operlog_stamp: "0",
    is_enabled: true,
    created_at: "2026-12-07T00:00:00Z",
    updated_at: "2026-12-07T09:00:00Z",
  },
];

const SAMPLE_SUMMARY: LivePresenceSummaryResponse = {
  as_of_utc: "2026-12-07T09:00:00Z",
  total_identities_inside: 24,
  quarter_residents_inside: 14,
  outside_workers_inside: 10,
  by_category_inside: { IAF_SERVING: 14, MES_WORKER: 10 },
  active_visitors_inside: 3,
  visitors_by_zone: { DOMESTIC_GREEN: 2, TECHNICAL_RED: 1 },
  vehicles_inside: 4,
  open_watchdog_alerts: 0,
  critical_watchdog_alerts: 0,
  zone_occupancy: {
    ZONE_A_DOMESTIC: {
      zone_id: "ZONE_A_DOMESTIC",
      label: "Zone A · Domestic & Admin",
      tone: "green",
      people_inside: 14,
      visitors_inside: 2,
      vehicles_inside: 3,
      total_inside: 19,
      overstays: 0,
    },
    ZONE_BC_TECHNICAL: {
      zone_id: "ZONE_BC_TECHNICAL",
      label: "Zone B / C · Technical Area",
      tone: "red",
      people_inside: 10,
      visitors_inside: 1,
      vehicles_inside: 1,
      total_inside: 12,
      overstays: 1,
    },
  },
  gate_occupancy: {
    G2_MAIN: {
      gate_id: "G2_MAIN",
      entries_today: 42,
      exits_today: 30,
      inside_now: 12,
      vehicles_today: 8,
      active_frts: 8,
      online_frts: 8,
    },
    PASS_SECTION: {
      gate_id: "PASS_SECTION",
      entries_today: 4,
      exits_today: 0,
      inside_now: 4,
      vehicles_today: 0,
      active_frts: 2,
      online_frts: 2,
    },
    G5_TECH: {
      gate_id: "G5_TECH",
      entries_today: 20,
      exits_today: 8,
      inside_now: 12,
      vehicles_today: 2,
      active_frts: 8,
      online_frts: 8,
    },
  },
};

describe("CommandMapFrtAndVerifierFlow", () => {
  beforeEach(() => {
    window.localStorage.clear();
  });

  afterEach(() => {
    vi.useRealTimers();
    vi.restoreAllMocks();
    cleanup();
  });

  it("renders G1-G7 PerimeterTopologyMap with indoor Pass Section distinction and filters", () => {
    const onSelectGateFilter = vi.fn();
    const onOpenWall = vi.fn();

    render(
      <ConsoleProviders mode="light">
        <PerimeterTopologyMap
          summary={SAMPLE_SUMMARY}
          selectedGateFilter=""
          onSelectGateFilter={onSelectGateFilter}
          onOpenWall={onOpenWall}
        />
      </ConsoleProviders>
    );

    expect(
      screen.getByText(/AFS Sulur Perimeter Topology & Gate Map \(G1–G7 \+ Pass Section\)/i)
    ).toBeInTheDocument();

    // Select indoor Pass Section node inside Zone A / Main Gate
    fireEvent.click(screen.getByText("PASS DESK (4)"));
    expect(
      screen.getByText("Pass Section Desk (Inside G2 Main Gate)")
    ).toBeInTheDocument();
    expect(screen.getByText("INDOOR DESK · AUTO-IN")).toBeInTheDocument();
    // Pass Section has no outdoor 55" Smart TV Wall button
    expect(
      screen.queryByRole("button", { name: /Open 55" Smart TV Wall/i })
    ).not.toBeInTheDocument();

    // Select outer perimeter Technical Gate G5
    fireEvent.click(screen.getByText("Tech Gate (12)"));
    expect(screen.getByText("Technical Area Gate")).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Filter Inside Roster \(G5\)/i }));
    expect(onSelectGateFilter).toHaveBeenCalledWith("G5_TECH");

    fireEvent.click(screen.getByRole("button", { name: /Open 55" Smart TV Wall/i }));
    expect(onOpenWall).toHaveBeenCalledWith("G5_TECH");
  });

  it("runs TimedFrtCaptureDialog 60s countdown, auto-cancels instantly on capture, and supports Clean Face", async () => {
    vi.useFakeTimers({ shouldAdvanceTime: true });
    let capturedYet = false;
    let faceDeleted = false;
    const cancelReasons: string[] = [];

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();

      if (url.includes("/trigger-enroll") && method === "POST") {
        capturedYet = true;
        return new Response(
          JSON.stringify({
            serial_number: "ESSL-SULUR-001",
            identity_id: "id-1",
            device_pin: 100042,
            bio_type: 9,
            slot_no: 0,
            queued_commands: 1,
            cmd_ids: [101],
          }),
          { status: 200 }
        );
      }

      if (url.includes("/enroll-status")) {
        const hasFace = capturedYet && !faceDeleted;
        return new Response(
          JSON.stringify({
            serial_number: "ESSL-SULUR-001",
            subject_id: "id-1",
            subject_kind: "IDENTITY",
            device_pin: 100042,
            face_enrolled: hasFace,
            fingerprint_enrolled: false,
            captured_since_start: url.includes("since=") && hasFace,
            captured_kinds: hasFace ? ["VISIBLE_FACE_BIODATA"] : [],
            queue_status: hasFace ? "ACK_OK" : "PENDING",
            last_error: null,
            credentials: hasFace
              ? [
                  {
                    id: "cred-1",
                    identity_id: "id-1",
                    credential_kind: "VISIBLE_FACE_BIODATA",
                    slot_no: 0,
                    bio_type_code: 9,
                    major_ver: 5,
                    minor_ver: 8,
                    is_duress: false,
                    payload_sha256: "abc123",
                    byte_size: 4096,
                    captured_by_device_serial: "ESSL-SULUR-001",
                    captured_at: "2026-12-07T09:05:00Z",
                    updated_at: "2026-12-07T09:05:00Z",
                  },
                ]
              : [],
          }),
          { status: 200 }
        );
      }

      if (url.includes("/cancel-enroll") && method === "POST") {
        const parsed = init?.body ? (JSON.parse(String(init.body)) as { reason: string }) : { reason: "" };
        cancelReasons.push(parsed.reason);
        return new Response(
          JSON.stringify({
            serial_number: "ESSL-SULUR-001",
            cancelled_queue_rows: 0,
            cancel_cmd_id: 102,
            status: "CANCELLED",
          }),
          { status: 200 }
        );
      }

      if (url.includes("/biometrics/identities/id-1/credentials") && method === "DELETE") {
        faceDeleted = true;
        return new Response(
          JSON.stringify({
            subject_id: "id-1",
            device_pin: 100042,
            cleared_count: 1,
            cleared_kinds: ["VISIBLE_FACE_BIODATA"],
            queued_delete_commands: 1,
          }),
          { status: 200 }
        );
      }

      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="dark">
        <TimedFrtCaptureDialog
          isOpen={true}
          token="admin-jwt"
          subjectKind="IDENTITY"
          subjectId="id-1"
          subjectLabel="S. Ramesh"
          subjectPin={100042}
          devices={SAMPLE_DESK_DEVICES}
          onClose={vi.fn()}
        />
      </ConsoleProviders>
    );

    const scanBtn = await screen.findByRole("button", { name: /Scan Face \(60s\)/i });
    fireEvent.click(scanBtn);

    await waitFor(() => {
      expect(screen.getByText(/00:60/)).toBeInTheDocument();
    });

    // Advance 1.3s so countdown ticks and poll detects captured face template
    await vi.advanceTimersByTimeAsync(1300);

    await waitFor(() => {
      expect(cancelReasons).toContain("COMPLETED_INSTANT_CLOSE");
    });

    const cleanBtn = await screen.findByRole("button", { name: /Clean Face/i });
    fireEvent.click(cleanBtn);

    await waitFor(() => {
      expect(
        screen.getByText(/Cleared 1 face template\(s\) from database/i)
      ).toBeInTheDocument();
    });
  });

  it("clicks uploaded supporting document chip in SupportingDocsPanel to preview offline", async () => {
    const savedDocs: IdentityDocumentSummaryResponse[] = [
      {
        id: "doc-1",
        identity_id: "id-99",
        doc_title: "Sponsor Posting Order",
        doc_kind: "POSTING_ORDER",
        original_filename: "Posting_Order.png",
        mime_type: "image/png",
        byte_size: 2048,
        payload_sha256: "deadbeef",
        uploaded_by_service_no: "IAF-10001",
        uploaded_at: "2026-12-07T08:00:00Z",
      },
    ];

    const createObjectUrlMock = vi.fn(() => "blob:http://localhost/doc-1");
    const revokeObjectUrlMock = vi.fn();
    vi.stubGlobal("URL", {
      ...URL,
      createObjectURL: createObjectUrlMock,
      revokeObjectURL: revokeObjectUrlMock,
    });

    const fetchMock = vi.fn(async (input: RequestInfo | URL) => {
      const url = String(input);
      if (url.endsWith("/documents")) {
        return new Response(JSON.stringify(savedDocs), { status: 200 });
      }
      if (url.endsWith("/documents/doc-1/content")) {
        return new Response(new Blob(["fake-png-bytes"], { type: "image/png" }), {
          status: 200,
        });
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="light">
        <SupportingDocsPanel token="admin-jwt" identityId="id-99" canDelete={true} />
      </ConsoleProviders>
    );

    const chip = await screen.findByText("Sponsor Posting Order");
    fireEvent.click(chip);

    await waitFor(() => {
      expect(createObjectUrlMock).toHaveBeenCalledTimes(1);
      expect(screen.getByAltText("Sponsor Posting Order")).toBeInTheDocument();
    });
  });

  it("loads registered Verifying Officers in BiometricApproverModal and attaches selected approver_service_no", async () => {
    const officers: OperatorDetailResponse[] = [
      {
        id: "op-ver-1",
        service_no: "VER-01",
        rank: "Sqn Ldr",
        full_name: "K. SHARMA",
        role: "PASS_AUTHORIZER",
        can_approve_passes: true,
        device_pin: 90001,
        is_active: true,
        face_enrolled: true,
        fingerprint_enrolled: false,
        biometric_count: 1,
        credentials: [],
        created_at: "2026-12-07T08:00:00Z",
      },
    ];

    let capturedMintBody: Record<string, unknown> | null = null;

    const fetchMock = vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/operators")) {
        return new Response(JSON.stringify(officers), { status: 200 });
      }
      if (url === "/api/v1/devices") {
        return new Response(JSON.stringify(SAMPLE_DESK_DEVICES), { status: 200 });
      }
      if (url.includes("/latest-approver-ticket")) {
        return new Response(
          JSON.stringify({
            serial_number: "ESSL-SULUR-001",
            available: false,
            ticket: null,
            expires_in_sec: null,
            approver_stamp: null,
          }),
          { status: 200 }
        );
      }
      if (url === "/api/v1/auth/approver-tickets" && method === "POST") {
        capturedMintBody = init?.body ? (JSON.parse(String(init.body)) as Record<string, unknown>) : null;
        return new Response(
          JSON.stringify({
            ticket: "apv1.verifier.ticket",
            expires_at: "2026-12-07T09:10:00Z",
            ttl_sec: 120,
            action: "ISSUE_PASS",
            approver_stamp: {
              approver_identity_id: "op-ver-1",
              approver_service_no: "VER-01",
              approver_rank: "Sqn Ldr",
              approver_full_name: "K. SHARMA",
              verify_method: "FACE",
              device_serial: "ESSL-SULUR-001",
              device_display_name: "Pass Section Desk 01",
              approved_at: "2026-12-07T09:05:00Z",
            },
          }),
          { status: 200 }
        );
      }
      return new Response("{}", { status: 200 });
    });
    vi.stubGlobal("fetch", fetchMock);

    render(
      <ConsoleProviders mode="light">
        <BiometricApproverModal
          isOpen={true}
          actionLabel="Issue New Pass"
          expectedAction="ISSUE_PASS"
          operatorRole="MASTER_ADMIN"
          token="admin-jwt"
          onConfirm={vi.fn()}
          onCancel={vi.fn()}
        />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(screen.getByText("Desk FRT PIN: 90001")).toBeInTheDocument();
      expect(screen.getByText("Face Registered")).toBeInTheDocument();
      expect(screen.getByText("Finger Pending")).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Mint Live Approver Stamp/i })
    );

    await waitFor(() => {
      expect(capturedMintBody).not.toBeNull();
      expect(capturedMintBody?.approver_service_no).toBe("VER-01");
    });
  });
});
