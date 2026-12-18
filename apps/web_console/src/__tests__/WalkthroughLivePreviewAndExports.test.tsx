import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { IafFooter } from "../components/iaf/IafFooter";
import { EntityInspectorDrawer } from "../components/EntityInspectorDrawer";
import { BaMachineTab } from "../pages/BaMachineTab";
import { CommandDashboardTab } from "../pages/CommandDashboardTab";
import { DevicesAndQueuesTab } from "../pages/DevicesAndQueuesTab";
import { FormBuilderTab } from "../pages/FormBuilderTab";
import type {
  FormTemplateResponse,
  IdentityDetailResponse,
  OperatorMeResponse,
} from "../api/types";

const ADMIN_ME: OperatorMeResponse = {
  operator_id: "op-admin-1",
  service_no: "CMD-ADMIN",
  rank: "Gp Capt",
  full_name: "Station Master Admin",
  role: "MASTER_ADMIN",
  can_approve_passes: true,
  effective_capabilities: [
    "ENROLL_MASTER_PERSONNEL",
    "ENROLL_DEPENDENT_AND_DOMESTIC",
    "REGISTER_AND_UPDATE_VEHICLE",
    "ISSUE_VISITOR_PASS",
    "RUN_WATCHDOG_AND_ACK_ALERTS",
    "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET",
    "EXPORT_EVACUATION_AND_DAILY_REPORTS",
  ],
};

const VEHICLE_TPL: FormTemplateResponse = {
  id: "tpl-veh-1",
  template_key: "VEHICLE_ENROLLMENT",
  base_target: "VEHICLE_ENROLLMENT",
  is_builtin_default: true,
  title: "Station Vehicle Registration",
  form_type_label: "Vehicle Enrollment Form",
  description: "Plate & insurance rules",
  default_station_category: null,
  is_active: true,
  version_no: 1,
  schema_payload: {
    sections: [
      {
        section_id: "vehicle_identity",
        title: "Vehicle Identity",
        description: null,
        order: 0,
      },
    ],
    fields: [
      {
        field_key: "plate_number",
        source: "BUILTIN",
        label: "Registration Plate Number",
        field_type: "ALPHANUMERIC",
        section_id: "vehicle_identity",
        order: 0,
        is_required: true,
        is_visible: true,
        is_core_locked: true,
        placeholder: "e.g., TN37AF1234",
        help_text: null,
        options: [],
        min_value: null,
        max_value: null,
        max_length: null,
        regex_pattern: "^[A-Z]{2}\\d{2}[A-Z]{1,3}\\d{1,4}$",
        default_value: null,
      },
    ],
  },
  updated_by_service_no: "SYSTEM",
  created_at: "2026-12-01T00:00:00Z",
  updated_at: "2026-12-01T00:00:00Z",
};

describe("Walkthrough Live Preview, One-Way Modes, BA Remarks, KPI & Person Log Exports", () => {
  afterEach(() => {
    cleanup();
    vi.restoreAllMocks();
  });

  it("renders trimmed IafFooter without spec sources or image credits", () => {
    render(
      <ConsoleProviders>
        <IafFooter />
      </ConsoleProviders>
    );
    expect(
      screen.getByText(/43 WING • AIR FORCE STATION SULUR/i)
    ).toBeInTheDocument();
    expect(screen.getByText(/नभः स्पृशं दीप्तम्/)).toBeInTheDocument();
    expect(
      screen.queryByText(/PUBLIC SPECIFICATION SOURCES/i)
    ).not.toBeInTheDocument();
    expect(
      screen.queryByText(/IMAGE CREDITS \(GODL-INDIA\)/i)
    ).not.toBeInTheDocument();
  });

  it("supports direct double-click & (i) Popover regex/rule edits in Form Studio Live Preview and Sponsor Catalog", async () => {
    let publishedBody: Record<string, unknown> | null = null;
    let addedSponsorCode: string | null = null;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/api/v1/forms/templates") && method === "GET") {
        return new Response(JSON.stringify([VEHICLE_TPL]), { status: 200 });
      }
      if (url.includes("/versions")) {
        return new Response("[]", { status: 200 });
      }
      if (url.includes("/api/v1/forms/templates/VEHICLE_ENROLLMENT") && method === "PUT") {
        publishedBody = JSON.parse(String(init?.body ?? "{}")) as Record<string, unknown>;
        return new Response(
          JSON.stringify({ ...VEHICLE_TPL, version_no: 2 }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/forms/sponsor-types") && method === "GET") {
        return new Response(
          JSON.stringify([
            {
              id: "st-1",
              sponsor_code: "AF_PERSONNEL",
              display_name: "AF Personnel",
              description: null,
              is_builtin_default: true,
              is_active: true,
              created_at: "2026-12-01T00:00:00Z",
              updated_at: "2026-12-01T00:00:00Z",
            },
          ]),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/forms/sponsor-types") && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          sponsor_code: string;
          display_name: string;
        };
        addedSponsorCode = body.sponsor_code;
        return new Response(
          JSON.stringify({
            id: "st-2",
            sponsor_code: body.sponsor_code,
            display_name: body.display_name,
            description: null,
            is_builtin_default: false,
            is_active: true,
            created_at: "2026-12-01T00:00:00Z",
            updated_at: "2026-12-01T00:00:00Z",
          }),
          { status: 201 }
        );
      }
      return new Response("{}", { status: 200 });
    });

    render(
      <ConsoleProviders>
        <FormBuilderTab me={ADMIN_ME} token="tok-admin" />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(screen.getByText(/Vehicle Identity/i)).toBeInTheDocument();
    });

    // Switch to Live Preview and clear plate regex via (i) Popover
    fireEvent.click(screen.getByRole("radio", { name: /Live Preview/i }));
    const infoBtn = await screen.findByRole("button", {
      name: /Rules & settings for Registration Plate Number/i,
    });
    fireEvent.click(infoBtn);
    const clearBtn = await screen.findByRole("button", { name: /Clear Rule/i });
    fireEvent.click(clearBtn);

    fireEvent.click(screen.getByRole("button", { name: /Save & Publish \(v2\)/i }));
    await waitFor(() => {
      expect(publishedBody).not.toBeNull();
    });
    const sentSchema = (
      publishedBody as unknown as {
        schema_payload?: {
          fields?: Array<{ field_key: string; regex_pattern: string | null }>;
        };
      } | null
    )?.schema_payload;
    const plateField = sentSchema?.fields?.find((f) => f.field_key === "plate_number");
    expect(plateField?.regex_pattern).toBeNull();

    // Open Sponsor Classifications catalog dialog and add custom option
    fireEvent.click(screen.getByRole("button", { name: /Sponsor Classifications/i }));
    const labelInput = await screen.findByLabelText(/Display Label/i);
    fireEvent.change(labelInput, { target: { value: "MES Runway Project" } });
    fireEvent.click(screen.getByRole("button", { name: /Add Classification/i }));
    await waitFor(() => {
      expect(addedSponsorCode).toBe("MES_RUNWAY_PROJECT");
    });
  });

  it("exposes DEDICATED_ENTRY mode, Online/Offline status, and bulk cooldown sync in Devices tab", async () => {
    let bulkCooldownPosted: number | null = null;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.endsWith("/api/v1/devices")) {
        return new Response(
          JSON.stringify([
            {
              id: "dev-1",
              serial_number: "ESSL-ONEWAY-IN",
              mac_address: "02:43:53:00:01:91",
              display_name: "Tech Area Entry Lane",
              gate_id: "G3_TECH",
              lane_type: "PEDESTRIAN",
              operational_mode: "DEDICATED_ENTRY",
              last_known_ip: "10.43.10.91",
              is_enabled: true,
              duplicate_cooldown_sec: 60,
              sync_pending_gate_purge: false,
              last_seen_at: new Date().toISOString(),
            },
          ]),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/devices/bulk-cooldown") && method === "POST") {
        const body = JSON.parse(String(init?.body ?? "{}")) as {
          duplicate_cooldown_sec: number;
        };
        bulkCooldownPosted = body.duplicate_cooldown_sec;
        return new Response(
          JSON.stringify({
            updated_device_count: 1,
            queued_commands_count: 1,
            duplicate_cooldown_sec: 120,
            device_serials: ["ESSL-ONEWAY-IN"],
          }),
          { status: 200 }
        );
      }
      if (
        url.includes("/api/v1/adms/") ||
        url.includes("/api/v1/devices/queues") ||
        url.includes("/api/v1/edge-sync/nodes") ||
        url.includes("/api/v1/workstations") ||
        url.includes("/api/v1/devices/pending")
      ) {
        return new Response("[]", { status: 200 });
      }
      return new Response("[]", { status: 200 });
    });

    render(
      <ConsoleProviders>
        <DevicesAndQueuesTab me={ADMIN_ME} token="tok-admin" />
      </ConsoleProviders>
    );

    await waitFor(() => {
      expect(screen.getByText("Tech Area Entry Lane")).toBeInTheDocument();
    });
    expect(
      screen.getAllByText(/One-Way Entry Gate \(IN Only\)/i).length
    ).toBeGreaterThan(0);
    expect(screen.getAllByText(/Online/i).length).toBeGreaterThan(0);

    fireEvent.click(screen.getByRole("button", { name: /^120s$/i }));
    await waitFor(() => {
      expect(bulkCooldownPosted).toBe(120);
    });
  });

  it("displays 300s BA default and lets operator update BA row remarks", async () => {
    let savedNotes: string | null = null;

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input, init) => {
      const url = String(input);
      const method = (init?.method ?? "GET").toUpperCase();
      if (url.includes("/api/v1/visitors/ba-checks/ba-row-1/remarks") && method === "PATCH") {
        const body = JSON.parse(String(init?.body ?? "{}")) as { notes: string | null };
        savedNotes = body.notes;
        return new Response(
          JSON.stringify({
            id: "ba-row-1",
            checked_at: "2026-12-14T08:00:00Z",
            gate_id: "G2_MAIN",
            device_serial: "ESSL-003",
            analyzer_serial_no: "SC806-1",
            subject_identity_id: "id-1",
            subject_visitor_pass_id: null,
            bac_mg_per_100ml: 0.0,
            result: "PASS_ZERO_BAC",
            auto_suspended_access: false,
            conducted_by_service_no: "SENTRY-01",
            notes: body.notes,
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/visitors/ba-checks")) {
        return new Response(
          JSON.stringify({
            items: [
              {
                id: "ba-row-1",
                checked_at: "2026-12-14T08:00:00Z",
                gate_id: "G2_MAIN",
                device_serial: "ESSL-003",
                analyzer_serial_no: "SC806-1",
                subject_kind: "IDENTITY",
                subject_id: "id-1",
                subject_code: "941320-F",
                subject_name: "Sgt Vikas",
                subject_rank_or_title: "Sgt",
                subject_category_or_zone: "IAF_SERVING",
                subject_current_status: "ACTIVE",
                bac_mg_per_100ml: 0.0,
                result: "PASS_ZERO_BAC",
                auto_suspended_access: false,
                conducted_by_service_no: "SENTRY-01",
                notes: null,
              },
            ],
            total_count: 1,
            pass_count: 1,
            fail_positive_count: 0,
            refused_count: 0,
            auto_suspended_count: 0,
            highest_bac_observed: 0.0,
            known_analyzer_serials: ["SC806-1"],
            by_gate: [],
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/edge/hardware/capabilities")) {
        return new Response(
          JSON.stringify({
            workstation_code: "WKS-G2",
            assigned_gate_id: "G2_MAIN",
            operating_mode: "ONLINE_SYNCED",
            qr_reader_enabled: true,
            adb_ba_enabled: true,
            adb_ba_status: "DISCONNECTED",
            anpr_enabled: false,
            ba_disconnect_grace_sec: 300,
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/edge/hardware/ba/status")) {
        return new Response(
          JSON.stringify({ enabled: true, state: "DISCONNECTED" }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/edge/hardware/ba/recent-punches")) {
        return new Response(
          JSON.stringify({ gate_id: "G2_MAIN", items: [], total_count: 0, has_more: false }),
          { status: 200 }
        );
      }
      return new Response("[]", { status: 200 });
    });

    render(
      <ConsoleProviders>
        <BaMachineTab me={ADMIN_ME} token="tok-admin" />
      </ConsoleProviders>
    );

    expect(await screen.findByRole("button", { name: /300s Default/i })).toBeInTheDocument();
    const addRemarkBtn = await screen.findByRole("button", { name: /Add Remark/i });
    fireEvent.click(addRemarkBtn);
    const remarkInput = await screen.findByPlaceholderText(/Add post-test remark/i);
    fireEvent.change(remarkInput, { target: { value: "Duty officer verified clear" } });
    fireEvent.click(screen.getByRole("button", { name: /^Save$/i }));
    await waitFor(() => {
      expect(savedNotes).toBe("Duty officer verified clear");
    });
  });

  it("shows KPI popup filter + PDF/Excel export and EntityInspector movement logs + export", async () => {
    const requestedUrls: string[] = [];
    vi.spyOn(URL, "createObjectURL").mockReturnValue("blob:test-export");
    vi.spyOn(URL, "revokeObjectURL").mockImplementation(() => {});

    vi.spyOn(globalThis, "fetch").mockImplementation(async (input) => {
      const url = String(input);
      requestedUrls.push(url);
      if (url.includes("/api/v1/command/presence-summary")) {
        return new Response(
          JSON.stringify({
            as_of_utc: "2026-12-14T10:00:00Z",
            total_identities_inside: 4,
            quarter_residents_inside: 2,
            outside_workers_inside: 2,
            living_in_total: 5,
            living_in_inside: 3,
            living_in_outside: 2,
            living_in_book_out: 2,
            living_in_overdue_outside: 0,
            living_in_on_leave_outside: 0,
            living_in_cutoff_time_ist: "20:00",
            active_visitors_inside: 1,
            vehicles_inside: 2,
            tech_area_still_not_out_count: 0,
            open_watchdog_alerts: 0,
            critical_watchdog_alerts: 0,
            by_category_inside: { IAF_SERVING: 4 },
            visitors_by_zone: {
              DOMESTIC_GREEN: 1,
              SCHOOL_AMBER: 0,
              TECHNICAL_RED: 0,
            },
            zone_occupancy: {},
            gate_occupancy: {},
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/command/kpi-drilldown/export")) {
        return new Response(new Blob(["%PDF-1.4"], { type: "application/pdf" }), {
          status: 200,
        });
      }
      if (url.includes("/api/v1/command/kpi-drilldown")) {
        return new Response(
          JSON.stringify({
            box_key: "TOTAL_INSIDE",
            title: "All Personnel Currently Inside Base",
            total_count: 1,
            items: [
              {
                subject_kind: "IDENTITY",
                subject_id: "id-941320",
                identifier_code: "941320-F",
                display_name: "Sgt Vikas",
                category_or_zone: "IAF_SERVING",
                unit_or_host: "43 WING OPS",
                residency_type: "INSIDE_QUARTER",
                phone: "9842201122",
                gate_id: "G2_MAIN",
                entered_at: "2026-12-14T08:00:00Z",
                duration_inside_minutes: 90,
                is_overstay: false,
                approved_by_summary: "Wg Cdr Sharma",
              },
            ],
            living_in_items: [],
            alerts: [],
          }),
          { status: 200 }
        );
      }
      if (url.includes("/api/v1/audit/transactions/export")) {
        return new Response(new Blob(["PK"], { type: "application/octet-stream" }), {
          status: 200,
        });
      }
      if (url.includes("/api/v1/audit/transactions")) {
        return new Response(
          JSON.stringify([
            {
              id: "tx-1",
              event_time: "2026-12-14T09:30:00Z",
              event_uid: "uid-1",
              device_serial: "SENTRY-WORKSTATION",
              device_display_name: "Sentry Workstation (G2_MAIN)",
              gate_id: "G2_MAIN",
              device_pin: 100011,
              identity_id: "id-941320",
              service_no_snapshot: "IAF-100011",
              full_name_snapshot: "Sgt Vikas",
              category_snapshot: "IAF_SERVING",
              verify_method: "SENTRY_OVERRIDE_BIO",
              decision: "ACCEPTED_OUT",
              resulting_presence: "OUTSIDE",
              approver_lineage_snapshot: null,
              manual_action_by: "Manual by Cpl Sentry (SENTRY-01)",
            },
          ]),
          { status: 200 }
        );
      }
      return new Response("[]", { status: 200 });
    });

    render(
      <ConsoleProviders>
        <CommandDashboardTab
          me={ADMIN_ME}
          token="tok-admin"
          manualCheckoutRequiresTicket={false}
          onInspectEntity={() => {}}
        />
      </ConsoleProviders>
    );

    const insideKpi = await screen.findByRole("button", {
      name: /Total Inside Base details/i,
    });
    fireEvent.click(insideKpi);
    expect(await screen.findByText(/Filter Name \/ Pass \/ Unit/i)).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /^Export PDF$/i }));
    await waitFor(() => {
      expect(
        requestedUrls.some((u) => u.includes("/api/v1/command/kpi-drilldown/export"))
      ).toBe(true);
    });

    cleanup();

    const samplePerson: IdentityDetailResponse = {
      id: "id-941320",
      device_pin: 100011,
      display_pass_code: "IAF-100011",
      enrollment_module: "MASTER_PERSONNEL",
      category: "IAF_SERVING",
      status: "ACTIVE",
      service_or_emp_no: "941320-F",
      rank_or_title: "Sgt",
      full_name: "Sgt Vikas",
      unit_or_org: "43 WING OPS",
      trade_or_branch: "FITTER",
      residency_type: "INSIDE_QUARTER",
      quarter_or_address: "SMQ-14/B",
      phone: "9842201122",
      rfid_card_no: null,
      is_govt_employee: true,
      pv_status: "NOT_REQUIRED",
      pv_reference_no: null,
      pv_reference_date: null,
      pv_valid_until: null,
      gov_id_verified_offline: true,
      gov_id_type: "Service ID",
      has_profile_photo: false,
      valid_from: "2026-12-01",
      valid_from_time: "00:00",
      valid_until: "2027-12-01",
      valid_until_time: "23:59",
      presence_state: "OUTSIDE",
      last_accepted_punch_at: "2026-12-14T09:30:00Z",
      last_gate_id: "G2_MAIN",
      last_device_serial: "SENTRY-WORKSTATION",
      enrolled_at_device_serial: "ESSL-001",
      enrolled_at_device_name: "Pass Desk",
      custom_metadata: {},
      approval_lineage: {
        created_approval: {
          approver_identity_id: "op-admin-1",
          approver_service_no: "CMD-ADMIN",
          approver_rank: "Gp Capt",
          approver_full_name: "Admin",
          verify_method: "FACE",
          device_serial: "ESSL-001",
          device_display_name: "Pass Desk",
          approved_at: "2026-12-01T00:00:00Z",
        },
        last_renewal_approval: null,
        sponsor_service_no: null,
        sponsor_full_name: null,
        active_sponsors: [],
        linked_dependents: [],
      },
      gate_permissions: [],
      school_links: [],
      created_at: "2026-12-01T00:00:00Z",
      updated_at: "2026-12-14T09:30:00Z",
    };

    render(
      <ConsoleProviders>
        <EntityInspectorDrawer
          entity={{ kind: "IDENTITY", data: samplePerson }}
          onClose={() => {}}
          me={ADMIN_ME}
          token="tok-admin"
          devices={[]}
          windows={[]}
          onEntityUpdated={() => {}}
          onDataChanged={() => {}}
        />
      </ConsoleProviders>
    );

    expect(
      await screen.findByText(/Movement & Gate Log History/i)
    ).toBeInTheDocument();
    expect(
      await screen.findByText(/Manual by Cpl Sentry \(SENTRY-01\)/i)
    ).toBeInTheDocument();
    fireEvent.click(screen.getByRole("button", { name: /Export Excel/i }));
    await waitFor(() => {
      expect(
        requestedUrls.some((u) => u.includes("/api/v1/audit/transactions/export"))
      ).toBe(true);
    });
  });
});
