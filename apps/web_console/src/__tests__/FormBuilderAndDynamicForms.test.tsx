import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, describe, expect, it, vi } from "vitest";
import { setStoredOperatorToken } from "../api/client";
import type {
  FormTemplateResponse,
  FormTemplateSchemaPayload,
  OperatorMeResponse,
  StationPolicyPayload,
} from "../api/types";
import { App } from "../App";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { EnrollmentAndQrRenewTab } from "../pages/EnrollmentAndQrRenewTab";
import { FormBuilderTab } from "../pages/FormBuilderTab";
import { VehicleComplianceTab } from "../pages/VehicleComplianceTab";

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
    "ENROLL_CONTRACTOR_AND_SCHOOL",
    "ISSUE_VISITOR_PASS",
    "REGISTER_AND_UPDATE_VEHICLE",
    "RUN_WATCHDOG_AND_ACK_ALERTS",
  ],
};

const AUTHORIZER_ME: OperatorMeResponse = {
  operator_id: "op-auth-1",
  service_no: "AUTH-01",
  rank: "Sqn Ldr",
  full_name: "Pass Authorizer",
  role: "PASS_AUTHORIZER",
  can_approve_passes: true,
  effective_capabilities: ["ENROLL_MASTER_PERSONNEL", "ISSUE_VISITOR_PASS"],
};

const BASE_PASS_SCHEMA: FormTemplateSchemaPayload = {
  sections: [
    {
      section_id: "identity_details",
      title: "Identity Details & Validity",
      description: "Core service details",
      order: 0,
    },
    {
      section_id: "verification_docs",
      title: "Verification & Credential Custody",
      description: "Documents and RFID",
      order: 1,
    },
  ],
  fields: [
    {
      field_key: "category",
      source: "BUILTIN",
      label: "Station Category",
      field_type: "DROPDOWN",
      section_id: "identity_details",
      order: 0,
      is_required: true,
      is_visible: true,
      is_core_locked: true,
      placeholder: null,
      help_text: null,
      options: [{ value: "IAF_SERVING", label: "IAF Serving" }],
      min_value: null,
      max_value: null,
      max_length: null,
      regex_pattern: null,
      default_value: "IAF_SERVING",
    },
    {
      field_key: "full_name",
      source: "BUILTIN",
      label: "Full Legal Name",
      field_type: "TEXT",
      section_id: "identity_details",
      order: 1,
      is_required: true,
      is_visible: true,
      is_core_locked: true,
      placeholder: null,
      help_text: null,
      options: [],
      min_value: null,
      max_value: null,
      max_length: null,
      regex_pattern: null,
      default_value: null,
    },
    {
      field_key: "service_or_emp_no",
      source: "BUILTIN",
      label: "Service / Employee No",
      field_type: "ALPHANUMERIC",
      section_id: "identity_details",
      order: 2,
      is_required: true,
      is_visible: true,
      is_core_locked: true,
      placeholder: null,
      help_text: null,
      options: [],
      min_value: null,
      max_value: null,
      max_length: null,
      regex_pattern: null,
      default_value: null,
    },
    {
      field_key: "phone",
      source: "BUILTIN",
      label: "Contact Phone",
      field_type: "PHONE",
      section_id: "identity_details",
      order: 3,
      is_required: false,
      is_visible: true,
      is_core_locked: false,
      placeholder: null,
      help_text: null,
      options: [],
      min_value: null,
      max_value: null,
      max_length: null,
      regex_pattern: null,
      default_value: null,
    },
    {
      field_key: "rfid_card_no",
      source: "BUILTIN",
      label: "Assigned RFID Token",
      field_type: "ALPHANUMERIC",
      section_id: "verification_docs",
      order: 0,
      is_required: false,
      is_visible: true,
      is_core_locked: false,
      placeholder: null,
      help_text: null,
      options: [],
      min_value: null,
      max_value: null,
      max_length: null,
      regex_pattern: null,
      default_value: null,
    },
  ],
};

function makeSampleTemplates(): FormTemplateResponse[] {
  return [
    {
      id: "tpl-pass-master",
      template_key: "PASS_MASTER_PERSONNEL",
      base_target: "PASS_MASTER_PERSONNEL",
      is_builtin_default: true,
      title: "Station Personnel Pass",
      form_type_label: "Pass Enrollment — Master Personnel",
      description: "IAF and civilian personnel pass form",
      default_station_category: "IAF_SERVING",
      is_active: true,
      version_no: 1,
      schema_payload: BASE_PASS_SCHEMA,
      updated_by_service_no: "SYSTEM_BOOTSTRAP",
      created_at: "2026-12-10T00:00:00Z",
      updated_at: "2026-12-10T00:00:00Z",
    },
    {
      id: "tpl-vehicle",
      template_key: "VEHICLE_ENROLLMENT",
      base_target: "VEHICLE_ENROLLMENT",
      is_builtin_default: true,
      title: "Vehicle Registration & Compliance (.C1/.C2)",
      form_type_label: "Vehicle Enrollment Form",
      description: "Vehicle certificates and RFID registration",
      default_station_category: null,
      is_active: true,
      version_no: 1,
      schema_payload: {
        sections: [
          {
            section_id: "vehicle_identity",
            title: "Owner, Plate & Vehicle Profile",
            description: null,
            order: 0,
          },
          {
            section_id: "transport_custom",
            title: "Transport Wing Inspection",
            description: "Custom inspection metadata",
            order: 1,
          },
        ],
        fields: [
          {
            field_key: "owner_identity_id",
            source: "BUILTIN",
            label: "Owner / Sponsor Identity",
            field_type: "TEXT",
            section_id: "vehicle_identity",
            order: 0,
            is_required: true,
            is_visible: true,
            is_core_locked: true,
            placeholder: null,
            help_text: null,
            options: [],
            min_value: null,
            max_value: null,
            max_length: null,
            regex_pattern: null,
            default_value: null,
          },
          {
            field_key: "fastag_serial",
            source: "CUSTOM",
            label: "Gate Sticker Serial",
            field_type: "ALPHANUMERIC",
            section_id: "transport_custom",
            order: 0,
            is_required: false,
            is_visible: true,
            is_core_locked: false,
            placeholder: "e.g., STN-43-001",
            help_text: null,
            options: [],
            min_value: null,
            max_value: null,
            max_length: null,
            regex_pattern: null,
            default_value: null,
          },
        ],
      },
      updated_by_service_no: "SYSTEM_BOOTSTRAP",
      created_at: "2026-12-10T00:00:00Z",
      updated_at: "2026-12-10T00:00:00Z",
    },
  ];
}

const SAMPLE_POLICY: StationPolicyPayload = {
  school_student_biometric_required: true,
  visitor_escort_zones: ["TECHNICAL_RED"],
  provisional_pv_allowed: true,
  provisional_pv_grace_days: 30,
  veteran_fast_track_enabled: true,
  veteran_fast_track_gates: ["G6_WELFARE"],
  default_duplicate_cooldown_sec: 60,
  category_cooldown_overrides: {},
  max_validity_days_by_category: { IAF_SERVING: 1827 },
  vehicle_yellow_warning_days: 30,
  vehicle_include_month_end_horizon: true,
  late_exit_action_mode: "ALLOW_WITH_ALERT",
  watchdog_shift_grace_minutes: 30,
  watchdog_max_outsider_hours: 14,
  watchdog_max_vehicle_hours: 18,
  custom_field_definitions: [],
};

describe("FormBuilderAndDynamicForms", () => {
  afterEach(() => {
    cleanup();
    setStoredOperatorToken(null);
    vi.restoreAllMocks();
  });

  it("exposes Form Builder Studio tab exclusively to MASTER_ADMIN and hides it from PASS_AUTHORIZER", async () => {
    const sampleTpls = makeSampleTemplates();
    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.startsWith("/api/v1/auth/me")) {
          return new Response(JSON.stringify(AUTHORIZER_ME), { status: 200 });
        }
        if (url.startsWith("/api/v1/forms/templates")) {
          return new Response(JSON.stringify(sampleTpls), { status: 200 });
        }
        if (url.startsWith("/api/v1/policies/active/bootstrap")) {
          return new Response(
            JSON.stringify({
              active_policy: {
                id: "pol-1",
                version_no: 1,
                payload: SAMPLE_POLICY,
              },
              station_rules: [],
              gate_capabilities: [],
            }),
            { status: 200 }
          );
        }
        if (url.startsWith("/api/v1/command/presence-summary") || url.startsWith("/api/v1/occupancy/summary")) {
          return new Response(
            JSON.stringify({
              as_of_utc: "2026-12-10T00:00:00Z",
              total_identities_inside: 0,
              quarter_residents_inside: 0,
              outside_workers_inside: 0,
              by_category_inside: {},
              active_visitors_inside: 0,
              visitors_by_zone: {},
              vehicles_inside: 0,
              open_watchdog_alerts: 0,
              critical_watchdog_alerts: 0,
              zone_occupancy: {},
              gate_occupancy: {},
            }),
            { status: 200 }
          );
        }
        if (url.startsWith("/api/v1/command/reports/daily-summary")) {
          return new Response(
            JSON.stringify({
              report_date: "2026-12-10",
              total_events: 0,
              entries_authorized: 0,
              exits_recorded: 0,
              denials_count: 0,
              by_gate: {},
            }),
            { status: 200 }
          );
        }
        return new Response("[]", { status: 200 });
      })
    );

    setStoredOperatorToken("auth-token");
    window.history.pushState({}, "", "/app/command");
    render(<App />);

    await waitFor(() => {
      expect(screen.getAllByText("Pass Section & Enrollment").length).toBeGreaterThanOrEqual(1);
    });
    expect(screen.queryByText("Form Builder Studio")).not.toBeInTheDocument();

    cleanup();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL) => {
        const url = String(input);
        if (url.startsWith("/api/v1/auth/me")) {
          return new Response(JSON.stringify(ADMIN_ME), { status: 200 });
        }
        if (url.startsWith("/api/v1/forms/templates")) {
          return new Response(JSON.stringify(sampleTpls), { status: 200 });
        }
        if (url.startsWith("/api/v1/policies/active/bootstrap")) {
          return new Response(
            JSON.stringify({
              active_policy: {
                id: "pol-1",
                version_no: 1,
                payload: SAMPLE_POLICY,
              },
              station_rules: [],
              gate_capabilities: [],
            }),
            { status: 200 }
          );
        }
        if (url.startsWith("/api/v1/command/presence-summary") || url.startsWith("/api/v1/occupancy/summary")) {
          return new Response(
            JSON.stringify({
              as_of_utc: "2026-12-10T00:00:00Z",
              total_identities_inside: 0,
              quarter_residents_inside: 0,
              outside_workers_inside: 0,
              by_category_inside: {},
              active_visitors_inside: 0,
              visitors_by_zone: {},
              vehicles_inside: 0,
              open_watchdog_alerts: 0,
              critical_watchdog_alerts: 0,
              zone_occupancy: {},
              gate_occupancy: {},
            }),
            { status: 200 }
          );
        }
        if (url.startsWith("/api/v1/command/reports/daily-summary")) {
          return new Response(
            JSON.stringify({
              report_date: "2026-12-10",
              total_events: 0,
              entries_authorized: 0,
              exits_recorded: 0,
              denials_count: 0,
              by_gate: {},
            }),
            { status: 200 }
          );
        }
        return new Response("[]", { status: 200 });
      })
    );

    setStoredOperatorToken("admin-token");
    window.history.pushState({}, "", "/app/forms");
    render(<App />);

    await waitFor(() => {
      expect(
        screen.getAllByText("Form Builder Studio").length
      ).toBeGreaterThanOrEqual(1);
    });
  }, 15000);

  it("walks through FormBuilderTab steps to add sections & custom fields, hide/restore fields, and publish", async () => {
    const sampleTpls = makeSampleTemplates();
    let publishedBody: Record<string, unknown> | null = null;
    const onTemplatesChanged = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.includes("/versions")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (
          url.endsWith("/api/v1/forms/templates/PASS_MASTER_PERSONNEL") &&
          method === "PUT"
        ) {
          publishedBody = JSON.parse(String(init?.body ?? "{}"));
          const updated: FormTemplateResponse = {
            ...sampleTpls[0]!,
            title: String(publishedBody?.title ?? sampleTpls[0]!.title),
            version_no: 2,
            schema_payload:
              (publishedBody?.schema_payload as FormTemplateSchemaPayload) ??
              sampleTpls[0]!.schema_payload,
          };
          return new Response(JSON.stringify(updated), { status: 200 });
        }
        if (url.startsWith("/api/v1/forms/templates")) {
          return new Response(JSON.stringify(sampleTpls), { status: 200 });
        }
        return new Response("[]", { status: 200 });
      })
    );

    render(
      <ConsoleProviders mode="dark">
        <FormBuilderTab
          me={ADMIN_ME}
          token="admin-jwt"
          onTemplatesUpdated={onTemplatesChanged}
        />
      </ConsoleProviders>
    );

    // Visual Canvas: verify sections & fields load directly in place
    await waitFor(() => {
      expect(
        screen.getAllByText(/Station Personnel Pass/i).length
      ).toBeGreaterThanOrEqual(1);
      expect(screen.getByText("Assigned RFID Token")).toBeInTheDocument();
    });

    // Remove optional built-in field `Assigned RFID Token`, then restore it
    fireEvent.click(
      screen.getByRole("button", { name: /Remove Assigned RFID Token/i })
    );
    await waitFor(() => {
      expect(
        screen.getByRole("button", { name: /Restore "Assigned RFID Token"/i })
      ).toBeInTheDocument();
    });
    fireEvent.click(
      screen.getByRole("button", { name: /Restore "Assigned RFID Token"/i })
    );
    await waitFor(() => {
      expect(screen.getByText("Assigned RFID Token")).toBeInTheDocument();
    });

    // Quick-add a Text field via inline palette & verify it enters inline title editing
    const addTextBtns = screen.getAllByRole("button", { name: /^Text$/i });
    fireEvent.click(addTextBtns[addTextBtns.length - 1]!);
    const titleInput = await screen.findByDisplayValue("New Text Field");
    fireEvent.change(titleInput, { target: { value: "Blood Group Note" } });
    fireEvent.blur(titleInput);

    await waitFor(() => {
      expect(screen.getByText("Blood Group Note")).toBeInTheDocument();
    });

    // Switch to Live Preview tab
    fireEvent.click(screen.getByRole("radio", { name: /Live Preview/i }));
    await waitFor(() => {
      expect(screen.getByText(/Live User Form Preview/i)).toBeInTheDocument();
    });

    fireEvent.click(
      screen.getByRole("button", { name: /Save & Publish \(v2\)/i })
    );

    await waitFor(() => {
      expect(publishedBody).not.toBeNull();
    });
    expect(onTemplatesChanged).toHaveBeenCalled();
  }, 15000);

  it("renders dynamic custom pass template, Excel toolbar, custom fields, & hidden built-ins in Enrollment and Vehicle tabs", async () => {
    const customPassTpl: FormTemplateResponse = {
      id: "tpl-custom-aircrew",
      template_key: "CUSTOM_AIRCREW_PASS",
      base_target: "PASS_MASTER_PERSONNEL",
      is_builtin_default: false,
      title: "Aircrew Flightline Pass",
      form_type_label: "Custom Aircrew Pass",
      description: "Customized aircrew checklist",
      default_station_category: "IAF_SERVING",
      is_active: true,
      version_no: 2,
      schema_payload: {
        sections: [
          ...BASE_PASS_SCHEMA.sections,
          {
            section_id: "flight_safety",
            title: "Flightline Safety Briefing",
            description: "Added in Form Builder Studio",
            order: 2,
          },
        ],
        fields: [
          ...BASE_PASS_SCHEMA.fields.map((f) =>
            f.field_key === "rfid_card_no" ? { ...f, is_visible: false } : f
          ),
          {
            field_key: "blood_group_alpha",
            source: "CUSTOM",
            label: "Medical Officer Name",
            field_type: "ALPHABETIC",
            section_id: "flight_safety",
            order: 0,
            is_required: true,
            is_visible: true,
            is_core_locked: false,
            placeholder: "Alphabetic only",
            help_text: null,
            options: [],
            min_value: null,
            max_value: null,
            max_length: null,
            regex_pattern: null,
            default_value: null,
          },
        ],
      },
      updated_by_service_no: "CMD-ADMIN",
      created_at: "2026-12-10T00:00:00Z",
      updated_at: "2026-12-10T00:00:00Z",
    };
    const templates = [...makeSampleTemplates(), customPassTpl];

    vi.stubGlobal(
      "fetch",
      vi.fn(async () => new Response("[]", { status: 200 }))
    );

    render(
      <ConsoleProviders mode="dark">
        <EnrollmentAndQrRenewTab
          me={ADMIN_ME}
          token="admin-jwt"
          activePolicy={SAMPLE_POLICY}
          formTemplates={templates}
        />
      </ConsoleProviders>
    );

    // Excel toolbar & custom pass template card appear immediately
    expect(
      screen.getByRole("button", { name: /Download Excel Template \(\.xlsx\)/i })
    ).toBeInTheDocument();
    expect(
      screen.getByRole("button", { name: /Bulk Import Excel \(\.xlsx\)/i })
    ).toBeInTheDocument();

    const aircrewCard = screen.getByRole("checkbox", {
      name: /Aircrew Flightline Pass/i,
    });
    fireEvent.click(aircrewCard);

    await waitFor(() => {
      expect(screen.getByText("Flightline Safety Briefing")).toBeInTheDocument();
      expect(screen.getByLabelText(/Medical Officer Name/i)).toBeInTheDocument();
    });
    expect(screen.queryByLabelText(/Assigned RFID Token/i)).not.toBeInTheDocument();

    cleanup();

    render(
      <ConsoleProviders mode="dark">
        <VehicleComplianceTab
          me={ADMIN_ME}
          token="admin-jwt"
          formTemplates={templates}
        />
      </ConsoleProviders>
    );

    fireEvent.click(screen.getByRole("radio", { name: /Enroll Vehicle/i }));
    await waitFor(() => {
      expect(screen.getByText("Transport Wing Inspection")).toBeInTheDocument();
      expect(screen.getByLabelText(/Gate Sticker Serial/i)).toBeInTheDocument();
    });
  }, 15000);

  it("converts Text field to Dropdown, adds multiple dropdown options, and exports/restores local JSON config", async () => {
    const sampleTpls = makeSampleTemplates();
    let exportedCalled = false;
    let restoredBody: Record<string, unknown> | null = null;
    const origCreateObjUrl = URL.createObjectURL;
    const origRevokeObjUrl = URL.revokeObjectURL;
    URL.createObjectURL = vi.fn(() => "blob:mock-config");
    URL.revokeObjectURL = vi.fn();

    vi.stubGlobal(
      "fetch",
      vi.fn(async (input: RequestInfo | URL, init?: RequestInit) => {
        const url = String(input);
        const method = (init?.method ?? "GET").toUpperCase();
        if (url.includes("/versions")) {
          return new Response(JSON.stringify([]), { status: 200 });
        }
        if (url.startsWith("/api/v1/forms/config-export")) {
          exportedCalled = true;
          return new Response(
            JSON.stringify({
              bundle_format: "AFS_SULUR_FORM_CONFIG_V1",
              exported_at_utc: "2026-12-13T00:00:00Z",
              station_code: "AFS-SULUR-43WG",
              templates: sampleTpls,
            }),
            { status: 200 }
          );
        }
        if (url.endsWith("/api/v1/forms/config-restore") && method === "POST") {
          restoredBody = JSON.parse(String(init?.body ?? "{}"));
          return new Response(
            JSON.stringify({
              restored_count: 1,
              created_count: 0,
              updated_count: 1,
              restored_keys: ["PASS_MASTER_PERSONNEL"],
              templates: sampleTpls,
            }),
            { status: 200 }
          );
        }
        if (url.startsWith("/api/v1/forms/templates")) {
          return new Response(JSON.stringify(sampleTpls), { status: 200 });
        }
        return new Response("[]", { status: 200 });
      })
    );

    try {
      render(
        <ConsoleProviders mode="dark">
          <FormBuilderTab me={ADMIN_ME} token="admin-jwt" />
        </ConsoleProviders>
      );

      await waitFor(() => {
        expect(screen.getByText("Contact Phone")).toBeInTheDocument();
      });

      // 1a. Verify clicking the type Popover pill stays open (dialog mounts cleanly)
      const typePillBtns = screen.getAllByRole("button", {
        name: /Field type: Phone/i,
      });
      fireEvent.click(typePillBtns[0]!);
      await waitFor(() => {
        expect(
          screen.getByRole("dialog", { name: /Change type for Contact Phone/i })
        ).toBeInTheDocument();
      });

      // 1b. Convert built-in `phone` field to Dropdown via 1-click button
      const toDropdownBtns = screen.getAllByRole("button", {
        name: /^To Dropdown$/i,
      });
      fireEvent.click(toDropdownBtns[toDropdownBtns.length - 1]!);

      // Verify seeded Option 1 / Option 2 appear & add multiple choices + auto-add
      await waitFor(() => {
        expect(screen.getByText(/Dropdown Choices \(2\)/i)).toBeInTheDocument();
      });

      const addInput = screen.getAllByPlaceholderText(
        /Type new choice \(or comma list\)/i
      )[0]!;
      fireEvent.change(addInput, { target: { value: "Duty Desk, Squadron HQ" } });
      fireEvent.click(screen.getAllByRole("button", { name: /^Add Option$/i })[0]!);

      await waitFor(() => {
        expect(screen.getByText(/Dropdown Choices \(4\)/i)).toBeInTheDocument();
        expect(screen.getByText("Duty Desk")).toBeInTheDocument();
        expect(screen.getByText("Squadron HQ")).toBeInTheDocument();
      });

      // Clicking Add Option with blank input still creates an editable new option
      fireEvent.click(screen.getAllByRole("button", { name: /^Add Option$/i })[0]!);
      await waitFor(() => {
        expect(screen.getByText(/Dropdown Choices \(5\)/i)).toBeInTheDocument();
      });

      // 2. Local config download
      fireEvent.click(
        screen.getByRole("button", { name: /Backup All Configs \(\.json\)/i })
      );
      await waitFor(() => {
        expect(exportedCalled).toBe(true);
      });

      // 3. Local config restore dialog
      fireEvent.click(
        screen.getByRole("button", { name: /^Restore Config \(\.json\)$/i })
      );
      await waitFor(() => {
        expect(
          screen.getByText(/Restore Form Configuration \(\.json\)/i)
        ).toBeInTheDocument();
      });

      const backupJson = JSON.stringify({
        bundle_format: "AFS_SULUR_FORM_CONFIG_V1",
        templates: [sampleTpls[0]!],
      });
      const fakeFile = new File([backupJson], "afs_config.json", {
        type: "application/json",
      });
      if (typeof fakeFile.text !== "function") {
        Object.defineProperty(fakeFile, "text", {
          value: async () => backupJson,
        });
      }
      const jsonInputEl = Array.from(
        document.querySelectorAll<HTMLInputElement>('input[type="file"]')
      ).find((el) => (el.getAttribute("accept") ?? "").includes(".json"));
      expect(jsonInputEl).toBeDefined();
      fireEvent.change(jsonInputEl!, { target: { files: [fakeFile] } });

      await waitFor(() => {
        expect(
          screen.getByText(/Ready to restore 1 template\(s\)/i)
        ).toBeInTheDocument();
      });
      fireEvent.click(
        screen.getByRole("button", { name: /Restore & Publish Configs/i })
      );
      await waitFor(() => {
        expect(restoredBody).not.toBeNull();
      });
    } finally {
      URL.createObjectURL = origCreateObjUrl;
      URL.revokeObjectURL = origRevokeObjUrl;
    }
  }, 15000);
});
