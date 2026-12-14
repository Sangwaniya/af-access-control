import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { Switch } from "@astryxdesign/core/Switch";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { ToggleButton } from "@astryxdesign/core/ToggleButton";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest, formatIstTimestamp } from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type CustomAccessRuleResponse,
  type GateAccessWindowResponse,
  type GateCapabilityProfileResponse,
  type GatePostureLevel,
  type LateExitActionMode,
  type OperatorMeResponse,
  type RoleCapabilitiesResponse,
  type RoleCapabilityGrantResponse,
  type RoleCapabilityKey,
  type RuleEffectKind,
  type RuleTargetScope,
  type SecurityZone,
  type StationCategory,
  type StationPolicyPayload,
  type StationPolicyVersionResponse,
  type SystemRole,
  type TarangShaktiToggleResponse,
  type VehicleCategory,
  type VerificationMethod,
} from "../api/types";
import { AuditIntegrityBadge } from "../components/AuditIntegrityBadge";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import { ClockIcon, RefreshIcon, ShieldIcon, SlidersIcon } from "../components/Icons";
import { ShiftManagerDialog } from "../components/ShiftManagerDialog";
import {
  CAPABILITY_META,
  formatRuleSentence,
  humanCategoryLabel,
  humanGateLabel,
  LATE_EXIT_LABELS,
  POSTURE_META,
  ROLE_META,
  RULE_EFFECT_LABELS,
  RULE_SCOPE_LABELS,
  SECURITY_ZONE_META,
  VEHICLE_CATEGORY_LABELS,
  VERIFY_METHOD_LABELS,
} from "../utils/humanLabels";

interface PolicyAndRuleStudioTabProps {
  me: OperatorMeResponse;
  token: string;
  onGovernanceUpdated?: () => Promise<void> | void;
}

type StudioSection = "ALL" | "POLICY" | "POSTURE" | "RULES" | "ROLES";

type PendingPolicyBio =
  | { kind: "PUBLISH_POLICY" }
  | { kind: "ROLLBACK_POLICY"; versionNo: number }
  | { kind: "SAVE_GATE_POSTURE"; gateId: string; payload: Record<string, unknown> }
  | { kind: "TOGGLE_TARANG"; activate: boolean }
  | { kind: "CREATE_RULE" }
  | { kind: "TOGGLE_RULE"; rule: CustomAccessRuleResponse }
  | { kind: "DELETE_RULE"; rule: CustomAccessRuleResponse }
  | { kind: "SAVE_ROLE_CAPS"; role: SystemRole };

const NON_ADMIN_ROLES: SystemRole[] = [
  "PASS_AUTHORIZER",
  "DATA_FEEDER",
  "GATE_SENTRY",
  "COMMAND_VIEWER",
];

const ALL_CAPABILITY_KEYS: RoleCapabilityKey[] = [
  "ENROLL_MASTER_PERSONNEL",
  "ENROLL_DEPENDENT_AND_DOMESTIC",
  "ENROLL_CONTRACTOR_AND_SCHOOL",
  "ISSUE_VISITOR_PASS",
  "REGISTER_AND_UPDATE_VEHICLE",
  "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET",
  "RUN_WATCHDOG_AND_ACK_ALERTS",
  "EXPORT_EVACUATION_AND_DAILY_REPORTS",
];

const ALL_CATEGORIES: StationCategory[] = [
  "IAF_SERVING",
  "DEFENCE_CIVILIAN",
  "ALLIED_FORCE_DRDO",
  "DSC_PERSONNEL",
  "FAMILY_DEPENDENT",
  "DOMESTIC_SERVANT",
  "QUARTER_GUEST",
  "MES_WORKER",
  "PARTNER_AGENCY",
  "COMMERCIAL_SHOP_MESS",
  "SCHOOL_GUARDIAN_STUDENT",
  "EX_SERVICEMAN",
];

function formatCountdownRemaining(
  autoRestoreIso: string | null,
  nowMs: number
): string | null {
  if (!autoRestoreIso) return null;
  const targetMs = new Date(autoRestoreIso).getTime();
  if (Number.isNaN(targetMs)) return null;
  const diffSec = Math.max(0, Math.floor((targetMs - nowMs) / 1000));
  if (diffSec === 0) return "Auto-restore imminent";
  const hrs = Math.floor(diffSec / 3600);
  const mins = Math.floor((diffSec % 3600) / 60);
  const secs = diffSec % 60;
  return `${hrs}h ${String(mins).padStart(2, "0")}m ${String(secs).padStart(
    2,
    "0"
  )}s remaining`;
}

export function PolicyAndRuleStudioTab({
  me,
  token,
  onGovernanceUpdated,
}: PolicyAndRuleStudioTabProps) {
  const [studioSection, setStudioSection] = useState<StudioSection>("ALL");
  const [loading, setLoading] = useState(false);
  const [nowMs, setNowMs] = useState(() => Date.now());

  const [activeVersion, setActiveVersion] =
    useState<StationPolicyVersionResponse | null>(null);
  const [versionHistory, setVersionHistory] = useState<
    StationPolicyVersionResponse[]
  >([]);
  const [gateProfiles, setGateProfiles] = useState<
    GateCapabilityProfileResponse[]
  >([]);
  const [rules, setRules] = useState<CustomAccessRuleResponse[]>([]);
  const [selectedRole, setSelectedRole] =
    useState<SystemRole>("GATE_SENTRY");
  const [roleGrants, setRoleGrants] = useState<RoleCapabilityGrantResponse[]>(
    []
  );
  const [serverWindows, setServerWindows] = useState<GateAccessWindowResponse[]>(
    []
  );
  const [shiftManagerOpen, setShiftManagerOpen] = useState(false);

  const [policySummary, setPolicySummary] = useState(
    "AOC Station Security & Compliance Directive Update"
  );
  const [policyDraft, setPolicyDraft] = useState<StationPolicyPayload | null>(
    null
  );

  const [tarangReason, setTarangReason] = useState(
    "Tarang Shakti / Station Emergency Surge"
  );
  const [tarangConfirmArmed, setTarangConfirmArmed] = useState(false);

  const [editingGateId, setEditingGateId] = useState<string>("G2_MAIN");
  const [draftPosture, setDraftPosture] =
    useState<GatePostureLevel>("LEVEL_3_STANDARD");
  const [draftFace, setDraftFace] = useState(true);
  const [draftFinger, setDraftFinger] = useState(true);
  const [draftRfid, setDraftRfid] = useState(true);
  const [draftAnpr, setDraftAnpr] = useState(true);
  const [draftBlockYellow, setDraftBlockYellow] = useState(false);
  const [draftTimeWindow, setDraftTimeWindow] = useState(true);
  const [draftRandomBaPct, setDraftRandomBaPct] = useState<number>(10);
  const [draftDegradedReason, setDraftDegradedReason] = useState(
    "Scheduled ANPR/Reader maintenance window"
  );
  const [draftRestoreMinutes, setDraftRestoreMinutes] = useState<number>(60);

  const [ruleCode, setRuleCode] = useState("NIGHT_TECH_BA_CHECK");
  const [ruleName, setRuleName] = useState(
    "Night Mandatory BA Check at Technical Gate"
  );
  const [ruleScope, setRuleScope] =
    useState<RuleTargetScope>("PERSONNEL_PUNCH");
  const [rulePriority, setRulePriority] = useState<number>(50);
  const [ruleGateFilter, setRuleGateFilter] = useState<string>("G5_TECH");
  const [ruleCategoryFilter, setRuleCategoryFilter] = useState<string>("");
  const [ruleVehicleCatFilter, setRuleVehicleCatFilter] = useState<string>("");
  const [ruleVerifyMethod, setRuleVerifyMethod] = useState<string>("");
  const [ruleStartIst, setRuleStartIst] = useState("22:00");
  const [ruleEndIst, setRuleEndIst] = useState("05:00");
  const [ruleEffect, setRuleEffect] = useState<RuleEffectKind>(
    "REQUIRE_BA_CHECK_PROMPT"
  );
  const [ruleEffectInt, setRuleEffectInt] = useState<number>(120);
  const [ruleMessage, setRuleMessage] = useState(
    "Mandatory night breathalyzer check active at Technical Gate."
  );

  const [bioAction, setBioAction] = useState<PendingPolicyBio | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    const timer = window.setInterval(() => setNowMs(Date.now()), 1000);
    return () => window.clearInterval(timer);
  }, []);

  const syncGateEditorFromProfile = useCallback(
    (gp: GateCapabilityProfileResponse) => {
      setEditingGateId(gp.gate_id);
      setDraftPosture(gp.posture_level);
      setDraftFace(gp.biometric_face_enabled);
      setDraftFinger(gp.biometric_finger_enabled);
      setDraftRfid(gp.rfid_card_enabled);
      setDraftAnpr(gp.anpr_enforcement_enabled);
      setDraftBlockYellow(gp.block_yellow_vehicles);
      setDraftTimeWindow(gp.time_window_check_enabled);
      setDraftRandomBaPct(gp.random_ba_check_pct);
      if (gp.degraded_reason) {
        setDraftDegradedReason(gp.degraded_reason);
      }
    },
    []
  );

  const loadGovernance = useCallback(async () => {
    setLoading(true);
    try {
      const [active, versions, gates, loadedRules, roleCaps, loadedWins] =
        await Promise.all([
          apiRequest<StationPolicyVersionResponse>("/api/v1/policies/active", {
            token,
          }),
          apiRequest<StationPolicyVersionResponse[]>(
            "/api/v1/policies/versions",
            { token }
          ).catch(() => []),
          apiRequest<GateCapabilityProfileResponse[]>(
            "/api/v1/policies/gates/capabilities",
            { token }
          ).catch(() => []),
          apiRequest<CustomAccessRuleResponse[]>("/api/v1/policies/rules", {
            token,
          }).catch(() => []),
          apiRequest<RoleCapabilitiesResponse>(
            `/api/v1/policies/roles/${selectedRole}/capabilities`,
            { token }
          ).catch(() => ({ role: selectedRole, grants: [] })),
          apiRequest<GateAccessWindowResponse[]>("/api/v1/access-windows", {
            token,
          }).catch(() => []),
        ]);

      if (active?.policy_payload) {
        setActiveVersion(active);
        setPolicyDraft(active.policy_payload);
      }
      const safeVersions = Array.isArray(versions) ? versions : [];
      const safeGates = Array.isArray(gates) ? gates : [];
      const safeRules = Array.isArray(loadedRules) ? loadedRules : [];
      const safeGrants = Array.isArray(roleCaps?.grants) ? roleCaps.grants : [];
      const safeWins = Array.isArray(loadedWins) ? loadedWins : [];

      setVersionHistory(safeVersions);
      setGateProfiles(safeGates);
      setRules(safeRules);
      setRoleGrants(safeGrants);
      setServerWindows(safeWins);

      const currentGp =
        safeGates.find((g) => g.gate_id === editingGateId) ?? safeGates[0];
      if (currentGp) {
        syncGateEditorFromProfile(currentGp);
      }
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load station governance"));
    } finally {
      setLoading(false);
    }
  }, [token, selectedRole, editingGateId, syncGateEditorFromProfile]);

  useEffect(() => {
    void loadGovernance();
  }, [loadGovernance]);

  const tarangProfile = useMemo(
    () => gateProfiles.find((g) => g.gate_id === "G7_TARANG") ?? null,
    [gateProfiles]
  );
  const tarangActive =
    tarangProfile?.posture_level === "LEVEL_1_EMERGENCY_SCRAMBLE";

  const draftRuleConditions = useMemo(() => {
    return {
      categories: ruleCategoryFilter
        ? [ruleCategoryFilter as StationCategory]
        : [],
      gate_ids: ruleGateFilter ? [ruleGateFilter] : [],
      verify_methods: ruleVerifyMethod
        ? [ruleVerifyMethod as VerificationMethod]
        : [],
      vehicle_categories: ruleVehicleCatFilter
        ? [ruleVehicleCatFilter as VehicleCategory]
        : [],
      weekdays: [],
      start_time_ist: ruleStartIst.trim() || null,
      end_time_ist: ruleEndIst.trim() || null,
      residency_types: [],
      pv_statuses: [],
      custom_metadata_equals: {},
    };
  }, [
    ruleCategoryFilter,
    ruleGateFilter,
    ruleVerifyMethod,
    ruleVehicleCatFilter,
    ruleStartIst,
    ruleEndIst,
  ]);

  const liveRuleSentencePreview = useMemo(
    () =>
      formatRuleSentence({
        targetScope: ruleScope,
        conditions: draftRuleConditions,
        effectKind: ruleEffect,
        effectValueInt:
          ruleEffect === "OVERRIDE_COOLDOWN_SEC" ? ruleEffectInt : null,
      }),
    [ruleScope, draftRuleConditions, ruleEffect, ruleEffectInt]
  );

  function handleRequestSaveGatePosture() {
    setErrorMsg(null);
    const isDegraded = draftPosture === "LEVEL_2_DEGRADED_HARDWARE";
    if (isDegraded && draftDegradedReason.trim().length < 3) {
      setErrorMsg(
        "Level 2 Degraded Hardware Bypass requires a written reason (at least 3 characters)."
      );
      return;
    }
    const autoRestoreIso = isDegraded
      ? new Date(
          Date.now() + Math.max(5, draftRestoreMinutes) * 60_000
        ).toISOString()
      : null;

    setBioAction({
      kind: "SAVE_GATE_POSTURE",
      gateId: editingGateId,
      payload: {
        posture_level: draftPosture,
        biometric_face_enabled: draftFace,
        biometric_finger_enabled: draftFinger,
        rfid_card_enabled: draftRfid,
        anpr_enforcement_enabled: draftAnpr,
        block_yellow_vehicles: draftBlockYellow,
        time_window_check_enabled: draftTimeWindow,
        random_ba_check_pct: draftRandomBaPct,
        degraded_reason: isDegraded ? draftDegradedReason.trim() : null,
        auto_restore_at: autoRestoreIso,
      },
    });
  }

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!bioAction) return;
    setErrorMsg(null);
    setStatusMsg(null);

    try {
      if (bioAction.kind === "PUBLISH_POLICY" && policyDraft) {
        const published = await apiRequest<StationPolicyVersionResponse>(
          "/api/v1/policies/active",
          {
            method: "PUT",
            token,
            approverTicket: ticket,
            body: {
              change_summary:
                policySummary.trim() || "Updated station policy",
              school_student_biometric_required:
                policyDraft.school_student_biometric_required,
              visitor_escort_zones: policyDraft.visitor_escort_zones,
              provisional_pv_allowed: policyDraft.provisional_pv_allowed,
              provisional_pv_grace_days: policyDraft.provisional_pv_grace_days,
              veteran_fast_track_enabled: policyDraft.veteran_fast_track_enabled,
              veteran_fast_track_gates: policyDraft.veteran_fast_track_gates,
              default_duplicate_cooldown_sec:
                policyDraft.default_duplicate_cooldown_sec,
              vehicle_yellow_warning_days: policyDraft.vehicle_yellow_warning_days,
              vehicle_include_month_end_horizon:
                policyDraft.vehicle_include_month_end_horizon,
              late_exit_action_mode: policyDraft.late_exit_action_mode,
              watchdog_shift_grace_minutes: policyDraft.watchdog_shift_grace_minutes,
              watchdog_max_outsider_hours: policyDraft.watchdog_max_outsider_hours,
              watchdog_max_vehicle_hours: policyDraft.watchdog_max_vehicle_hours,
            },
          }
        );
        setStatusMsg(
          `Published Station Policy v${published.version_no}: ${published.change_summary}`
        );
      } else if (bioAction.kind === "ROLLBACK_POLICY") {
        const rolled = await apiRequest<StationPolicyVersionResponse>(
          `/api/v1/policies/rollback/${bioAction.versionNo}`,
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              change_summary: `Rolled back active configuration to v${bioAction.versionNo}`,
            },
          }
        );
        setStatusMsg(
          `Rolled back to active policy v${rolled.version_no}.`
        );
      } else if (bioAction.kind === "SAVE_GATE_POSTURE") {
        const updated = await apiRequest<GateCapabilityProfileResponse>(
          `/api/v1/policies/gates/${encodeURIComponent(
            bioAction.gateId
          )}/capabilities`,
          {
            method: "PUT",
            token,
            approverTicket: ticket,
            body: bioAction.payload,
          }
        );
        setStatusMsg(
          `Updated ${humanGateLabel(updated.gate_id)} posture to ${POSTURE_META[updated.posture_level].label}.`
        );
      } else if (bioAction.kind === "TOGGLE_TARANG") {
        const res = await apiRequest<TarangShaktiToggleResponse>(
          "/api/v1/policies/tarang-shakti/toggle",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              activate: bioAction.activate,
              reason: tarangReason.trim() || "Station emergency surge posture",
            },
          }
        );
        setTarangConfirmArmed(false);
        setStatusMsg(
          `Tarang Shakti ${res.activated ? "ACTIVATED" : "STOOD DOWN"} (${res.queued_commands} FRT commands queued).`
        );
      } else if (bioAction.kind === "CREATE_RULE") {
        const created = await apiRequest<CustomAccessRuleResponse>(
          "/api/v1/policies/rules",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              rule_code: ruleCode.trim().toUpperCase(),
              display_name: ruleName.trim(),
              priority: rulePriority,
              is_enabled: true,
              target_scope: ruleScope,
              conditions: draftRuleConditions,
              effect_kind: ruleEffect,
              effect_value_int:
                ruleEffect === "OVERRIDE_COOLDOWN_SEC" ? ruleEffectInt : null,
              rule_message: ruleMessage.trim(),
            },
          }
        );
        setStatusMsg(
          `Activated No-Code Rule ${created.rule_code} (${created.display_name}).`
        );
      } else if (bioAction.kind === "TOGGLE_RULE") {
        const r = bioAction.rule;
        await apiRequest<CustomAccessRuleResponse>(
          `/api/v1/policies/rules/${r.id}`,
          {
            method: "PATCH",
            token,
            approverTicket: ticket,
            body: { is_enabled: !r.is_enabled },
          }
        );
        setStatusMsg(
          `Rule ${r.rule_code} ${!r.is_enabled ? "enabled" : "paused"}.`
        );
      } else if (bioAction.kind === "DELETE_RULE") {
        await apiRequest(
          `/api/v1/policies/rules/${bioAction.rule.id}`,
          {
            method: "DELETE",
            token,
            approverTicket: ticket,
          }
        );
        setStatusMsg(`Deleted rule ${bioAction.rule.rule_code}.`);
      } else if (bioAction.kind === "SAVE_ROLE_CAPS") {
        await apiRequest<RoleCapabilitiesResponse>(
          `/api/v1/policies/roles/${bioAction.role}/capabilities`,
          {
            method: "PUT",
            token,
            approverTicket: ticket,
            body: {
              grants: (Array.isArray(roleGrants) ? roleGrants : []).map((g) => ({
                capability_key: g.capability_key,
                is_allowed: g.is_allowed,
                requires_approver_ticket: g.requires_approver_ticket,
              })),
            },
          }
        );
        setStatusMsg(
          `Saved sub-capability matrix for ${ROLE_META[bioAction.role].label}.`
        );
      }

      setBioAction(null);
      await loadGovernance();
      await onGovernanceUpdated?.();
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Governance update failed"));
    }
  }

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>Station Policy Governance Studio</Heading>
          <Text type="supporting" color="secondary">
            Zero-code policy versioning, per-gate security postures, timed hardware bypasses, IF → THEN access rules &amp; role permissions
          </Text>
        </VStack>

        <HStack gap={2} wrap="wrap">
          <SegmentedControl
            label="Policy studio section view"
            value={studioSection}
            onChange={(v) => setStudioSection(v as StudioSection)}
          >
            <SegmentedControlItem value="ALL" label="All Studios" />
            <SegmentedControlItem
              value="POLICY"
              label={`AOC Policy v${activeVersion?.version_no ?? 1}`}
            />
            <SegmentedControlItem value="POSTURE" label="Gate Postures" />
            <SegmentedControlItem
              value="RULES"
              label={`Rules (${rules.length})`}
            />
            <SegmentedControlItem value="ROLES" label="Role Permissions" />
          </SegmentedControl>
          <Button
            size="sm"
            variant="secondary"
            icon={<ClockIcon width={14} height={14} />}
            label={`Shift Windows (${serverWindows.length})`}
            onClick={() => setShiftManagerOpen(true)}
          />
          <AuditIntegrityBadge token={token} canVerify />
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label="Reload"
            isLoading={loading}
            onClick={() => void loadGovernance()}
          />
        </HStack>
      </HStack>
      </div>

      <FeedbackBanner
        statusMsg={statusMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      {(studioSection === "ALL" || studioSection === "POLICY") && policyDraft && (
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0}>
                <HStack gap={1.5} vAlign="center">
                  <Heading level={3}>Active AOC Policy Rules</Heading>
                  {activeVersion && (
                    <Badge
                      label={`Active v${activeVersion.version_no}`}
                      variant="green"
                    />
                  )}
                </HStack>
                <Text type="supporting" color="secondary">
                  {activeVersion?.change_summary ?? "Station default policy"}
                </Text>
              </VStack>
              <Button
                variant="primary"
                icon={<SlidersIcon width={14} height={14} />}
                label={`Publish Policy v${(activeVersion?.version_no ?? 0) + 1} (Biometric Seal)`}
                onClick={() => setBioAction({ kind: "PUBLISH_POLICY" })}
              />
            </HStack>

            <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
              <Switch
                label="Require KV School Student Biometrics"
                value={policyDraft.school_student_biometric_required}
                onChange={(v) =>
                  setPolicyDraft({
                    ...policyDraft,
                    school_student_biometric_required: v,
                  })
                }
              />
              <Switch
                label="Allow Provisional Online Police Verification"
                value={policyDraft.provisional_pv_allowed}
                onChange={(v) =>
                  setPolicyDraft({ ...policyDraft, provisional_pv_allowed: v })
                }
              />
              <Switch
                label="Veteran Fast-Track Corridor Enabled"
                value={policyDraft.veteran_fast_track_enabled}
                onChange={(v) =>
                  setPolicyDraft({
                    ...policyDraft,
                    veteran_fast_track_enabled: v,
                  })
                }
              />
              <NumberInput
                label="Provisional PV Grace Window (Days)"
                value={policyDraft.provisional_pv_grace_days}
                onChange={(v) =>
                  setPolicyDraft({ ...policyDraft, provisional_pv_grace_days: v })
                }
                min={0}
                max={180}
                isIntegerOnly
              />
              <NumberInput
                label="Default Duplicate Scan Cooldown (sec)"
                value={policyDraft.default_duplicate_cooldown_sec}
                onChange={(v) =>
                  setPolicyDraft({
                    ...policyDraft,
                    default_duplicate_cooldown_sec: v,
                  })
                }
                min={10}
                max={3600}
                isIntegerOnly
              />
              <NumberInput
                label="Vehicle Yellow Warning Lead Time (Days)"
                value={policyDraft.vehicle_yellow_warning_days}
                onChange={(v) =>
                  setPolicyDraft({
                    ...policyDraft,
                    vehicle_yellow_warning_days: v,
                  })
                }
                min={1}
                max={90}
                isIntegerOnly
              />
              <NumberInput
                label="Watchdog Shift Grace (Minutes)"
                value={policyDraft.watchdog_shift_grace_minutes}
                onChange={(v) =>
                  setPolicyDraft({
                    ...policyDraft,
                    watchdog_shift_grace_minutes: v,
                  })
                }
                min={0}
                max={240}
                isIntegerOnly
              />
              <NumberInput
                label="Max Outsider Inside Hours"
                value={policyDraft.watchdog_max_outsider_hours}
                onChange={(v) =>
                  setPolicyDraft({
                    ...policyDraft,
                    watchdog_max_outsider_hours: v,
                  })
                }
                min={1}
                max={72}
                isIntegerOnly
              />
              <Selector
                placement="below"
                label="Late Exit Enforcement Behaviour"
                value={policyDraft.late_exit_action_mode}
                onChange={(v) =>
                  setPolicyDraft({
                    ...policyDraft,
                    late_exit_action_mode: v as LateExitActionMode,
                  })
                }
                options={(
                  Object.keys(LATE_EXIT_LABELS) as LateExitActionMode[]
                ).map((m) => ({
                  label: LATE_EXIT_LABELS[m],
                  value: m,
                }))}
              />
            </Grid>

            <Grid columns={{ minWidth: 280, max: 2 }} gap={3}>
              <VStack gap={1}>
                <Text type="supporting" weight="semibold">
                  Visitor Zones Requiring Mandatory Escort
                </Text>
                <HStack gap={1.5} wrap="wrap">
                  {(Object.keys(SECURITY_ZONE_META) as SecurityZone[]).map(
                    (z) => {
                      const active = (
                        policyDraft.visitor_escort_zones ?? []
                      ).includes(z);
                      return (
                        <ToggleButton
                          key={z}
                          label={SECURITY_ZONE_META[z].label}
                          isPressed={active}
                          size="sm"
                          onPressedChange={(sel) =>
                            setPolicyDraft({
                              ...policyDraft,
                              visitor_escort_zones: sel
                                ? [
                                    ...new Set([
                                      ...policyDraft.visitor_escort_zones,
                                      z,
                                    ]),
                                  ]
                                : policyDraft.visitor_escort_zones.filter(
                                    (item) => item !== z
                                  ),
                            })
                          }
                        />
                      );
                    }
                  )}
                </HStack>
              </VStack>

              <TextInput
                label="Policy Version Audit Note"
                value={policySummary}
                onChange={setPolicySummary}
                isRequired
              />
            </Grid>

            {versionHistory.length > 0 && (
              <>
                <Divider />
                <Text weight="semibold">Version History &amp; 1-Click Rollback</Text>
                <Table density="compact" hasHover>
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Version</TableHeaderCell>
                      <TableHeaderCell>Change Summary</TableHeaderCell>
                      <TableHeaderCell>Author</TableHeaderCell>
                      <TableHeaderCell>Timestamp</TableHeaderCell>
                      <TableHeaderCell>Rollback</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {versionHistory.map((ver) => (
                      <TableRow key={ver.policy_id}>
                        <TableCell>
                          <Badge
                            label={ver.is_active ? `v${ver.version_no} ACTIVE` : `v${ver.version_no}`}
                            variant={ver.is_active ? "green" : "neutral"}
                          />
                        </TableCell>
                        <TableCell>{ver.change_summary}</TableCell>
                        <TableCell>{ver.created_by_service_no}</TableCell>
                        <TableCell>{formatIstTimestamp(ver.created_at)}</TableCell>
                        <TableCell>
                          {!ver.is_active && (
                            <Button
                              size="sm"
                              variant="secondary"
                              label={`Rollback to v${ver.version_no}`}
                              onClick={() =>
                                setBioAction({
                                  kind: "ROLLBACK_POLICY",
                                  versionNo: ver.version_no,
                                })
                              }
                            />
                          )}
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </>
            )}
          </VStack>
        </Card>
      )}

      {(studioSection === "ALL" || studioSection === "POSTURE") && (
        <VStack gap={3}>
          <Card padding={4} variant={tarangActive ? "red" : "default"}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <VStack gap={0.5}>
                  <Heading level={3}>
                    1-Click Tarang Shakti Emergency Gate
                  </Heading>
                  <Text type="supporting" color="secondary">
                    Normal Technical Area direct highway gate at Level 3; Surge Scramble opens G7 to all active station personnel
                  </Text>
                </VStack>
                <Badge
                  label={
                    tarangActive
                      ? "ACTIVE SURGE SCRAMBLE"
                      : "NORMAL TECH DIRECT (G7)"
                  }
                  variant={tarangActive ? "red" : "green"}
                />
              </HStack>

              <Grid columns={{ minWidth: 280, max: 2 }} gap={2} align="end">
                <TextInput
                  label="Emergency Activation / Stand-Down Reason"
                  value={tarangReason}
                  onChange={setTarangReason}
                />
                <HStack hAlign="end" gap={2}>
                  {!tarangConfirmArmed ? (
                    <Button
                      variant={tarangActive ? "secondary" : "destructive"}
                      icon={<ShieldIcon width={14} height={14} />}
                      label={
                        tarangActive
                          ? "Arm G7 Stand-Down (Step 1/2)"
                          : "Arm Tarang Shakti Scramble (Step 1/2)"
                      }
                      onClick={() => setTarangConfirmArmed(true)}
                    />
                  ) : (
                    <Banner
                      status="warning"
                      title={
                        tarangActive
                          ? "Confirm Return to Normal Gate Posture (Step 2/2)"
                          : "Confirm Emergency Surge Activation (Step 2/2)"
                      }
                      description={`Proceeding requires Master Admin Biometric Stamp to switch G7_TARANG (${tarangReason}).`}
                      collapsible={false}
                      endContent={
                        <HStack gap={1.5}>
                          <Button
                            size="sm"
                            variant="destructive"
                            label={
                              tarangActive
                                ? "Confirm Stand Down & Seal"
                                : "Confirm Scramble & Seal"
                            }
                            onClick={() =>
                              setBioAction({
                                kind: "TOGGLE_TARANG",
                                activate: !tarangActive,
                              })
                            }
                          />
                          <Button
                            size="sm"
                            variant="ghost"
                            label="Cancel"
                            onClick={() => setTarangConfirmArmed(false)}
                          />
                        </HStack>
                      }
                    />
                  )}
                </HStack>
              </Grid>
            </VStack>
          </Card>

          <Card padding={4}>
            <VStack gap={3}>
              <Heading level={3}>
                Per-Gate Security Postures &amp; Degraded Hardware Bypasses
              </Heading>
              <Grid columns={{ minWidth: 215, max: 4 }} gap={3}>
                {STATION_GATES.map((gateId) => {
                  const gp = gateProfiles.find((p) => p.gate_id === gateId);
                  const posture = gp?.posture_level ?? "LEVEL_3_STANDARD";
                  const meta = POSTURE_META[posture];
                  const countdown = gp
                    ? formatCountdownRemaining(gp.auto_restore_at, nowMs)
                    : null;
                  const isEditing = editingGateId === gateId;

                  return (
                    <Card
                      key={gateId}
                      padding={3}
                      variant={isEditing ? "blue" : "default"}
                    >
                      <VStack gap={2}>
                        <HStack hAlign="between" vAlign="center">
                          <Text weight="bold">{humanGateLabel(gateId)}</Text>
                          <Badge
                            label={meta.tier}
                            variant={
                              meta.tier === "RED"
                                ? "red"
                                : meta.tier === "YELLOW"
                                ? "yellow"
                                : "green"
                            }
                          />
                        </HStack>
                        <Text type="supporting" weight="semibold">
                          {meta.label}
                        </Text>
                        <Text type="supporting" color="secondary">
                          {meta.description}
                        </Text>
                        {gp && (
                          <HStack gap={1} wrap="wrap">
                            <Badge
                              label={gp.biometric_face_enabled ? "Face ON" : "Face OFF"}
                              variant={gp.biometric_face_enabled ? "green" : "red"}
                            />
                            <Badge
                              label={gp.rfid_card_enabled ? "RFID ON" : "RFID OFF"}
                              variant={gp.rfid_card_enabled ? "green" : "neutral"}
                            />
                            <Badge
                              label={gp.anpr_enforcement_enabled ? "ANPR ON" : "ANPR BYPASS"}
                              variant={gp.anpr_enforcement_enabled ? "green" : "yellow"}
                            />
                            <Badge
                              label={`BA ${gp.random_ba_check_pct}%`}
                              variant="info"
                            />
                          </HStack>
                        )}
                        {countdown && (
                          <Banner
                            status="warning"
                            title="Timed Hardware Bypass"
                            description={`${gp?.degraded_reason ?? "Degraded mode"} (${countdown})`}
                            collapsible={false}
                          />
                        )}
                        <Button
                          size="sm"
                          variant={isEditing ? "primary" : "secondary"}
                          label={isEditing ? "Editing Below" : "Configure Posture"}
                          onClick={() => gp && syncGateEditorFromProfile(gp)}
                        />
                      </VStack>
                    </Card>
                  );
                })}
              </Grid>

              <Divider />

              <VStack gap={3}>
                <Text weight="semibold">
                  Editing Posture — {humanGateLabel(editingGateId)}
                </Text>
                <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                  <Selector
                    placement="below"
                    label="Gate Security Posture Level"
                    value={draftPosture}
                    onChange={(v) => setDraftPosture(v as GatePostureLevel)}
                    options={(
                      Object.keys(POSTURE_META) as GatePostureLevel[]
                    ).map((lvl) => ({
                      label: POSTURE_META[lvl].label,
                      value: lvl,
                    }))}
                  />
                  <NumberInput
                    label="Random Breathalyzer Sampling (%)"
                    value={draftRandomBaPct}
                    onChange={setDraftRandomBaPct}
                    min={0}
                    max={100}
                    isIntegerOnly
                  />
                  {draftPosture === "LEVEL_2_DEGRADED_HARDWARE" && (
                    <NumberInput
                      label="Auto-Restore Countdown (Minutes)"
                      value={draftRestoreMinutes}
                      onChange={setDraftRestoreMinutes}
                      min={5}
                      max={1440}
                      isIntegerOnly
                    />
                  )}
                </Grid>

                {draftPosture === "LEVEL_2_DEGRADED_HARDWARE" && (
                  <TextInput
                    label="Mandatory Hardware Degradation Reason"
                    value={draftDegradedReason}
                    onChange={setDraftDegradedReason}
                    isRequired
                  />
                )}

                <Grid columns={{ minWidth: 165, max: 6 }} gap={2}>
                  <Switch
                    label="Face FRT"
                    value={draftFace}
                    onChange={setDraftFace}
                  />
                  <Switch
                    label="Fingerprint"
                    value={draftFinger}
                    onChange={setDraftFinger}
                  />
                  <Switch
                    label="RFID Tap"
                    value={draftRfid}
                    onChange={setDraftRfid}
                  />
                  <Switch
                    label="ANPR Camera"
                    value={draftAnpr}
                    onChange={setDraftAnpr}
                  />
                  <Switch
                    label="Halt Yellow Vehicles"
                    value={draftBlockYellow}
                    onChange={setDraftBlockYellow}
                  />
                  <Switch
                    label="Shift Window Check"
                    value={draftTimeWindow}
                    onChange={setDraftTimeWindow}
                  />
                </Grid>

                <HStack hAlign="end">
                  <Button
                    variant="primary"
                    label={`Apply Posture on ${humanGateLabel(editingGateId)} (Biometric Seal)`}
                    onClick={handleRequestSaveGatePosture}
                  />
                </HStack>
              </VStack>
            </VStack>
          </Card>
        </VStack>
      )}

      {(studioSection === "ALL" || studioSection === "RULES") && (
        <Card padding={4}>
          <VStack gap={3}>
            <Heading level={3}>
              Zero-Code Station Rule Builder (IF → THEN)
            </Heading>

            <Banner
              status="info"
              title="Live Plain-English Rule Preview"
              description={liveRuleSentencePreview}
              collapsible={false}
            />

            <Grid columns={{ minWidth: 235, max: 3 }} gap={3}>
              <TextInput
                label="Rule Code (UPPER_SNAKE)"
                value={ruleCode}
                onChange={setRuleCode}
                isRequired
              />
              <TextInput
                label="Human-Readable Rule Name"
                value={ruleName}
                onChange={setRuleName}
                isRequired
              />
              <Selector
                placement="below"
                label="Applies To Stream"
                value={ruleScope}
                onChange={(v) => setRuleScope(v as RuleTargetScope)}
                options={(Object.keys(RULE_SCOPE_LABELS) as RuleTargetScope[]).map(
                  (s) => ({
                    label: RULE_SCOPE_LABELS[s],
                    value: s,
                  })
                )}
              />
              <Selector
                placement="below"
                label="Gate Condition"
                value={ruleGateFilter}
                onChange={setRuleGateFilter}
                options={[
                  { label: "Any Station Gate", value: "" },
                  ...STATION_GATES.map((g) => ({
                    label: humanGateLabel(g),
                    value: g,
                  })),
                ]}
              />
              {ruleScope === "PERSONNEL_PUNCH" ? (
                <Selector
                  placement="below"
                  label="Personnel Category"
                  value={ruleCategoryFilter}
                  onChange={setRuleCategoryFilter}
                  options={[
                    { label: "Any Category", value: "" },
                    ...ALL_CATEGORIES.map((c) => ({
                      label: humanCategoryLabel(c),
                      value: c,
                    })),
                  ]}
                />
              ) : (
                <Selector
                  placement="below"
                  label="Vehicle Category"
                  value={ruleVehicleCatFilter}
                  onChange={setRuleVehicleCatFilter}
                  options={[
                    { label: "Any Vehicle Category", value: "" },
                    ...(
                      Object.keys(VEHICLE_CATEGORY_LABELS) as VehicleCategory[]
                    ).map((vc) => ({
                      label: VEHICLE_CATEGORY_LABELS[vc],
                      value: vc,
                    })),
                  ]}
                />
              )}
              <Selector
                placement="below"
                label="Verification Method"
                value={ruleVerifyMethod}
                onChange={setRuleVerifyMethod}
                options={[
                  { label: "Any Method", value: "" },
                  ...(
                    Object.keys(VERIFY_METHOD_LABELS) as VerificationMethod[]
                  ).map((vm) => ({
                    label: VERIFY_METHOD_LABELS[vm],
                    value: vm,
                  })),
                ]}
              />
              <TextInput
                label="Active From (HH:MM IST)"
                value={ruleStartIst}
                onChange={setRuleStartIst}
                isOptional
                placeholder="e.g., 22:00"
              />
              <TextInput
                label="Active Until (HH:MM IST)"
                value={ruleEndIst}
                onChange={setRuleEndIst}
                isOptional
                placeholder="e.g., 05:00"
              />
              <NumberInput
                label="Evaluation Priority (1 = Highest)"
                value={rulePriority}
                onChange={setRulePriority}
                min={1}
                max={10000}
                isIntegerOnly
              />
              <Selector
                placement="below"
                label="THEN Enforced Action"
                value={ruleEffect}
                onChange={(v) => setRuleEffect(v as RuleEffectKind)}
                options={(Object.keys(RULE_EFFECT_LABELS) as RuleEffectKind[]).map(
                  (ek) => ({
                    label: RULE_EFFECT_LABELS[ek],
                    value: ek,
                  })
                )}
              />
              {ruleEffect === "OVERRIDE_COOLDOWN_SEC" && (
                <NumberInput
                  label="Cooldown Override (Seconds)"
                  value={ruleEffectInt}
                  onChange={setRuleEffectInt}
                  min={10}
                  max={3600}
                  isIntegerOnly
                />
              )}
              <TextInput
                label="Operator / Sentry Display Message"
                value={ruleMessage}
                onChange={setRuleMessage}
                isRequired
              />
            </Grid>

            <HStack hAlign="end">
              <Button
                variant="primary"
                label="Activate Rule (Biometric Seal)"
                isDisabled={
                  !ruleCode.trim() ||
                  !ruleName.trim() ||
                  ruleMessage.trim().length < 3
                }
                onClick={() => setBioAction({ kind: "CREATE_RULE" })}
              />
            </HStack>

            <Divider />

            <Table density="compact" hasHover>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Rule Code</TableHeaderCell>
                  <TableHeaderCell>Plain-English Condition → Action</TableHeaderCell>
                  <TableHeaderCell>Status</TableHeaderCell>
                  <TableHeaderCell>Actions</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {rules.map((r) => (
                  <TableRow key={r.id}>
                    <TableCell>
                      <VStack gap={0}>
                        <Text type="code" weight="semibold">
                          {r.rule_code}
                        </Text>
                        <Text type="supporting" color="secondary">
                          Priority {r.priority} · {r.display_name}
                        </Text>
                      </VStack>
                    </TableCell>
                    <TableCell>
                      <Text type="supporting">
                        {formatRuleSentence({
                          targetScope: r.target_scope,
                          conditions: r.conditions,
                          effectKind: r.effect_kind,
                          effectValueInt: r.effect_value_int,
                          validUntilIso: r.valid_until,
                        })}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Badge
                        label={r.is_enabled ? "ENABLED" : "PAUSED"}
                        variant={r.is_enabled ? "green" : "neutral"}
                      />
                    </TableCell>
                    <TableCell>
                      <HStack gap={1}>
                        <Button
                          size="sm"
                          variant="secondary"
                          label={r.is_enabled ? "Pause" : "Enable"}
                          onClick={() =>
                            setBioAction({ kind: "TOGGLE_RULE", rule: r })
                          }
                        />
                        <Button
                          size="sm"
                          variant="destructive"
                          label="Delete"
                          onClick={() =>
                            setBioAction({ kind: "DELETE_RULE", rule: r })
                          }
                        />
                      </HStack>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </VStack>
        </Card>
      )}

      {(studioSection === "ALL" || studioSection === "ROLES") && (
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0}>
                <Heading level={3}>
                  Role Sub-Capability Permission Matrix
                </Heading>
                <Text type="supporting" color="secondary">
                  {ROLE_META[selectedRole].label} — {ROLE_META[selectedRole].description}
                </Text>
              </VStack>
              <SegmentedControl
                label="Station role selector"
                value={selectedRole}
                onChange={(v) => setSelectedRole(v as SystemRole)}
                size="sm"
              >
                {NON_ADMIN_ROLES.map((r) => (
                  <SegmentedControlItem
                    key={r}
                    value={r}
                    label={ROLE_META[r].label}
                  />
                ))}
              </SegmentedControl>
            </HStack>

            <Table density="compact" hasHover>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Operational Capability</TableHeaderCell>
                  <TableHeaderCell>Permitted for Role</TableHeaderCell>
                  <TableHeaderCell>Require Authorizer Stamp</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {ALL_CAPABILITY_KEYS.map((capKey) => {
                  const existing = (Array.isArray(roleGrants) ? roleGrants : []).find(
                    (g) => g.capability_key === capKey
                  ) ?? {
                    role: selectedRole,
                    capability_key: capKey,
                    is_allowed: false,
                    requires_approver_ticket: false,
                    updated_by_service_no: me.service_no,
                    updated_at: new Date().toISOString(),
                  };
                  const meta = CAPABILITY_META[capKey];
                  return (
                    <TableRow key={capKey}>
                      <TableCell>
                        <VStack gap={0}>
                          <Text weight="semibold">{meta.label}</Text>
                          <Text type="supporting" color="secondary">
                            {meta.description}
                          </Text>
                        </VStack>
                      </TableCell>
                      <TableCell>
                        <Switch
                          label={`Allow ${meta.label}`}
                          isLabelHidden
                          value={existing.is_allowed}
                          onChange={(chk) =>
                            setRoleGrants((prev) => {
                              const filtered = prev.filter(
                                (item) => item.capability_key !== capKey
                              );
                              return [
                                ...filtered,
                                { ...existing, is_allowed: chk },
                              ];
                            })
                          }
                        />
                      </TableCell>
                      <TableCell>
                        <Switch
                          label={`Biometric stamp for ${meta.label}`}
                          isLabelHidden
                          value={existing.requires_approver_ticket}
                          isDisabled={!existing.is_allowed}
                          onChange={(chk) =>
                            setRoleGrants((prev) => {
                              const filtered = prev.filter(
                                (item) => item.capability_key !== capKey
                              );
                              return [
                                ...filtered,
                                { ...existing, requires_approver_ticket: chk },
                              ];
                            })
                          }
                        />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>

            <HStack hAlign="between" vAlign="center">
              <MetadataList columns={2}>
                <MetadataListItem label="Editing Role">
                  {ROLE_META[selectedRole].label}
                </MetadataListItem>
                <MetadataListItem label="Permitted Capabilities">
                  {`${roleGrants.filter((g) => g.is_allowed).length} of ${
                    ALL_CAPABILITY_KEYS.length
                  }`}
                </MetadataListItem>
              </MetadataList>
              <Button
                variant="primary"
                label={`Save ${ROLE_META[selectedRole].label} Matrix (Biometric Seal)`}
                onClick={() =>
                  setBioAction({ kind: "SAVE_ROLE_CAPS", role: selectedRole })
                }
              />
            </HStack>
          </VStack>
        </Card>
      )}

      <BiometricApproverModal
        isOpen={bioAction !== null}
        actionLabel={
          bioAction?.kind === "TOGGLE_TARANG"
            ? `${bioAction.activate ? "ACTIVATE" : "STAND DOWN"} Tarang Shakti Emergency Gate`
            : bioAction?.kind === "SAVE_GATE_POSTURE"
            ? `Update Posture for ${humanGateLabel(bioAction.gateId)}`
            : bioAction?.kind === "PUBLISH_POLICY"
            ? `Publish Station Policy v${(activeVersion?.version_no ?? 0) + 1}`
            : bioAction?.kind === "ROLLBACK_POLICY"
            ? `Rollback Active Policy to v${bioAction.versionNo}`
            : bioAction?.kind === "SAVE_ROLE_CAPS"
            ? `Save ${ROLE_META[bioAction.role].label} Permissions`
            : "Update Station Governance Rule"
        }
        expectedAction="POLICY_GOVERNANCE_MUTATION"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setBioAction(null)}
      />

      <ShiftManagerDialog
        isOpen={shiftManagerOpen}
        onClose={() => setShiftManagerOpen(false)}
        me={me}
        token={token}
        serverWindows={serverWindows}
        onShiftsUpdated={() => {}}
        onServerWindowsChanged={async () => {
          await loadGovernance();
          await onGovernanceUpdated?.();
        }}
      />
    </VStack>
  );
}
