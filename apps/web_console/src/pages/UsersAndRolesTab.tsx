import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { DateInput } from "@astryxdesign/core/DateInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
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
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest, formatValidityWindow24h } from "../api/client";
import { Time24Input } from "../components/Time24Input";
import { IdentityPickerField } from "../components/IdentityPickerField";
import {
  ALL_ROLE_CAPABILITIES,
  STATION_GATES,
  type ApproverStampRecord,
  type DeviceResponse,
  type FormTemplateResponse,
  type GateAccessWindowResponse,
  type GatePermissionInput,
  type IdentityDetailResponse,
  type IdentitySortBy,
  type OperatorDetailResponse,
  type OperatorDeleteResponse,
  type OperatorMeResponse,
  type RoleCapabilitiesResponse,
  type RoleCapabilityGrantResponse,
  type SystemRole,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import {
  DynamicCustomSections,
  SchemaAdaptableField,
} from "../components/DynamicFormFields";
import { ExcelTemplateToolbar } from "../components/ExcelTemplateToolbar";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import { ClockIcon, PlusIcon, RefreshIcon, SlidersIcon, TrashIcon } from "../components/Icons";
import { ShiftManagerDialog } from "../components/ShiftManagerDialog";
import { TimedFrtCaptureDialog } from "../components/TimedFrtCaptureDialog";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";
import {
  CAPABILITY_META,
  CATEGORY_LABELS,
  humanCategoryLabel,
  humanGateLabel,
  ROLE_META,
  toIsoDateString,
  toIsoTimeString,
} from "../utils/humanLabels";
import {
  buildGateShiftOptions,
  getAllAvailableLocalShifts,
  hydratePermSelectionsFromIdentity,
  resolvePermissionsAndLocalSchedules,
  type SavedShiftDefinition,
} from "../utils/shiftWindows";
import {
  collectDefaultCustomValues,
  getBuiltinFieldLabel,
  getBuiltinFieldPlaceholder,
  isBuiltinFieldRequired,
  isBuiltinFieldVisible,
  sanitizeCustomMetadataForSubmit,
  validateSchemaCustomFields,
} from "../utils/formTemplates";

type UsersTabSection = "OPERATORS" | "CAPABILITIES" | "ACCESS";

const NON_ADMIN_ROLES: SystemRole[] = [
  "PASS_AUTHORIZER",
  "DATA_FEEDER",
  "GATE_SENTRY",
  "COMMAND_VIEWER",
];

const ALL_SYSTEM_ROLE_OPTIONS: { value: SystemRole; label: string }[] = [
  { value: "MASTER_ADMIN", label: "Admin — Station Master Admin" },
  { value: "PASS_AUTHORIZER", label: "Verifier — Pass Authorizing Officer" },
  { value: "DATA_FEEDER", label: "Normal User — Pass Section Clerk (Data Feeder)" },
  { value: "GATE_SENTRY", label: "Gate Sentry — Entry/Exit Verification" },
  { value: "COMMAND_VIEWER", label: "Viewer — Command Read-Only" },
];

interface UsersAndRolesTabProps {
  me: OperatorMeResponse;
  token: string;
  windows: GateAccessWindowResponse[];
  devices: DeviceResponse[];
  formTemplates?: FormTemplateResponse[];
  refreshSignal: number;
  onInspectEntity: (entity: InspectedEntity) => void;
  onDataChanged: () => Promise<void> | void;
  onWindowsChanged: () => Promise<void> | void;
}

type PendingBioAction =
  | { kind: "SAVE_ROLE_CAPS"; role: SystemRole }
  | {
      kind: "SAVE_PASS_GATES";
      identity: IdentityDetailResponse;
      permissions: GatePermissionInput[];
    }
  | {
      kind: "RENEW_PASS_VALIDITY";
      identity: IdentityDetailResponse;
      validFrom: string;
      validFromTime: string;
      validUntil: string;
      validUntilTime: string;
    };

export function UsersAndRolesTab({
  me,
  token,
  windows,
  devices,
  formTemplates,
  refreshSignal,
  onInspectEntity,
  onDataChanged,
  onWindowsChanged,
}: UsersAndRolesTabProps) {
  const [section, setSection] = useState<UsersTabSection>("OPERATORS");
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [fetchedFormTemplates, setFetchedFormTemplates] = useState<FormTemplateResponse[]>([]);
  const [selectedTemplateKey, setSelectedTemplateKey] = useState<string>(
    "OPERATOR_REGISTRATION"
  );
  const [customValues, setCustomValues] = useState<Record<string, unknown>>({});

  // Operators CRUD state
  const [operators, setOperators] = useState<OperatorDetailResponse[]>([]);
  const [loadingOps, setLoadingOps] = useState(false);
  const [showCreateForm, setShowCreateForm] = useState(false);
  const [newServiceNo, setNewServiceNo] = useState("");
  const [newRank, setNewRank] = useState("");
  const [newFullName, setNewFullName] = useState("");
  const [newRole, setNewRole] = useState<SystemRole>("PASS_AUTHORIZER");
  const [newPassword, setNewPassword] = useState("SulurPass#2026");
  const [newCanApprove, setNewCanApprove] = useState(true);
  const [newEnrollOnFrt, setNewEnrollOnFrt] = useState(true);
  const [newStandbyAdmin, setNewStandbyAdmin] = useState(false);
  const [newLinkedIdentityId, setNewLinkedIdentityId] = useState("");
  const [newLinkedIdentity, setNewLinkedIdentity] =
    useState<IdentityDetailResponse | null>(null);
  const [newAdminValidUntil, setNewAdminValidUntil] = useState("");

  const [editingOp, setEditingOp] = useState<OperatorDetailResponse | null>(null);
  const [editRank, setEditRank] = useState("");
  const [editFullName, setEditFullName] = useState("");
  const [editRole, setEditRole] = useState<SystemRole>("PASS_AUTHORIZER");
  const [editCanApprove, setEditCanApprove] = useState(false);
  const [editIsActive, setEditIsActive] = useState(true);
  const [editNewPassword, setEditNewPassword] = useState("");
  const [editAllocatePin, setEditAllocatePin] = useState(true);
  const [editStandbyAdmin, setEditStandbyAdmin] = useState(false);
  const [editLinkedIdentityId, setEditLinkedIdentityId] = useState("");
  const [editLinkedIdentity, setEditLinkedIdentity] =
    useState<IdentityDetailResponse | null>(null);
  const [editAdminValidUntil, setEditAdminValidUntil] = useState("");
  const [savingOp, setSavingOp] = useState(false);
  const [removingOp, setRemovingOp] = useState<OperatorDetailResponse | null>(null);
  const [showRemovedOps, setShowRemovedOps] = useState(false);

  const [frtTarget, setFrtTarget] = useState<OperatorDetailResponse | null>(null);

  // Role Feature Permissions Matrix state
  const [capRole, setCapRole] = useState<SystemRole>("DATA_FEEDER");
  const [roleGrants, setRoleGrants] = useState<RoleCapabilityGrantResponse[]>([]);
  const [loadingCaps, setLoadingCaps] = useState(false);

  // Pass Holders Area Access, Validity & Shifts state
  const [passSearchName, setPassSearchName] = useState("");
  const [passSearchCode, setPassSearchCode] = useState("");
  const [passCatFilter, setPassCatFilter] = useState("");
  const [passSortBy, setPassSortBy] = useState<IdentitySortBy>("recent_updated");
  const [passRows, setPassRows] = useState<IdentityDetailResponse[]>([]);
  const [loadingPasses, setLoadingPasses] = useState(false);
  const [localShifts, setLocalShifts] = useState<SavedShiftDefinition[]>(() =>
    getAllAvailableLocalShifts()
  );
  const [shiftManagerOpen, setShiftManagerOpen] = useState(false);

  const [editingPass, setEditingPass] = useState<IdentityDetailResponse | null>(null);
  const [passValidFrom, setPassValidFrom] = useState("");
  const [passValidFromTime, setPassValidFromTime] = useState("00:00");
  const [passValidUntil, setPassValidUntil] = useState("");
  const [passValidUntilTime, setPassValidUntilTime] = useState("23:59");
  const [passGates, setPassGates] = useState<Record<string, GatePermissionInput>>({});

  const [bioAction, setBioAction] = useState<PendingBioAction | null>(null);

  const effectiveTemplates = useMemo(
    () => (formTemplates !== undefined ? formTemplates : fetchedFormTemplates),
    [formTemplates, fetchedFormTemplates]
  );

  const operatorTemplates = useMemo(
    () =>
      effectiveTemplates.filter(
        (t) => t.is_active && t.base_target === "OPERATOR_REGISTRATION"
      ),
    [effectiveTemplates]
  );

  const activeOperatorTemplate = useMemo<FormTemplateResponse | null>(() => {
    if (operatorTemplates.length === 0) return null;
    return (
      operatorTemplates.find((t) => t.template_key === selectedTemplateKey) ??
      operatorTemplates[0] ??
      null
    );
  }, [operatorTemplates, selectedTemplateKey]);

  const activeSchema = activeOperatorTemplate?.schema_payload ?? null;

  useEffect(() => {
    if (formTemplates !== undefined) return;
    let active = true;
    apiRequest<FormTemplateResponse[]>("/api/v1/forms/templates", {
      token,
      params: { active_only: true },
    })
      .then((rows) => {
        if (active && Array.isArray(rows)) {
          setFetchedFormTemplates(rows);
        }
      })
      .catch(() => {
        // Standalone test fallback
      });
    return () => {
      active = false;
    };
  }, [formTemplates, token, refreshSignal]);

  useEffect(() => {
    if (!activeSchema) return;
    setCustomValues((prev) => collectDefaultCustomValues(activeSchema, prev));
  }, [activeSchema]);

  const loadOperators = useCallback(async () => {
    setLoadingOps(true);
    try {
      const list = await apiRequest<OperatorDetailResponse[]>("/api/v1/operators", {
        token,
      });
      setOperators(list);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load station users"));
    } finally {
      setLoadingOps(false);
    }
  }, [token]);

  const loadRoleCapabilities = useCallback(async () => {
    setLoadingCaps(true);
    try {
      const resp = await apiRequest<RoleCapabilitiesResponse>(
        `/api/v1/policies/roles/${capRole}/capabilities`,
        { token }
      );
      setRoleGrants(Array.isArray(resp.grants) ? resp.grants : []);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load feature permissions"));
    } finally {
      setLoadingCaps(false);
    }
  }, [capRole, token]);

  const loadPassHolders = useCallback(async () => {
    setLoadingPasses(true);
    try {
      const rows = await apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
        token,
        params: {
          full_name: passSearchName.trim() || undefined,
          display_pass_code: passSearchCode.trim().toUpperCase() || undefined,
          category: passCatFilter || undefined,
          sort_by: passSortBy,
          limit: 100,
        },
      });
      setPassRows(rows);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load station pass holders"));
    } finally {
      setLoadingPasses(false);
    }
  }, [passCatFilter, passSearchCode, passSearchName, passSortBy, token]);

  useEffect(() => {
    void loadOperators();
  }, [loadOperators, refreshSignal]);

  useEffect(() => {
    if (section === "CAPABILITIES") {
      void loadRoleCapabilities();
    }
  }, [loadRoleCapabilities, refreshSignal, section]);

  useEffect(() => {
    if (section === "ACCESS") {
      void loadPassHolders();
    }
  }, [loadPassHolders, refreshSignal, section]);

  function openEditOperator(op: OperatorDetailResponse) {
    setEditingOp(op);
    setEditRank(op.rank);
    setEditFullName(op.full_name);
    setEditRole(op.role);
    setEditCanApprove(op.can_approve_passes);
    setEditIsActive(op.is_active);
    setEditNewPassword("");
    setEditAllocatePin(op.device_pin !== null || op.role !== "COMMAND_VIEWER");
    setEditStandbyAdmin(Boolean(op.is_device_super_admin));
    setEditLinkedIdentityId(op.linked_identity_id ?? "");
    setEditLinkedIdentity(null);
    setEditAdminValidUntil(op.device_admin_valid_until ?? "");
  }

  function openEditPassAccess(idRow: IdentityDetailResponse) {
    setEditingPass(idRow);
    setPassValidFrom(idRow.valid_from);
    setPassValidFromTime(idRow.valid_from_time ?? "00:00");
    setPassValidUntil(idRow.valid_until);
    setPassValidUntilTime(idRow.valid_until_time ?? "23:59");
    setPassGates(
      hydratePermSelectionsFromIdentity(
        idRow.gate_permissions,
        idRow.custom_metadata
      )
    );
  }

  async function handleCreateOperator() {
    const rankRequired = isBuiltinFieldRequired(activeSchema, "rank", true);
    if (
      !newServiceNo.trim() ||
      (rankRequired && !newRank.trim()) ||
      !newFullName.trim() ||
      newPassword.length < 8
    ) {
      setErrorMsg("Enter Service No, Rank, Full Name, and at least an 8-character password.");
      return;
    }
    const customErr = validateSchemaCustomFields(activeSchema, customValues);
    if (customErr) {
      setErrorMsg(customErr);
      return;
    }
    setSavingOp(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const cleanedCustom = sanitizeCustomMetadataForSubmit(activeSchema, customValues);
      const created = await apiRequest<OperatorDetailResponse>("/api/v1/operators", {
        method: "POST",
        token,
        body: {
          service_no: newServiceNo.trim(),
          rank: newRank.trim() || "Staff",
          full_name: newFullName.trim(),
          role: newRole,
          password: newPassword,
          can_approve_passes: newCanApprove,
          enroll_on_frt: newEnrollOnFrt,
          is_device_super_admin: newStandbyAdmin,
          linked_identity_id: newLinkedIdentityId.trim() || null,
          device_admin_valid_until:
            newStandbyAdmin && newAdminValidUntil.trim()
              ? newAdminValidUntil.trim()
              : null,
          form_template_key: activeOperatorTemplate?.template_key ?? null,
          custom_metadata: cleanedCustom,
        },
      });
      setStatusMsg(
        `Created user ${created.rank} ${created.full_name} (${created.service_no}) as ${ROLE_META[created.role].label}${
          created.device_pin ? ` · Desk PIN ${created.device_pin}` : ""
        }.`
      );
      setShowCreateForm(false);
      setNewServiceNo("");
      setNewRank("");
      setNewFullName("");
      setNewStandbyAdmin(false);
      setNewLinkedIdentityId("");
      setNewLinkedIdentity(null);
      setNewAdminValidUntil("");
      setCustomValues({});
      await loadOperators();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to create station user"));
    } finally {
      setSavingOp(false);
    }
  }

  async function handleSaveEditedOperator() {
    if (!editingOp) return;
    if (!editRank.trim() || !editFullName.trim()) {
      setErrorMsg("Rank and Full Name cannot be empty.");
      return;
    }
    if (editNewPassword && editNewPassword.length < 8) {
      setErrorMsg("New password must be at least 8 characters if provided.");
      return;
    }
    setSavingOp(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const updated = await apiRequest<OperatorDetailResponse>(
        `/api/v1/operators/${editingOp.id}`,
        {
          method: "PATCH",
          token,
          body: {
            rank: editRank.trim(),
            full_name: editFullName.trim(),
            role: editRole,
            can_approve_passes: editCanApprove,
            is_active: editIsActive,
            new_password: editNewPassword.trim() ? editNewPassword : null,
            enroll_on_frt: editAllocatePin,
            is_device_super_admin: editStandbyAdmin,
            linked_identity_id: editLinkedIdentityId.trim() || null,
            device_admin_valid_until:
              editStandbyAdmin && editAdminValidUntil.trim()
                ? editAdminValidUntil.trim()
                : null,
          },
        }
      );
      setStatusMsg(
        `Updated ${updated.rank} ${updated.full_name} (${updated.service_no}) → ${ROLE_META[updated.role].label}.`
      );
      setEditingOp(null);
      await loadOperators();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to update user"));
    } finally {
      setSavingOp(false);
    }
  }

  async function handleConfirmRemoveOperator(op: OperatorDetailResponse) {
    setErrorMsg(null);
    setStatusMsg(null);
    setSavingOp(true);
    try {
      const res = await apiRequest<OperatorDeleteResponse>(
        `/api/v1/operators/${op.id}`,
        {
          method: "DELETE",
          token,
        }
      );
      setStatusMsg(res.detail);
      setRemovingOp(null);
      await loadOperators();
      await onDataChanged();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to remove user / officer"));
    } finally {
      setSavingOp(false);
    }
  }

  async function handleOpenFrtCapture(op: OperatorDetailResponse) {
    setErrorMsg(null);
    if (op.device_pin === null) {
      try {
        const patched = await apiRequest<OperatorDetailResponse>(
          `/api/v1/operators/${op.id}`,
          {
            method: "PATCH",
            token,
            body: { enroll_on_frt: true },
          }
        );
        await loadOperators();
        setFrtTarget(patched);
        return;
      } catch (err) {
        setErrorMsg(formatOperatorError(err, "Failed to allocate FRT Desk PIN"));
        return;
      }
    }
    setFrtTarget(op);
  }

  async function handleConfirmBioAction(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!bioAction) return;
    setErrorMsg(null);
    setStatusMsg(null);

    try {
      if (bioAction.kind === "SAVE_ROLE_CAPS") {
        await apiRequest<RoleCapabilitiesResponse>(
          `/api/v1/policies/roles/${bioAction.role}/capabilities`,
          {
            method: "PUT",
            token,
            approverTicket: ticket,
            body: {
              grants: roleGrants.map((g) => ({
                capability_key: g.capability_key,
                is_allowed: g.is_allowed,
                requires_approver_ticket: g.requires_approver_ticket,
              })),
            },
          }
        );
        setStatusMsg(
          `Saved software feature permissions for ${ROLE_META[bioAction.role].label}.`
        );
        setBioAction(null);
        await loadRoleCapabilities();
        await onDataChanged();
      } else if (bioAction.kind === "SAVE_PASS_GATES") {
        const plan = await apiRequest<{ display_pass_code: string }>(
          `/api/v1/identities/${bioAction.identity.id}/gate-permissions`,
          {
            method: "PUT",
            token,
            approverTicket: ticket,
            body: { permissions: bioAction.permissions },
          }
        );
        setStatusMsg(
          `Updated area gate access & shift windows for ${plan.display_pass_code}.`
        );
        setBioAction(null);
        setEditingPass(null);
        await loadPassHolders();
        await onDataChanged();
      } else if (bioAction.kind === "RENEW_PASS_VALIDITY") {
        const updated = await apiRequest<IdentityDetailResponse>(
          `/api/v1/identities/${bioAction.identity.id}/renew`,
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              valid_from: bioAction.validFrom || undefined,
              valid_from_time: bioAction.validFromTime || "00:00",
              valid_until: bioAction.validUntil,
              valid_until_time: bioAction.validUntilTime || "23:59",
            },
          }
        );
        setStatusMsg(
          `Updated 24H validity for ${updated.display_pass_code}: ${formatValidityWindow24h(
            updated.valid_from,
            updated.valid_from_time,
            updated.valid_until,
            updated.valid_until_time
          )}.`
        );
        setBioAction(null);
        setEditingPass(updated);
        await loadPassHolders();
        await onDataChanged();
      }
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Update failed"));
    }
  }

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>Users, Roles, Feature Permissions &amp; Pass Access</Heading>
          <Text type="supporting" color="secondary">
            Create &amp; edit Admins, Verifiers, and Operators; manage FRT Face/Finger enrollment; configure software permissions, gate areas, shifts, and time validity.
          </Text>
        </VStack>

        <SegmentedControl
          label="Users and Roles workspace view"
          value={section}
          onChange={(v) => setSection(v as UsersTabSection)}
        >
          <SegmentedControlItem value="OPERATORS" label="Station Users & Roles" />
          <SegmentedControlItem value="CAPABILITIES" label="Feature Permissions" />
          <SegmentedControlItem value="ACCESS" label="Area Access, Validity & Shifts" />
        </SegmentedControl>
      </HStack>
      </div>

      <FeedbackBanner
        statusMsg={statusMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      {section === "OPERATORS" && (
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0}>
                <Heading level={3}>Console Operators, Verifiers &amp; Admins</Heading>
                <Text type="supporting" color="secondary">
                  Assign roles (Admin, Verifier, Normal Data Feeder, Sentry, Viewer), reset passwords, or enroll FRT Face &amp; Fingerprint biometrics.
                </Text>
              </VStack>
              <HStack gap={3} wrap="wrap" vAlign="center">
                {operators.some((op) => !op.is_active) && (
                  <Switch
                    label={`Show Removed (${operators.filter((op) => !op.is_active).length})`}
                    value={showRemovedOps}
                    onChange={setShowRemovedOps}
                  />
                )}
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<RefreshIcon width={14} height={14} />}
                  label="Refresh"
                  isLoading={loadingOps}
                  onClick={() => void loadOperators()}
                />
                <Button
                  size="sm"
                  variant={showCreateForm ? "secondary" : "primary"}
                  icon={<PlusIcon width={14} height={14} />}
                  label={showCreateForm ? "Hide Form" : "Add User / Officer"}
                  onClick={() => setShowCreateForm((prev) => !prev)}
                />
                <ExcelTemplateToolbar
                  templateKey={
                    activeOperatorTemplate?.template_key ?? "OPERATOR_REGISTRATION"
                  }
                  templateTitle={
                    activeOperatorTemplate?.title ?? "User & Operator Registration"
                  }
                  token={token}
                  onImportCompleted={loadOperators}
                />
              </HStack>
            </HStack>

            {showCreateForm && (
              <Card padding={3} variant="blue">
                <VStack gap={3}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <VStack gap={0}>
                      <Heading level={4}>
                        {activeOperatorTemplate && activeOperatorTemplate.version_no > 1
                          ? activeOperatorTemplate.title
                          : "Create New Station User"}
                      </Heading>
                      {activeOperatorTemplate && (
                        <Text type="supporting" color="secondary">
                          {activeOperatorTemplate.form_type_label}
                        </Text>
                      )}
                    </VStack>
                    {operatorTemplates.length > 1 && (
                      <Selector
                        placement="below"
                        label="Registration Form Variant"
                        value={
                          activeOperatorTemplate?.template_key ?? "OPERATOR_REGISTRATION"
                        }
                        onChange={(v) => v && setSelectedTemplateKey(v)}
                        options={operatorTemplates.map((t) => ({
                          label: t.title,
                          value: t.template_key,
                        }))}
                      />
                    )}
                  </HStack>
                  <IdentityPickerField
                    label="Link Pass Holder from Station DB (Optional — auto-fills details)"
                    value={newLinkedIdentityId}
                    selectedIdentity={newLinkedIdentity}
                    token={token}
                    onChange={(_idVal, picked) => {
                      const chosen = picked ?? null;
                      setNewLinkedIdentity(chosen);
                      setNewLinkedIdentityId(chosen?.id ?? "");
                      if (chosen) {
                        if (chosen.service_or_emp_no || chosen.display_pass_code) {
                          setNewServiceNo(
                            chosen.service_or_emp_no ?? chosen.display_pass_code
                          );
                        }
                        if (chosen.rank_or_title) {
                          setNewRank(chosen.rank_or_title);
                        }
                        setNewFullName(chosen.full_name);
                      }
                    }}
                  />
                  <Grid columns={{ minWidth: 190, max: 3 }} gap={3}>
                    <TextInput
                      label={getBuiltinFieldLabel(
                        activeSchema,
                        "service_no",
                        "Service / User ID"
                      )}
                      isRequired
                      value={newServiceNo}
                      onChange={setNewServiceNo}
                      placeholder={
                        getBuiltinFieldPlaceholder(
                          activeSchema,
                          "service_no",
                          "e.g., VERIFIER-01 or 30512-F"
                        ) ?? "e.g., VERIFIER-01 or 30512-F"
                      }
                    />
                    <SchemaAdaptableField
                      schema={activeSchema}
                      fieldKey="rank"
                      fallbackLabel="Rank / Designation"
                      fallbackPlaceholder="e.g., Sqn Ldr / Sgt"
                      fallbackRequired
                      value={newRank}
                      onChange={setNewRank}
                    />
                    <SchemaAdaptableField
                      schema={activeSchema}
                      fieldKey="full_name"
                      fallbackLabel="Full Name"
                      fallbackPlaceholder="e.g., RAJESH KUMAR"
                      fallbackRequired
                      value={newFullName}
                      onChange={setNewFullName}
                    />
                    <Selector
                      placement="below"
                      label={getBuiltinFieldLabel(activeSchema, "role", "System Role")}
                      value={newRole}
                      onChange={(val) => {
                        const r = val as SystemRole;
                        setNewRole(r);
                        setNewCanApprove(r === "MASTER_ADMIN" || r === "PASS_AUTHORIZER");
                      }}
                      options={ALL_SYSTEM_ROLE_OPTIONS}
                    />
                    <TextInput
                      label={getBuiltinFieldLabel(
                        activeSchema,
                        "password",
                        "Initial Password (min 8 chars)"
                      )}
                      isRequired
                      type="password"
                      value={newPassword}
                      onChange={setNewPassword}
                    />
                  </Grid>
                  <HStack gap={4} wrap="wrap" vAlign="center">
                    {isBuiltinFieldVisible(activeSchema, "can_approve_passes", true) && (
                      <Switch
                        label={getBuiltinFieldLabel(
                          activeSchema,
                          "can_approve_passes",
                          "Can Authorize & Approve Passes"
                        )}
                        value={newCanApprove}
                        onChange={setNewCanApprove}
                      />
                    )}
                    {isBuiltinFieldVisible(activeSchema, "enroll_on_frt", true) && (
                      <Switch
                        label={getBuiltinFieldLabel(
                          activeSchema,
                          "enroll_on_frt",
                          "Allocate FRT Desk PIN (for Face/Finger Verification)"
                        )}
                        value={newEnrollOnFrt}
                        onChange={setNewEnrollOnFrt}
                      />
                    )}
                    <Switch
                      label="Standby Device Super Admin (Pri=14 across all 38 gate FRTs · max 7)"
                      value={newStandbyAdmin}
                      onChange={(checked) => {
                        setNewStandbyAdmin(checked);
                        if (checked) setNewEnrollOnFrt(true);
                      }}
                    />
                  </HStack>
                  {newStandbyAdmin && (
                    <DateInput
                      label="Standby Super Admin Expiry (Optional)"
                      format="system_date"
                      presentation="native"
                      value={
                        newAdminValidUntil
                          ? toIsoDateString(newAdminValidUntil)
                          : undefined
                      }
                      onChange={(v) => setNewAdminValidUntil(v ?? "")}
                      hasClear
                      isOptional
                    />
                  )}
                  <DynamicCustomSections
                    schema={activeSchema}
                    values={customValues}
                    onChangeValue={(fieldKey, nextVal) =>
                      setCustomValues((prev) => ({ ...prev, [fieldKey]: nextVal }))
                    }
                    token={token}
                    targetScope="OPERATOR_REGISTRATION"
                  />
                  <HStack hAlign="end" gap={2}>
                    <Button
                      size="sm"
                      variant="secondary"
                      label="Cancel"
                      onClick={() => setShowCreateForm(false)}
                    />
                    <Button
                      size="sm"
                      variant="primary"
                      label="Create User"
                      isLoading={savingOp}
                      onClick={() => void handleCreateOperator()}
                    />
                  </HStack>
                </VStack>
              </Card>
            )}

            <Table aria-label="Station operators and verifying officers" density="compact" hasHover>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Service ID &amp; Name</TableHeaderCell>
                  <TableHeaderCell>Role</TableHeaderCell>
                  <TableHeaderCell>Approver</TableHeaderCell>
                  <TableHeaderCell>Account</TableHeaderCell>
                  <TableHeaderCell>Desk PIN</TableHeaderCell>
                  <TableHeaderCell>FRT Face / Finger</TableHeaderCell>
                  <TableHeaderCell>Actions</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {operators
                  .filter((op) => showRemovedOps || op.is_active)
                  .map((op) => (
                  <TableRow key={op.id}>
                    <TableCell>
                      <VStack gap={0}>
                        <Text weight="semibold">
                          {op.rank} {op.full_name}
                        </Text>
                        <Text type="code" size="sm" color="secondary">
                          {op.service_no}
                        </Text>
                        {op.is_device_super_admin && (
                          <Badge
                            variant="blue"
                            label={
                              op.device_admin_valid_until
                                ? `Device Super Admin until ${op.device_admin_valid_until}`
                                : "Device Super Admin (Pri=14)"
                            }
                          />
                        )}
                      </VStack>
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={
                          op.role === "MASTER_ADMIN"
                            ? "cyan"
                            : op.role === "PASS_AUTHORIZER"
                            ? "green"
                            : "neutral"
                        }
                        label={ROLE_META[op.role].label}
                      />
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={op.can_approve_passes ? "green" : "neutral"}
                        label={op.can_approve_passes ? "Can Approve" : "Standard"}
                      />
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={op.is_active ? "green" : "red"}
                        label={op.is_active ? "Active" : "Removed"}
                      />
                    </TableCell>
                    <TableCell>
                      <Text type="code" size="sm">
                        {op.device_pin ?? "Unassigned"}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <HStack gap={1} wrap="wrap">
                        <Badge
                          variant={op.face_enrolled ? "green" : "yellow"}
                          label={op.face_enrolled ? "Face OK" : "No Face"}
                        />
                        <Badge
                          variant={op.fingerprint_enrolled ? "green" : "yellow"}
                          label={op.fingerprint_enrolled ? "Finger OK" : "No Finger"}
                        />
                      </HStack>
                    </TableCell>
                    <TableCell>
                      <HStack gap={1} wrap="wrap">
                        <Button
                          size="sm"
                          variant="secondary"
                          label="Edit User / Role"
                          onClick={() => openEditOperator(op)}
                        />
                        {op.is_active && (
                          <Button
                            size="sm"
                            variant={
                              op.face_enrolled && op.fingerprint_enrolled
                                ? "secondary"
                                : "primary"
                            }
                            label="Enroll FRT Face/Finger"
                            onClick={() => void handleOpenFrtCapture(op)}
                          />
                        )}
                        {op.is_active && op.service_no !== me.service_no && (
                          <Button
                            size="sm"
                            variant="ghost"
                            icon={<TrashIcon width={14} height={14} />}
                            label="Remove"
                            onClick={() => setRemovingOp(op)}
                          />
                        )}
                      </HStack>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </VStack>
        </Card>
      )}

      {section === "CAPABILITIES" && (
        <Card padding={4}>
          <VStack gap={3}>
            <Banner
              status="info"
              title="MASTER_ADMIN retains all operational and administrative capabilities"
              description="Use the role selector below to customize which software features each Verifier, Normal Operator (Data Feeder), Gate Sentry, or Command Viewer role can perform."
              collapsible={false}
            />

            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0}>
                <Heading level={3}>{ROLE_META[capRole].label} Feature Permissions</Heading>
                <Text type="supporting" color="secondary">
                  {ROLE_META[capRole].description}
                </Text>
              </VStack>
              <SegmentedControl
                label="Role feature permissions selector"
                value={capRole}
                onChange={(v) => setCapRole(v as SystemRole)}
                size="sm"
              >
                {NON_ADMIN_ROLES.map((r) => (
                  <SegmentedControlItem key={r} value={r} label={ROLE_META[r].label} />
                ))}
              </SegmentedControl>
            </HStack>

            <Table aria-label="Role feature capabilities matrix" density="compact" hasHover>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Software Feature / Action</TableHeaderCell>
                  <TableHeaderCell>Allowed for Role</TableHeaderCell>
                  <TableHeaderCell>Require Authorizer Stamp</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {ALL_ROLE_CAPABILITIES.map((capKey) => {
                  const existing = roleGrants.find((g) => g.capability_key === capKey) ?? {
                    role: capRole,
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
                          isDisabled={loadingCaps}
                          value={existing.is_allowed}
                          onChange={(chk) =>
                            setRoleGrants((prev) => [
                              ...prev.filter((item) => item.capability_key !== capKey),
                              { ...existing, is_allowed: chk },
                            ])
                          }
                        />
                      </TableCell>
                      <TableCell>
                        <Switch
                          label={`Require authorizer stamp for ${meta.label}`}
                          isLabelHidden
                          isDisabled={loadingCaps || !existing.is_allowed}
                          value={existing.requires_approver_ticket}
                          onChange={(chk) =>
                            setRoleGrants((prev) => [
                              ...prev.filter((item) => item.capability_key !== capKey),
                              { ...existing, requires_approver_ticket: chk },
                            ])
                          }
                        />
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>

            <HStack hAlign="end">
              <Button
                variant="primary"
                icon={<SlidersIcon width={14} height={14} />}
                label={`Save ${ROLE_META[capRole].label} Permissions`}
                onClick={() => setBioAction({ kind: "SAVE_ROLE_CAPS", role: capRole })}
              />
            </HStack>
          </VStack>
        </Card>
      )}

      {section === "ACCESS" && (
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0}>
                <Heading level={3}>
                  Pass Holders: Area Gate Access, Time Validity &amp; Shift Windows
                </Heading>
                <Text type="supporting" color="secondary">
                  Search any pass holder to edit their permitted station gates, shift schedules, and valid from/until dates.
                </Text>
              </VStack>
              <HStack gap={2} wrap="wrap">
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<ClockIcon width={14} height={14} />}
                  label="Manage Shift Windows"
                  onClick={() => setShiftManagerOpen(true)}
                />
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<RefreshIcon width={14} height={14} />}
                  label="Refresh Passes"
                  isLoading={loadingPasses}
                  onClick={() => void loadPassHolders()}
                />
              </HStack>
            </HStack>

            <Grid columns={{ minWidth: 190, max: 4 }} gap={2}>
              <TextInput
                label="Search Name"
                value={passSearchName}
                onChange={setPassSearchName}
                placeholder="Filter by name..."
              />
              <TextInput
                label="Search Pass / Service ID"
                value={passSearchCode}
                onChange={setPassSearchCode}
                placeholder="e.g. MES-0001 or 28491-F"
              />
              <Selector
                placement="below"
                label="Category Filter"
                value={passCatFilter}
                onChange={setPassCatFilter}
                options={[
                  { label: "All Categories", value: "" },
                  ...Object.entries(CATEGORY_LABELS).map(([val, lbl]) => ({
                    value: val,
                    label: lbl,
                  })),
                ]}
              />
              <Selector
                placement="below"
                label="Sort Order"
                value={passSortBy}
                onChange={(val) =>
                  setPassSortBy((val || "recent_updated") as IdentitySortBy)
                }
                options={[
                  { label: "Recently Updated First", value: "recent_updated" },
                  { label: "Recently Added First", value: "recent_added" },
                  { label: "Pass Code (A → Z)", value: "pass_code" },
                  { label: "Expiring Soonest", value: "expiry_soon" },
                ]}
              />
            </Grid>

            <Table aria-label="Pass holders area access and validity" density="compact" hasHover>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Pass ID &amp; Holder</TableHeaderCell>
                  <TableHeaderCell>Category</TableHeaderCell>
                  <TableHeaderCell>Area Gates &amp; Shifts</TableHeaderCell>
                  <TableHeaderCell>Time Validity</TableHeaderCell>
                  <TableHeaderCell>Status</TableHeaderCell>
                  <TableHeaderCell>Actions</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {passRows.map((row) => {
                  const allowed = row.gate_permissions.filter((g) => g.is_allowed);
                  return (
                    <TableRow key={row.id}>
                      <TableCell>
                        <VStack gap={0}>
                          <Text weight="semibold">
                            {row.rank_or_title ? `${row.rank_or_title} ` : ""}
                            {row.full_name}
                          </Text>
                          <Text type="code" size="sm" color="secondary">
                            {row.display_pass_code} · FRT PIN {row.device_pin}
                          </Text>
                        </VStack>
                      </TableCell>
                      <TableCell>
                        <Badge variant="neutral" label={humanCategoryLabel(row.category)} />
                      </TableCell>
                      <TableCell>
                        <Text type="supporting">
                          {allowed.length > 0
                            ? allowed
                                .map(
                                  (g) =>
                                    `${humanGateLabel(g.gate_id)}${
                                      g.window_code ? ` (${g.window_code})` : ""
                                    }`
                                )
                                .join(", ")
                            : "No active gates"}
                        </Text>
                      </TableCell>
                      <TableCell>
                        <Text type="code" size="sm" hasTabularNumbers>
                          {formatValidityWindow24h(
                            row.valid_from,
                            row.valid_from_time,
                            row.valid_until,
                            row.valid_until_time
                          )}
                        </Text>
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={row.status === "ACTIVE" ? "green" : "yellow"}
                          label={row.status}
                        />
                      </TableCell>
                      <TableCell>
                        <HStack gap={1} wrap="wrap">
                          <Button
                            size="sm"
                            variant="primary"
                            label="Edit Gates, Shifts & Validity"
                            onClick={() => openEditPassAccess(row)}
                          />
                          <Button
                            size="sm"
                            variant="secondary"
                            label="Inspect"
                            onClick={() => onInspectEntity({ kind: "IDENTITY", data: row })}
                          />
                        </HStack>
                      </TableCell>
                    </TableRow>
                  );
                })}
              </TableBody>
            </Table>
          </VStack>
        </Card>
      )}

      {/* Edit Operator Role / Password / Active Dialog */}
      <Dialog
        isOpen={editingOp !== null}
        onOpenChange={(open) => {
          if (!open) setEditingOp(null);
        }}
        width={540}
        purpose="form"
      >
        {editingOp && (
          <Layout
            header={
              <DialogHeader
                title={`Edit User: ${editingOp.service_no}`}
                subtitle="Change system role, approval authority, account active status, or password."
                onOpenChange={(open) => {
                  if (!open) setEditingOp(null);
                }}
              />
            }
            content={
              <LayoutContent>
                <VStack gap={3}>
                  <Grid columns={{ minWidth: 200, max: 2 }} gap={3}>
                    <TextInput
                      label="Rank / Designation"
                      isRequired
                      value={editRank}
                      onChange={setEditRank}
                    />
                    <TextInput
                      label="Full Name"
                      isRequired
                      value={editFullName}
                      onChange={setEditFullName}
                    />
                  </Grid>
                  <Selector
                    placement="below"
                    label="Assigned Role"
                    value={editRole}
                    onChange={(v) => setEditRole(v as SystemRole)}
                    options={ALL_SYSTEM_ROLE_OPTIONS}
                  />
                  <Switch
                    label="Can Approve / Authorize Passes (Verifier Authority)"
                    value={editCanApprove}
                    onChange={setEditCanApprove}
                  />
                  <Switch
                    label="Account Active (Can Sign In)"
                    value={editIsActive}
                    onChange={setEditIsActive}
                  />
                  <Switch
                    label="Keep / Allocate FRT Desk PIN"
                    value={editAllocatePin}
                    onChange={setEditAllocatePin}
                  />
                  <Switch
                    label="Standby Device Super Admin (Unlock all 38 FRTs · max 7)"
                    value={editStandbyAdmin}
                    onChange={(checked) => {
                      setEditStandbyAdmin(checked);
                      if (checked) setEditAllocatePin(true);
                    }}
                  />
                  {editStandbyAdmin && (
                    <DateInput
                      label="Standby Super Admin Expiry Date (Optional)"
                      format="system_date"
                      presentation="native"
                      value={
                        editAdminValidUntil
                          ? toIsoDateString(editAdminValidUntil)
                          : undefined
                      }
                      onChange={(v) => setEditAdminValidUntil(v ?? "")}
                      hasClear
                      isOptional
                    />
                  )}
                  <IdentityPickerField
                    label="Link Pass Holder from Station DB (Optional)"
                    value={editLinkedIdentityId}
                    selectedIdentity={editLinkedIdentity}
                    token={token}
                    onChange={(_idVal, picked) => {
                      const chosen = picked ?? null;
                      setEditLinkedIdentity(chosen);
                      setEditLinkedIdentityId(chosen?.id ?? "");
                    }}
                  />
                  <TextInput
                    label="Reset Password (leave blank to keep current password)"
                    type="password"
                    isOptional
                    value={editNewPassword}
                    onChange={setEditNewPassword}
                    placeholder="Minimum 8 characters if resetting"
                  />
                </VStack>
              </LayoutContent>
            }
            footer={
              <LayoutFooter hasDivider>
                <HStack hAlign="end" gap={2} width="100%">
                  <Button
                    variant="secondary"
                    label="Cancel"
                    onClick={() => setEditingOp(null)}
                  />
                  <Button
                    variant="primary"
                    label="Save User Changes"
                    isLoading={savingOp}
                    onClick={() => void handleSaveEditedOperator()}
                  />
                </HStack>
              </LayoutFooter>
            }
          />
        )}
      </Dialog>

      {/* Edit Pass Holder Area Access, Shifts & Validity Dialog */}
      <Dialog
        isOpen={editingPass !== null}
        onOpenChange={(open) => {
          if (!open) setEditingPass(null);
        }}
        width={680}
        purpose="form"
      >
        {editingPass && (
          <Layout
            header={
              <DialogHeader
                title={`Edit Access, Shifts & Validity — ${editingPass.display_pass_code}`}
                subtitle={`${editingPass.full_name} · ${humanCategoryLabel(editingPass.category)}`}
                onOpenChange={(open) => {
                  if (!open) setEditingPass(null);
                }}
              />
            }
            content={
              <LayoutContent>
                <VStack gap={4}>
                  <Card padding={3}>
                    <VStack gap={2}>
                      <Heading level={4}>Validity Window (24H Format)</Heading>
                      <Grid columns={{ minWidth: 165, max: 4 }} gap={2}>
                        <DateInput
                          label="Valid From"
                          value={toIsoDateString(passValidFrom)}
                          onChange={(val) => val && setPassValidFrom(val)}
                          format="system_date"
                          presentation="native"
                        />
                        <Time24Input
                          label="From Time (24H)"
                          value={toIsoTimeString(passValidFromTime, "00:00")}
                          onChange={(val) => setPassValidFromTime(val ?? "00:00")}
                        />
                        <DateInput
                          label="Valid Until"
                          value={toIsoDateString(passValidUntil)}
                          onChange={(val) => val && setPassValidUntil(val)}
                          format="system_date"
                          presentation="native"
                        />
                        <Time24Input
                          label="Until Time (24H)"
                          value={toIsoTimeString(passValidUntilTime, "23:59")}
                          onChange={(val) => setPassValidUntilTime(val ?? "23:59")}
                        />
                      </Grid>
                      <HStack hAlign="end">
                        <Button
                          size="sm"
                          variant="primary"
                          label="Update Time Validity"
                          isDisabled={!passValidUntil}
                          onClick={() =>
                            setBioAction({
                              kind: "RENEW_PASS_VALIDITY",
                              identity: editingPass,
                              validFrom: passValidFrom,
                              validFromTime: passValidFromTime || "00:00",
                              validUntil: passValidUntil,
                              validUntilTime: passValidUntilTime || "23:59",
                            })
                          }
                        />
                      </HStack>
                    </VStack>
                  </Card>

                  <Divider />

                  <Card padding={3}>
                    <VStack gap={2}>
                      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                        <Heading level={4}>Permitted Area Gates &amp; Shift Windows</Heading>
                        <Button
                          size="sm"
                          variant="secondary"
                          icon={<ClockIcon width={14} height={14} />}
                          label="Edit Shift Presets"
                          onClick={() => setShiftManagerOpen(true)}
                        />
                      </HStack>

                      {STATION_GATES.map((gateId) => {
                        const perm = passGates[gateId] ?? {
                          gate_id: gateId,
                          window_code: null,
                          is_allowed: false,
                        };
                        return (
                          <HStack
                            key={gateId}
                            hAlign="between"
                            vAlign="center"
                            gap={3}
                            wrap="wrap"
                          >
                            <CheckboxInput
                              label={humanGateLabel(gateId)}
                              value={perm.is_allowed}
                              onChange={(chk) =>
                                setPassGates((prev) => ({
                                  ...prev,
                                  [gateId]: {
                                    ...perm,
                                    is_allowed: chk,
                                  },
                                }))
                              }
                            />
                            <Selector
                              placement="below"
                              label={`Shift window for ${humanGateLabel(gateId)}`}
                              isLabelHidden
                              isDisabled={!perm.is_allowed}
                              value={perm.window_code ?? ""}
                              onChange={(v) =>
                                setPassGates((prev) => ({
                                  ...prev,
                                  [gateId]: {
                                    ...perm,
                                    window_code: v || null,
                                  },
                                }))
                              }
                              options={buildGateShiftOptions(
                                gateId,
                                windows,
                                localShifts
                              )}
                            />
                          </HStack>
                        );
                      })}

                      <HStack hAlign="end">
                        <Button
                          size="sm"
                          variant="primary"
                          label="Save Gate & Shift Access"
                          onClick={() => {
                            const { backendPermissions } =
                              resolvePermissionsAndLocalSchedules(
                                Object.values(passGates),
                                windows,
                                localShifts
                              );
                            setBioAction({
                              kind: "SAVE_PASS_GATES",
                              identity: editingPass,
                              permissions: backendPermissions,
                            });
                          }}
                        />
                      </HStack>
                    </VStack>
                  </Card>
                </VStack>
              </LayoutContent>
            }
            footer={
              <LayoutFooter hasDivider>
                <HStack hAlign="end" width="100%">
                  <Button
                    variant="secondary"
                    label="Close"
                    onClick={() => setEditingPass(null)}
                  />
                </HStack>
              </LayoutFooter>
            }
          />
        )}
      </Dialog>

      {frtTarget && (
        <TimedFrtCaptureDialog
          isOpen={frtTarget !== null}
          token={token}
          subjectKind="OPERATOR"
          subjectId={frtTarget.id}
          subjectLabel={`${frtTarget.rank} ${frtTarget.full_name} (${frtTarget.service_no})`}
          subjectPin={frtTarget.device_pin}
          devices={devices}
          onClose={() => setFrtTarget(null)}
          onCredentialsChanged={async () => {
            await loadOperators();
          }}
        />
      )}

      <Dialog
        isOpen={removingOp !== null}
        onOpenChange={(open) => {
          if (!open && !savingOp) setRemovingOp(null);
        }}
        aria-label="Remove User or Officer"
        width={460}
      >
        {removingOp && (
          <Layout
            header={
              <DialogHeader
                hasDivider
                title={`Remove ${removingOp.rank} ${removingOp.full_name}?`}
                subtitle={`${removingOp.service_no} · ${ROLE_META[removingOp.role].label}`}
                onOpenChange={(open) => {
                  if (!open && !savingOp) setRemovingOp(null);
                }}
              />
            }
            content={
              <LayoutContent>
                <Text color="secondary">
                  This marks the user account Removed, revokes sign-in and pass approval rights, clears stored FRT Face/Fingerprint templates, and queues terminal user deletion while preserving audit logs.
                </Text>
              </LayoutContent>
            }
            footer={
              <LayoutFooter hasDivider>
                <HStack hAlign="end" gap={2} width="100%">
                  <Button
                    variant="secondary"
                    label="Cancel"
                    isDisabled={savingOp}
                    onClick={() => setRemovingOp(null)}
                  />
                  <Button
                    variant="primary"
                    label="Confirm Remove"
                    isLoading={savingOp}
                    onClick={() => void handleConfirmRemoveOperator(removingOp)}
                  />
                </HStack>
              </LayoutFooter>
            }
          />
        )}
      </Dialog>

      <ShiftManagerDialog
        isOpen={shiftManagerOpen}
        onClose={() => setShiftManagerOpen(false)}
        me={me}
        token={token}
        serverWindows={windows}
        onShiftsUpdated={(updated) => setLocalShifts(updated)}
        onServerWindowsChanged={async () => {
          await onWindowsChanged();
        }}
      />

      <BiometricApproverModal
        isOpen={bioAction !== null}
        actionLabel={
          bioAction?.kind === "SAVE_ROLE_CAPS"
            ? `Save ${ROLE_META[bioAction.role].label} Software Permissions`
            : bioAction?.kind === "SAVE_PASS_GATES"
            ? `Save Gate & Shift Access (${bioAction.identity.display_pass_code})`
            : bioAction?.kind === "RENEW_PASS_VALIDITY"
            ? `Update Time Validity (${bioAction.identity.display_pass_code})`
            : "Authorize Station Action"
        }
        expectedAction={
          bioAction?.kind === "SAVE_ROLE_CAPS"
            ? "POLICY_GOVERNANCE_MUTATION"
            : "PASS_APPROVAL"
        }
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBioAction}
        onCancel={() => setBioAction(null)}
      />
    </VStack>
  );
}
