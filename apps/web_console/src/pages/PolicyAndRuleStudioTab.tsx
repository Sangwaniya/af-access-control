import { useCallback, useEffect, useState } from "react";
import { ApiError, apiRequest, formatIstTimestamp } from "../api/client";
import {
  ALL_ROLE_CAPABILITIES,
  STATION_GATES,
  type ActiveGovernanceBootstrapResponse,
  type ApproverStampRecord,
  type CustomAccessRuleResponse,
  type CustomFieldDefinition,
  type CustomFieldType,
  type EnrollmentModule,
  type GateCapabilityProfileResponse,
  type GatePostureLevel,
  type LateExitActionMode,
  type OperatorMeResponse,
  type RoleCapabilityKey,
  type RuleEffectKind,
  type RuleTargetScope,
  type SecurityZone,
  type StationCategory,
  type StationPolicyVersionResponse,
  type SystemRole,
  type TarangShaktiToggleResponse,
  type VehicleCategory,
  type VerificationMethod,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";

interface PolicyAndRuleStudioTabProps {
  me: OperatorMeResponse;
  token: string;
  onGovernanceChanged: () => Promise<void> | void;
}

type PendingGovAction =
  | { kind: "SAVE_POLICY" }
  | { kind: "ROLLBACK_POLICY"; versionNo: number }
  | {
      kind: "UPDATE_GATE";
      gateId: string;
      body: Record<string, unknown>;
    }
  | { kind: "TARANG_TOGGLE"; activate: boolean }
  | { kind: "CREATE_RULE" }
  | { kind: "TOGGLE_RULE"; rule: CustomAccessRuleResponse }
  | { kind: "DELETE_RULE"; rule: CustomAccessRuleResponse }
  | {
      kind: "UPDATE_ROLE_CAP";
      role: SystemRole;
      capabilityKey: RoleCapabilityKey;
      isAllowed: boolean;
      requiresApproverTicket: boolean;
    };

const NON_ADMIN_ROLES: readonly SystemRole[] = [
  "PASS_AUTHORIZER",
  "DATA_FEEDER",
  "GATE_SENTRY",
  "COMMAND_VIEWER",
];

export function PolicyAndRuleStudioTab({
  me,
  token,
  onGovernanceChanged,
}: PolicyAndRuleStudioTabProps) {
  const [bootstrap, setBootstrap] =
    useState<ActiveGovernanceBootstrapResponse | null>(null);
  const [versions, setVersions] = useState<StationPolicyVersionResponse[]>([]);

  // 4 AOC Toggles & Global Policy Form
  const [changeSummary, setChangeSummary] = useState(
    "Updated AOC policy & station thresholds"
  );
  const [schoolStudentBio, setSchoolStudentBio] = useState(false);
  const [escortZones, setEscortZones] = useState<SecurityZone[]>([
    "TECHNICAL_RED",
  ]);
  const [provisionalPvAllowed, setProvisionalPvAllowed] = useState(true);
  const [provisionalPvGraceDays, setProvisionalPvGraceDays] = useState(30);
  const [veteranFastTrackEnabled, setVeteranFastTrackEnabled] = useState(true);
  const [veteranFastTrackGates, setVeteranFastTrackGates] = useState(
    "G6_WELFARE,G2_MAIN"
  );
  const [defaultCooldownSec, setDefaultCooldownSec] = useState(60);
  const [mesCooldownSec, setMesCooldownSec] = useState("");
  const [yellowWarningDays, setYellowWarningDays] = useState(30);
  const [includeMonthEnd, setIncludeMonthEnd] = useState(true);
  const [lateExitMode, setLateExitMode] =
    useState<LateExitActionMode>("ALLOW_WITH_ALERT");
  const [watchdogShiftGrace, setWatchdogShiftGrace] = useState(15);
  const [watchdogMaxOutsiderHours, setWatchdogMaxOutsiderHours] = useState(14);
  const [watchdogMaxVehicleHours, setWatchdogMaxVehicleHours] = useState(16);
  const [customFields, setCustomFields] = useState<CustomFieldDefinition[]>([]);

  // New Custom Field Draft
  const [newFieldKey, setNewFieldKey] = useState("");
  const [newFieldLabel, setNewFieldLabel] = useState("");
  const [newFieldType, setNewFieldType] = useState<CustomFieldType>("TEXT");
  const [newFieldModule, setNewFieldModule] = useState<EnrollmentModule>(
    "CONTRACTOR_INSTITUTIONAL"
  );
  const [newFieldOptions, setNewFieldOptions] = useState("DAY,NIGHT");
  const [newFieldRequired, setNewFieldRequired] = useState(false);

  // Per-gate posture editor
  const [selectedGate, setSelectedGate] = useState("G2_MAIN");
  const [gatePosture, setGatePosture] =
    useState<GatePostureLevel>("LEVEL_3_STANDARD");
  const [gateFace, setGateFace] = useState(true);
  const [gateFinger, setGateFinger] = useState(true);
  const [gateRfid, setGateRfid] = useState(true);
  const [gateAnpr, setGateAnpr] = useState(true);
  const [gateBlockYellow, setGateBlockYellow] = useState(false);
  const [gateTvBroadcast, setGateTvBroadcast] = useState(true);
  const [gateTimeWindow, setGateTimeWindow] = useState(true);
  const [gateRandomBaPct, setGateRandomBaPct] = useState(0);
  const [gateDegradedReason, setGateDegradedReason] = useState("");
  const [gateAutoRestoreHours, setGateAutoRestoreHours] = useState(12);

  // Tarang Shakti
  const [tarangReason, setTarangReason] = useState(
    "Tarang Shakti surge gate activation"
  );

  // No-Code Rule Builder
  const [ruleCode, setRuleCode] = useState("");
  const [ruleName, setRuleName] = useState("");
  const [rulePriority, setRulePriority] = useState(100);
  const [ruleScope, setRuleScope] =
    useState<RuleTargetScope>("PERSONNEL_PUNCH");
  const [ruleGateIds, setRuleGateIds] = useState("");
  const [ruleCategories, setRuleCategories] = useState("");
  const [ruleVerifyMethods, setRuleVerifyMethods] = useState("");
  const [ruleVehicleCategories, setRuleVehicleCategories] = useState("");
  const [ruleEffectKind, setRuleEffectKind] = useState<RuleEffectKind>(
    "REQUIRE_BA_CHECK_PROMPT"
  );
  const [ruleEffectInt, setRuleEffectInt] = useState("");
  const [ruleMessage, setRuleMessage] = useState(
    "Mandatory sentry verification required"
  );
  const [ruleValidDays, setRuleValidDays] = useState("");

  const [pendingAction, setPendingAction] = useState<PendingGovAction | null>(
    null
  );
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const hydrateFromBootstrap = useCallback(
    (boot: ActiveGovernanceBootstrapResponse) => {
      const p = boot.active_policy.policy_payload;
      setSchoolStudentBio(p.school_student_biometric_required);
      setEscortZones(p.visitor_escort_zones);
      setProvisionalPvAllowed(p.provisional_pv_allowed);
      setProvisionalPvGraceDays(p.provisional_pv_grace_days);
      setVeteranFastTrackEnabled(p.veteran_fast_track_enabled);
      setVeteranFastTrackGates(p.veteran_fast_track_gates.join(","));
      setDefaultCooldownSec(p.default_duplicate_cooldown_sec);
      setMesCooldownSec(
        p.category_cooldown_overrides.MES_WORKER !== undefined
          ? String(p.category_cooldown_overrides.MES_WORKER)
          : ""
      );
      setYellowWarningDays(p.vehicle_yellow_warning_days);
      setIncludeMonthEnd(p.vehicle_include_month_end_horizon);
      setLateExitMode(p.late_exit_action_mode);
      setWatchdogShiftGrace(p.watchdog_shift_grace_minutes);
      setWatchdogMaxOutsiderHours(p.watchdog_max_outsider_hours);
      setWatchdogMaxVehicleHours(p.watchdog_max_vehicle_hours);
      setCustomFields(p.custom_field_definitions);
    },
    []
  );

  const loadGovernance = useCallback(async () => {
    try {
      const [boot, vers] = await Promise.all([
        apiRequest<ActiveGovernanceBootstrapResponse>("/api/v1/policies/active", {
          token,
        }),
        apiRequest<StationPolicyVersionResponse[]>("/api/v1/policies/versions", {
          token,
        }),
      ]);
      setBootstrap(boot);
      setVersions(vers);
      hydrateFromBootstrap(boot);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError
          ? err.detail
          : "Failed to load policy governance studio"
      );
    }
  }, [hydrateFromBootstrap, token]);

  useEffect(() => {
    void loadGovernance();
  }, [loadGovernance]);

  function loadGateIntoEditor(profile: GateCapabilityProfileResponse) {
    setSelectedGate(profile.gate_id);
    setGatePosture(profile.posture_level);
    setGateFace(profile.biometric_face_enabled);
    setGateFinger(profile.biometric_finger_enabled);
    setGateRfid(profile.rfid_card_enabled);
    setGateAnpr(profile.anpr_enforcement_enabled);
    setGateBlockYellow(profile.block_yellow_vehicles);
    setGateTvBroadcast(profile.tv_wall_broadcast_enabled);
    setGateTimeWindow(profile.time_window_check_enabled);
    setGateRandomBaPct(profile.random_ba_check_pct);
    setGateDegradedReason(profile.degraded_reason ?? "");
  }

  function handleAddCustomField() {
    if (!newFieldKey.trim() || !newFieldLabel.trim()) {
      return;
    }
    const def: CustomFieldDefinition = {
      field_key: newFieldKey.trim().toLowerCase(),
      label: newFieldLabel.trim(),
      field_type: newFieldType,
      applies_to_modules: [newFieldModule],
      allowed_options:
        newFieldType === "SELECT_ENUM"
          ? newFieldOptions
              .split(",")
              .map((s) => s.trim())
              .filter(Boolean)
          : [],
      required: newFieldRequired,
      is_active: true,
    };
    setCustomFields((prev) => [...prev, def]);
    setNewFieldKey("");
    setNewFieldLabel("");
  }

  function buildGateUpdateBody(): Record<string, unknown> {
    const body: Record<string, unknown> = {
      posture_level: gatePosture,
      biometric_face_enabled: gateFace,
      biometric_finger_enabled: gateFinger,
      rfid_card_enabled:
        gatePosture === "LEVEL_4_HIGH_ALERT" ? false : gateRfid,
      anpr_enforcement_enabled: gateAnpr,
      block_yellow_vehicles: gateBlockYellow,
      tv_wall_broadcast_enabled: gateTvBroadcast,
      time_window_check_enabled: gateTimeWindow,
      random_ba_check_pct: Number(gateRandomBaPct),
    };
    const needsDegradeTimer =
      gatePosture === "LEVEL_2_DEGRADED_HARDWARE" ||
      !gateAnpr ||
      (gatePosture !== "LEVEL_1_EMERGENCY_SCRAMBLE" && !gateTimeWindow);
    if (needsDegradeTimer) {
      const restoreAt = new Date(
        Date.now() + Math.max(1, Math.min(72, gateAutoRestoreHours)) * 3600 * 1000
      ).toISOString();
      body.degraded_reason = gateDegradedReason.trim() || "Maintenance window";
      body.auto_restore_at = restoreAt;
    }
    return body;
  }

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!pendingAction) {
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);

    if (pendingAction.kind === "SAVE_POLICY") {
      const overrides: Record<string, number> = {};
      if (mesCooldownSec.trim()) {
        overrides.MES_WORKER = Number(mesCooldownSec);
      }
      const updated = await apiRequest<StationPolicyVersionResponse>(
        "/api/v1/policies/active",
        {
          method: "PUT",
          token,
          approverTicket: ticket,
          body: {
            change_summary: changeSummary.trim(),
            school_student_biometric_required: schoolStudentBio,
            visitor_escort_zones: escortZones,
            provisional_pv_allowed: provisionalPvAllowed,
            provisional_pv_grace_days: Number(provisionalPvGraceDays),
            veteran_fast_track_enabled: veteranFastTrackEnabled,
            veteran_fast_track_gates: veteranFastTrackGates
              .split(",")
              .map((g) => g.trim().toUpperCase())
              .filter(Boolean),
            default_duplicate_cooldown_sec: Number(defaultCooldownSec),
            category_cooldown_overrides: overrides,
            vehicle_yellow_warning_days: Number(yellowWarningDays),
            vehicle_include_month_end_horizon: includeMonthEnd,
            late_exit_action_mode: lateExitMode,
            watchdog_shift_grace_minutes: Number(watchdogShiftGrace),
            watchdog_max_outsider_hours: Number(watchdogMaxOutsiderHours),
            watchdog_max_vehicle_hours: Number(watchdogMaxVehicleHours),
            custom_field_definitions: customFields,
          },
        }
      );
      setStatusMsg(
        `Published Station Policy v${updated.version_no}: ${updated.change_summary}`
      );
    } else if (pendingAction.kind === "ROLLBACK_POLICY") {
      const rolled = await apiRequest<StationPolicyVersionResponse>(
        `/api/v1/policies/rollback/${pendingAction.versionNo}`,
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: { change_summary: `Rollback to v${pendingAction.versionNo}` },
        }
      );
      setStatusMsg(
        `Rolled back cleanly — published append-only v${rolled.version_no}`
      );
    } else if (pendingAction.kind === "UPDATE_GATE") {
      const updated = await apiRequest<GateCapabilityProfileResponse>(
        `/api/v1/policies/gates/${encodeURIComponent(pendingAction.gateId)}/capabilities`,
        {
          method: "PUT",
          token,
          approverTicket: ticket,
          body: pendingAction.body,
        }
      );
      setStatusMsg(
        `Updated ${updated.gate_id} posture to ${updated.posture_level}`
      );
    } else if (pendingAction.kind === "TARANG_TOGGLE") {
      const res = await apiRequest<TarangShaktiToggleResponse>(
        "/api/v1/policies/tarang-shakti/toggle",
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            activate: pendingAction.activate,
            reason: tarangReason.trim(),
          },
        }
      );
      setStatusMsg(
        `Tarang Shakti ${res.activated ? "ACTIVATED" : "STOOD DOWN"} (${res.posture_level}, ${res.queued_commands} ADMS cmds)`
      );
    } else if (pendingAction.kind === "CREATE_RULE") {
      const splitCsv = (raw: string) =>
        raw
          .split(",")
          .map((s) => s.trim().toUpperCase())
          .filter(Boolean);
      const nowIso = new Date().toISOString();
      const validUntilIso = ruleValidDays.trim()
        ? new Date(
            Date.now() + Number(ruleValidDays) * 86400 * 1000
          ).toISOString()
        : null;

      const created = await apiRequest<CustomAccessRuleResponse>(
        "/api/v1/policies/rules",
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            rule_code: ruleCode.trim().toUpperCase(),
            display_name: ruleName.trim(),
            priority: Number(rulePriority),
            is_enabled: true,
            target_scope: ruleScope,
            conditions: {
              gate_ids: splitCsv(ruleGateIds),
              categories: splitCsv(ruleCategories) as StationCategory[],
              verify_methods: splitCsv(
                ruleVerifyMethods
              ) as VerificationMethod[],
              vehicle_categories: splitCsv(
                ruleVehicleCategories
              ) as VehicleCategory[],
            },
            effect_kind: ruleEffectKind,
            effect_value_int: ruleEffectInt.trim()
              ? Number(ruleEffectInt)
              : null,
            rule_message: ruleMessage.trim(),
            valid_from: validUntilIso ? nowIso : null,
            valid_until: validUntilIso,
          },
        }
      );
      setStatusMsg(`Created custom rule ${created.rule_code}`);
      setRuleCode("");
      setRuleName("");
    } else if (pendingAction.kind === "TOGGLE_RULE") {
      const updated = await apiRequest<CustomAccessRuleResponse>(
        `/api/v1/policies/rules/${pendingAction.rule.id}`,
        {
          method: "PATCH",
          token,
          approverTicket: ticket,
          body: { is_enabled: !pendingAction.rule.is_enabled },
        }
      );
      setStatusMsg(
        `${updated.rule_code} is now ${updated.is_enabled ? "ENABLED" : "DISABLED"}`
      );
    } else if (pendingAction.kind === "DELETE_RULE") {
      await apiRequest(`/api/v1/policies/rules/${pendingAction.rule.id}`, {
        method: "DELETE",
        token,
        approverTicket: ticket,
      });
      setStatusMsg(`Deleted rule ${pendingAction.rule.rule_code}`);
    } else if (pendingAction.kind === "UPDATE_ROLE_CAP") {
      await apiRequest(
        `/api/v1/policies/roles/${encodeURIComponent(pendingAction.role)}/capabilities`,
        {
          method: "PUT",
          token,
          approverTicket: ticket,
          body: {
            capability_key: pendingAction.capabilityKey,
            is_allowed: pendingAction.isAllowed,
            requires_approver_ticket: pendingAction.requiresApproverTicket,
          },
        }
      );
      setStatusMsg(
        `Updated ${pendingAction.role} capability ${pendingAction.capabilityKey}`
      );
    }

    setPendingAction(null);
    await loadGovernance();
    await onGovernanceChanged();
  }

  const tarangProfile = bootstrap?.gate_capabilities.find(
    (g) => g.gate_id === "G7_TARANG"
  );
  const tarangActive =
    tarangProfile?.posture_level === "LEVEL_1_EMERGENCY_SCRAMBLE";

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1.1rem" }}>
      {statusMsg && <div className="alert-banner alert-success">{statusMsg}</div>}
      {errorMsg && <div className="alert-banner alert-error">{errorMsg}</div>}

      {/* 1. 4 AOC Policies & Versioned Engine */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">
              Station Policy Governance Studio (Active: v
              {bootstrap?.active_policy.version_no ?? 1})
            </h2>
            <p className="topbar-subtitle">
              All 4 AOC toggles, cooldowns, yellow warning horizon, late-exit mode, and custom fields
            </p>
          </div>
          <button
            type="button"
            className="btn btn-primary"
            onClick={() => setPendingAction({ kind: "SAVE_POLICY" })}
          >
            Publish Policy Version
          </button>
        </div>

        <div className="form-grid">
          <div className="field-group">
            <label htmlFor="pol-summary">Change Summary</label>
            <input
              id="pol-summary"
              className="input"
              value={changeSummary}
              onChange={(e) => setChangeSummary(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>AOC 1: Student Biometrics</label>
            <label className="row-actions" style={{ marginTop: "0.4rem" }}>
              <input
                type="checkbox"
                checked={schoolStudentBio}
                onChange={(e) => setSchoolStudentBio(e.target.checked)}
              />
              Require Student Biometrics (Not Dormant)
            </label>
          </div>
          <div className="field-group">
            <label>AOC 2: Visitor Escort Zones</label>
            <div className="row-actions" style={{ marginTop: "0.3rem" }}>
              {(
                ["DOMESTIC_GREEN", "SCHOOL_AMBER", "TECHNICAL_RED"] as const
              ).map((zone) => (
                <label key={zone} className="row-actions" style={{ fontSize: "0.78rem" }}>
                  <input
                    type="checkbox"
                    checked={escortZones.includes(zone)}
                    onChange={(e) =>
                      setEscortZones((prev) =>
                        e.target.checked
                          ? [...prev, zone]
                          : prev.filter((z) => z !== zone)
                      )
                    }
                  />
                  {zone}
                </label>
              ))}
            </div>
          </div>
          <div className="field-group">
            <label>AOC 3: Provisional Online PV</label>
            <div className="row-actions">
              <label className="row-actions" style={{ fontSize: "0.82rem" }}>
                <input
                  type="checkbox"
                  checked={provisionalPvAllowed}
                  onChange={(e) => setProvisionalPvAllowed(e.target.checked)}
                />
                Allow
              </label>
              <input
                type="number"
                className="input mono"
                style={{ width: "90px" }}
                min={0}
                max={180}
                value={provisionalPvGraceDays}
                onChange={(e) =>
                  setProvisionalPvGraceDays(Number(e.target.value))
                }
              />
              <span style={{ fontSize: "0.78rem" }}>grace days</span>
            </div>
          </div>
          <div className="field-group">
            <label>AOC 4: Veteran Fast-Track</label>
            <div className="row-actions">
              <input
                type="checkbox"
                checked={veteranFastTrackEnabled}
                onChange={(e) => setVeteranFastTrackEnabled(e.target.checked)}
              />
              <input
                className="input mono"
                value={veteranFastTrackGates}
                onChange={(e) => setVeteranFastTrackGates(e.target.value)}
                placeholder="G6_WELFARE,G2_MAIN"
              />
            </div>
          </div>
          <div className="field-group">
            <label>Default 60s Cooldown (sec)</label>
            <input
              type="number"
              className="input mono"
              min={10}
              max={3600}
              value={defaultCooldownSec}
              onChange={(e) => setDefaultCooldownSec(Number(e.target.value))}
            />
          </div>
          <div className="field-group">
            <label>MES_WORKER Cooldown Override</label>
            <input
              type="number"
              className="input mono"
              placeholder="Optional (10..3600)"
              value={mesCooldownSec}
              onChange={(e) => setMesCooldownSec(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Vehicle Yellow Warning Days</label>
            <div className="row-actions">
              <input
                type="number"
                className="input mono"
                style={{ width: "85px" }}
                min={1}
                max={90}
                value={yellowWarningDays}
                onChange={(e) => setYellowWarningDays(Number(e.target.value))}
              />
              <label className="row-actions" style={{ fontSize: "0.78rem" }}>
                <input
                  type="checkbox"
                  checked={includeMonthEnd}
                  onChange={(e) => setIncludeMonthEnd(e.target.checked)}
                />
                Month-End
              </label>
            </div>
          </div>
          <div className="field-group">
            <label>Late-Exit Policy Mode</label>
            <select
              className="select"
              value={lateExitMode}
              onChange={(e) =>
                setLateExitMode(e.target.value as LateExitActionMode)
              }
            >
              <option value="ALLOW_WITH_ALERT">ALLOW_WITH_ALERT</option>
              <option value="HARD_DENY_EXIT">HARD_DENY_EXIT</option>
            </select>
          </div>
          <div className="field-group">
            <label>Watchdog Shift Grace (min)</label>
            <input
              type="number"
              className="input mono"
              value={watchdogShiftGrace}
              onChange={(e) => setWatchdogShiftGrace(Number(e.target.value))}
            />
          </div>
          <div className="field-group">
            <label>Watchdog Max Outsider (hrs)</label>
            <input
              type="number"
              className="input mono"
              value={watchdogMaxOutsiderHours}
              onChange={(e) =>
                setWatchdogMaxOutsiderHours(Number(e.target.value))
              }
            />
          </div>
          <div className="field-group">
            <label>Watchdog Max Vehicle (hrs)</label>
            <input
              type="number"
              className="input mono"
              value={watchdogMaxVehicleHours}
              onChange={(e) =>
                setWatchdogMaxVehicleHours(Number(e.target.value))
              }
            />
          </div>
        </div>

        {/* Custom Enrollment Fields */}
        <div className="card" style={{ background: "var(--bg-elevated)", marginTop: "0.9rem" }}>
          <div className="card-header" style={{ marginBottom: "0.5rem" }}>
            <h4 className="card-title">
              No-Code Custom Enrollment Fields ({customFields.length})
            </h4>
          </div>
          <div className="form-grid">
            <input
              className="input mono"
              placeholder="field_key (snake_case)"
              value={newFieldKey}
              onChange={(e) => setNewFieldKey(e.target.value)}
            />
            <input
              className="input"
              placeholder="Display Label"
              value={newFieldLabel}
              onChange={(e) => setNewFieldLabel(e.target.value)}
            />
            <select
              className="select"
              value={newFieldType}
              onChange={(e) =>
                setNewFieldType(e.target.value as CustomFieldType)
              }
            >
              <option value="TEXT">TEXT</option>
              <option value="INTEGER">INTEGER</option>
              <option value="BOOLEAN">BOOLEAN</option>
              <option value="DATE_ISO">DATE_ISO</option>
              <option value="SELECT_ENUM">SELECT_ENUM</option>
            </select>
            <select
              className="select"
              value={newFieldModule}
              onChange={(e) =>
                setNewFieldModule(e.target.value as EnrollmentModule)
              }
            >
              <option value="CONTRACTOR_INSTITUTIONAL">
                CONTRACTOR_INSTITUTIONAL
              </option>
              <option value="MASTER_PERSONNEL">MASTER_PERSONNEL</option>
              <option value="DEPENDENT_FAMILY">DEPENDENT_FAMILY</option>
              <option value="DOMESTIC_AND_GUEST">DOMESTIC_AND_GUEST</option>
              <option value="SCHOOL_AND_VETERAN">SCHOOL_AND_VETERAN</option>
            </select>
            {newFieldType === "SELECT_ENUM" && (
              <input
                className="input"
                placeholder="Options comma-separated"
                value={newFieldOptions}
                onChange={(e) => setNewFieldOptions(e.target.value)}
              />
            )}
            <div className="row-actions">
              <label className="row-actions" style={{ fontSize: "0.8rem" }}>
                <input
                  type="checkbox"
                  checked={newFieldRequired}
                  onChange={(e) => setNewFieldRequired(e.target.checked)}
                />
                Required
              </label>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={handleAddCustomField}
              >
                + Add Field
              </button>
            </div>
          </div>
          {customFields.length > 0 && (
            <div className="row-actions" style={{ marginTop: "0.6rem" }}>
              {customFields.map((cf) => (
                <span key={cf.field_key} className="badge badge-sky mono">
                  {cf.field_key} ({cf.field_type})
                  <button
                    type="button"
                    className="btn btn-secondary btn-sm"
                    style={{ padding: "0 0.3rem", marginLeft: "0.25rem" }}
                    onClick={() =>
                      setCustomFields((prev) =>
                        prev.filter((item) => item.field_key !== cf.field_key)
                      )
                    }
                  >
                    x
                  </button>
                </span>
              ))}
            </div>
          )}
        </div>
      </div>

      {/* 2. Version History & 1-Click Rollback + Tarang Shakti */}
      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Policy Version History &amp; 1-Click Rollback</h3>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Ver</th>
                  <th>Summary</th>
                  <th>Author</th>
                  <th>Rollback</th>
                </tr>
              </thead>
              <tbody>
                {versions.map((v) => (
                  <tr key={v.policy_id}>
                    <td className="mono">
                      v{v.version_no}{" "}
                      {v.is_active && (
                        <span className="badge badge-green">ACTIVE</span>
                      )}
                    </td>
                    <td>{v.change_summary}</td>
                    <td className="mono">
                      {v.created_by_service_no}
                      <div style={{ fontSize: "0.72rem", color: "var(--text-muted)" }}>
                        {formatIstTimestamp(v.created_at)}
                      </div>
                    </td>
                    <td>
                      {!v.is_active && (
                        <button
                          type="button"
                          className="btn btn-warning btn-sm"
                          onClick={() =>
                            setPendingAction({
                              kind: "ROLLBACK_POLICY",
                              versionNo: v.version_no,
                            })
                          }
                        >
                          Rollback to v{v.version_no}
                        </button>
                      )}
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h3 className="card-title">1-Click Tarang Shakti Emergency Gate (G7_TARANG)</h3>
            <span
              className={tarangActive ? "badge badge-red" : "badge badge-neutral"}
            >
              {tarangActive ? "ACTIVE SCRAMBLE" : "DORMANT STANDBY"}
            </span>
          </div>
          <div className="field-group">
            <label htmlFor="tarang-reason">Activation / Stand-Down Reason</label>
            <input
              id="tarang-reason"
              className="input"
              value={tarangReason}
              onChange={(e) => setTarangReason(e.target.value)}
            />
          </div>
          <div className="row-actions" style={{ marginTop: "0.8rem" }}>
            <button
              type="button"
              className={tarangActive ? "btn btn-success" : "btn btn-danger"}
              onClick={() =>
                setPendingAction({
                  kind: "TARANG_TOGGLE",
                  activate: !tarangActive,
                })
              }
            >
              {tarangActive
                ? "Stand Down Tarang Shakti Gate"
                : "Activate Tarang Shakti Emergency Gate"}
            </button>
          </div>
        </div>
      </div>

      {/* 3. Per-Gate Capability Posture Cards */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">
            Per-Gate Self-Upgrade / Self-Degrade Capability Matrix
          </h3>
        </div>
        <div className="grid-4" style={{ marginBottom: "0.9rem" }}>
          {(bootstrap?.gate_capabilities ?? []).map((gp) => (
            <div
              key={gp.gate_id}
              className="stat-card"
              style={{
                borderColor:
                  gp.gate_id === selectedGate
                    ? "var(--accent-sky)"
                    : "var(--border-subtle)",
              }}
            >
              <div className="row-actions" style={{ justifyContent: "space-between" }}>
                <strong className="mono">{gp.gate_id}</strong>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => loadGateIntoEditor(gp)}
                >
                  Configure
                </button>
              </div>
              <div style={{ marginTop: "0.45rem" }}>
                <span
                  className={`badge ${
                    gp.posture_level === "LEVEL_4_HIGH_ALERT" ||
                    gp.posture_level === "LEVEL_1_EMERGENCY_SCRAMBLE"
                      ? "badge-red"
                      : gp.posture_level === "LEVEL_2_DEGRADED_HARDWARE"
                        ? "badge-yellow"
                        : "badge-green"
                  }`}
                >
                  {gp.posture_level}
                </span>
              </div>
              <div style={{ fontSize: "0.75rem", color: "var(--text-muted)", marginTop: "0.35rem" }}>
                RFID: {gp.rfid_card_enabled ? "ON" : "LOCKED"} · ANPR:{" "}
                {gp.anpr_enforcement_enabled ? "ON" : "BYPASS"} · BA:{" "}
                {gp.random_ba_check_pct}%
              </div>
            </div>
          ))}
        </div>

        <div className="card" style={{ background: "var(--bg-elevated)" }}>
          <div className="card-header" style={{ marginBottom: "0.5rem" }}>
            <div className="row-actions">
              <h4 className="card-title">Configure Gate:</h4>
              <select
                aria-label="Select Station Gate"
                className="select mono"
                style={{ width: "auto" }}
                value={selectedGate}
                onChange={(e) => {
                  const nextGate = e.target.value;
                  const found = bootstrap?.gate_capabilities.find(
                    (g) => g.gate_id === nextGate
                  );
                  if (found) {
                    loadGateIntoEditor(found);
                  } else {
                    setSelectedGate(nextGate);
                  }
                }}
              >
                {STATION_GATES.map((gate) => (
                  <option key={gate} value={gate}>
                    {gate}
                  </option>
                ))}
              </select>
            </div>
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() =>
                setPendingAction({
                  kind: "UPDATE_GATE",
                  gateId: selectedGate,
                  body: buildGateUpdateBody(),
                })
              }
            >
              Apply Posture to {selectedGate}
            </button>
          </div>
          <div className="form-grid">
            <div className="field-group">
              <label>Posture Level</label>
              <select
                className="select"
                value={gatePosture}
                onChange={(e) => {
                  const p = e.target.value as GatePostureLevel;
                  setGatePosture(p);
                  if (p === "LEVEL_4_HIGH_ALERT") {
                    setGateRfid(false);
                    setGateBlockYellow(true);
                  } else if (p === "LEVEL_3_STANDARD") {
                    setGateRfid(true);
                    setGateBlockYellow(false);
                    setGateAnpr(true);
                    setGateTimeWindow(true);
                  }
                }}
              >
                <option value="LEVEL_3_STANDARD">LEVEL_3_STANDARD</option>
                <option value="LEVEL_4_HIGH_ALERT">LEVEL_4_HIGH_ALERT</option>
                <option value="LEVEL_2_DEGRADED_HARDWARE">
                  LEVEL_2_DEGRADED_HARDWARE
                </option>
              </select>
            </div>
            <div className="field-group">
              <label>Random BA Check % (0–100)</label>
              <input
                type="number"
                className="input mono"
                min={0}
                max={100}
                value={gateRandomBaPct}
                onChange={(e) => setGateRandomBaPct(Number(e.target.value))}
              />
            </div>
            <div className="field-group">
              <label>Degraded Reason (Required for Degrade)</label>
              <input
                className="input"
                value={gateDegradedReason}
                onChange={(e) => setGateDegradedReason(e.target.value)}
                placeholder="e.g. ANPR camera maintenance"
              />
            </div>
            <div className="field-group">
              <label>Auto-Restore Hours (1–72h)</label>
              <input
                type="number"
                className="input mono"
                min={1}
                max={72}
                value={gateAutoRestoreHours}
                onChange={(e) => setGateAutoRestoreHours(Number(e.target.value))}
              />
            </div>
          </div>
          <div className="row-actions" style={{ marginTop: "0.7rem" }}>
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={gateFace}
                onChange={(e) => setGateFace(e.target.checked)}
              />
              Face
            </label>
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={gateFinger}
                onChange={(e) => setGateFinger(e.target.checked)}
              />
              Fingerprint
            </label>
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={gateRfid}
                disabled={gatePosture === "LEVEL_4_HIGH_ALERT"}
                onChange={(e) => setGateRfid(e.target.checked)}
              />
              RFID Card
            </label>
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={gateAnpr}
                onChange={(e) => setGateAnpr(e.target.checked)}
              />
              ANPR Enforcement
            </label>
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={gateBlockYellow}
                onChange={(e) => setGateBlockYellow(e.target.checked)}
              />
              Block Yellow Vehicles
            </label>
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={gateTvBroadcast}
                onChange={(e) => setGateTvBroadcast(e.target.checked)}
              />
              55&quot; TV Broadcast
            </label>
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={gateTimeWindow}
                onChange={(e) => setGateTimeWindow(e.target.checked)}
              />
              Time-Window Check
            </label>
          </div>
        </div>
      </div>

      {/* 4. No-Code Custom Access Rules */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">No-Code Declarative Access &amp; Compliance Rules</h3>
        </div>
        <div className="form-grid" style={{ marginBottom: "0.85rem" }}>
          <div className="field-group">
            <label>Rule Code</label>
            <input
              className="input mono"
              placeholder="RULE-BA-MAIN"
              value={ruleCode}
              onChange={(e) => setRuleCode(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Display Name</label>
            <input
              className="input"
              placeholder="Main Gate Mandatory BA Check"
              value={ruleName}
              onChange={(e) => setRuleName(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Priority (1–10000)</label>
            <input
              type="number"
              className="input mono"
              value={rulePriority}
              onChange={(e) => setRulePriority(Number(e.target.value))}
            />
          </div>
          <div className="field-group">
            <label>Target Scope</label>
            <select
              className="select"
              value={ruleScope}
              onChange={(e) => setRuleScope(e.target.value as RuleTargetScope)}
            >
              <option value="PERSONNEL_PUNCH">PERSONNEL_PUNCH</option>
              <option value="VEHICLE_ANPR">VEHICLE_ANPR</option>
            </select>
          </div>
          <div className="field-group">
            <label>Gate IDs (CSV)</label>
            <input
              className="input mono"
              placeholder="G2_MAIN,G5_TECH"
              value={ruleGateIds}
              onChange={(e) => setRuleGateIds(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Categories (CSV)</label>
            <input
              className="input mono"
              placeholder="MES_WORKER"
              value={ruleCategories}
              onChange={(e) => setRuleCategories(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Verify Methods (CSV)</label>
            <input
              className="input mono"
              placeholder="FACE,RFID_CARD"
              value={ruleVerifyMethods}
              onChange={(e) => setRuleVerifyMethods(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Vehicle Categories (CSV)</label>
            <input
              className="input mono"
              placeholder="HEAVY_COMMERCIAL"
              value={ruleVehicleCategories}
              onChange={(e) => setRuleVehicleCategories(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Effect Kind</label>
            <select
              className="select"
              value={ruleEffectKind}
              onChange={(e) =>
                setRuleEffectKind(e.target.value as RuleEffectKind)
              }
            >
              <option value="REQUIRE_BA_CHECK_PROMPT">
                REQUIRE_BA_CHECK_PROMPT
              </option>
              <option value="DENY_ACCESS">DENY_ACCESS</option>
              <option value="ALLOW_TEMPORARY_WINDOW_BYPASS">
                ALLOW_TEMPORARY_WINDOW_BYPASS
              </option>
              <option value="OVERRIDE_COOLDOWN_SEC">OVERRIDE_COOLDOWN_SEC</option>
            </select>
          </div>
          <div className="field-group">
            <label>Effect Seconds (Cooldown Override)</label>
            <input
              type="number"
              className="input mono"
              value={ruleEffectInt}
              onChange={(e) => setRuleEffectInt(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Temp Bypass Days (1–30)</label>
            <input
              type="number"
              className="input mono"
              value={ruleValidDays}
              onChange={(e) => setRuleValidDays(e.target.value)}
            />
          </div>
          <div className="field-group">
            <label>Rule Message</label>
            <input
              className="input"
              value={ruleMessage}
              onChange={(e) => setRuleMessage(e.target.value)}
            />
          </div>
        </div>
        <button
          type="button"
          className="btn btn-primary btn-sm"
          disabled={!ruleCode.trim() || !ruleName.trim()}
          onClick={() => setPendingAction({ kind: "CREATE_RULE" })}
        >
          Create No-Code Rule
        </button>

        <div className="table-wrap" style={{ marginTop: "0.85rem" }}>
          <table>
            <thead>
              <tr>
                <th>Code &amp; Priority</th>
                <th>Scope &amp; Effect</th>
                <th>Message</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {(bootstrap?.custom_rules ?? []).map((r) => (
                <tr key={r.id}>
                  <td className="mono">
                    <strong>{r.rule_code}</strong> (p{r.priority})
                  </td>
                  <td>
                    <span className="badge badge-sky">{r.target_scope}</span>{" "}
                    <span className="badge badge-yellow">{r.effect_kind}</span>
                  </td>
                  <td>{r.rule_message}</td>
                  <td>
                    <div className="row-actions">
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() =>
                          setPendingAction({ kind: "TOGGLE_RULE", rule: r })
                        }
                      >
                        {r.is_enabled ? "Disable" : "Enable"}
                      </button>
                      <button
                        type="button"
                        className="btn btn-danger btn-sm"
                        onClick={() =>
                          setPendingAction({ kind: "DELETE_RULE", rule: r })
                        }
                      >
                        Delete
                      </button>
                    </div>
                  </td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      {/* 5. Role Sub-Capability Matrix */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">Role Sub-Capability Permission Matrix</h3>
          <span className="badge badge-green">MASTER_ADMIN Immutable</span>
        </div>
        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Capability Key</th>
                {NON_ADMIN_ROLES.map((r) => (
                  <th key={r}>{r}</th>
                ))}
              </tr>
            </thead>
            <tbody>
              {ALL_ROLE_CAPABILITIES.map((capKey) => (
                <tr key={capKey}>
                  <td className="mono" style={{ fontSize: "0.78rem" }}>
                    {capKey}
                  </td>
                  {NON_ADMIN_ROLES.map((role) => {
                    const grant =
                      bootstrap?.role_capability_matrix?.[role]?.[capKey];
                    const allowed = Boolean(grant?.is_allowed);
                    const reqTicket = Boolean(grant?.requires_approver_ticket);
                    return (
                      <td key={`${role}-${capKey}`}>
                        <div className="row-actions">
                          <label className="row-actions" style={{ fontSize: "0.76rem" }}>
                            <input
                              type="checkbox"
                              checked={allowed}
                              aria-label={`${role} ${capKey} allowed`}
                              onChange={(e) =>
                                setPendingAction({
                                  kind: "UPDATE_ROLE_CAP",
                                  role,
                                  capabilityKey: capKey,
                                  isAllowed: e.target.checked,
                                  requiresApproverTicket: reqTicket,
                                })
                              }
                            />
                            Allow
                          </label>
                          {capKey ===
                            "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET" && (
                            <label className="row-actions" style={{ fontSize: "0.74rem" }}>
                              <input
                                type="checkbox"
                                checked={reqTicket}
                                onChange={(e) =>
                                  setPendingAction({
                                    kind: "UPDATE_ROLE_CAP",
                                    role,
                                    capabilityKey: capKey,
                                    isAllowed: allowed,
                                    requiresApproverTicket: e.target.checked,
                                  })
                                }
                              />
                              Req Ticket
                            </label>
                          )}
                        </div>
                      </td>
                    );
                  })}
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <BiometricApproverModal
        isOpen={pendingAction !== null}
        actionLabel={
          pendingAction?.kind === "SAVE_POLICY"
            ? "Publish Station Policy Version"
            : pendingAction?.kind === "ROLLBACK_POLICY"
              ? `Rollback Policy to v${pendingAction.versionNo}`
              : pendingAction?.kind === "UPDATE_GATE"
                ? `Update Gate Posture (${pendingAction.gateId})`
                : pendingAction?.kind === "TARANG_TOGGLE"
                  ? "Toggle Tarang Shakti Emergency Gate"
                  : pendingAction?.kind === "CREATE_RULE"
                    ? `Create Rule ${ruleCode}`
                    : pendingAction?.kind === "UPDATE_ROLE_CAP"
                      ? `Update ${pendingAction.role} ${pendingAction.capabilityKey}`
                      : "Governance Rule Mutation"
        }
        expectedAction="POLICY_GOVERNANCE_MUTATION"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setPendingAction(null)}
      />
    </div>
  );
}
