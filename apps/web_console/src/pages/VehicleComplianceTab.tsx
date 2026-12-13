import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { DateInput } from "@astryxdesign/core/DateInput";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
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
import { TimeInput } from "@astryxdesign/core/TimeInput";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  edgeHardwareRequest,
  fetchEdgeHardwareCapabilities,
  formatIstTimestamp,
  formatValidityWindow24h,
  type EdgeHardwareEndpoint,
} from "../api/client";
import {
  STATION_GATES,
  type AnprGateDecisionResponse,
  type ApproverStampRecord,
  type ComplianceAlertTier,
  type EdgeAnprIngestResponse,
  type FormTemplateResponse,
  type OperatorMeResponse,
  type PlateFormat,
  type VehicleCategory,
  type VehicleDetailResponse,
  type VehicleDocKind,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import {
  DynamicCustomSections,
  SchemaAdaptableField,
} from "../components/DynamicFormFields";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";
import { ExcelTemplateToolbar } from "../components/ExcelTemplateToolbar";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import { RefreshIcon, ShieldIcon, VehicleIcon } from "../components/Icons";
import { IdentityPickerField } from "../components/IdentityPickerField";
import {
  humanGateLabel,
  PLATE_FORMAT_LABELS,
  PUNCH_DECISION_LABELS,
  toIsoDateString,
  toIsoTimeString,
  VEHICLE_CATEGORY_LABELS,
  VEHICLE_DOC_LABELS,
  VEHICLE_STATUS_LABELS,
} from "../utils/humanLabels";
import { computeMinVehiclePermitDate } from "../utils/vehicleValidity";
import {
  collectDefaultCustomValues,
  getBuiltinFieldLabel,
  getBuiltinFieldPlaceholder,
  isBuiltinFieldRequired,
  isBuiltinFieldVisible,
  sanitizeCustomMetadataForSubmit,
  validateSchemaCustomFields,
} from "../utils/formTemplates";

interface VehicleComplianceTabProps {
  me: OperatorMeResponse;
  token: string;
  formTemplates?: FormTemplateResponse[];
  refreshSignal?: number;
  onInspectEntity?: (entity: InspectedEntity) => void;
}

type VehicleWorkspaceView = "REGISTRY" | "ENROLL" | "EDGE_ANPR";

type PendingVehicleBio =
  | { kind: "ENROLL_VEHICLE" }
  | { kind: "RENEW_DOCS"; vehicleId: string; plate: string }
  | { kind: "BLACKLIST_VEHICLE"; vehicle: VehicleDetailResponse };

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

function addDaysIso(days: number): string {
  const d = new Date();
  d.setUTCDate(d.getUTCDate() + days);
  return d.toISOString().slice(0, 10);
}

function tierBadgeVariant(tier: ComplianceAlertTier): "green" | "yellow" | "red" {
  if (tier === "RED") return "red";
  if (tier === "YELLOW") return "yellow";
  return "green";
}

export function VehicleComplianceTab({
  me,
  token,
  formTemplates,
  refreshSignal = 0,
  onInspectEntity,
}: VehicleComplianceTabProps) {
  const [viewMode, setViewMode] = useState<VehicleWorkspaceView>("REGISTRY");
  const [fetchedFormTemplates, setFetchedFormTemplates] = useState<FormTemplateResponse[]>([]);
  const [selectedTemplateKey, setSelectedTemplateKey] = useState<string>("VEHICLE_ENROLLMENT");
  const [customValues, setCustomValues] = useState<Record<string, unknown>>({});

  const [plateSearch, setPlateSearch] = useState("");
  const [tierFilter, setTierFilter] = useState<string>("");
  const [vehicles, setVehicles] = useState<VehicleDetailResponse[]>([]);
  const [loadingList, setLoadingList] = useState(false);

  const [renewTarget, setRenewTarget] = useState<VehicleDetailResponse | null>(null);
  const [renewRcExpiry, setRenewRcExpiry] = useState("");
  const [renewDlExpiry, setRenewDlExpiry] = useState("");
  const [renewInsExpiry, setRenewInsExpiry] = useState("");
  const [renewPucExpiry, setRenewPucExpiry] = useState("");
  const [renewPermitUntil, setRenewPermitUntil] = useState("");
  const [renewPermitManual, setRenewPermitManual] = useState(false);
  const [renewPermitFromTime, setRenewPermitFromTime] = useState("00:00");
  const [renewPermitUntilTime, setRenewPermitUntilTime] = useState("23:59");
  const [blacklistReason, setBlacklistReason] = useState(
    "Security compliance halt"
  );

  const [ownerIdentityId, setOwnerIdentityId] = useState("");
  const [plateNumber, setPlateNumber] = useState("");
  const [plateFormat, setPlateFormat] = useState<PlateFormat>("CIVILIAN_HSRP");
  const [vehicleCategory, setVehicleCategory] =
    useState<VehicleCategory>("FOUR_WHEELER");
  const [makeModel, setMakeModel] = useState("");
  const [color, setColor] = useState("");
  const [rfidTagUid, setRfidTagUid] = useState("");
  const [rcNumber, setRcNumber] = useState("");
  const [rcExpiry, setRcExpiry] = useState(() => addDaysIso(365));
  const [dlNumber, setDlNumber] = useState("");
  const [dlHolderName, setDlHolderName] = useState("");
  const [dlExpiry, setDlExpiry] = useState(() => addDaysIso(365));
  const [insPolicyNo, setInsPolicyNo] = useState("");
  const [insProvider, setInsProvider] = useState("");
  const [insExpiry, setInsExpiry] = useState(() => addDaysIso(365));
  const [pucNumber, setPucNumber] = useState("");
  const [pucExpiry, setPucExpiry] = useState(() => addDaysIso(180));
  const [exemptPuc, setExemptPuc] = useState(false);
  const [exemptInsurance, setExemptInsurance] = useState(false);
  const [permitFrom, setPermitFrom] = useState(() => todayIso());
  const [permitFromTime, setPermitFromTime] = useState("00:00");
  const [permitUntil, setPermitUntil] = useState(() => addDaysIso(180));
  const [permitUntilTime, setPermitUntilTime] = useState("23:59");
  const [permitUntilManual, setPermitUntilManual] = useState(false);

  const [anprPlateText, setAnprPlateText] = useState("");
  const [anprGateId, setAnprGateId] = useState("G2_MAIN");
  const [anprDecision, setAnprDecision] =
    useState<AnprGateDecisionResponse | null>(null);
  const [anprBusy, setAnprBusy] = useState(false);
  const [edgeHw, setEdgeHw] = useState<EdgeHardwareEndpoint | null>(null);

  const [bioAction, setBioAction] = useState<PendingVehicleBio | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [warningMsg, setWarningMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadVehicles = useCallback(async () => {
    setLoadingList(true);
    try {
      const [list, hw] = await Promise.all([
        apiRequest<VehicleDetailResponse[]>("/api/v1/vehicles", {
          token,
          params: {
            plate_number: plateSearch.trim() || undefined,
            alert_tier: tierFilter || undefined,
            limit: 100,
          },
        }),
        fetchEdgeHardwareCapabilities(token),
      ]);
      setVehicles(list);
      setEdgeHw(hw);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load vehicle registry"));
    } finally {
      setLoadingList(false);
    }
  }, [token, plateSearch, tierFilter]);

  const effectiveTemplates = useMemo(
    () => (formTemplates !== undefined ? formTemplates : fetchedFormTemplates),
    [formTemplates, fetchedFormTemplates]
  );

  const vehicleTemplates = useMemo(
    () =>
      effectiveTemplates.filter(
        (t) => t.is_active && t.base_target === "VEHICLE_ENROLLMENT"
      ),
    [effectiveTemplates]
  );

  const activeVehicleTemplate = useMemo<FormTemplateResponse | null>(() => {
    if (vehicleTemplates.length === 0) return null;
    return (
      vehicleTemplates.find((t) => t.template_key === selectedTemplateKey) ??
      vehicleTemplates[0] ??
      null
    );
  }, [vehicleTemplates, selectedTemplateKey]);

  const activeSchema = activeVehicleTemplate?.schema_payload ?? null;

  const computedMinPermit = useMemo(
    () =>
      computeMinVehiclePermitDate({
        rcExpiry,
        dlExpiry,
        insuranceExpiry: insExpiry,
        pucExpiry,
        exemptInsurance:
          vehicleCategory === "MILITARY_SERVICE_VEHICLE" && exemptInsurance,
        exemptPuc: vehicleCategory === "MILITARY_SERVICE_VEHICLE" && exemptPuc,
        fallbackBaseDate: permitFrom,
      }),
    [
      rcExpiry,
      dlExpiry,
      insExpiry,
      pucExpiry,
      exemptInsurance,
      exemptPuc,
      vehicleCategory,
      permitFrom,
    ]
  );

  useEffect(() => {
    if (!permitUntilManual) {
      setPermitUntil(computedMinPermit.date);
    }
  }, [computedMinPermit.date, permitUntilManual]);

  useEffect(() => {
    void loadVehicles();
  }, [loadVehicles, refreshSignal]);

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

  function handleRequestEnrollVehicle() {
    setErrorMsg(null);
    if (!ownerIdentityId.trim() || !plateNumber.trim()) {
      setErrorMsg("Owner / Sponsor Identity UUID and Registration Plate Number are required.");
      return;
    }
    const textChecks: { key: string; val: string; fallbackReq?: boolean }[] = [
      { key: "make_model", val: makeModel, fallbackReq: true },
      { key: "color", val: color, fallbackReq: true },
      { key: "rfid_tag_uid", val: rfidTagUid },
      { key: "rc_number", val: rcNumber },
      { key: "dl_number", val: dlNumber },
      { key: "dl_holder_name", val: dlHolderName },
      { key: "insurance_policy_no", val: insPolicyNo },
      { key: "insurance_provider", val: insProvider },
      { key: "puc_number", val: pucNumber },
    ];
    for (const chk of textChecks) {
      if (
        isBuiltinFieldRequired(activeSchema, chk.key, chk.fallbackReq ?? false) &&
        !chk.val.trim()
      ) {
        setErrorMsg(
          `Form field "${getBuiltinFieldLabel(activeSchema, chk.key, chk.key)}" is mandatory.`
        );
        return;
      }
    }
    const customErr = validateSchemaCustomFields(activeSchema, customValues);
    if (customErr) {
      setErrorMsg(customErr);
      return;
    }
    setBioAction({ kind: "ENROLL_VEHICLE" });
  }

  function openRenewEditor(v: VehicleDetailResponse) {
    setRenewTarget(v);
    setRenewRcExpiry(v.rc_expiry ?? "");
    setRenewDlExpiry(v.dl_expiry ?? "");
    setRenewInsExpiry(v.insurance_expiry ?? "");
    setRenewPucExpiry(v.puc_expiry ?? "");
    setRenewPermitUntil(v.permit_valid_until);
    setRenewPermitManual(false);
    setRenewPermitFromTime(v.permit_valid_from_time ?? "00:00");
    setRenewPermitUntilTime(v.permit_valid_until_time ?? "23:59");
  }

  function handleCategoryChange(cat: VehicleCategory) {
    setVehicleCategory(cat);
    if (cat === "MILITARY_SERVICE_VEHICLE") {
      setPlateFormat("MILITARY_BROAD_ARROW");
      setExemptPuc(true);
      setExemptInsurance(true);
    } else {
      setExemptPuc(false);
      setExemptInsurance(false);
    }
  }

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!bioAction) return;
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      if (bioAction.kind === "ENROLL_VEHICLE") {
        const exemptDocs: VehicleDocKind[] = [];
        if (vehicleCategory === "MILITARY_SERVICE_VEHICLE") {
          if (exemptPuc) exemptDocs.push("PUC");
          if (exemptInsurance) exemptDocs.push("INSURANCE");
        }
        const cleanedCustom = sanitizeCustomMetadataForSubmit(activeSchema, customValues);
        const created = await apiRequest<VehicleDetailResponse>("/api/v1/vehicles", {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            owner_identity_id: ownerIdentityId.trim(),
            plate_number: plateNumber.trim(),
            plate_format: plateFormat,
            vehicle_category: vehicleCategory,
            make_model: makeModel.trim() || "Unspecified",
            color: color.trim() || "Unspecified",
            rfid_tag_uid: rfidTagUid.trim() || null,
            rc_number: rcNumber.trim() || null,
            rc_expiry: isBuiltinFieldVisible(activeSchema, "rc_expiry", true)
              ? rcExpiry || null
              : null,
            dl_number: dlNumber.trim() || null,
            dl_holder_name: dlHolderName.trim() || null,
            dl_expiry: isBuiltinFieldVisible(activeSchema, "dl_expiry", true)
              ? dlExpiry || null
              : null,
            insurance_policy_no: insPolicyNo.trim() || null,
            insurance_provider: insProvider.trim() || null,
            insurance_expiry: isBuiltinFieldVisible(
              activeSchema,
              "insurance_expiry",
              true
            )
              ? insExpiry || null
              : null,
            puc_number: pucNumber.trim() || null,
            puc_expiry: isBuiltinFieldVisible(activeSchema, "puc_expiry", true)
              ? pucExpiry || null
              : null,
            exempt_documents:
              vehicleCategory === "MILITARY_SERVICE_VEHICLE" ? exemptDocs : [],
            permit_valid_from: permitFrom,
            permit_valid_from_time: permitFromTime || "00:00",
            permit_valid_until: permitUntil,
            permit_valid_until_time: permitUntilTime || "23:59",
            form_template_key: activeVehicleTemplate?.template_key ?? null,
            custom_metadata: cleanedCustom,
          },
        });
        setStatusMsg(
          `Vehicle ${created.plate_number_normalized} (${created.vehicle_pass_code}) registered — Compliance Tier: ${created.compliance_report.alert_tier}.`
        );
        setBioAction(null);
        setPlateNumber("");
        setMakeModel("");
        setColor("");
        setCustomValues({});
        setViewMode("REGISTRY");
        void loadVehicles();
        return;
      }

      if (bioAction.kind === "RENEW_DOCS") {
        const body: Record<string, string | null> = {};
        if (renewRcExpiry) body.rc_expiry = renewRcExpiry;
        if (renewDlExpiry) body.dl_expiry = renewDlExpiry;
        if (renewInsExpiry) body.insurance_expiry = renewInsExpiry;
        if (renewPucExpiry) body.puc_expiry = renewPucExpiry;
        if (renewPermitUntil) body.permit_valid_until = renewPermitUntil;
        if (renewPermitFromTime) body.permit_valid_from_time = renewPermitFromTime;
        if (renewPermitUntilTime) body.permit_valid_until_time = renewPermitUntilTime;
        const updated = await apiRequest<VehicleDetailResponse>(
          `/api/v1/vehicles/${bioAction.vehicleId}/documents`,
          {
            method: "PATCH",
            token,
            approverTicket: ticket,
            body,
          }
        );
        setStatusMsg(
          `Updated certificates for ${updated.plate_number_normalized} — Current Tier: ${updated.compliance_report.alert_tier}.`
        );
        setBioAction(null);
        setRenewTarget(null);
        void loadVehicles();
        return;
      }

      if (bioAction.kind === "BLACKLIST_VEHICLE") {
        const veh = bioAction.vehicle;
        const updated = await apiRequest<VehicleDetailResponse>(
          `/api/v1/vehicles/${veh.id}/blacklist`,
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              is_blacklisted: !veh.is_blacklisted,
              reason: blacklistReason.trim() || "Station security directive",
            },
          }
        );
        setStatusMsg(
          `Vehicle ${updated.plate_number_normalized} status changed to ${VEHICLE_STATUS_LABELS[updated.status]}.`
        );
        setBioAction(null);
        void loadVehicles();
      }
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Vehicle biometric operation failed"));
    }
  }

  async function handleEdgeAnprScan() {
    if (!anprPlateText.trim()) {
      setErrorMsg("Enter a plate number to evaluate gate ANPR compliance.");
      return;
    }
    setAnprBusy(true);
    setErrorMsg(null);
    setWarningMsg(null);
    setStatusMsg(null);
    try {
      let resp: AnprGateDecisionResponse;
      let syncNote = "";
      if (edgeHw?.capabilities.anpr_enabled) {
        const ingestResp = await edgeHardwareRequest<EdgeAnprIngestResponse>(
          edgeHw.baseUrl,
          "/api/v1/edge/hardware/anpr/ingest",
          {
            method: "POST",
            token,
            body: {
              raw_plate_text: anprPlateText.trim(),
              gate_id: anprGateId,
              source_mode: "SENTRY_MANUAL",
            },
          }
        );
        resp = ingestResp.decision;
        syncNote = ingestResp.upstream_synced
          ? " · Synced live to ML110"
          : ingestResp.outbox_queued
          ? " · Buffered in encrypted Island Outbox"
          : "";
      } else {
        resp = await apiRequest<AnprGateDecisionResponse>(
          "/api/v1/vehicles/edge/anpr-event",
          {
            method: "POST",
            token,
            body: {
              raw_plate_text: anprPlateText.trim(),
              gate_id: anprGateId,
              source_mode: "SENTRY_MANUAL",
            },
          }
        );
      }
      setAnprDecision(resp);
      if (resp.sentry_halt_required) {
        setWarningMsg(
          `SENTRY HALT REQUIRED (${resp.alert_tier}): ${resp.primary_reason}${syncNote}`
        );
      } else {
        setStatusMsg(
          `${resp.plate_number_normalized} evaluated (${resp.alert_tier}): ${PUNCH_DECISION_LABELS[resp.movement_decision]}${syncNote}`
        );
      }
      void loadVehicles();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "ANPR evaluation failed"));
    } finally {
      setAnprBusy(false);
    }
  }

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>
            Vehicles, 5-Certificate Compliance &amp; Edge ANPR
          </Heading>
          <Text type="supporting" color="secondary">
            Track RC, DL, Insurance, PUC &amp; Station Permit compliance with Military Broad Arrow (↑) exemptions
          </Text>
        </VStack>

        <HStack gap={2} wrap="wrap">
          <SegmentedControl
            label="Vehicle workspace view"
            value={viewMode}
            onChange={(v) => setViewMode(v as VehicleWorkspaceView)}
          >
            <SegmentedControlItem
              value="REGISTRY"
              label={`Vehicle Registry (${vehicles.length})`}
              icon={<VehicleIcon width={14} height={14} />}
            />
            <SegmentedControlItem value="ENROLL" label="Enroll Vehicle" />
            <SegmentedControlItem
              value="EDGE_ANPR"
              label="Edge ANPR Check"
              icon={<ShieldIcon width={14} height={14} />}
            />
          </SegmentedControl>
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label="Refresh"
            isLoading={loadingList}
            onClick={() => void loadVehicles()}
          />
          <ExcelTemplateToolbar
            templateKey={activeVehicleTemplate?.template_key ?? "VEHICLE_ENROLLMENT"}
            templateTitle={activeVehicleTemplate?.title ?? "Vehicle Registration"}
            token={token}
            onImportCompleted={loadVehicles}
          />
        </HStack>
      </HStack>
      </div>

      <FeedbackBanner
        statusMsg={statusMsg}
        warningMsg={warningMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissWarning={() => setWarningMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      {edgeHw?.capabilities.anpr_enabled && (
        <Card padding={3} variant="blue">
          <VStack gap={2}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <Text weight="semibold">
                Local Edge ANPR Engine · {edgeHw.capabilities.workstation_code} (
                {humanGateLabel(edgeHw.capabilities.assigned_gate_id)})
              </Text>
              <Badge
                label={edgeHw.capabilities.operating_mode}
                variant={
                  edgeHw.capabilities.operating_mode === "ONLINE_SYNCED"
                    ? "green"
                    : "yellow"
                }
              />
            </HStack>
            <HStack gap={1.5} wrap="wrap">
              {edgeHw.capabilities.anpr_cameras.length > 0 ? (
                edgeHw.capabilities.anpr_cameras.map((cam) => (
                  <Badge
                    key={cam.camera_id}
                    label={`${cam.camera_id}: ${cam.status} (${cam.events_seen})`}
                    variant={
                      cam.status === "ONLINE"
                        ? "green"
                        : cam.status === "DEGRADED"
                        ? "red"
                        : "neutral"
                    }
                  />
                ))
              ) : (
                <Badge label="GPU ANPR Pipeline Ready" variant="blue" />
              )}
            </HStack>
          </VStack>
        </Card>
      )}

      {viewMode === "REGISTRY" && (
        <VStack gap={3}>
          <Card padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="end" wrap="wrap" gap={2}>
                <HStack gap={2} vAlign="end" wrap="wrap">
                  <TextInput
                    label="Search Registration Plate"
                    value={plateSearch}
                    onChange={setPlateSearch}
                    placeholder="e.g., TN37AF1234 or ↑22D123456A"
                    hasClear
                  />
                  <SegmentedControl
                    label="Compliance Alert Tier Filter"
                    value={tierFilter}
                    onChange={setTierFilter}
                    size="sm"
                  >
                    <SegmentedControlItem value="" label="All Tiers" />
                    <SegmentedControlItem value="GREEN" label="GREEN Clear" />
                    <SegmentedControlItem value="YELLOW" label="YELLOW Warn" />
                    <SegmentedControlItem value="RED" label="RED Halt" />
                  </SegmentedControl>
                </HStack>
                <TextInput
                  label="Blacklist / Suspension Reason Note"
                  value={blacklistReason}
                  onChange={setBlacklistReason}
                  size="sm"
                />
              </HStack>

              {vehicles.length === 0 ? (
                <EmptyState
                  title="No vehicles match current filters"
                  description="Switch compliance tier filter or register a new station vehicle."
                  isCompact
                />
              ) : (
                <Table hasHover density="compact">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Plate Number</TableHeaderCell>
                      <TableHeaderCell>Owner / Sponsor</TableHeaderCell>
                      <TableHeaderCell>Category &amp; Model</TableHeaderCell>
                      <TableHeaderCell>Compliance Tier</TableHeaderCell>
                      <TableHeaderCell>5 Certificate Checks</TableHeaderCell>
                      <TableHeaderCell>Status</TableHeaderCell>
                      <TableHeaderCell>Actions</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {vehicles.map((veh) => (
                      <TableRow key={veh.id}>
                        <TableCell>
                          <VStack gap={0.5}>
                            <Badge
                              label={veh.plate_number_normalized}
                              variant={tierBadgeVariant(veh.compliance_report.alert_tier)}
                            />
                            <Text type="code" color="secondary">
                              {veh.vehicle_pass_code} ·{" "}
                              {PLATE_FORMAT_LABELS[veh.plate_format]}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={0}>
                            <Text weight="semibold">
                              {veh.owner_rank_or_title
                                ? `${veh.owner_rank_or_title} `
                                : ""}
                              {veh.owner_full_name}
                            </Text>
                            <Text type="supporting" color="secondary">
                              {veh.owner_display_pass_code}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={0}>
                            <Text type="supporting">
                              {VEHICLE_CATEGORY_LABELS[veh.vehicle_category]}
                            </Text>
                            <Text type="supporting" color="secondary">
                              {veh.make_model} ({veh.color})
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={0.5}>
                            <Badge
                              label={veh.compliance_report.alert_tier}
                              variant={tierBadgeVariant(veh.compliance_report.alert_tier)}
                            />
                            <Text type="supporting" color="secondary">
                              {veh.compliance_report.primary_reason}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={0.5}>
                            <HStack gap={1} wrap="wrap">
                              {veh.compliance_report.certificate_statuses.map((cert) => (
                                <Badge
                                  key={cert.doc_kind}
                                  label={
                                    cert.is_exempt
                                      ? `${cert.doc_kind}:EXEMPT`
                                      : `${cert.doc_kind}:${cert.days_remaining ?? "?"}d`
                                  }
                                  variant={
                                    cert.is_exempt
                                      ? "blue"
                                      : tierBadgeVariant(cert.tier)
                                  }
                                />
                              ))}
                            </HStack>
                            <Text type="code" size="xsm" color="secondary">
                              Permit (24H):{" "}
                              {formatValidityWindow24h(
                                veh.permit_valid_from,
                                veh.permit_valid_from_time,
                                veh.permit_valid_until,
                                veh.permit_valid_until_time
                              )}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <Badge
                            label={VEHICLE_STATUS_LABELS[veh.status]}
                            variant={veh.status === "ACTIVE" ? "green" : "red"}
                          />
                        </TableCell>
                        <TableCell>
                          <HStack gap={1}>
                            {onInspectEntity && (
                              <Button
                                size="sm"
                                variant="secondary"
                                label="Inspect"
                                onClick={() =>
                                  onInspectEntity({ kind: "VEHICLE", data: veh })
                                }
                              />
                            )}
                            <Button
                              size="sm"
                              variant="ghost"
                              label="Renew"
                              onClick={() => openRenewEditor(veh)}
                            />
                            <Button
                              size="sm"
                              variant={veh.is_blacklisted ? "secondary" : "destructive"}
                              label={veh.is_blacklisted ? "Restore" : "Blacklist"}
                              onClick={() =>
                                setBioAction({
                                  kind: "BLACKLIST_VEHICLE",
                                  vehicle: veh,
                                })
                              }
                            />
                          </HStack>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </VStack>
          </Card>

          {renewTarget && (
            <Card padding={4} variant="blue">
              <VStack gap={3}>
                <HStack hAlign="between" vAlign="center">
                  <Heading level={3}>
                    Renew Certificates — {renewTarget.plate_number_normalized}
                  </Heading>
                  <Button
                    size="sm"
                    variant="ghost"
                    label="Close Editor"
                    onClick={() => setRenewTarget(null)}
                  />
                </HStack>
                <Grid columns={{ minWidth: 165, max: 4 }} gap={2}>
                  <DateInput
                    label="RC Expiry"
                    value={toIsoDateString(renewRcExpiry)}
                    onChange={(v) => {
                      const next = v ?? "";
                      setRenewRcExpiry(next);
                      if (!renewPermitManual) {
                        const m = computeMinVehiclePermitDate({
                          rcExpiry: next || renewTarget.rc_expiry,
                          dlExpiry: renewDlExpiry || renewTarget.dl_expiry,
                          insuranceExpiry:
                            renewInsExpiry || renewTarget.insurance_expiry,
                          pucExpiry: renewPucExpiry || renewTarget.puc_expiry,
                          exemptInsurance:
                            renewTarget.exempt_documents.includes("INSURANCE"),
                          exemptPuc: renewTarget.exempt_documents.includes("PUC"),
                        });
                        if (m.sourceLabel) setRenewPermitUntil(m.date);
                      }
                    }}
                    format="system_date"
                    presentation="native"
                  />
                  <DateInput
                    label="DL Expiry"
                    value={toIsoDateString(renewDlExpiry)}
                    onChange={(v) => {
                      const next = v ?? "";
                      setRenewDlExpiry(next);
                      if (!renewPermitManual) {
                        const m = computeMinVehiclePermitDate({
                          rcExpiry: renewRcExpiry || renewTarget.rc_expiry,
                          dlExpiry: next || renewTarget.dl_expiry,
                          insuranceExpiry:
                            renewInsExpiry || renewTarget.insurance_expiry,
                          pucExpiry: renewPucExpiry || renewTarget.puc_expiry,
                          exemptInsurance:
                            renewTarget.exempt_documents.includes("INSURANCE"),
                          exemptPuc: renewTarget.exempt_documents.includes("PUC"),
                        });
                        if (m.sourceLabel) setRenewPermitUntil(m.date);
                      }
                    }}
                    format="system_date"
                    presentation="native"
                  />
                  <DateInput
                    label="Insurance Expiry"
                    value={toIsoDateString(renewInsExpiry)}
                    onChange={(v) => {
                      const next = v ?? "";
                      setRenewInsExpiry(next);
                      if (!renewPermitManual) {
                        const m = computeMinVehiclePermitDate({
                          rcExpiry: renewRcExpiry || renewTarget.rc_expiry,
                          dlExpiry: renewDlExpiry || renewTarget.dl_expiry,
                          insuranceExpiry:
                            next || renewTarget.insurance_expiry,
                          pucExpiry: renewPucExpiry || renewTarget.puc_expiry,
                          exemptInsurance:
                            renewTarget.exempt_documents.includes("INSURANCE"),
                          exemptPuc: renewTarget.exempt_documents.includes("PUC"),
                        });
                        if (m.sourceLabel) setRenewPermitUntil(m.date);
                      }
                    }}
                    format="system_date"
                    presentation="native"
                  />
                  <DateInput
                    label="PUC Expiry"
                    value={toIsoDateString(renewPucExpiry)}
                    onChange={(v) => {
                      const next = v ?? "";
                      setRenewPucExpiry(next);
                      if (!renewPermitManual) {
                        const m = computeMinVehiclePermitDate({
                          rcExpiry: renewRcExpiry || renewTarget.rc_expiry,
                          dlExpiry: renewDlExpiry || renewTarget.dl_expiry,
                          insuranceExpiry:
                            renewInsExpiry || renewTarget.insurance_expiry,
                          pucExpiry: next || renewTarget.puc_expiry,
                          exemptInsurance:
                            renewTarget.exempt_documents.includes("INSURANCE"),
                          exemptPuc: renewTarget.exempt_documents.includes("PUC"),
                        });
                        if (m.sourceLabel) setRenewPermitUntil(m.date);
                      }
                    }}
                    format="system_date"
                    presentation="native"
                  />
                  <DateInput
                    label="Station Permit Until (Min Cert)"
                    value={toIsoDateString(renewPermitUntil)}
                    onChange={(v) => {
                      if (v) {
                        setRenewPermitManual(true);
                        setRenewPermitUntil(v);
                      }
                    }}
                    format="system_date"
                    presentation="native"
                  />
                  <TimeInput
                    label="Permit From Time (24H)"
                    hourFormat="24h"
                    presentation="native"
                    value={toIsoTimeString(renewPermitFromTime, "00:00")}
                    onChange={(v) => setRenewPermitFromTime(v ?? "00:00")}
                  />
                  <TimeInput
                    label="Permit Until Time (24H)"
                    hourFormat="24h"
                    presentation="native"
                    value={toIsoTimeString(renewPermitUntilTime, "23:59")}
                    onChange={(v) => setRenewPermitUntilTime(v ?? "23:59")}
                  />
                </Grid>
                <HStack hAlign="end">
                  <Button
                    variant="primary"
                    label="Seal Certificate Renewal"
                    onClick={() =>
                      setBioAction({
                        kind: "RENEW_DOCS",
                        vehicleId: renewTarget.id,
                        plate: renewTarget.plate_number_normalized,
                      })
                    }
                  />
                </HStack>
              </VStack>
            </Card>
          )}
        </VStack>
      )}

      {viewMode === "ENROLL" && (
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0.5}>
                <Heading level={3}>
                  {activeVehicleTemplate && activeVehicleTemplate.version_no > 1
                    ? activeVehicleTemplate.title
                    : "Enroll Sponsor-Linked Vehicle (.C1 / .C2)"}
                </Heading>
                {activeVehicleTemplate && (
                  <Text type="supporting" color="secondary">
                    {activeVehicleTemplate.form_type_label}
                    {activeVehicleTemplate.description ? ` — ${activeVehicleTemplate.description}` : ""}
                  </Text>
                )}
              </VStack>
              {vehicleTemplates.length > 1 && (
                <Selector
                  placement="below"
                  label="Vehicle Form Variant"
                  value={activeVehicleTemplate?.template_key ?? "VEHICLE_ENROLLMENT"}
                  onChange={(v) => v && setSelectedTemplateKey(v)}
                  options={vehicleTemplates.map((t) => ({
                    label: t.title,
                    value: t.template_key,
                  }))}
                />
              )}
            </HStack>

            <IdentityPickerField
              label={getBuiltinFieldLabel(
                activeSchema,
                "owner_identity_id",
                "Owner / Sponsor Identity UUID"
              )}
              value={ownerIdentityId}
              onChange={(v, picked) => {
                setOwnerIdentityId(v);
                if (picked && !dlHolderName.trim()) {
                  setDlHolderName(picked.full_name);
                }
              }}
              token={token}
              isRequired
            />

            <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
              <TextInput
                label={getBuiltinFieldLabel(
                  activeSchema,
                  "plate_number",
                  "Registration Plate Number"
                )}
                value={plateNumber}
                onChange={setPlateNumber}
                isRequired
                placeholder={
                  getBuiltinFieldPlaceholder(
                    activeSchema,
                    "plate_number",
                    "e.g., TN37AF1234 or ↑22D123456A"
                  ) ?? "e.g., TN37AF1234 or ↑22D123456A"
                }
              />
              {isBuiltinFieldVisible(activeSchema, "plate_format", true) && (
                <Selector
                  placement="below"
                  label={getBuiltinFieldLabel(activeSchema, "plate_format", "Plate Format")}
                  value={plateFormat}
                  onChange={(v) => setPlateFormat(v as PlateFormat)}
                  options={(Object.keys(PLATE_FORMAT_LABELS) as PlateFormat[]).map(
                    (pf) => ({
                      label: PLATE_FORMAT_LABELS[pf],
                      value: pf,
                    })
                  )}
                />
              )}
              <Selector
                placement="below"
                label={getBuiltinFieldLabel(
                  activeSchema,
                  "vehicle_category",
                  "Vehicle Category"
                )}
                value={vehicleCategory}
                onChange={(v) => handleCategoryChange(v as VehicleCategory)}
                options={(
                  Object.keys(VEHICLE_CATEGORY_LABELS) as VehicleCategory[]
                ).map((vc) => ({
                  label: VEHICLE_CATEGORY_LABELS[vc],
                  value: vc,
                }))}
              />
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="make_model"
                fallbackLabel="Make & Model"
                fallbackPlaceholder="e.g., Maruti Brezza / Ashok Leyland Stallion"
                fallbackRequired
                value={makeModel}
                onChange={setMakeModel}
              />
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="color"
                fallbackLabel="Vehicle Color"
                fallbackPlaceholder="e.g., Olive Green / Silver"
                fallbackRequired
                value={color}
                onChange={setColor}
              />
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="rfid_tag_uid"
                fallbackLabel="Windshield / Underbody RFID UID"
                fallbackPlaceholder="Optional UHF tag UID"
                value={rfidTagUid}
                onChange={setRfidTagUid}
              />
            </Grid>

            {vehicleCategory === "MILITARY_SERVICE_VEHICLE" && (
              <Banner
                status="info"
                title="Military Service Vehicle Exemptions"
                description="Military Broad Arrow (↑) service vehicles may exempt PUC and/or Insurance under station transport rules."
                collapsible={false}
              />
            )}

            {vehicleCategory === "MILITARY_SERVICE_VEHICLE" && (
              <HStack gap={3}>
                {isBuiltinFieldVisible(activeSchema, "exempt_puc", true) && (
                  <CheckboxInput
                    label={getBuiltinFieldLabel(
                      activeSchema,
                      "exempt_puc",
                      "Exempt PUC (Pollution Under Control)"
                    )}
                    value={exemptPuc}
                    onChange={setExemptPuc}
                  />
                )}
                {isBuiltinFieldVisible(activeSchema, "exempt_insurance", true) && (
                  <CheckboxInput
                    label={getBuiltinFieldLabel(
                      activeSchema,
                      "exempt_insurance",
                      "Exempt Commercial Insurance"
                    )}
                    value={exemptInsurance}
                    onChange={setExemptInsurance}
                  />
                )}
              </HStack>
            )}

            <Divider />

            <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="rc_number"
                fallbackLabel="RC Number"
                value={rcNumber}
                onChange={setRcNumber}
              />
              {isBuiltinFieldVisible(activeSchema, "rc_expiry", true) && (
                <DateInput
                  label={getBuiltinFieldLabel(activeSchema, "rc_expiry", "RC Valid Until")}
                  value={toIsoDateString(rcExpiry)}
                  onChange={(v) => v && setRcExpiry(v)}
                  format="system_date"
                  presentation="native"
                />
              )}
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="dl_number"
                fallbackLabel="DL Number"
                value={dlNumber}
                onChange={setDlNumber}
              />
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="dl_holder_name"
                fallbackLabel="Driver / DL Holder Name"
                value={dlHolderName}
                onChange={setDlHolderName}
              />
              {isBuiltinFieldVisible(activeSchema, "dl_expiry", true) && (
                <DateInput
                  label={getBuiltinFieldLabel(activeSchema, "dl_expiry", "DL Valid Until")}
                  value={toIsoDateString(dlExpiry)}
                  onChange={(v) => v && setDlExpiry(v)}
                  format="system_date"
                  presentation="native"
                />
              )}
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="insurance_policy_no"
                fallbackLabel="Insurance Policy No"
                value={insPolicyNo}
                onChange={setInsPolicyNo}
              />
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="insurance_provider"
                fallbackLabel="Insurance Provider"
                value={insProvider}
                onChange={setInsProvider}
              />
              {isBuiltinFieldVisible(activeSchema, "insurance_expiry", true) && (
                <DateInput
                  label={getBuiltinFieldLabel(
                    activeSchema,
                    "insurance_expiry",
                    "Insurance Expiry"
                  )}
                  value={toIsoDateString(insExpiry)}
                  onChange={(v) => v && setInsExpiry(v)}
                  format="system_date"
                  presentation="native"
                  isDisabled={exemptInsurance}
                />
              )}
              <SchemaAdaptableField
                schema={activeSchema}
                fieldKey="puc_number"
                fallbackLabel="PUC Number"
                value={pucNumber}
                onChange={setPucNumber}
              />
              {isBuiltinFieldVisible(activeSchema, "puc_expiry", true) && (
                <DateInput
                  label={getBuiltinFieldLabel(activeSchema, "puc_expiry", "PUC Expiry")}
                  value={toIsoDateString(pucExpiry)}
                  onChange={(v) => v && setPucExpiry(v)}
                  format="system_date"
                  presentation="native"
                  isDisabled={exemptPuc}
                />
              )}
              <DateInput
                label={getBuiltinFieldLabel(
                  activeSchema,
                  "permit_valid_from",
                  "Station Permit From"
                )}
                value={toIsoDateString(permitFrom)}
                onChange={(v) => v && setPermitFrom(v)}
                format="system_date"
                presentation="native"
                isRequired
              />
              <TimeInput
                label="Permit From Time (24H)"
                hourFormat="24h"
                presentation="native"
                value={toIsoTimeString(permitFromTime, "00:00")}
                onChange={(v) => setPermitFromTime(v ?? "00:00")}
                isRequired
              />
              <DateInput
                label={getBuiltinFieldLabel(
                  activeSchema,
                  "permit_valid_until",
                  "Station Permit Until (Min Cert)"
                )}
                description={
                  computedMinPermit.sourceLabel
                    ? permitUntilManual
                      ? `Manual override (Earliest cert: ${computedMinPermit.date})`
                      : `Auto-set to earliest expiry (${computedMinPermit.sourceLabel})`
                    : undefined
                }
                value={toIsoDateString(permitUntil)}
                onChange={(v) => {
                  if (v) {
                    setPermitUntilManual(true);
                    setPermitUntil(v);
                  }
                }}
                format="system_date"
                presentation="native"
                isRequired
              />
              <TimeInput
                label="Permit Until Time (24H)"
                hourFormat="24h"
                presentation="native"
                value={toIsoTimeString(permitUntilTime, "23:59")}
                onChange={(v) => setPermitUntilTime(v ?? "23:59")}
                isRequired
              />
            </Grid>
            {permitUntilManual && computedMinPermit.sourceLabel && (
              <HStack gap={2} vAlign="center">
                <Badge
                  variant="neutral"
                  label={`Earliest Certificate Date: ${computedMinPermit.date} (${computedMinPermit.sourceLabel})`}
                />
                <Button
                  size="sm"
                  variant="ghost"
                  label="Reset Permit Expiry to Earliest Certificate"
                  onClick={() => {
                    setPermitUntilManual(false);
                    setPermitUntil(computedMinPermit.date);
                  }}
                />
              </HStack>
            )}

            <DynamicCustomSections
              schema={activeSchema}
              values={customValues}
              onChangeValue={(fieldKey, nextVal) =>
                setCustomValues((prev) => ({ ...prev, [fieldKey]: nextVal }))
              }
              token={token}
              targetScope="VEHICLE_ENROLLMENT"
            />

            <HStack hAlign="end">
              <Button
                variant="primary"
                size="lg"
                label="Open Biometric Seal & Register Vehicle"
                isDisabled={
                  !ownerIdentityId.trim() ||
                  !plateNumber.trim() ||
                  (isBuiltinFieldRequired(activeSchema, "make_model", true) &&
                    !makeModel.trim()) ||
                  (isBuiltinFieldRequired(activeSchema, "color", true) && !color.trim())
                }
                onClick={handleRequestEnrollVehicle}
              />
            </HStack>
          </VStack>
        </Card>
      )}

      {viewMode === "EDGE_ANPR" && (
        <Card padding={4}>
          <VStack gap={3}>
            <Heading level={3}>Live Sentry / Edge ANPR Verification</Heading>
            <Text type="supporting" color="secondary">
              Evaluate any license plate (including Military Broad Arrow ↑) against station compliance tiers before gate entry.
            </Text>

            <Grid columns={{ minWidth: 240, max: 3 }} gap={2}>
              <TextInput
                label="Plate Number (Normalized or Raw OCR)"
                value={anprPlateText}
                onChange={setAnprPlateText}
                onEnter={() => void handleEdgeAnprScan()}
                placeholder="e.g., TN37AF1234 or ↑22D123456A"
                hasClear
              />
              <Selector
                placement="below"
                label="Gate Lane"
                value={anprGateId}
                onChange={setAnprGateId}
                options={STATION_GATES.map((g) => ({
                  label: humanGateLabel(g),
                  value: g,
                }))}
              />
              <VStack vAlign="end">
                <Button
                  variant="primary"
                  label="Evaluate Plate Compliance"
                  isLoading={anprBusy}
                  onClick={() => void handleEdgeAnprScan()}
                />
              </VStack>
            </Grid>

            {anprDecision && (
              <Card
                padding={4}
                variant={
                  anprDecision.alert_tier === "GREEN"
                    ? "green"
                    : anprDecision.alert_tier === "YELLOW"
                    ? "yellow"
                    : "red"
                }
              >
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <div className="afs-plate-plaque">
                      {anprDecision.plate_number_normalized}
                    </div>
                    <HStack gap={1.5}>
                      <Badge
                        label={anprDecision.alert_tier}
                        variant={tierBadgeVariant(anprDecision.alert_tier)}
                      />
                      {anprDecision.sentry_halt_required && (
                        <Badge label="SENTRY HALT" variant="red" />
                      )}
                      {anprDecision.ba_check_prompt_required && (
                        <Badge label="BA CHECK REQUIRED" variant="red" />
                      )}
                    </HStack>
                  </HStack>

                  <Text weight="semibold">{anprDecision.led_banner.headline_banner}</Text>
                  <MetadataList columns={2}>
                    <MetadataListItem label="Movement Decision">
                      {PUNCH_DECISION_LABELS[anprDecision.movement_decision]}
                    </MetadataListItem>
                    <MetadataListItem label="Evaluated At">
                      {formatIstTimestamp(anprDecision.scanned_at)}
                    </MetadataListItem>
                    <MetadataListItem label="Primary Reason">
                      {anprDecision.primary_reason}
                    </MetadataListItem>
                    <MetadataListItem label="Owner">
                      {anprDecision.led_banner.owner_summary ?? "Unregistered"}
                    </MetadataListItem>
                  </MetadataList>

                  <HStack gap={1.5} wrap="wrap">
                    {anprDecision.compliance_report.certificate_statuses.map((c) => (
                      <Badge
                        key={c.doc_kind}
                        label={`${VEHICLE_DOC_LABELS[c.doc_kind]}: ${
                          c.is_exempt ? "EXEMPT" : `${c.days_remaining ?? "?"}d`
                        }`}
                        variant={c.is_exempt ? "blue" : tierBadgeVariant(c.tier)}
                      />
                    ))}
                  </HStack>
                </VStack>
              </Card>
            )}
          </VStack>
        </Card>
      )}

      <BiometricApproverModal
        isOpen={bioAction !== null}
        actionLabel={
          bioAction?.kind === "RENEW_DOCS"
            ? `Renew Certificates for ${bioAction.plate}`
            : bioAction?.kind === "BLACKLIST_VEHICLE"
            ? `${bioAction.vehicle.is_blacklisted ? "Restore" : "Blacklist"} ${bioAction.vehicle.plate_number_normalized}`
            : `Enroll Vehicle ${plateNumber.trim()}`
        }
        expectedAction="PASS_APPROVAL"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setBioAction(null)}
      />
    </VStack>
  );
}
