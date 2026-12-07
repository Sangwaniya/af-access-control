import { useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { DateInput } from "@astryxdesign/core/DateInput";
import { Divider } from "@astryxdesign/core/Divider";
import { Drawer, DrawerHeader } from "@astryxdesign/core/Drawer";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest, formatIstTimestamp } from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type ComplianceAlertTier,
  type DeviceResponse,
  type GateAccessWindowResponse,
  type GatePermissionInput,
  type GatePermissionsSyncPlanResponse,
  type IdentityDetailResponse,
  type IdentityStatus,
  type OperatorMeResponse,
  type QrStickySlipResponse,
  type TriggerRemoteEnrollResponse,
  type VehicleDetailResponse,
  type VisitorPassResponse,
} from "../api/types";
import {
  formatDaysUntil,
  humanCategoryLabel,
  humanGateLabel,
  IDENTITY_STATUS_LABELS,
  PLATE_FORMAT_LABELS,
  PV_STATUS_LABELS,
  RESIDENCY_LABELS,
  SECURITY_ZONE_META,
  toIsoDateString,
  VEHICLE_CATEGORY_LABELS,
  VEHICLE_DOC_LABELS,
  VEHICLE_STATUS_LABELS,
  VISITOR_STATUS_LABELS,
} from "../utils/humanLabels";
import { ApprovalLineageCard } from "./ApprovalLineageCard";
import { BiometricApproverModal } from "./BiometricApproverModal";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { CameraIcon, ClockIcon, PrinterIcon, QrCodeIcon } from "./Icons";
import { ShiftManagerDialog } from "./ShiftManagerDialog";
import {
  buildGateShiftOptions,
  getAllAvailableLocalShifts,
  hydratePermSelectionsFromIdentity,
  resolvePermissionsAndLocalSchedules,
  type SavedShiftDefinition,
} from "../utils/shiftWindows";

export type InspectedEntity =
  | { kind: "IDENTITY"; data: IdentityDetailResponse }
  | { kind: "VISITOR_PASS"; data: VisitorPassResponse }
  | { kind: "VEHICLE"; data: VehicleDetailResponse };

interface EntityInspectorDrawerProps {
  entity: InspectedEntity | null;
  me: OperatorMeResponse;
  token: string;
  windows: GateAccessWindowResponse[];
  devices: DeviceResponse[];
  onClose: () => void;
  onEntityUpdated: (updated: InspectedEntity) => void;
  onDataChanged: () => Promise<void> | void;
  onWindowsChanged?: () => Promise<void> | void;
}

type PendingDrawerBioAction =
  | { kind: "RENEW_IDENTITY" }
  | { kind: "SAVE_GATE_MATRIX" }
  | { kind: "ROTATE_QR" }
  | { kind: "STATUS_CHANGE"; newStatus: IdentityStatus; reason: string }
  | { kind: "RENEW_VEHICLE_DOCS" }
  | { kind: "TOGGLE_BLACKLIST" };

function addDaysIso(days: number): string {
  const dt = new Date();
  dt.setDate(dt.getDate() + days);
  return dt.toISOString().slice(0, 10);
}

function tierToBadgeVariant(
  tier: ComplianceAlertTier
): "green" | "yellow" | "red" {
  if (tier === "GREEN") return "green";
  if (tier === "YELLOW") return "yellow";
  return "red";
}

export function EntityInspectorDrawer({
  entity,
  me,
  token,
  windows,
  devices,
  onClose,
  onEntityUpdated,
  onDataChanged,
  onWindowsChanged,
}: EntityInspectorDrawerProps) {
  const [renewValidUntil, setRenewValidUntil] = useState(addDaysIso(365));
  const [drawerGates, setDrawerGates] = useState<
    Record<string, GatePermissionInput>
  >({});
  const [localShifts, setLocalShifts] = useState<SavedShiftDefinition[]>(() =>
    getAllAvailableLocalShifts()
  );
  const [shiftManagerOpen, setShiftManagerOpen] = useState(false);
  const [cameraDeviceSerial, setCameraDeviceSerial] = useState("ESSL-SULUR-001");
  const [cameraBioType, setCameraBioType] = useState<"9" | "1">("9");
  const [qrSlip, setQrSlip] = useState<QrStickySlipResponse | null>(null);
  const [syncPlan, setSyncPlan] =
    useState<GatePermissionsSyncPlanResponse | null>(null);

  const [renewRc, setRenewRc] = useState("");
  const [renewDl, setRenewDl] = useState("");
  const [renewIns, setRenewIns] = useState("");
  const [renewPuc, setRenewPuc] = useState("");
  const [renewPermit, setRenewPermit] = useState("");
  const [blacklistReason, setBlacklistReason] = useState(
    "Security compliance hold / Sentry verification"
  );

  const [pendingAction, setPendingAction] =
    useState<PendingDrawerBioAction | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const canModifyPasses =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "DATA_FEEDER";
  const canEditGatesAndStatus =
    me.role === "MASTER_ADMIN" || me.role === "PASS_AUTHORIZER";
  const canCheckoutVisitor =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "DATA_FEEDER" ||
    me.role === "GATE_SENTRY";
  const canRenewVehicle =
    (me.role === "MASTER_ADMIN" ||
      me.role === "PASS_AUTHORIZER" ||
      me.role === "DATA_FEEDER") &&
    me.effective_capabilities.includes("REGISTER_AND_UPDATE_VEHICLE");

  useEffect(() => {
    setStatusMsg(null);
    setErrorMsg(null);
    setQrSlip(null);
    setSyncPlan(null);
    setPendingAction(null);
    setLocalShifts(getAllAvailableLocalShifts());
    if (!entity) {
      return;
    }
    if (entity.kind === "IDENTITY") {
      setDrawerGates(
        hydratePermSelectionsFromIdentity(
          entity.data.gate_permissions,
          entity.data.custom_metadata
        )
      );
      setRenewValidUntil(addDaysIso(365));
      const desk = devices.find(
        (d) =>
          d.is_enabled &&
          (d.operational_mode === "PASS_GATE_ENROLL_IN" ||
            d.operational_mode === "ENROLLMENT_DESK")
      );
      if (desk) {
        setCameraDeviceSerial(desk.serial_number);
      }
    } else if (entity.kind === "VEHICLE") {
      setRenewRc("");
      setRenewDl("");
      setRenewIns("");
      setRenewPuc("");
      setRenewPermit("");
    }
  }, [devices, entity]);

  async function handleTriggerEnrollCamera(identityId: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await apiRequest<TriggerRemoteEnrollResponse>(
        `/api/v1/adms/devices/${encodeURIComponent(cameraDeviceSerial)}/trigger-enroll`,
        {
          method: "POST",
          token,
          body: {
            identity_id: identityId,
            bio_type: Number(cameraBioType) as 1 | 9,
            slot_no: 0,
            overwrite: true,
          },
        }
      );
      setStatusMsg(
        `Woke FRT camera on ${res.serial_number} (${res.queued_commands} command queued for PIN ${res.device_pin})`
      );
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Remote camera trigger failed"));
    }
  }

  async function handleShowQrSlip(identityId: string) {
    setErrorMsg(null);
    try {
      const slip = await apiRequest<QrStickySlipResponse>(
        `/api/v1/lifecycle/identities/${identityId}/qr-slip`,
        { token }
      );
      setQrSlip(slip);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to issue QR sticky-slip"));
    }
  }

  async function handleCheckoutVisitor(passId: string, gateId: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const closed = await apiRequest<VisitorPassResponse>(
        `/api/v1/visitors/passes/${passId}/checkout`,
        {
          method: "POST",
          token,
          body: { checked_out_gate_id: gateId || "G2_MAIN" },
        }
      );
      setStatusMsg(
        `Checked out visitor ${closed.pass_number} · RFID ${closed.rfid_card_label ?? "none"} returned`
      );
      onEntityUpdated({ kind: "VISITOR_PASS", data: closed });
      await onDataChanged();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Visitor checkout failed"));
    }
  }

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!entity || !pendingAction) {
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);

    if (entity.kind === "IDENTITY") {
      if (pendingAction.kind === "RENEW_IDENTITY") {
        const updated = await apiRequest<IdentityDetailResponse>(
          `/api/v1/identities/${entity.data.id}/renew`,
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: { valid_until: renewValidUntil },
          }
        );
        setStatusMsg(
          `Renewed ${updated.display_pass_code} until ${updated.valid_until}`
        );
        onEntityUpdated({ kind: "IDENTITY", data: updated });
      } else if (pendingAction.kind === "SAVE_GATE_MATRIX") {
        const { backendPermissions } = resolvePermissionsAndLocalSchedules(
          Object.values(drawerGates),
          windows,
          localShifts
        );
        const plan = await apiRequest<GatePermissionsSyncPlanResponse>(
          `/api/v1/identities/${entity.data.id}/gate-permissions`,
          {
            method: "PUT",
            token,
            approverTicket: ticket,
            body: { permissions: backendPermissions },
          }
        );
        setSyncPlan(plan);
        const refreshed = await apiRequest<IdentityDetailResponse>(
          `/api/v1/identities/${entity.data.id}`,
          { token }
        );
        setStatusMsg(
          `Updated Gate & Shift Window permissions for ${plan.display_pass_code}`
        );
        onEntityUpdated({ kind: "IDENTITY", data: refreshed });
      } else if (pendingAction.kind === "ROTATE_QR") {
        const rotated = await apiRequest<QrStickySlipResponse>(
          `/api/v1/lifecycle/identities/${entity.data.id}/qr-slip/rotate`,
          {
            method: "POST",
            token,
            approverTicket: ticket,
          }
        );
        setQrSlip(rotated);
        setStatusMsg(
          `Rotated QR Sticky-Slip to v${rotated.qr_slip_version} for ${rotated.display_pass_code}`
        );
      } else if (pendingAction.kind === "STATUS_CHANGE") {
        await apiRequest(`/api/v1/lifecycle/identities/${entity.data.id}/status`, {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            new_status: pendingAction.newStatus,
            reason_note: pendingAction.reason,
          },
        });
        const refreshed = await apiRequest<IdentityDetailResponse>(
          `/api/v1/identities/${entity.data.id}`,
          { token }
        );
        setStatusMsg(
          `Updated pass ${refreshed.display_pass_code} to ${IDENTITY_STATUS_LABELS[refreshed.status]}`
        );
        onEntityUpdated({ kind: "IDENTITY", data: refreshed });
      }
    } else if (entity.kind === "VEHICLE") {
      if (pendingAction.kind === "RENEW_VEHICLE_DOCS") {
        const patchBody: Record<string, unknown> = {};
        if (renewRc) patchBody.rc_expiry = renewRc;
        if (renewDl) patchBody.dl_expiry = renewDl;
        if (renewIns) patchBody.insurance_expiry = renewIns;
        if (renewPuc) patchBody.puc_expiry = renewPuc;
        if (renewPermit) patchBody.permit_valid_until = renewPermit;

        const updated = await apiRequest<VehicleDetailResponse>(
          `/api/v1/vehicles/${entity.data.id}/documents`,
          {
            method: "PATCH",
            token,
            approverTicket: ticket,
            body: patchBody,
          }
        );
        setStatusMsg(
          `Renewed vehicle certificates for ${updated.plate_number_normalized} (${updated.compliance_report.alert_tier})`
        );
        onEntityUpdated({ kind: "VEHICLE", data: updated });
      } else if (pendingAction.kind === "TOGGLE_BLACKLIST") {
        const updated = await apiRequest<VehicleDetailResponse>(
          `/api/v1/vehicles/${entity.data.id}/blacklist`,
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              is_blacklisted: !entity.data.is_blacklisted,
              reason: blacklistReason.trim(),
            },
          }
        );
        setStatusMsg(
          `Updated blacklist status for ${updated.plate_number_normalized}: ${VEHICLE_STATUS_LABELS[updated.status]}`
        );
        onEntityUpdated({ kind: "VEHICLE", data: updated });
      }
    }

    setPendingAction(null);
    await onDataChanged();
  }

  const drawerLabel =
    entity?.kind === "IDENTITY"
      ? `Profile Inspector: ${entity.data.full_name}`
      : entity?.kind === "VISITOR_PASS"
        ? `Visitor Inspector: ${entity.data.visitor_full_name}`
        : entity?.kind === "VEHICLE"
          ? `Vehicle Inspector: ${entity.data.plate_number_normalized}`
          : "Profile Inspector";

  const deskOptions =
    devices.filter(
      (d) =>
        d.operational_mode === "PASS_GATE_ENROLL_IN" ||
        d.operational_mode === "ENROLLMENT_DESK"
    ).length > 0
      ? devices
          .filter(
            (d) =>
              d.operational_mode === "PASS_GATE_ENROLL_IN" ||
              d.operational_mode === "ENROLLMENT_DESK"
          )
          .map((d) => ({
            value: d.serial_number,
            label: `${d.display_name} (${d.serial_number})`,
          }))
      : [{ value: "ESSL-SULUR-001", label: "Pass Gate Counter 1 (ESSL-SULUR-001)" }];

  return (
    <>
      <Drawer
        isOpen={entity !== null}
        onOpenChange={(open) => {
          if (!open) {
            onClose();
          }
        }}
        side="end"
        width={580}
        label={drawerLabel}
        padding={0}
      >
        {entity && (
          <Layout
            padding={4}
            header={
              <DrawerHeader
                title={
                  entity.kind === "IDENTITY"
                    ? `${entity.data.rank_or_title ? `${entity.data.rank_or_title} ` : ""}${entity.data.full_name}`
                    : entity.kind === "VISITOR_PASS"
                      ? entity.data.visitor_full_name
                      : entity.data.plate_number_normalized
                }
                subtitle={
                  entity.kind === "IDENTITY"
                    ? `${entity.data.display_pass_code} · ${humanCategoryLabel(entity.data.category)}`
                    : entity.kind === "VISITOR_PASS"
                      ? `${entity.data.pass_number} · ${SECURITY_ZONE_META[entity.data.assigned_zone].label}`
                      : `${entity.data.vehicle_pass_code} · ${VEHICLE_CATEGORY_LABELS[entity.data.vehicle_category]}`
                }
                onOpenChange={(open) => {
                  if (!open) onClose();
                }}
                endContent={
                  entity.kind === "IDENTITY" ? (
                    <Badge
                      variant={
                        entity.data.presence_state === "INSIDE"
                          ? "green"
                          : "neutral"
                      }
                      label={
                        entity.data.presence_state === "INSIDE"
                          ? "INSIDE BASE"
                          : "OUTSIDE"
                      }
                    />
                  ) : entity.kind === "VISITOR_PASS" ? (
                    <Badge
                      variant="green"
                      label={entity.data.id_redaction_status}
                    />
                  ) : (
                    <Badge
                      variant={tierToBadgeVariant(
                        entity.data.compliance_report.alert_tier
                      )}
                      label={entity.data.compliance_report.alert_tier}
                    />
                  )
                }
              />
            }
            content={
              <LayoutContent>
                <VStack gap={4}>
                  <FeedbackBanner
                    statusMsg={statusMsg}
                    errorMsg={errorMsg}
                    onDismissStatus={() => setStatusMsg(null)}
                    onDismissError={() => setErrorMsg(null)}
                  />

                  {entity.kind === "IDENTITY" && (() => {
                    const person = entity.data;
                    const validity = formatDaysUntil(person.valid_until);
                    return (
                      <>
                        <Card padding={3}>
                          <VStack gap={2}>
                            <HStack gap={2} wrap="wrap" vAlign="center">
                              <StatusDot
                                variant={
                                  person.presence_state === "INSIDE"
                                    ? "success"
                                    : "neutral"
                                }
                                label={person.presence_state}
                              />
                              <Badge
                                variant={
                                  person.status === "ACTIVE" ? "green" : "red"
                                }
                                label={IDENTITY_STATUS_LABELS[person.status]}
                              />
                              <Badge
                                variant={tierToBadgeVariant(validity.tier)}
                                label={`Valid until ${person.valid_until} — ${validity.text}`}
                              />
                              <Badge
                                variant="blue"
                                label={`FRT PIN: ${person.device_pin ?? "Dormant"}`}
                              />
                            </HStack>

                            <MetadataList columns="multi">
                              <MetadataListItem label="Unit / Organization">
                                {person.unit_or_org ?? "—"}
                              </MetadataListItem>
                              <MetadataListItem label="Residency">
                                {RESIDENCY_LABELS[person.residency_type]}
                              </MetadataListItem>
                              <MetadataListItem label="Quarter / Address">
                                {person.quarter_or_address ?? "—"}
                              </MetadataListItem>
                              <MetadataListItem label="Police Verification">
                                {PV_STATUS_LABELS[person.pv_status]}
                              </MetadataListItem>
                              <MetadataListItem label="Last Gate">
                                {person.last_gate_id
                                  ? humanGateLabel(person.last_gate_id)
                                  : "No gate punch yet"}
                              </MetadataListItem>
                              <MetadataListItem label="Last Punch (IST)">
                                {formatIstTimestamp(person.last_accepted_punch_at)}
                              </MetadataListItem>
                            </MetadataList>
                          </VStack>
                        </Card>

                        <ApprovalLineageCard
                          lineage={person.approval_lineage}
                        />

                        {canModifyPasses && (
                          <Card padding={3}>
                            <VStack gap={3}>
                              <Heading level={4}>
                                Pass Renewal, QR Slip &amp; FRT Capture
                              </Heading>
                              <HStack gap={2} vAlign="end" wrap="wrap">
                                <DateInput
                                  label="Extend Validity Until"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewValidUntil)}
                                  onChange={(val) => {
                                    if (val) setRenewValidUntil(val);
                                  }}
                                />
                                <Button
                                  variant="primary"
                                  size="sm"
                                  label="Renew Pass Validity"
                                  onClick={() =>
                                    setPendingAction({ kind: "RENEW_IDENTITY" })
                                  }
                                />
                              </HStack>

                              <HStack gap={2} wrap="wrap">
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  icon={<QrCodeIcon width={14} height={14} />}
                                  label="Show QR Sticky-Slip"
                                  onClick={() => void handleShowQrSlip(person.id)}
                                />
                                {canEditGatesAndStatus && (
                                  <Button
                                    size="sm"
                                    variant="secondary"
                                    icon={<QrCodeIcon width={14} height={14} />}
                                    label="Rotate QR Version"
                                    onClick={() =>
                                      setPendingAction({ kind: "ROTATE_QR" })
                                    }
                                  />
                                )}
                                {canEditGatesAndStatus && (
                                  <>
                                    <Button
                                      size="sm"
                                      variant={
                                        person.status === "ACTIVE"
                                          ? "destructive"
                                          : "primary"
                                      }
                                      label={
                                        person.status === "ACTIVE"
                                          ? "Suspend Pass"
                                          : "Reinstate Pass"
                                      }
                                      onClick={() =>
                                        setPendingAction({
                                          kind: "STATUS_CHANGE",
                                          newStatus:
                                            person.status === "ACTIVE"
                                              ? "SUSPENDED"
                                              : "ACTIVE",
                                          reason:
                                            "Operator lifecycle update from Profile Inspector",
                                        })
                                      }
                                    />
                                    {person.status === "ACTIVE" && (
                                      <Button
                                        size="sm"
                                        variant="secondary"
                                        label="Mark Posted Out"
                                        onClick={() =>
                                          setPendingAction({
                                            kind: "STATUS_CHANGE",
                                            newStatus: "POSTED_OUT",
                                            reason: "Transfer / Posting Out",
                                          })
                                        }
                                      />
                                    )}
                                  </>
                                )}
                              </HStack>

                              {qrSlip && (
                                <Banner
                                  status="info"
                                  collapsible={false}
                                  title={`QR Sticky-Slip v${qrSlip.qr_slip_version} · Valid until ${qrSlip.valid_until}`}
                                  description={qrSlip.qr_token}
                                />
                              )}

                              <Divider />

                              <Heading level={5}>
                                Remote FRT Camera / Sensor Trigger (ENROLL_BIO)
                              </Heading>
                              <HStack gap={2} vAlign="end" wrap="wrap">
                                <Selector
                                  label="Enrollment Desk FRT"
                                  value={cameraDeviceSerial}
                                  options={deskOptions}
                                  onChange={(v) => {
                                    if (v) setCameraDeviceSerial(v);
                                  }}
                                />
                                <Selector
                                  label="Capture Mode"
                                  value={cameraBioType}
                                  options={[
                                    { value: "9", label: "Visible Face (Type 9)" },
                                    { value: "1", label: "Fingerprint (Type 1)" },
                                  ]}
                                  onChange={(v) => {
                                    if (v === "1" || v === "9")
                                      setCameraBioType(v);
                                  }}
                                />
                                <Button
                                  size="sm"
                                  variant="primary"
                                  icon={<CameraIcon width={14} height={14} />}
                                  label="Wake FRT Camera"
                                  onClick={() =>
                                    void handleTriggerEnrollCamera(person.id)
                                  }
                                />
                              </HStack>
                            </VStack>
                          </Card>
                        )}

                        {canEditGatesAndStatus && (
                          <Card padding={3}>
                            <VStack gap={3}>
                              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                                <Heading level={4}>
                                  Permitted Gates &amp; Shift Windows
                                </Heading>
                                <HStack gap={1.5}>
                                  <Button
                                    size="sm"
                                    variant="secondary"
                                    icon={<ClockIcon width={14} height={14} />}
                                    label="Manage Shifts"
                                    onClick={() => setShiftManagerOpen(true)}
                                  />
                                  <Button
                                    size="sm"
                                    variant="primary"
                                    label="Save Gate Matrix"
                                    onClick={() =>
                                      setPendingAction({
                                        kind: "SAVE_GATE_MATRIX",
                                      })
                                    }
                                  />
                                </HStack>
                              </HStack>

                              <Grid columns={{ minWidth: 230 }} gap={2}>
                                {STATION_GATES.map((gate) => {
                                  const entry = drawerGates[gate];
                                  const allowed = Boolean(entry?.is_allowed);
                                  return (
                                    <Card
                                      key={gate}
                                      padding={2}
                                      variant={allowed ? "blue" : "muted"}
                                    >
                                      <VStack gap={1.5}>
                                        <CheckboxInput
                                          label={humanGateLabel(gate)}
                                          value={allowed}
                                          onChange={(checked) =>
                                            setDrawerGates((prev) => ({
                                              ...prev,
                                              [gate]: {
                                                gate_id: gate,
                                                window_code:
                                                  entry?.window_code ?? null,
                                                is_allowed: checked,
                                              },
                                            }))
                                          }
                                        />
                                        {allowed && (
                                          <Selector
                                            label="Shift Window"
                                            isLabelHidden
                                            size="sm"
                                            value={entry?.window_code ?? ""}
                                            options={buildGateShiftOptions(
                                              gate,
                                              windows,
                                              localShifts
                                            )}
                                            onChange={(v) =>
                                              setDrawerGates((prev) => ({
                                                ...prev,
                                                [gate]: {
                                                  gate_id: gate,
                                                  window_code: v || null,
                                                  is_allowed: true,
                                                },
                                              }))
                                            }
                                          />
                                        )}
                                      </VStack>
                                    </Card>
                                  );
                                })}
                              </Grid>

                              {syncPlan && (
                                <Banner
                                  status="info"
                                  collapsible={false}
                                  title="ADMS Device Sync Plan Queued"
                                  description={`Upserted on [${syncPlan.gates_to_upsert_userinfo.map(humanGateLabel).join(", ") || "None"}] · Removed from [${syncPlan.gates_to_delete_userinfo.map(humanGateLabel).join(", ") || "None"}]`}
                                />
                              )}
                            </VStack>
                          </Card>
                        )}
                      </>
                    );
                  })()}

                  {entity.kind === "VISITOR_PASS" && (() => {
                    const vp = entity.data;
                    const zoneMeta = SECURITY_ZONE_META[vp.assigned_zone];
                    return (
                      <>
                        <Card padding={3}>
                          <VStack gap={2}>
                            <HStack gap={2} wrap="wrap">
                              <Badge
                                variant={zoneMeta.badgeVariant}
                                label={zoneMeta.label}
                              />
                              <Badge
                                variant="green"
                                label={vp.id_redaction_status}
                              />
                              <Badge
                                variant="blue"
                                label={VISITOR_STATUS_LABELS[vp.status]}
                              />
                              <Badge
                                variant="neutral"
                                label={
                                  vp.rfid_card_label ?? "No Physical RFID"
                                }
                              />
                            </HStack>

                            <MetadataList columns="multi">
                              <MetadataListItem label="Host Officer / Resident">
                                {vp.printable_pass_summary.host_summary}
                              </MetadataListItem>
                              <MetadataListItem label="Assigned Escort">
                                {vp.printable_pass_summary.escort_summary ??
                                  "Not required"}
                              </MetadataListItem>
                              <MetadataListItem label="Check-In Gate">
                                {humanGateLabel(vp.checked_in_gate_id)}
                              </MetadataListItem>
                              <MetadataListItem label="Purpose">
                                {vp.purpose_of_visit}
                              </MetadataListItem>
                              <MetadataListItem label="Valid Window">
                                {vp.printable_pass_summary.valid_from_ist} →{" "}
                                {vp.printable_pass_summary.valid_until_ist}
                              </MetadataListItem>
                            </MetadataList>
                          </VStack>
                        </Card>

                        <ApprovalLineageCard lineage={vp.approval_lineage} />

                        <div className="afs-printable-pass">
                          <VStack gap={1}>
                            <HStack hAlign="between" vAlign="center">
                              <Text weight="bold">
                                AFS SULUR — VISITOR GATE PASS
                              </Text>
                              <Text type="code" weight="bold">
                                {vp.printable_pass_summary.pass_number}
                              </Text>
                            </HStack>
                            <Text>
                              Visitor:{" "}
                              <strong>
                                {vp.printable_pass_summary.visitor_full_name}
                              </strong>
                            </Text>
                            <Text>
                              Zone: {zoneMeta.label}{" "}
                              {vp.printable_pass_summary.granular_subzones.join(
                                ", "
                              )}
                            </Text>
                            <Text>
                              Host: {vp.printable_pass_summary.host_summary}
                            </Text>
                            {vp.printable_pass_summary.escort_summary && (
                              <Text>
                                Escort:{" "}
                                {vp.printable_pass_summary.escort_summary}
                              </Text>
                            )}
                            <Text>
                              RFID Tag:{" "}
                              {vp.printable_pass_summary.rfid_card_label ??
                                "None"}
                            </Text>
                            <Text>
                              Privacy:{" "}
                              <strong>
                                {vp.printable_pass_summary.id_redaction_status}
                              </strong>{" "}
                              · Approved By:{" "}
                              {vp.printable_pass_summary.approved_by}
                            </Text>
                          </VStack>
                        </div>

                        <HStack gap={2} wrap="wrap">
                          <Button
                            size="sm"
                            variant="secondary"
                            icon={<PrinterIcon width={14} height={14} />}
                            label="Print Visitor Pass"
                            onClick={() => window.print()}
                          />
                          {(vp.status === "CHECKED_IN_ACTIVE" ||
                            vp.status === "OVERSTAY_ALERT") &&
                            canCheckoutVisitor && (
                              <Button
                                size="sm"
                                variant="primary"
                                label="Check Out Visitor & Release RFID"
                                onClick={() =>
                                  void handleCheckoutVisitor(
                                    vp.id,
                                    vp.checked_in_gate_id
                                  )
                                }
                              />
                            )}
                        </HStack>
                      </>
                    );
                  })()}

                  {entity.kind === "VEHICLE" && (() => {
                    const veh = entity.data;
                    return (
                      <>
                        <Card padding={3}>
                          <VStack gap={2}>
                            <HStack hAlign="between" vAlign="center" wrap="wrap">
                              <span className="afs-plate-plaque">
                                {veh.plate_number_normalized}
                              </span>
                              <HStack gap={1.5}>
                                <Badge
                                  variant={tierToBadgeVariant(
                                    veh.compliance_report.alert_tier
                                  )}
                                  label={`${veh.compliance_report.alert_tier} · ${VEHICLE_STATUS_LABELS[veh.status]}`}
                                />
                                <Badge
                                  variant="neutral"
                                  label={PLATE_FORMAT_LABELS[veh.plate_format]}
                                />
                              </HStack>
                            </HStack>

                            <MetadataList columns="multi">
                              <MetadataListItem label="Owner">
                                {veh.owner_rank_or_title
                                  ? `${veh.owner_rank_or_title} `
                                  : ""}
                                {veh.owner_full_name} ({veh.owner_display_pass_code})
                              </MetadataListItem>
                              <MetadataListItem label="Make & Color">
                                {veh.make_model} · {veh.color}
                              </MetadataListItem>
                              <MetadataListItem label="Presence">
                                {veh.presence_state}
                                {veh.last_gate_id
                                  ? ` (${humanGateLabel(veh.last_gate_id)})`
                                  : ""}
                              </MetadataListItem>
                              <MetadataListItem label="Compliance Finding">
                                {veh.compliance_report.primary_reason}
                              </MetadataListItem>
                            </MetadataList>
                          </VStack>
                        </Card>

                        <ApprovalLineageCard lineage={veh.approval_lineage} />

                        <Grid columns={{ minWidth: 150 }} gap={2}>
                          {veh.compliance_report.certificate_statuses.map(
                            (cert) => (
                              <Card
                                key={cert.doc_kind}
                                padding={2}
                                variant={tierToBadgeVariant(cert.tier)}
                              >
                                <VStack gap={1}>
                                  <HStack hAlign="between" vAlign="center">
                                    <Text weight="bold" type="supporting">
                                      {VEHICLE_DOC_LABELS[cert.doc_kind]}
                                    </Text>
                                    <Badge
                                      variant={tierToBadgeVariant(cert.tier)}
                                      label={cert.tier}
                                    />
                                  </HStack>
                                  <Text type="code">
                                    {cert.is_exempt
                                      ? "MILITARY EXEMPT"
                                      : cert.expiry_date ?? "MISSING"}
                                  </Text>
                                </VStack>
                              </Card>
                            )
                          )}
                        </Grid>

                        {canRenewVehicle && (
                          <Card padding={3}>
                            <VStack gap={3}>
                              <Heading level={4}>
                                Renew Vehicle Certificates
                              </Heading>
                              <Grid columns={{ minWidth: 165 }} gap={2}>
                                <DateInput
                                  label="RC Expiry"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewRc)}
                                  onChange={(v) => setRenewRc(v ?? "")}
                                />
                                <DateInput
                                  label="DL Expiry"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewDl)}
                                  onChange={(v) => setRenewDl(v ?? "")}
                                />
                                <DateInput
                                  label="Insurance Expiry"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewIns)}
                                  onChange={(v) => setRenewIns(v ?? "")}
                                />
                                <DateInput
                                  label="PUC Expiry"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewPuc)}
                                  onChange={(v) => setRenewPuc(v ?? "")}
                                />
                                <DateInput
                                  label="Permit Until"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewPermit)}
                                  onChange={(v) => setRenewPermit(v ?? "")}
                                />
                              </Grid>
                              <Button
                                size="sm"
                                variant="primary"
                                label="Approve & Renew Certificates"
                                onClick={() =>
                                  setPendingAction({
                                    kind: "RENEW_VEHICLE_DOCS",
                                  })
                                }
                              />
                            </VStack>
                          </Card>
                        )}

                        {canEditGatesAndStatus && (
                          <HStack gap={2} vAlign="end" wrap="wrap">
                            <TextInput
                              label="Blacklist / Reinstate Reason"
                              value={blacklistReason}
                              onChange={setBlacklistReason}
                              width="100%"
                            />
                            <Button
                              size="sm"
                              variant={
                                veh.is_blacklisted ? "primary" : "destructive"
                              }
                              label={
                                veh.is_blacklisted
                                  ? "Clear Blacklist & Reinstate"
                                  : "Blacklist Vehicle"
                              }
                              onClick={() =>
                                setPendingAction({ kind: "TOGGLE_BLACKLIST" })
                              }
                            />
                          </HStack>
                        )}
                      </>
                    );
                  })()}
                </VStack>
              </LayoutContent>
            }
            footer={
              <LayoutFooter hasDivider>
                <HStack hAlign="end" width="100%">
                  <Button
                    variant="secondary"
                    label="Close Inspector"
                    onClick={onClose}
                  />
                </HStack>
              </LayoutFooter>
            }
          />
        )}
      </Drawer>

      <BiometricApproverModal
        isOpen={pendingAction !== null}
        actionLabel={
          pendingAction?.kind === "RENEW_IDENTITY"
            ? `Renew Pass (${entity?.kind === "IDENTITY" ? entity.data.display_pass_code : ""})`
            : pendingAction?.kind === "SAVE_GATE_MATRIX"
              ? `Update Gate Matrix (${entity?.kind === "IDENTITY" ? entity.data.display_pass_code : ""})`
              : pendingAction?.kind === "ROTATE_QR"
                ? `Rotate QR Sticky-Slip`
                : pendingAction?.kind === "RENEW_VEHICLE_DOCS"
                  ? `Renew Vehicle Certificates`
                  : pendingAction?.kind === "TOGGLE_BLACKLIST"
                    ? `Toggle Vehicle Blacklist`
                    : `Change Pass Status`
        }
        expectedAction="PASS_APPROVAL"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setPendingAction(null)}
      />

      <ShiftManagerDialog
        isOpen={shiftManagerOpen}
        onClose={() => setShiftManagerOpen(false)}
        me={me}
        token={token}
        serverWindows={windows}
        onShiftsUpdated={(updatedShifts) => setLocalShifts(updatedShifts)}
        onServerWindowsChanged={onWindowsChanged}
      />
    </>
  );
}
