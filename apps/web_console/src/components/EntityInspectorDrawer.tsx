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
import {
  Layout,
  LayoutContent,
  LayoutFooter,
  LayoutHeader,
} from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  apiRequestBlob,
  downloadPersonGateLogs,
  fetchAuthorizedImageDataUrl,
  formatIstTimestamp,
  formatValidityWindow24h,
} from "../api/client";
import { Time24Input } from "./Time24Input";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type ComplianceAlertTier,
  type DeviceResponse,
  type FormAttachmentSummaryResponse,
  type GateAccessWindowResponse,
  type GatePermissionInput,
  type GatePermissionsSyncPlanResponse,
  type GateTransactionResponse,
  type IdentityDetailResponse,
  type IdentityStatus,
  type IdentityUpdateRequest,
  type LinkSpouseRequest,
  type OperatorMeResponse,
  type QrStickySlipResponse,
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
  toIsoTimeString,
  VEHICLE_CATEGORY_LABELS,
  VEHICLE_DOC_LABELS,
  VEHICLE_STATUS_LABELS,
  VISITOR_STATUS_LABELS,
} from "../utils/humanLabels";
import { computeMinVehiclePermitDate } from "../utils/vehicleValidity";
import { ApprovalLineageCard } from "./ApprovalLineageCard";
import { BiometricApproverModal } from "./BiometricApproverModal";
import { DirectPrintActions } from "./DirectPrintActions";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import {
  renderVehiclePermitToPngBase64,
  renderVisitorPassToPngBase64,
} from "../utils/passCardRenderer";
import {
  CameraIcon,
  ClockIcon,
  DownloadIcon,
  PrinterIcon,
  QrCodeIcon,
} from "./Icons";
import { IdentityProfileEditCard } from "./IdentityProfileEditCard";
import { ShiftManagerDialog } from "./ShiftManagerDialog";
import { StationPassCardModal } from "./StationPassCardModal";
import { SupportingDocsPanel } from "./SupportingDocsPanel";
import { TimedFrtCaptureDialog } from "./TimedFrtCaptureDialog";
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

const INTERNAL_META_KEYS = new Set([
  "local_shift_schedules",
  "deferred_enrollment_frt",
  "excel_bulk_imported",
  "excel_import_form_key",
]);

function formatCustomMetaValue(val: unknown): string {
  if (val === null || val === undefined) return "—";
  if (typeof val === "boolean") return val ? "Yes" : "No";
  if (typeof val === "object" && !Array.isArray(val)) {
    const obj = val as Record<string, unknown>;
    if (typeof obj.filename === "string") {
      return `Encrypted Attachment: ${obj.filename}`;
    }
    return JSON.stringify(obj);
  }
  return String(val);
}

interface CustomMetadataSectionProps {
  formTemplateKey?: string | null;
  customMetadata?: Record<string, unknown> | null;
  attachments: FormAttachmentSummaryResponse[];
  onDownloadAttachment: (att: FormAttachmentSummaryResponse) => void;
}

function EntityCustomMetadataSection({
  formTemplateKey,
  customMetadata,
  attachments,
  onDownloadAttachment,
}: CustomMetadataSectionProps) {
  const entries = Object.entries(customMetadata ?? {}).filter(
    ([k, v]) =>
      !INTERNAL_META_KEYS.has(k) &&
      v !== null &&
      v !== undefined &&
      String(v).trim() !== ""
  );
  if (!formTemplateKey && entries.length === 0 && attachments.length === 0) {
    return null;
  }
  return (
    <Card padding={3}>
      <VStack gap={2}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={1.5}>
          <Heading level={4}>Configured Form Fields &amp; Encrypted Media</Heading>
          {formTemplateKey && (
            <Badge label={`Form: ${formTemplateKey}`} variant="neutral" />
          )}
        </HStack>
        {entries.length > 0 && (
          <MetadataList columns="multi">
            {entries.map(([key, val]) => (
              <MetadataListItem key={key} label={key}>
                {formatCustomMetaValue(val)}
              </MetadataListItem>
            ))}
          </MetadataList>
        )}
        {attachments.length > 0 && (
          <VStack gap={1.5}>
            <Text type="supporting" weight="semibold">
              AES-256-GCM Encrypted Form Attachments ({attachments.length})
            </Text>
            {attachments.map((att) => (
              <HStack
                key={att.id}
                hAlign="between"
                vAlign="center"
                wrap="wrap"
                gap={2}
              >
                <HStack gap={1.5} vAlign="center">
                  <Badge
                    label={
                      att.capture_source === "CAMERA_CAPTURE"
                        ? "Camera Scan"
                        : "File Upload"
                    }
                    variant="blue"
                  />
                  <Text size="sm">
                    {att.field_key}: {att.original_filename} (
                    {Math.max(1, Math.round(att.byte_size / 1024))} KB)
                  </Text>
                </HStack>
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<DownloadIcon width={14} height={14} />}
                  label="Download"
                  onClick={() => onDownloadAttachment(att)}
                />
              </HStack>
            ))}
          </VStack>
        )}
      </VStack>
    </Card>
  );
}

type PendingDrawerBioAction =
  | { kind: "RENEW_IDENTITY" }
  | { kind: "EDIT_IDENTITY_PROFILE"; payload: IdentityUpdateRequest }
  | { kind: "LINK_SPOUSE"; req: LinkSpouseRequest }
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
  const [renewValidFrom, setRenewValidFrom] = useState("");
  const [renewValidFromTime, setRenewValidFromTime] = useState("00:00");
  const [renewValidUntil, setRenewValidUntil] = useState(addDaysIso(365));
  const [renewValidUntilTime, setRenewValidUntilTime] = useState("23:59");
  const [drawerGates, setDrawerGates] = useState<
    Record<string, GatePermissionInput>
  >({});
  const [localShifts, setLocalShifts] = useState<SavedShiftDefinition[]>(() =>
    getAllAvailableLocalShifts()
  );
  const [shiftManagerOpen, setShiftManagerOpen] = useState(false);
  const [frtCaptureOpen, setFrtCaptureOpen] = useState(false);
  const [isEditingProfile, setIsEditingProfile] = useState(false);
  const [passCardOpen, setPassCardOpen] = useState(false);
  const [qrSlip, setQrSlip] = useState<QrStickySlipResponse | null>(null);
  const [syncPlan, setSyncPlan] =
    useState<GatePermissionsSyncPlanResponse | null>(null);

  const [renewRc, setRenewRc] = useState("");
  const [renewDl, setRenewDl] = useState("");
  const [renewIns, setRenewIns] = useState("");
  const [renewPuc, setRenewPuc] = useState("");
  const [renewPermit, setRenewPermit] = useState("");
  const [renewPermitManual, setRenewPermitManual] = useState(false);
  const [renewPermitFromTime, setRenewPermitFromTime] = useState("00:00");
  const [renewPermitUntilTime, setRenewPermitUntilTime] = useState("23:59");
  const [blacklistReason, setBlacklistReason] = useState(
    "Security compliance hold / Sentry verification"
  );

  const [pendingAction, setPendingAction] =
    useState<PendingDrawerBioAction | null>(null);
  const [formAttachments, setFormAttachments] = useState<
    FormAttachmentSummaryResponse[]
  >([]);
  const [movementLogs, setMovementLogs] = useState<GateTransactionResponse[]>([]);
  const [logsLoading, setLogsLoading] = useState(false);
  const [logsExporting, setLogsExporting] = useState(false);
  const [profilePhotoUrl, setProfilePhotoUrl] = useState<string | null>(null);
  const [visitorPhotoUrl, setVisitorPhotoUrl] = useState<string | null>(null);
  const [showVehiclePermitPrint, setShowVehiclePermitPrint] = useState(false);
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
    setIsEditingProfile(false);
    setPassCardOpen(false);
    setFormAttachments([]);
    setMovementLogs([]);
    setLogsLoading(false);
    setProfilePhotoUrl(null);
    setVisitorPhotoUrl(null);
    setShowVehiclePermitPrint(false);
    setLocalShifts(getAllAvailableLocalShifts());
    if (!entity) {
      return;
    }
    let active = true;
    apiRequest<FormAttachmentSummaryResponse[]>(
      `/api/v1/forms/attachments/entity/${entity.data.id}`,
      { token }
    )
      .then((rows) => {
        if (active && Array.isArray(rows)) {
          setFormAttachments(rows);
        }
      })
      .catch(() => {
        // Ignore if endpoint is unmocked or entity has no attachments
      });
    if (entity.kind === "IDENTITY") {
      if (entity.data.has_profile_photo !== false) {
        void fetchAuthorizedImageDataUrl(
          `/api/v1/biometrics/identities/${entity.data.id}/photo`,
          token
        ).then((url) => {
          if (active && url) setProfilePhotoUrl(url);
        });
      }
      setDrawerGates(
        hydratePermSelectionsFromIdentity(
          entity.data.gate_permissions,
          entity.data.custom_metadata
        )
      );
      setRenewValidFrom(entity.data.valid_from);
      setRenewValidFromTime(entity.data.valid_from_time ?? "00:00");
      setRenewValidUntil(addDaysIso(365));
      setRenewValidUntilTime(entity.data.valid_until_time ?? "23:59");
      setLogsLoading(true);
      apiRequest<GateTransactionResponse[]>("/api/v1/audit/transactions", {
        token,
        params: { identity_id: entity.data.id, limit: 60 },
      })
        .then((logs) => {
          if (active && Array.isArray(logs)) setMovementLogs(logs);
        })
        .catch(() => {})
        .finally(() => {
          if (active) setLogsLoading(false);
        });
    } else if (entity.kind === "VISITOR_PASS") {
      if (entity.data.has_visitor_photo) {
        void fetchAuthorizedImageDataUrl(
          `/api/v1/visitors/passes/${entity.data.id}/photo`,
          token
        ).then((url) => {
          if (active && url) setVisitorPhotoUrl(url);
        });
      }
      setLogsLoading(true);
      apiRequest<GateTransactionResponse[]>("/api/v1/audit/transactions", {
        token,
        params: { service_no: entity.data.pass_number, limit: 60 },
      })
        .then((logs) => {
          if (active && Array.isArray(logs)) setMovementLogs(logs);
        })
        .catch(() => {})
        .finally(() => {
          if (active) setLogsLoading(false);
        });
    } else if (entity.kind === "VEHICLE") {
      setRenewRc("");
      setRenewDl("");
      setRenewIns("");
      setRenewPuc("");
      setRenewPermit("");
      setRenewPermitManual(false);
      setRenewPermitFromTime(entity.data.permit_valid_from_time ?? "00:00");
      setRenewPermitUntilTime(entity.data.permit_valid_until_time ?? "23:59");
    }
    return () => {
      active = false;
    };
  }, [devices, entity, token]);

  async function handleDownloadFormAttachment(att: FormAttachmentSummaryResponse) {
    setErrorMsg(null);
    try {
      const blob = await apiRequestBlob(`/api/v1/forms/attachments/${att.id}/content`, {
        token,
      });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = att.original_filename;
      document.body.appendChild(link);
      link.click();
      link.remove();
      URL.revokeObjectURL(url);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to decrypt attachment"));
    }
  }

  async function handleExportMovementLogs(
    format: "pdf" | "xlsx" | "csv",
    params: { identity_id?: string; service_no?: string }
  ) {
    setLogsExporting(true);
    setErrorMsg(null);
    try {
      await downloadPersonGateLogs(format, params, token);
      setStatusMsg(`Exported movement logs (.${format.toUpperCase()}).`);
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, `Failed to export .${format.toUpperCase()} logs`)
      );
    } finally {
      setLogsExporting(false);
    }
  }

  function renderMovementLogsSection(exportParams: {
    identity_id?: string;
    service_no?: string;
  }) {
    return (
      <Card padding={3}>
        <VStack gap={2}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <Heading level={4}>
              Movement &amp; Gate Log History ({movementLogs.length})
            </Heading>
            <HStack gap={1} wrap="wrap">
              <Button
                size="sm"
                variant="secondary"
                icon={<DownloadIcon width={13} height={13} />}
                label="Export PDF"
                isLoading={logsExporting}
                onClick={() => void handleExportMovementLogs("pdf", exportParams)}
              />
              <Button
                size="sm"
                variant="secondary"
                icon={<DownloadIcon width={13} height={13} />}
                label="Export Excel (.xlsx)"
                isLoading={logsExporting}
                onClick={() => void handleExportMovementLogs("xlsx", exportParams)}
              />
              <Button
                size="sm"
                variant="ghost"
                label="CSV"
                isLoading={logsExporting}
                onClick={() => void handleExportMovementLogs("csv", exportParams)}
              />
            </HStack>
          </HStack>
          {logsLoading ? (
            <Text size="sm" color="secondary">
              Loading gate transactions...
            </Text>
          ) : movementLogs.length === 0 ? (
            <Text size="sm" color="secondary">
              No gate punch or pass-desk transactions recorded yet.
            </Text>
          ) : (
            <VStack gap={1}>
              {movementLogs.slice(0, 20).map((tx) => (
                <Card key={tx.id} padding={2} variant="muted">
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={1.5}>
                    <VStack gap={0.5}>
                      <HStack gap={1} vAlign="center" wrap="wrap">
                        <Badge
                          variant={
                            tx.decision.startsWith("ACCEPTED")
                              ? "green"
                              : tx.decision === "DUPLICATE_IGNORED"
                                ? "yellow"
                                : "red"
                          }
                          label={tx.decision}
                        />
                        <Text weight="semibold">
                          {humanGateLabel(tx.gate_id)} · {tx.device_display_name}
                        </Text>
                      </HStack>
                      <Text type="code" size="sm" color="secondary">
                        {formatIstTimestamp(tx.event_time)} · {tx.verify_method}
                      </Text>
                    </VStack>
                    <HStack gap={1} wrap="wrap">
                      {tx.resulting_presence && (
                        <Badge
                          label={tx.resulting_presence}
                          variant={
                            tx.resulting_presence === "INSIDE" ? "blue" : "neutral"
                          }
                        />
                      )}
                      {tx.manual_action_by && (
                        <Badge label={tx.manual_action_by} variant="yellow" />
                      )}
                    </HStack>
                  </HStack>
                </Card>
              ))}
            </VStack>
          )}
        </VStack>
      </Card>
    );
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
            body: {
              valid_from: renewValidFrom || undefined,
              valid_from_time: renewValidFromTime || "00:00",
              valid_until: renewValidUntil,
              valid_until_time: renewValidUntilTime || "23:59",
            },
          }
        );
        setStatusMsg(
          `Renewed ${updated.display_pass_code} until ${updated.valid_until} ${updated.valid_until_time ?? "23:59"}`
        );
        onEntityUpdated({ kind: "IDENTITY", data: updated });
      } else if (pendingAction.kind === "EDIT_IDENTITY_PROFILE") {
        const updated = await apiRequest<IdentityDetailResponse>(
          `/api/v1/identities/${entity.data.id}`,
          {
            method: "PATCH",
            token,
            approverTicket: ticket,
            body: pendingAction.payload,
          }
        );
        setIsEditingProfile(false);
        setStatusMsg(
          `Updated details for ${updated.display_pass_code} (${updated.full_name}) and synced changes.`
        );
        onEntityUpdated({ kind: "IDENTITY", data: updated });
      } else if (pendingAction.kind === "LINK_SPOUSE") {
        const updated = await apiRequest<IdentityDetailResponse>(
          `/api/v1/identities/${entity.data.id}/link-spouse`,
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: pendingAction.req,
          }
        );
        setIsEditingProfile(false);
        setStatusMsg(
          `Created symmetric Government-Employed Spouse link for ${updated.display_pass_code}.`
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
        if (renewPermitFromTime) patchBody.permit_valid_from_time = renewPermitFromTime;
        if (renewPermitUntilTime) patchBody.permit_valid_until_time = renewPermitUntilTime;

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
      >
        {entity && (
          <Layout
            header={
              <LayoutHeader hasDivider>
                <DrawerHeader
                  hasDivider={false}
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
              </LayoutHeader>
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
                              {profilePhotoUrl && (
                                <img
                                  src={profilePhotoUrl}
                                  alt={`${person.full_name} Pass Photo`}
                                  style={{
                                    width: 64,
                                    height: 76,
                                    objectFit: "cover",
                                    borderRadius: 6,
                                    border: "1px solid var(--color-border-subtle)",
                                  }}
                                />
                              )}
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
                                label={`Valid: ${formatValidityWindow24h(
                                  person.valid_from,
                                  person.valid_from_time,
                                  person.valid_until,
                                  person.valid_until_time
                                )} (${validity.text})`}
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
                                {RESIDENCY_LABELS[person.residency_type] ??
                                  person.residency_type}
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

                            {canModifyPasses && (
                              <HStack gap={2} wrap="wrap">
                                <Button
                                  size="sm"
                                  variant={isEditingProfile ? "primary" : "secondary"}
                                  label={
                                    isEditingProfile
                                      ? "Hide Profile Editor"
                                      : "Edit Person Details"
                                  }
                                  onClick={() =>
                                    setIsEditingProfile((prev) => !prev)
                                  }
                                />
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  icon={<PrinterIcon width={14} height={14} />}
                                  label="Print Pass & QR Card"
                                  onClick={() => setPassCardOpen(true)}
                                />
                              </HStack>
                            )}
                          </VStack>
                        </Card>

                        {isEditingProfile && canModifyPasses && (
                          <IdentityProfileEditCard
                            person={person}
                            token={token}
                            onCancel={() => setIsEditingProfile(false)}
                            onRequestSave={(payload) =>
                              setPendingAction({
                                kind: "EDIT_IDENTITY_PROFILE",
                                payload,
                              })
                            }
                            onRequestSpouseLink={(req) =>
                              setPendingAction({ kind: "LINK_SPOUSE", req })
                            }
                          />
                        )}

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
                                  label="Valid From"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewValidFrom)}
                                  onChange={(val) => {
                                    if (val) setRenewValidFrom(val);
                                  }}
                                />
                                <Time24Input
                                  label="From Time (24H)"
                                  value={toIsoTimeString(renewValidFromTime, "00:00")}
                                  onChange={(val) =>
                                    setRenewValidFromTime(val ?? "00:00")
                                  }
                                />
                                <DateInput
                                  label="Extend Validity Until"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewValidUntil)}
                                  onChange={(val) => {
                                    if (val) setRenewValidUntil(val);
                                  }}
                                />
                                <Time24Input
                                  label="Until Time (24H)"
                                  value={toIsoTimeString(renewValidUntilTime, "23:59")}
                                  onChange={(val) =>
                                    setRenewValidUntilTime(val ?? "23:59")
                                  }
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
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  icon={<PrinterIcon width={14} height={14} />}
                                  label="Open Printable Pass Card"
                                  onClick={() => setPassCardOpen(true)}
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

                              {person.device_pin !== null ? (
                                <>
                                  <Heading level={5}>
                                    Timed FRT Biometrics (Face &amp; Finger Re-Registration)
                                  </Heading>
                                  <HStack gap={2} vAlign="center" wrap="wrap">
                                    <Text type="supporting" color="secondary">
                                      Launch the 60-second FRT capture window to register, clean/wipe, or re-register Face &amp; Fingerprint templates.
                                    </Text>
                                    <Button
                                      size="sm"
                                      variant="primary"
                                      icon={<CameraIcon width={14} height={14} />}
                                      label="Manage / Re-Register FRT Biometrics"
                                      onClick={() => setFrtCaptureOpen(true)}
                                    />
                                  </HStack>
                                </>
                              ) : (
                                <>
                                  <Heading level={5}>
                                    Registry-Only Record (No FRT PIN)
                                  </Heading>
                                  <Text type="supporting" color="secondary">
                                    This Org Anchor / dormant profile has no eSSL FRT PIN allocated, so no terminal biometrics or gate sync are needed.
                                  </Text>
                                </>
                              )}
                            </VStack>
                          </Card>
                        )}

                        <SupportingDocsPanel
                          token={token}
                          identityId={person.id}
                          canDelete={canEditGatesAndStatus}
                        />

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
                                            placement="below"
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

                        <EntityCustomMetadataSection
                          formTemplateKey={person.form_template_key}
                          customMetadata={person.custom_metadata}
                          attachments={formAttachments}
                          onDownloadAttachment={(att) =>
                            void handleDownloadFormAttachment(att)
                          }
                        />

                        {renderMovementLogsSection({
                          identity_id: person.id,
                          service_no: person.display_pass_code,
                        })}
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
                              {vp.is_still_not_out && (
                                <Badge variant="red" label="Still Not Out" />
                              )}
                              {vp.biometric_verified_in && (
                                <Badge variant="green" label="Bio Verified IN" />
                              )}
                              {vp.device_pin && (
                                <Badge
                                  variant="neutral"
                                  label={`PIN #${vp.device_pin}`}
                                />
                              )}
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
                              <MetadataListItem label="Valid Window (24H)">
                                {formatIstTimestamp(
                                  vp.printable_pass_summary.valid_from_ist
                                )}{" "}
                                →{" "}
                                {formatIstTimestamp(
                                  vp.printable_pass_summary.valid_until_ist
                                )}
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
                            {visitorPhotoUrl && (
                              <img
                                src={visitorPhotoUrl}
                                alt={`${vp.visitor_full_name} Photo`}
                                style={{
                                  width: 72,
                                  height: 84,
                                  objectFit: "cover",
                                  borderRadius: 6,
                                  border: "1px solid var(--color-border-subtle)",
                                }}
                              />
                            )}
                            <Text>
                              Visitor:{" "}
                              <strong>
                                {vp.printable_pass_summary.visitor_full_name}
                              </strong>
                              {vp.visitor_gender ? ` (${vp.visitor_gender})` : ""}
                            </Text>
                            <Text>
                              Zone: {zoneMeta.label}{" "}
                              {vp.printable_pass_summary.granular_subzones.join(
                                ", "
                              )}
                            </Text>
                            {(vp.visit_kind || vp.place_of_visit) && (
                              <Text>
                                Visit: {vp.visit_kind ?? "CASUAL"}
                                {vp.place_of_visit ? ` · Place: ${vp.place_of_visit}` : ""}
                              </Text>
                            )}
                            {(vp.valid_from_time || vp.valid_until_time) && (
                              <Text>
                                Time Window (24H):{" "}
                                {`${vp.valid_from_time ?? "08:00"} – ${vp.valid_until_time ?? "18:00"} IST`}
                              </Text>
                            )}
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

                        <EntityCustomMetadataSection
                          formTemplateKey={vp.form_template_key}
                          customMetadata={vp.custom_metadata}
                          attachments={formAttachments}
                          onDownloadAttachment={(att) =>
                            void handleDownloadFormAttachment(att)
                          }
                        />

                        {renderMovementLogsSection({
                          service_no: vp.pass_number,
                        })}

                        <HStack gap={2} wrap="wrap" vAlign="center">
                          <DirectPrintActions
                            token={token}
                            jobTitle={`VisitorPass-${vp.pass_number}`}
                            browserPrintLabel="Print Visitor Pass"
                            renderPngBase64={async () =>
                              await renderVisitorPassToPngBase64({
                                pass: vp,
                                photoDataUrl: visitorPhotoUrl,
                                zoneLabel:
                                  SECURITY_ZONE_META[
                                    vp.printable_pass_summary.assigned_zone
                                  ].label,
                                validFromText: formatIstTimestamp(
                                  vp.printable_pass_summary.valid_from_ist
                                ),
                                validUntilText: formatIstTimestamp(
                                  vp.printable_pass_summary.valid_until_ist
                                ),
                              })
                            }
                          />
                          {(vp.status === "CHECKED_IN_ACTIVE" ||
                            vp.status === "OVERSTAY_ALERT" ||
                            Boolean(vp.is_still_not_out)) &&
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
                              <MetadataListItem label="Permit Window (24H)">
                                {formatValidityWindow24h(
                                  veh.permit_valid_from,
                                  veh.permit_valid_from_time,
                                  veh.permit_valid_until,
                                  veh.permit_valid_until_time
                                )}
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

                        <EntityCustomMetadataSection
                          formTemplateKey={veh.form_template_key}
                          customMetadata={veh.custom_metadata}
                          attachments={formAttachments}
                          onDownloadAttachment={(att) =>
                            void handleDownloadFormAttachment(att)
                          }
                        />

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
                                  onChange={(v) => {
                                    const next = v ?? "";
                                    setRenewRc(next);
                                    if (!renewPermitManual) {
                                      const min = computeMinVehiclePermitDate({
                                        rcExpiry: next || veh.rc_expiry,
                                        dlExpiry: renewDl || veh.dl_expiry,
                                        insuranceExpiry:
                                          renewIns || veh.insurance_expiry,
                                        pucExpiry: renewPuc || veh.puc_expiry,
                                        exemptInsurance:
                                          veh.exempt_documents.includes("INSURANCE"),
                                        exemptPuc:
                                          veh.exempt_documents.includes("PUC"),
                                      });
                                      if (min.sourceLabel) setRenewPermit(min.date);
                                    }
                                  }}
                                />
                                <DateInput
                                  label="DL Expiry"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewDl)}
                                  onChange={(v) => {
                                    const next = v ?? "";
                                    setRenewDl(next);
                                    if (!renewPermitManual) {
                                      const min = computeMinVehiclePermitDate({
                                        rcExpiry: renewRc || veh.rc_expiry,
                                        dlExpiry: next || veh.dl_expiry,
                                        insuranceExpiry:
                                          renewIns || veh.insurance_expiry,
                                        pucExpiry: renewPuc || veh.puc_expiry,
                                        exemptInsurance:
                                          veh.exempt_documents.includes("INSURANCE"),
                                        exemptPuc:
                                          veh.exempt_documents.includes("PUC"),
                                      });
                                      if (min.sourceLabel) setRenewPermit(min.date);
                                    }
                                  }}
                                />
                                <DateInput
                                  label="Insurance Expiry"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewIns)}
                                  onChange={(v) => {
                                    const next = v ?? "";
                                    setRenewIns(next);
                                    if (!renewPermitManual) {
                                      const min = computeMinVehiclePermitDate({
                                        rcExpiry: renewRc || veh.rc_expiry,
                                        dlExpiry: renewDl || veh.dl_expiry,
                                        insuranceExpiry:
                                          next || veh.insurance_expiry,
                                        pucExpiry: renewPuc || veh.puc_expiry,
                                        exemptInsurance:
                                          veh.exempt_documents.includes("INSURANCE"),
                                        exemptPuc:
                                          veh.exempt_documents.includes("PUC"),
                                      });
                                      if (min.sourceLabel) setRenewPermit(min.date);
                                    }
                                  }}
                                />
                                <DateInput
                                  label="PUC Expiry"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewPuc)}
                                  onChange={(v) => {
                                    const next = v ?? "";
                                    setRenewPuc(next);
                                    if (!renewPermitManual) {
                                      const min = computeMinVehiclePermitDate({
                                        rcExpiry: renewRc || veh.rc_expiry,
                                        dlExpiry: renewDl || veh.dl_expiry,
                                        insuranceExpiry:
                                          renewIns || veh.insurance_expiry,
                                        pucExpiry: next || veh.puc_expiry,
                                        exemptInsurance:
                                          veh.exempt_documents.includes("INSURANCE"),
                                        exemptPuc:
                                          veh.exempt_documents.includes("PUC"),
                                      });
                                      if (min.sourceLabel) setRenewPermit(min.date);
                                    }
                                  }}
                                />
                                <DateInput
                                  label="Permit Until (Auto Min)"
                                  format="system_date"
                                  presentation="native"
                                  value={toIsoDateString(renewPermit)}
                                  onChange={(v) => {
                                    setRenewPermitManual(true);
                                    setRenewPermit(v ?? "");
                                  }}
                                />
                                <Time24Input
                                  label="Permit From Time (24H)"
                                  value={toIsoTimeString(renewPermitFromTime, "00:00")}
                                  onChange={(v) =>
                                    setRenewPermitFromTime(v ?? "00:00")
                                  }
                                />
                                <Time24Input
                                  label="Permit Until Time (24H)"
                                  value={toIsoTimeString(renewPermitUntilTime, "23:59")}
                                  onChange={(v) =>
                                    setRenewPermitUntilTime(v ?? "23:59")
                                  }
                                />
                              </Grid>
                              <HStack gap={2} wrap="wrap">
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
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  icon={<PrinterIcon width={14} height={14} />}
                                  label="Vehicle Permit Print View"
                                  onClick={() =>
                                    setShowVehiclePermitPrint((prev) => !prev)
                                  }
                                />
                              </HStack>
                            </VStack>
                          </Card>
                        )}

                        {showVehiclePermitPrint && (
                          <Card padding={3}>
                            <div className="afs-printable-pass">
                              <VStack gap={1}>
                                <HStack hAlign="between" vAlign="center">
                                  <Text weight="bold">
                                    AIR FORCE STATION SULUR — VEHICLE PERMIT
                                  </Text>
                                  <Text type="code" weight="bold">
                                    {veh.station_permit_no ?? veh.plate_number_normalized}
                                  </Text>
                                </HStack>
                                <Text>
                                  Registration: <strong>{veh.plate_number_normalized}</strong> ({veh.vehicle_category})
                                </Text>
                                <Text>
                                  Owner: {veh.owner_rank_or_title ? `${veh.owner_rank_or_title} ` : ""}
                                  {veh.owner_full_name} ({veh.owner_display_pass_code})
                                </Text>
                                <Text>Make &amp; Color: {veh.make_model} · {veh.color}</Text>
                                <Text>
                                  Permit Window (24H):{" "}
                                  {formatValidityWindow24h(
                                    veh.permit_valid_from,
                                    veh.permit_valid_from_time,
                                    veh.permit_valid_until,
                                    veh.permit_valid_until_time
                                  )}
                                </Text>
                                <Text>
                                  Tier: {veh.compliance_report.alert_tier} · RFID Tag: {veh.rfid_tag_uid ?? "None"}
                                </Text>
                                <HStack hAlign="end">
                                  <DirectPrintActions
                                    token={token}
                                    jobTitle={`VehiclePermit-${veh.plate_number_normalized}`}
                                    browserPrintLabel="Print Vehicle Permit"
                                    renderPngBase64={async () =>
                                      await renderVehiclePermitToPngBase64({
                                        vehicle: veh,
                                        permitWindowText: formatValidityWindow24h(
                                          veh.permit_valid_from,
                                          veh.permit_valid_from_time,
                                          veh.permit_valid_until,
                                          veh.permit_valid_until_time
                                        ),
                                      })
                                    }
                                  />
                                </HStack>
                              </VStack>
                            </div>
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
            : pendingAction?.kind === "EDIT_IDENTITY_PROFILE"
              ? `Save Edited Profile (${entity?.kind === "IDENTITY" ? entity.data.display_pass_code : ""})`
              : pendingAction?.kind === "LINK_SPOUSE"
                ? `Link Mutual Spouse (${entity?.kind === "IDENTITY" ? entity.data.display_pass_code : ""})`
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

      {entity?.kind === "IDENTITY" && (
        <>
          <TimedFrtCaptureDialog
            isOpen={frtCaptureOpen}
            token={token}
            subjectKind="IDENTITY"
            subjectId={entity.data.id}
            subjectLabel={`${entity.data.full_name} (${entity.data.display_pass_code})`}
            subjectPin={entity.data.device_pin}
            devices={devices}
            onClose={() => setFrtCaptureOpen(false)}
            onCredentialsChanged={async () => {
              const refreshed = await apiRequest<IdentityDetailResponse>(
                `/api/v1/identities/${entity.data.id}`,
                { token }
              );
              onEntityUpdated({ kind: "IDENTITY", data: refreshed });
              await onDataChanged();
            }}
          />
          {passCardOpen && (
            <StationPassCardModal
              isOpen={passCardOpen}
              onClose={() => setPassCardOpen(false)}
              token={token}
              identity={entity.data}
              initialQrSlip={qrSlip}
            />
          )}
        </>
      )}
    </>
  );
}
