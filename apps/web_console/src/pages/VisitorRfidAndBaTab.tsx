import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxInput } from "@astryxdesign/core/CheckboxInput";
import { Divider } from "@astryxdesign/core/Divider";
import { EmptyState } from "@astryxdesign/core/EmptyState";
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
import {
  apiRequest,
  buildEdgeHardwareWsUrl,
  edgeHardwareRequest,
  fetchAuthorizedImageDataUrl,
  fetchEdgeHardwareCapabilities,
  fileToBase64,
  formatIstTimestamp,
  runVisitorRfidDailyReset,
  type EdgeHardwareEndpoint,
} from "../api/client";
import { Time24Input } from "../components/Time24Input";
import {
  STATION_GATES,
  type AdbBreathalyzerStatusResponse,
  type ApproverStampRecord,
  type BreathalyzerCheckResponse,
  type BreathalyzerResult,
  type DeviceResponse,
  type EdgeHardwareDeviceState,
  type EdgeHardwareLiveEvent,
  type FormTemplateResponse,
  type OperatorMeResponse,
  type ParsedOfflineVisitorDemographics,
  type RecentFrtPunchesResponse,
  type RecentFrtPunchItem,
  type RfidCardColorBatch,
  type RfidCardResponse,
  type RfidPoolSeedResponse,
  type SecurityZone,
  type SentryCooldownOverrideResponse,
  type StationPolicyPayload,
  type VisitorPassResponse,
} from "../api/types";
import { ApprovalLineageCard } from "../components/ApprovalLineageCard";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import { DirectPrintActions } from "../components/DirectPrintActions";
import {
  DynamicCustomSections,
  SchemaAdaptableField,
} from "../components/DynamicFormFields";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";
import { ExcelTemplateToolbar } from "../components/ExcelTemplateToolbar";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  CameraIcon,
  QrCodeIcon,
  RefreshIcon,
  ShieldIcon,
  VisitorPassIcon,
} from "../components/Icons";
import { renderVisitorPassToPngBase64 } from "../utils/passCardRenderer";
import { IdentityPickerField } from "../components/IdentityPickerField";
import { OfflineQrFetchDialog } from "../components/OfflineQrFetchDialog";
import { TimedFrtCaptureDialog } from "../components/TimedFrtCaptureDialog";
import { WebcamPhotoCaptureDialog } from "../components/WebcamPhotoCaptureDialog";
import {
  BA_RESULT_LABELS,
  humanGateLabel,
  RFID_BATCH_LABELS,
  RFID_STATUS_LABELS,
  SECURITY_ZONE_META,
  VISITOR_STATUS_LABELS,
} from "../utils/humanLabels";
import {
  collectDefaultCustomValues,
  getBuiltinFieldLabel,
  isBuiltinFieldRequired,
  isBuiltinFieldVisible,
  sanitizeCustomMetadataForSubmit,
  validateSchemaCustomFields,
} from "../utils/formTemplates";

interface VisitorRfidAndBaTabProps {
  me: OperatorMeResponse;
  token: string;
  activePolicy: StationPolicyPayload | null;
  formTemplates?: FormTemplateResponse[];
  refreshSignal?: number;
  onInspectEntity?: (entity: InspectedEntity) => void;
}

type VisitorWorkspaceTab = "VISITOR_DESK" | "SENTRY_CHECKS";
type RfidGridFilter = "MATCH_ZONE" | "AVAILABLE_ONLY" | "ALL" | RfidCardColorBatch;

const SUBZONES = [
  { code: "COE", label: "COE · Station HQ / Tech Wing" },
  { code: "COM", label: "COM · Shopping & Community" },
  { code: "V2M", label: "V2M · Visiting Quarters" },
  { code: "HT", label: "HT · Hired Transport / Hangar" },
] as const;

function tileBatchClass(batch: RfidCardColorBatch): string {
  switch (batch) {
    case "PINK_DOMESTIC":
      return "batch-pink";
    case "AMBER_SCHOOL":
      return "batch-amber";
    case "RED_TECHNICAL":
      return "batch-red";
    case "BLUE_SPECIAL":
      return "batch-blue";
  }
}

function defaultBatchForZone(zone: SecurityZone): RfidCardColorBatch {
  if (zone === "SCHOOL_AMBER") return "AMBER_SCHOOL";
  if (zone === "TECHNICAL_RED") return "RED_TECHNICAL";
  return "PINK_DOMESTIC";
}

function adbBadgeMeta(
  state: EdgeHardwareDeviceState,
  serial: string | null
): { label: string; variant: "green" | "yellow" | "red" | "neutral" } {
  switch (state) {
    case "CONNECTED_READY":
      return {
        label: `ADB BA Connected: ${serial ?? "USB Ready"}`,
        variant: "green",
      };
    case "DEVICE_UNAUTHORIZED":
      return {
        label: `ADB Unauthorized (${serial ?? "Check USB Prompt"})`,
        variant: "yellow",
      };
    case "DISCONNECTED":
      return {
        label: "ADB Disconnected · Check USB",
        variant: "red",
      };
    case "DISABLED_ON_THIS_WORKSTATION":
      return {
        label: "ADB BA Disabled on PC",
        variant: "neutral",
      };
  }
}

export function VisitorRfidAndBaTab({
  me,
  token,
  activePolicy,
  formTemplates,
  refreshSignal = 0,
  onInspectEntity,
}: VisitorRfidAndBaTabProps) {
  const [workspaceTab, setWorkspaceTab] =
    useState<VisitorWorkspaceTab>("VISITOR_DESK");
  const [fetchedFormTemplates, setFetchedFormTemplates] = useState<FormTemplateResponse[]>([]);
  const [selectedTemplateKey, setSelectedTemplateKey] = useState<string>("VISITOR_PASS");
  const [customValues, setCustomValues] = useState<Record<string, unknown>>({});

  const [rfidCards, setRfidCards] = useState<RfidCardResponse[]>([]);
  const [visitorPasses, setVisitorPasses] = useState<VisitorPassResponse[]>([]);
  const [devices, setDevices] = useState<DeviceResponse[]>([]);
  const [loadingLists, setLoadingLists] = useState(false);

  const [offlineQrPayload, setOfflineQrPayload] = useState("");
  const [parsedQr, setParsedQr] =
    useState<ParsedOfflineVisitorDemographics | null>(null);
  const [visitorFullName, setVisitorFullName] = useState("");
  const [visitorPhone, setVisitorPhone] = useState("");
  const [localitySummary, setLocalitySummary] = useState("");
  const [visitorGender, setVisitorGender] = useState("");
  const [permanentAddress, setPermanentAddress] = useState("");
  const [idCardNumber, setIdCardNumber] = useState("");
  const [visitKind, setVisitKind] = useState<"CASUAL" | "SERVICE">("CASUAL");
  const [placeOfVisit, setPlaceOfVisit] = useState("");
  const [rcDlVerified, setRcDlVerified] = useState(false);
  const [nationality, setNationality] = useState("Indian");
  const [validFromTime, setValidFromTime] = useState("08:00");
  const [validUntilTime, setValidUntilTime] = useState("18:00");
  const [uploadedPhotoB64, setUploadedPhotoB64] = useState<string | null>(null);
  const [qrScanDialogOpen, setQrScanDialogOpen] = useState(false);
  const [photoCameraOpen, setPhotoCameraOpen] = useState(false);
  const [frtCaptureTarget, setFrtCaptureTarget] =
    useState<VisitorPassResponse | null>(null);
  const [assignedZone, setAssignedZone] =
    useState<SecurityZone>("DOMESTIC_GREEN");
  const [selectedSubzones, setSelectedSubzones] = useState<string[]>(["COM"]);
  const [hostIdentityId, setHostIdentityId] = useState("");
  const [hostQuarterOrUnit, setHostQuarterOrUnit] = useState("");
  const [escortIdentityId, setEscortIdentityId] = useState("");
  const [purposeOfVisit, setPurposeOfVisit] = useState("Official / Domestic Visit");
  const [checkedInGate, setCheckedInGate] = useState("G2_MAIN");

  const [showRfidPool, setShowRfidPool] = useState(false);
  const [rfidFilter, setRfidFilter] = useState<RfidGridFilter>("MATCH_ZONE");
  const [selectedRfidCard, setSelectedRfidCard] = useState<number | null>(null);
  const [printablePass, setPrintablePass] = useState<VisitorPassResponse | null>(
    null
  );
  const [printablePhotoUrl, setPrintablePhotoUrl] = useState<string | null>(null);

  const [baGateId, setBaGateId] = useState("G2_MAIN");
  const [analyzerSerial, setAnalyzerSerial] = useState("BA-ALK-SULUR-01");
  const [baSubjectKind, setBaSubjectKind] = useState<"IDENTITY" | "VISITOR_PASS">(
    "IDENTITY"
  );
  const [baIdentityId, setBaIdentityId] = useState("");
  const [baVisitorPassId, setBaVisitorPassId] = useState("");
  const [baBacValue, setBaBacValue] = useState<number>(0);
  const [baNotes, setBaNotes] = useState("");
  const [lastBaResult, setLastBaResult] =
    useState<BreathalyzerCheckResponse | null>(null);

  const [overrideIdentityId, setOverrideIdentityId] = useState("");
  const [overrideDeviceSerial, setOverrideDeviceSerial] = useState("");
  const [overrideDirection, setOverrideDirection] = useState<"IN" | "OUT">("IN");
  const [overrideReason, setOverrideReason] = useState("");

  const [pendingBioKind, setPendingBioKind] = useState<
    "ISSUE_VISITOR_PASS" | "COOLDOWN_OVERRIDE" | null
  >(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [warningMsg, setWarningMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [edgeHw, setEdgeHw] = useState<EdgeHardwareEndpoint | null>(null);
  const [adbStatus, setAdbStatus] =
    useState<AdbBreathalyzerStatusResponse | null>(null);
  const [adbCaptureBusy, setAdbCaptureBusy] = useState(false);
  const [recentPunches, setRecentPunches] = useState<RecentFrtPunchItem[]>([]);

  const escortRequiredZones = useMemo(
    () => activePolicy?.visitor_escort_zones ?? ["TECHNICAL_RED"],
    [activePolicy]
  );
  const requiresEscort = escortRequiredZones.includes(assignedZone);

  const effectiveTemplates = useMemo(
    () => (formTemplates !== undefined ? formTemplates : fetchedFormTemplates),
    [formTemplates, fetchedFormTemplates]
  );

  const visitorTemplates = useMemo(
    () =>
      effectiveTemplates.filter(
        (t) => t.is_active && t.base_target === "VISITOR_PASS"
      ),
    [effectiveTemplates]
  );

  const activeVisitorTemplate = useMemo<FormTemplateResponse | null>(() => {
    if (visitorTemplates.length === 0) return null;
    return (
      visitorTemplates.find((t) => t.template_key === selectedTemplateKey) ??
      visitorTemplates[0] ??
      null
    );
  }, [visitorTemplates, selectedTemplateKey]);

  const activeSchema = activeVisitorTemplate?.schema_payload ?? null;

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
        // Fallback smoothly in standalone unit tests
      });
    return () => {
      active = false;
    };
  }, [formTemplates, token, refreshSignal]);

  useEffect(() => {
    if (!activeSchema) return;
    setCustomValues((prev) => collectDefaultCustomValues(activeSchema, prev));
  }, [activeSchema]);

  const loadAll = useCallback(async () => {
    setLoadingLists(true);
    try {
      const [cards, passes, devs, hw, punchesResp] = await Promise.all([
        apiRequest<RfidCardResponse[]>("/api/v1/visitors/rfid-cards", {
          token,
        }).catch(() => []),
        apiRequest<VisitorPassResponse[]>("/api/v1/visitors/passes", {
          token,
          params: { limit: 100 },
        }).catch(() => []),
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }).catch(() => []),
        fetchEdgeHardwareCapabilities(token),
        apiRequest<RecentFrtPunchesResponse>(
          "/api/v1/edge-sync/recent-punches",
          {
            token,
            params: { limit: 10 },
          }
        ).catch(() => ({ items: [], server_time_utc: "" })),
      ]);
      setRfidCards(cards);
      setVisitorPasses(passes);
      setDevices(devs);
      setEdgeHw(hw);
      setRecentPunches(punchesResp.items ?? []);
      if (hw?.capabilities.adb_ba_enabled) {
        try {
          const baStatus =
            await edgeHardwareRequest<AdbBreathalyzerStatusResponse>(
              hw.baseUrl,
              "/api/v1/edge/hardware/ba/status",
              { token }
            );
          setAdbStatus(baStatus);
        } catch {
          setAdbStatus({
            enabled: true,
            state: hw.capabilities.adb_ba_status,
            device_serial: hw.capabilities.adb_device_serial,
            device_model: hw.capabilities.adb_device_model,
            battery_level: null,
            usb_powered: null,
            ac_powered: null,
            clock_offset_sec: null,
            last_reading_at: null,
            detail: null,
          });
        }
      } else {
        setAdbStatus(null);
      }
      const firstGateDev = devs.find((d) => d.is_enabled);
      if (firstGateDev) {
        setOverrideDeviceSerial((prev) => prev || firstGateDev.serial_number);
      }
    } finally {
      setLoadingLists(false);
    }
  }, [token]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshSignal]);

  useEffect(() => {
    if (!edgeHw || typeof WebSocket === "undefined") {
      return;
    }
    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(buildEdgeHardwareWsUrl(edgeHw.baseUrl, token));
      ws.onmessage = (msgEvent) => {
        try {
          const parsedEvt = JSON.parse(
            String(msgEvent.data)
          ) as EdgeHardwareLiveEvent;
          if (
            parsedEvt.event_kind === "LOCAL_QR_DECODED" &&
            parsedEvt.qr_decoded?.demographics
          ) {
            const demo = parsedEvt.qr_decoded.demographics;
            setParsedQr(demo);
            setVisitorFullName(demo.full_name);
            if (demo.locality_city_state) {
              setLocalitySummary(demo.locality_city_state);
            }
            setStatusMsg(
              `Workstation USB QR scanned in RAM: ${demo.full_name} (${demo.id_redaction_marker})`
            );
          } else if (
            parsedEvt.event_kind === "ADB_BA_STATUS_CHANGED" &&
            parsedEvt.adb_ba_status
          ) {
            setAdbStatus(parsedEvt.adb_ba_status);
          } else if (
            parsedEvt.event_kind === "ADB_BA_CHECK_CAPTURED" &&
            parsedEvt.ba_check_result
          ) {
            setLastBaResult(parsedEvt.ba_check_result);
          }
        } catch {
          // Ignore malformed WS payloads
        }
      };
    } catch {
      return;
    }
    return () => {
      ws?.close();
    };
  }, [edgeHw, token]);

  const rfidCounts = useMemo(() => {
    let available = 0;
    let issued = 0;
    let retiredOrLost = 0;
    for (const c of rfidCards) {
      if (c.status === "AVAILABLE") available += 1;
      else if (c.status === "ISSUED") issued += 1;
      else retiredOrLost += 1;
    }
    return { total: rfidCards.length, available, issued, retiredOrLost };
  }, [rfidCards]);

  const visibleRfidCards = useMemo(() => {
    const zoneBatch = defaultBatchForZone(assignedZone);
    return rfidCards.filter((card) => {
      if (rfidFilter === "AVAILABLE_ONLY") {
        return card.status === "AVAILABLE";
      }
      if (rfidFilter === "MATCH_ZONE") {
        return (
          card.color_batch === zoneBatch || card.color_batch === "BLUE_SPECIAL"
        );
      }
      if (rfidFilter === "ALL") {
        return true;
      }
      return card.color_batch === rfidFilter;
    });
  }, [rfidCards, rfidFilter, assignedZone]);

  async function handleSeedRfidPool() {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await apiRequest<RfidPoolSeedResponse>(
        "/api/v1/visitors/rfid-cards/seed",
        {
          method: "POST",
          token,
        }
      );
      setStatusMsg(
        `200-Card RFID Pool ready: ${res.total_cards} cards (${res.newly_seeded_count} newly created).`
      );
      void loadAll();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to seed 200-card RFID pool"));
    }
  }

  function handleZoneChange(nextZone: SecurityZone) {
    setAssignedZone(nextZone);
    if (nextZone === "TECHNICAL_RED") {
      setSelectedSubzones(["COE"]);
    } else if (nextZone === "SCHOOL_AMBER") {
      setSelectedSubzones(["COM"]);
    }
    if (selectedRfidCard !== null) {
      const card = rfidCards.find((c) => c.card_number === selectedRfidCard);
      if (card && card.allowed_zone !== nextZone && card.color_batch !== "BLUE_SPECIAL") {
        setSelectedRfidCard(null);
      }
    }
  }

  function handleRequestIssuePass() {
    setErrorMsg(null);
    setWarningMsg(null);

    if (!offlineQrPayload.trim() && !visitorFullName.trim()) {
      setErrorMsg(
        "Scan an offline QR code or enter Visitor Full Name before issuing a pass."
      );
      return;
    }
    if (
      isBuiltinFieldRequired(activeSchema, "visitor_phone", false) &&
      !visitorPhone.trim()
    ) {
      setErrorMsg(
        `Form field "${getBuiltinFieldLabel(activeSchema, "visitor_phone", "Visitor Mobile")}" is mandatory.`
      );
      return;
    }
    if (
      isBuiltinFieldRequired(activeSchema, "locality_summary", false) &&
      !localitySummary.trim()
    ) {
      setErrorMsg(
        `Form field "${getBuiltinFieldLabel(activeSchema, "locality_summary", "City / Locality Summary")}" is mandatory.`
      );
      return;
    }
    const hostQuarterVisible = isBuiltinFieldVisible(
      activeSchema,
      "host_quarter_or_unit",
      true
    );
    if (
      !hostIdentityId.trim() ||
      (hostQuarterVisible &&
        isBuiltinFieldRequired(activeSchema, "host_quarter_or_unit", true) &&
        !hostQuarterOrUnit.trim())
    ) {
      setErrorMsg(
        "Host Identity UUID and Host Quarter / Unit are required before issuing a visitor pass."
      );
      return;
    }
    if (
      (requiresEscort ||
        isBuiltinFieldRequired(activeSchema, "escort_identity_id", false)) &&
      !escortIdentityId.trim()
    ) {
      setErrorMsg(
        `Mandatory Escort Required: ${SECURITY_ZONE_META[assignedZone].label} requires linking an authorised Escort Identity UUID.`
      );
      return;
    }
    if (
      isBuiltinFieldVisible(activeSchema, "purpose_of_visit", true) &&
      isBuiltinFieldRequired(activeSchema, "purpose_of_visit", true) &&
      !purposeOfVisit.trim()
    ) {
      setErrorMsg("Enter a brief Purpose of Visit.");
      return;
    }
    if (
      isBuiltinFieldVisible(activeSchema, "rfid_card_number", true) &&
      isBuiltinFieldRequired(activeSchema, "rfid_card_number", false) &&
      selectedRfidCard === null
    ) {
      setErrorMsg(
        `Form field "${getBuiltinFieldLabel(activeSchema, "rfid_card_number", "Physical RFID Card #")}" is mandatory.`
      );
      return;
    }
    const customErr = validateSchemaCustomFields(activeSchema, customValues);
    if (customErr) {
      setErrorMsg(customErr);
      return;
    }
    setPendingBioKind("ISSUE_VISITOR_PASS");
  }

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    setErrorMsg(null);
    setStatusMsg(null);

    try {
      if (pendingBioKind === "ISSUE_VISITOR_PASS") {
        const cleanedCustom = sanitizeCustomMetadataForSubmit(activeSchema, customValues);
        const created = await apiRequest<VisitorPassResponse>(
          "/api/v1/visitors/passes",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              offline_qr_payload: offlineQrPayload.trim() || null,
              visitor_full_name: visitorFullName.trim() || null,
              visitor_phone: isBuiltinFieldVisible(activeSchema, "visitor_phone", true)
                ? visitorPhone.trim() || null
                : null,
              locality_summary: isBuiltinFieldVisible(activeSchema, "locality_summary", true)
                ? localitySummary.trim() || null
                : null,
              visitor_gender: visitorGender.trim() || null,
              permanent_address: permanentAddress.trim() || null,
              id_card_number_masked: idCardNumber.trim() || null,
              visit_kind: visitKind,
              place_of_visit: placeOfVisit.trim() || null,
              rc_dl_verified: rcDlVerified,
              nationality: nationality.trim() || "Indian",
              remarks: null,
              valid_from_time: validFromTime || "08:00",
              valid_until_time: validUntilTime || "18:00",
              id_verification_source: parsedQr ? "OFFLINE_QR_SCAN" : "MANUAL_GOVT_ID",
              visitor_photo_b64:
                uploadedPhotoB64 ?? parsedQr?.embedded_photo_b64 ?? null,
              assigned_zone: assignedZone,
              granular_subzones: isBuiltinFieldVisible(
                activeSchema,
                "granular_subzones",
                true
              )
                ? selectedSubzones
                : [],
              host_identity_id: hostIdentityId.trim(),
              host_quarter_or_unit: hostQuarterOrUnit.trim() || "Station Host",
              escort_identity_id: escortIdentityId.trim() || null,
              rfid_card_number: selectedRfidCard,
              purpose_of_visit: purposeOfVisit.trim() || "Official / Domestic Visit",
              checked_in_gate_id: checkedInGate,
              form_template_key: activeVisitorTemplate?.template_key ?? null,
              custom_metadata: cleanedCustom,
            },
          }
        );
        setPrintablePass(created);
        setPrintablePhotoUrl(
          uploadedPhotoB64
            ? `data:image/jpeg;base64,${uploadedPhotoB64}`
            : parsedQr?.embedded_photo_b64
              ? `data:image/jpeg;base64,${parsedQr.embedded_photo_b64}`
              : null
        );
        if (created.has_visitor_photo) {
          void fetchAuthorizedImageDataUrl(
            `/api/v1/visitors/passes/${created.id}/photo`,
            token
          ).then((url) => {
            if (url) setPrintablePhotoUrl(url);
          });
        }
        setStatusMsg(
          `Issued Visitor Pass ${created.pass_number} for ${created.visitor_full_name}${
            created.rfid_card_label ? ` (RFID ${created.rfid_card_label})` : ""
          }.`
        );
        setPendingBioKind(null);
        setOfflineQrPayload("");
        setParsedQr(null);
        setVisitorFullName("");
        setVisitorPhone("");
        setLocalitySummary("");
        setSelectedRfidCard(null);
        setCustomValues({});
        void loadAll();
        return;
      }

      if (pendingBioKind === "COOLDOWN_OVERRIDE") {
        const resp = await apiRequest<SentryCooldownOverrideResponse>(
          "/api/v1/adms/sentry-override",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              identity_id: overrideIdentityId.trim(),
              device_serial: overrideDeviceSerial.trim(),
              forced_direction: overrideDirection,
              reason_note: overrideReason.trim(),
            },
          }
        );
        setStatusMsg(
          `Cooldown Override Sealed: ${resp.display_pass_code} forced ${resp.resulting_presence} at ${humanGateLabel(resp.gate_id)}.`
        );
        setPendingBioKind(null);
        setOverrideReason("");
      }
    } catch (err) {
      setPendingBioKind(null);
      setErrorMsg(formatOperatorError(err, "Biometric visitor/sentry operation failed"));
    }
  }

  async function handleCheckoutVisitor(pass: VisitorPassResponse) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const updated = await apiRequest<VisitorPassResponse>(
        `/api/v1/visitors/passes/${pass.id}/checkout`,
        {
          method: "POST",
          token,
          body: { checked_out_gate_id: checkedInGate },
        }
      );
      setStatusMsg(
        `Checked out ${updated.visitor_full_name} (${updated.pass_number}) and released RFID card.`
      );
      if (printablePass?.id === updated.id) {
        setPrintablePass(updated);
      }
      void loadAll();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Visitor checkout failed"));
    }
  }

  async function handleSelectRecentPunchForBa(punch: RecentFrtPunchItem) {
    if (!punch.identity_id) {
      setErrorMsg("Selected FRT punch does not resolve to an enrolled identity.");
      return;
    }
    setErrorMsg(null);
    setWarningMsg(null);
    setBaSubjectKind("IDENTITY");
    setBaIdentityId(punch.identity_id);
    if (STATION_GATES.includes(punch.gate_id as (typeof STATION_GATES)[number])) {
      setBaGateId(punch.gate_id);
    }
    if (edgeHw?.capabilities.adb_ba_enabled) {
      try {
        const armResp = await edgeHardwareRequest<{ speech_text: string }>(
          edgeHw.baseUrl,
          "/api/v1/edge/hardware/ba/arm",
          {
            method: "POST",
            token,
            body: {
              identity_id: punch.identity_id,
              employee_id: punch.employee_id,
              employee_name: punch.rank_or_title
                ? `${punch.rank_or_title} ${punch.full_name}`
                : punch.full_name,
              gate_id: punch.gate_id,
            },
          }
        );
        setStatusMsg(armResp.speech_text);
        return;
      } catch {
        // Fallback to local selection without aborting
      }
    }
    setStatusMsg(
      `Selected recent FRT user ${punch.full_name} (${punch.display_pass_code}) for BA check.`
    );
  }

  async function handleRefreshAdbBaStatus() {
    if (!edgeHw?.capabilities.adb_ba_enabled) {
      return;
    }
    setErrorMsg(null);
    try {
      const statusResp =
        await edgeHardwareRequest<AdbBreathalyzerStatusResponse>(
          edgeHw.baseUrl,
          "/api/v1/edge/hardware/ba/status",
          { token }
        );
      setAdbStatus(statusResp);
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, "Unable to probe local USB ADB Breathalyzer")
      );
    }
  }

  async function handleCaptureAdbBa() {
    if (!edgeHw?.capabilities.adb_ba_enabled) {
      return;
    }
    setErrorMsg(null);
    setWarningMsg(null);
    setStatusMsg(null);
    if (baSubjectKind === "IDENTITY" && !baIdentityId.trim()) {
      setErrorMsg(
        "Pick a Subject Identity UUID before fetching a live ADB Breathalyzer reading."
      );
      return;
    }
    if (baSubjectKind === "VISITOR_PASS" && !baVisitorPassId.trim()) {
      setErrorMsg(
        "Select an Active Visitor Pass before fetching a live ADB Breathalyzer reading."
      );
      return;
    }

    setAdbCaptureBusy(true);
    try {
      const res = await edgeHardwareRequest<BreathalyzerCheckResponse>(
        edgeHw.baseUrl,
        "/api/v1/edge/hardware/ba/capture-and-submit",
        {
          method: "POST",
          token,
          body: {
            gate_id: baGateId,
            subject_identity_id:
              baSubjectKind === "IDENTITY" ? baIdentityId.trim() : null,
            subject_visitor_pass_id:
              baSubjectKind === "VISITOR_PASS" ? baVisitorPassId.trim() : null,
            analyzer_serial_no: analyzerSerial.trim() || null,
            notes: baNotes.trim() || null,
          },
        }
      );
      setBaBacValue(res.bac_mg_per_100ml);
      setLastBaResult(res);
      if (res.auto_suspended_access) {
        setWarningMsg(
          `USB ADB BA Check ${BA_RESULT_LABELS[res.result]} (${res.bac_mg_per_100ml} mg/100mL): Subject automatically SUSPENDED locally and synced!`
        );
      } else {
        setStatusMsg(
          `USB ADB BA Check cleared at ${humanGateLabel(res.gate_id)}: ${res.bac_mg_per_100ml} mg/100mL PASS.`
        );
      }
      void loadAll();
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, "Failed to capture live reading via USB (ADB)")
      );
    } finally {
      setAdbCaptureBusy(false);
    }
  }

  async function handleQuickBaSubmit(result: BreathalyzerResult) {
    setErrorMsg(null);
    setStatusMsg(null);
    if (baSubjectKind === "IDENTITY" && !baIdentityId.trim()) {
      setErrorMsg("Pick a Subject Identity UUID before recording a Breathalyzer check.");
      return;
    }
    if (baSubjectKind === "VISITOR_PASS" && !baVisitorPassId.trim()) {
      setErrorMsg("Select an Active Visitor Pass before recording a Breathalyzer check.");
      return;
    }

    const bacVal =
      result === "PASS_ZERO_BAC"
        ? 0
        : baBacValue > 0
        ? baBacValue
        : 0.05;

    try {
      const res = await apiRequest<BreathalyzerCheckResponse>(
        "/api/v1/visitors/ba-checks",
        {
          method: "POST",
          token,
          body: {
            gate_id: baGateId,
            analyzer_serial_no: analyzerSerial.trim() || "BA-ALK-SULUR-01",
            subject_identity_id:
              baSubjectKind === "IDENTITY" ? baIdentityId.trim() : null,
            subject_visitor_pass_id:
              baSubjectKind === "VISITOR_PASS" ? baVisitorPassId.trim() : null,
            bac_mg_per_100ml: bacVal,
            result,
            notes: baNotes.trim() || null,
          },
        }
      );
      setLastBaResult(res);
      if (res.auto_suspended_access) {
        setWarningMsg(
          `BA Check ${BA_RESULT_LABELS[res.result]}: Subject automatically SUSPENDED and station access revoked!`
        );
      } else {
        setStatusMsg(
          `BA Check recorded at ${humanGateLabel(res.gate_id)}: 0.00 mg PASS.`
        );
      }
      void loadAll();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to record Breathalyzer check"));
    }
  }

  const activeVisitors = useMemo(
    () =>
      visitorPasses.filter(
        (v) =>
          v.status === "CHECKED_IN_ACTIVE" || v.status === "OVERSTAY_ALERT"
      ),
    [visitorPasses]
  );

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>Visitors, 200-RFID Cards &amp; Gate BA Check</Heading>
          <Text type="supporting" color="secondary">
            Zero-retention offline QR reception, visual 001–200 RFID card assignment &amp; 2-click gate breathalyzer logging
          </Text>
        </VStack>

        <HStack gap={2} wrap="wrap">
          <SegmentedControl
            label="Reception vs Sentry tool switcher"
            value={workspaceTab}
            onChange={(v) => setWorkspaceTab(v as VisitorWorkspaceTab)}
          >
            <SegmentedControlItem
              value="VISITOR_DESK"
              label="Visitor Reception & 200-RFID"
              icon={<VisitorPassIcon width={14} height={14} />}
            />
            <SegmentedControlItem
              value="SENTRY_CHECKS"
              label="BA Check & 60s Override"
              icon={<ShieldIcon width={14} height={14} />}
            />
          </SegmentedControl>
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label="Refresh"
            isLoading={loadingLists}
            onClick={() => void loadAll()}
          />
          <ExcelTemplateToolbar
            templateKey={activeVisitorTemplate?.template_key ?? "VISITOR_PASS"}
            templateTitle={activeVisitorTemplate?.title ?? "Visitor Pass Desk"}
            token={token}
            onImportCompleted={loadAll}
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

      {workspaceTab === "VISITOR_DESK" && (
        <VStack gap={4}>
          <Grid columns={{ minWidth: 380, max: 2 }} gap={4}>
            <VStack gap={3}>
              <Card padding={4}>
                <VStack gap={3}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={1.5}>
                    <VStack gap={0.5}>
                      <Heading level={3}>
                        {activeVisitorTemplate && activeVisitorTemplate.version_no > 1
                          ? activeVisitorTemplate.title
                          : "1. Offline ID / QR Reception"}
                      </Heading>
                      {activeVisitorTemplate && (
                        <Text type="supporting" color="secondary">
                          {activeVisitorTemplate.form_type_label}
                        </Text>
                      )}
                    </VStack>
                    <HStack gap={1} vAlign="center" wrap="wrap">
                      {visitorTemplates.length > 1 && (
                        <Selector
                          placement="below"
                          label="Visitor Form Variant"
                          value={activeVisitorTemplate?.template_key ?? "VISITOR_PASS"}
                          onChange={(v) => v && setSelectedTemplateKey(v)}
                          options={visitorTemplates.map((t) => ({
                            label: t.title,
                            value: t.template_key,
                          }))}
                        />
                      )}
                      {edgeHw?.capabilities.qr_reader_enabled && (
                        <Badge
                          label={`Local PC RAM (${edgeHw.capabilities.workstation_code})`}
                          variant="blue"
                        />
                      )}
                      <Badge label="[Aadhaar Redacted] Policy" variant="green" />
                    </HStack>
                  </HStack>

                  <HStack gap={2} vAlign="center" wrap="wrap">
                    <Button
                      variant="secondary"
                      icon={<QrCodeIcon width={14} height={14} />}
                      label="Scan Aadhaar / QR"
                      onClick={() => setQrScanDialogOpen(true)}
                    />
                    {parsedQr && (
                      <Button
                        variant="ghost"
                        size="sm"
                        label="Clear QR Data"
                        onClick={() => {
                          setOfflineQrPayload("");
                          setParsedQr(null);
                        }}
                      />
                    )}
                  </HStack>

                  {parsedQr && (
                    <Banner
                      status="success"
                      title={`QR Verified · ${parsedQr.id_redaction_marker}`}
                      description={`Name: ${parsedQr.full_name} · Locality: ${parsedQr.locality_city_state ?? "Verified"}${
                        parsedQr.year_of_birth ? ` · YOB: ${parsedQr.year_of_birth}` : ""
                      }`}
                      collapsible={false}
                    />
                  )}

                  <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
                    <SchemaAdaptableField
                      schema={activeSchema}
                      fieldKey="visitor_full_name"
                      fallbackLabel="Visitor Full Name"
                      fallbackPlaceholder="Full name"
                      fallbackRequired={!offlineQrPayload.trim()}
                      value={visitorFullName}
                      onChange={setVisitorFullName}
                    />
                    <SchemaAdaptableField
                      schema={activeSchema}
                      fieldKey="visitor_phone"
                      fallbackLabel="Visitor Mobile"
                      fallbackPlaceholder="10-digit mobile"
                      value={visitorPhone}
                      onChange={setVisitorPhone}
                    />
                    <SchemaAdaptableField
                      schema={activeSchema}
                      fieldKey="locality_summary"
                      fallbackLabel="City / Locality Summary"
                      fallbackPlaceholder="e.g., Sulur, Coimbatore"
                      value={localitySummary}
                      onChange={setLocalitySummary}
                    />
                    <SchemaAdaptableField
                      schema={activeSchema}
                      fieldKey="purpose_of_visit"
                      fallbackLabel="Purpose of Visit"
                      fallbackRequired
                      value={purposeOfVisit}
                      onChange={setPurposeOfVisit}
                    />
                    <Selector
                      placement="below"
                      label="Visit Type (Casual / Service)"
                      value={visitKind}
                      onChange={(v) =>
                        setVisitKind((v as "CASUAL" | "SERVICE") ?? "CASUAL")
                      }
                      options={[
                        { value: "CASUAL", label: "Casual / Personal Visit" },
                        { value: "SERVICE", label: "Service / Official Work" },
                      ]}
                    />
                    <Selector
                      placement="below"
                      label="Visitor Gender"
                      hasClear
                      value={visitorGender || null}
                      onChange={(v) => setVisitorGender(v ?? "")}
                      options={[
                        { value: "Male", label: "Male" },
                        { value: "Female", label: "Female" },
                        { value: "Other", label: "Other" },
                      ]}
                    />
                    <TextInput
                      label="Place of Visit (Quarter / Unit / Shop)"
                      value={placeOfVisit}
                      onChange={setPlaceOfVisit}
                      isOptional
                      placeholder="e.g., MES Office / Qtr 14-B"
                    />
                    <TextInput
                      label="Permanent Address"
                      value={permanentAddress}
                      onChange={setPermanentAddress}
                      isOptional
                      placeholder="Home town / district / state"
                    />
                    <TextInput
                      label="Govt ID / Aadhaar No (12-digit auto-masked)"
                      value={idCardNumber}
                      onChange={setIdCardNumber}
                      isOptional
                      placeholder="Aadhaar masks to XXXX-XXXX-1234"
                    />
                    <TextInput
                      label="Nationality"
                      value={nationality}
                      onChange={setNationality}
                      isOptional
                    />
                    <Time24Input
                      label="Entry Time IST (24H)"
                      value={validFromTime}
                      onChange={(v) => setValidFromTime(v ? v.slice(0, 5) : "08:00")}
                    />
                    <Time24Input
                      label="Expected Exit Time IST (24H)"
                      value={validUntilTime}
                      onChange={(v) => setValidUntilTime(v ? v.slice(0, 5) : "18:00")}
                    />
                  </Grid>
                  <HStack gap={3} wrap="wrap" vAlign="center">
                    <CheckboxInput
                      label="Vehicle RC / DL Visually Checked at Gate"
                      value={rcDlVerified}
                      onChange={setRcDlVerified}
                    />
                    <HStack gap={2} vAlign="center" wrap="wrap">
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={<CameraIcon width={14} height={14} />}
                        label="Capture / Scan Photo"
                        onClick={() => setPhotoCameraOpen(true)}
                      />
                      <label>
                        <Text size="sm" weight="semibold">
                          Or Upload Photo File
                        </Text>
                        <input
                          type="file"
                          accept="image/*"
                          onChange={(e) => {
                            const f = e.target.files?.[0];
                            if (!f) {
                              setUploadedPhotoB64(null);
                              return;
                            }
                            void fileToBase64(f).then(setUploadedPhotoB64);
                          }}
                        />
                      </label>
                      {uploadedPhotoB64 && (
                        <>
                          <img
                            src={`data:image/jpeg;base64,${uploadedPhotoB64}`}
                            alt="Captured visitor preview"
                            style={{
                              width: 44,
                              height: 52,
                              objectFit: "cover",
                              borderRadius: 6,
                            }}
                          />
                          <Button
                            size="sm"
                            variant="ghost"
                            label="Clear Photo"
                            onClick={() => setUploadedPhotoB64(null)}
                          />
                        </>
                      )}
                    </HStack>
                  </HStack>
                </VStack>
              </Card>

              <Card padding={4}>
                <VStack gap={3}>
                  <Heading level={3}>2. Security Zone, Host &amp; Escort</Heading>

                  <VStack gap={1}>
                    <Text type="supporting" weight="semibold">
                      Security Zone Classification
                    </Text>
                    <SegmentedControl
                      label="Visitor security zone"
                      value={assignedZone}
                      onChange={(v) => handleZoneChange(v as SecurityZone)}
                      layout="fill"
                    >
                      {(Object.keys(SECURITY_ZONE_META) as SecurityZone[]).map(
                        (zoneKey) => (
                          <SegmentedControlItem
                            key={zoneKey}
                            value={zoneKey}
                            label={SECURITY_ZONE_META[zoneKey].label}
                          />
                        )
                      )}
                    </SegmentedControl>
                    <Text type="supporting" color="secondary">
                      {SECURITY_ZONE_META[assignedZone].description}
                    </Text>
                  </VStack>

                  {requiresEscort && (
                    <Banner
                      status="warning"
                      title="Mandatory Escort Enforcement Active"
                      description={`${SECURITY_ZONE_META[assignedZone].label} requires linking an authorised station Escort Identity UUID before pass issuance is permitted.`}
                      collapsible={false}
                    />
                  )}

                  {isBuiltinFieldVisible(activeSchema, "granular_subzones", true) && (
                    <VStack gap={1}>
                      <Text type="supporting" weight="semibold">
                        {getBuiltinFieldLabel(
                          activeSchema,
                          "granular_subzones",
                          "Granular Enclave Subzones"
                        )}
                      </Text>
                      <HStack gap={1.5} wrap="wrap">
                        {SUBZONES.map((sz) => {
                          const active = selectedSubzones.includes(sz.code);
                          return (
                            <ToggleButton
                              key={sz.code}
                              label={sz.label}
                              isPressed={active}
                              size="sm"
                              onPressedChange={(sel) =>
                                setSelectedSubzones((prev) =>
                                  sel
                                    ? [...new Set([...prev, sz.code])]
                                    : prev.filter((item) => item !== sz.code)
                                )
                              }
                            />
                          );
                        })}
                      </HStack>
                    </VStack>
                  )}

                  <IdentityPickerField
                    label={getBuiltinFieldLabel(
                      activeSchema,
                      "host_identity_id",
                      "Station Host (Search by Name / Service No / Pass)"
                    )}
                    value={hostIdentityId}
                    onChange={(idVal, picked) => {
                      setHostIdentityId(idVal);
                      if (picked && !hostQuarterOrUnit.trim()) {
                        setHostQuarterOrUnit(
                          picked.quarter_or_address ??
                            picked.unit_or_org ??
                            picked.display_pass_code
                        );
                      }
                    }}
                    token={token}
                    searchFirstMode
                    allowManualUuid={false}
                    isRequired
                  />

                  <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
                    {isBuiltinFieldVisible(activeSchema, "host_quarter_or_unit", true) && (
                      <TextInput
                        label={getBuiltinFieldLabel(
                          activeSchema,
                          "host_quarter_or_unit",
                          "Host Quarter or Unit"
                        )}
                        value={hostQuarterOrUnit}
                        onChange={setHostQuarterOrUnit}
                        isRequired={isBuiltinFieldRequired(
                          activeSchema,
                          "host_quarter_or_unit",
                          true
                        )}
                        isOptional={
                          !isBuiltinFieldRequired(
                            activeSchema,
                            "host_quarter_or_unit",
                            true
                          )
                        }
                        placeholder="e.g., Qtr 14-B or 43 Wing Ops"
                      />
                    )}
                    <Selector
                      placement="below"
                      label={getBuiltinFieldLabel(
                        activeSchema,
                        "checked_in_gate_id",
                        "Check-In Gate Corridor"
                      )}
                      value={checkedInGate}
                      onChange={setCheckedInGate}
                      options={STATION_GATES.map((g) => ({
                        label: humanGateLabel(g),
                        value: g,
                      }))}
                    />
                  </Grid>

                  {(requiresEscort ||
                    isBuiltinFieldVisible(activeSchema, "escort_identity_id", true)) && (
                    <IdentityPickerField
                      label={
                        requiresEscort
                          ? "Mandatory Authorised Escort (Search by Name / Service No / Pass)"
                          : getBuiltinFieldLabel(
                              activeSchema,
                              "escort_identity_id",
                              "Authorised Escort Identity"
                            )
                      }
                      value={escortIdentityId}
                      onChange={(idVal) => setEscortIdentityId(idVal)}
                      token={token}
                      searchFirstMode
                      allowManualUuid={false}
                      isRequired={
                        requiresEscort ||
                        isBuiltinFieldRequired(activeSchema, "escort_identity_id", false)
                      }
                      isOptional={
                        !requiresEscort &&
                        !isBuiltinFieldRequired(activeSchema, "escort_identity_id", false)
                      }
                    />
                  )}

                  <DynamicCustomSections
                    schema={activeSchema}
                    values={customValues}
                    onChangeValue={(fieldKey, nextVal) =>
                      setCustomValues((prev) => ({ ...prev, [fieldKey]: nextVal }))
                    }
                    token={token}
                    targetScope="VISITOR_PASS"
                  />
                </VStack>
              </Card>
            </VStack>

            <VStack gap={3}>
              <Card padding={4}>
                <VStack gap={3}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <VStack gap={0.5}>
                      <Heading level={3}>
                        3. Station RFID Card Assignment (001–200)
                      </Heading>
                      <Text type="supporting" color="secondary">
                        Available: {rfidCounts.available} · Issued: {rfidCounts.issued} · Lost/Retired: {rfidCounts.retiredOrLost}
                      </Text>
                    </VStack>
                    <HStack gap={1.5} wrap="wrap">
                      <Button
                        size="sm"
                        variant="secondary"
                        label={
                          showRfidPool
                            ? "Hide 200-RFID Pool Grid"
                            : "Show 200-RFID Pool"
                        }
                        onClick={() => setShowRfidPool((prev) => !prev)}
                      />
                      <Button
                        size="sm"
                        variant="ghost"
                        label="Run Daily RFID Reset"
                        onClick={() =>
                          void runVisitorRfidDailyReset(token).then(async (r) => {
                            setStatusMsg(
                              `Released ${r.released_count} expired visitor RFID card(s).`
                            );
                            await loadAll();
                          })
                        }
                      />
                      {me.role === "MASTER_ADMIN" && rfidCounts.total === 0 && (
                        <Button
                          size="sm"
                          variant="primary"
                          label="Seed 200-Card Pool (001–200)"
                          onClick={() => void handleSeedRfidPool()}
                        />
                      )}
                    </HStack>
                  </HStack>

                  <Selector
                    placement="below"
                    label="Assign Available RFID Card (Quick Picker)"
                    hasClear
                    placeholder="None (Paper / Slipped Visitor)"
                    value={
                      selectedRfidCard !== null ? String(selectedRfidCard) : null
                    }
                    onChange={(val) =>
                      setSelectedRfidCard(val ? Number(val) : null)
                    }
                    options={visibleRfidCards
                      .filter((c) => c.status === "AVAILABLE")
                      .map((c) => ({
                        value: String(c.card_number),
                        label: `#${String(c.card_number).padStart(3, "0")} — ${RFID_BATCH_LABELS[c.color_batch]}`,
                      }))}
                  />

                  {showRfidPool && (
                    <>
                      <HStack gap={1.5} wrap="wrap">
                        {(
                          [
                            { id: "MATCH_ZONE", label: "Match Selected Zone" },
                            { id: "PINK_DOMESTIC", label: "Pink 001–120" },
                            { id: "AMBER_SCHOOL", label: "Amber 121–160" },
                            { id: "RED_TECHNICAL", label: "Red 161–200" },
                            { id: "AVAILABLE_ONLY", label: "Available Only" },
                            { id: "ALL", label: "All 200 Cards" },
                          ] as const
                        ).map((chip) => (
                          <ToggleButton
                            key={chip.id}
                            label={chip.label}
                            isPressed={rfidFilter === chip.id}
                            size="sm"
                            onPressedChange={() => setRfidFilter(chip.id)}
                          />
                        ))}
                      </HStack>

                      {visibleRfidCards.length === 0 ? (
                        <EmptyState
                          title="No RFID cards in filter"
                          description="Switch filter or seed the 200-card station pool."
                          isCompact
                        />
                      ) : (
                        <div
                          className="afs-rfid-grid"
                          role="listbox"
                          aria-label="200-Card RFID Visual Grid"
                        >
                          {visibleRfidCards.map((card) => {
                            const isAvail = card.status === "AVAILABLE";
                            const isSel = selectedRfidCard === card.card_number;
                            return (
                              <button
                                key={card.card_number}
                                type="button"
                                className={`afs-rfid-tile ${tileBatchClass(
                                  card.color_batch
                                )} ${isSel ? "is-selected" : ""}`}
                                disabled={!isAvail}
                                aria-selected={isSel}
                                aria-label={`RFID Card ${String(card.card_number).padStart(
                                  3,
                                  "0"
                                )} ${RFID_BATCH_LABELS[card.color_batch]} ${
                                  RFID_STATUS_LABELS[card.status]
                                }`}
                                onClick={() =>
                                  setSelectedRfidCard((prev) =>
                                    prev === card.card_number
                                      ? null
                                      : card.card_number
                                  )
                                }
                              >
                                <span>{String(card.card_number).padStart(3, "0")}</span>
                                <span style={{ fontSize: "0.62rem", opacity: 0.85 }}>
                                  {card.status === "AVAILABLE"
                                    ? "FREE"
                                    : card.status === "ISSUED"
                                      ? "OUT"
                                      : "BLK"}
                                </span>
                              </button>
                            );
                          })}
                        </div>
                      )}
                    </>
                  )}

                  <Divider />

                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <VStack gap={0.5}>
                      <Text weight="semibold">
                        Selected RFID Card:{" "}
                        {selectedRfidCard !== null
                          ? `#${String(selectedRfidCard).padStart(3, "0")}`
                          : "None (Paper Slip Only)"}
                      </Text>
                      <Text type="supporting" color="secondary">
                        Pass sealed via Authorizer Face / Fingerprint at Pass Gate
                      </Text>
                    </VStack>

                    <Button
                      variant="primary"
                      size="lg"
                      label="Issue Visitor Pass (Biometric Seal)"
                      isDisabled={
                        !hostIdentityId.trim() ||
                        (requiresEscort && !escortIdentityId.trim())
                      }
                      onClick={handleRequestIssuePass}
                    />
                  </HStack>
                </VStack>
              </Card>

              {printablePass && (
                <Card padding={4}>
                  <VStack gap={3}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <Heading level={3}>Printable Visitor Gate Pass</Heading>
                      <HStack gap={1.5} wrap="wrap">
                        {!printablePass.checked_out_at &&
                          printablePass.status !== "REVOKED" &&
                          printablePass.status !== "EXPIRED" && (
                            <Button
                              size="sm"
                              variant="secondary"
                              icon={<CameraIcon width={14} height={14} />}
                              label="Capture Visitor FRT Bio"
                              onClick={() => setFrtCaptureTarget(printablePass)}
                            />
                          )}
                        <DirectPrintActions
                          token={token}
                          jobTitle={`VisitorPass-${printablePass.pass_number}`}
                          browserPrintLabel="Print Visitor Pass"
                          renderPngBase64={async () =>
                            await renderVisitorPassToPngBase64({
                              pass: printablePass,
                              photoDataUrl: printablePhotoUrl,
                              zoneLabel:
                                SECURITY_ZONE_META[
                                  printablePass.printable_pass_summary.assigned_zone
                                ].label,
                              validFromText: formatIstTimestamp(
                                printablePass.printable_pass_summary.valid_from_ist
                              ),
                              validUntilText: formatIstTimestamp(
                                printablePass.printable_pass_summary.valid_until_ist
                              ),
                            })
                          }
                        />
                      </HStack>
                    </HStack>

                    <div
                      className="afs-printable-pass"
                      data-testid="printable-visitor-pass"
                    >
                      <VStack gap={1.5}>
                        <HStack hAlign="between" vAlign="center">
                          <strong>AFS SULUR · VISITOR GATE PASS</strong>
                          <strong>{printablePass.printable_pass_summary.pass_number}</strong>
                        </HStack>
                        {printablePhotoUrl && (
                          <img
                            src={printablePhotoUrl}
                            alt={`Visitor ${printablePass.visitor_full_name}`}
                            style={{
                              width: 72,
                              height: 84,
                              objectFit: "cover",
                              borderRadius: 6,
                            }}
                          />
                        )}
                        <div>
                          <strong>Visitor:</strong>{" "}
                          {printablePass.printable_pass_summary.visitor_full_name}
                          {printablePass.visitor_gender
                            ? ` (${printablePass.visitor_gender})`
                            : ""}
                        </div>
                        {(printablePass.visit_kind || printablePass.place_of_visit) && (
                          <div>
                            <strong>Visit:</strong> {printablePass.visit_kind ?? "CASUAL"}
                            {printablePass.place_of_visit
                              ? ` · Place: ${printablePass.place_of_visit}`
                              : ""}
                          </div>
                        )}
                        <div>
                          <strong>DPDP-23 Verification:</strong>{" "}
                          {printablePass.printable_pass_summary.id_redaction_status}
                        </div>
                        <div>
                          <strong>Zone &amp; Subzones:</strong>{" "}
                          {
                            SECURITY_ZONE_META[
                              printablePass.printable_pass_summary.assigned_zone
                            ].label
                          }{" "}
                          (
                          {printablePass.printable_pass_summary.granular_subzones.join(
                            ", "
                          ) || "General"}
                          )
                        </div>
                        <div>
                          <strong>RFID Card:</strong>{" "}
                          {printablePass.printable_pass_summary.rfid_card_label ??
                            "No RFID Card"}
                        </div>
                        <div>
                          <strong>Host:</strong>{" "}
                          {printablePass.printable_pass_summary.host_summary}
                        </div>
                        {printablePass.printable_pass_summary.escort_summary && (
                          <div>
                            <strong>Mandatory Escort:</strong>{" "}
                            {printablePass.printable_pass_summary.escort_summary}
                          </div>
                        )}
                        <div>
                          <strong>Valid IST (24H):</strong>{" "}
                          {formatIstTimestamp(
                            printablePass.printable_pass_summary.valid_from_ist
                          )}{" "}
                          →{" "}
                          {formatIstTimestamp(
                            printablePass.printable_pass_summary.valid_until_ist
                          )}
                        </div>
                        <div style={{ fontSize: "0.78rem", opacity: 0.85 }}>
                          <strong>Sealed By:</strong>{" "}
                          {printablePass.printable_pass_summary.approved_by}
                        </div>
                      </VStack>
                    </div>

                    <ApprovalLineageCard
                      lineage={printablePass.approval_lineage}
                      title={`Pass Approval · ${printablePass.pass_number}`}
                    />
                  </VStack>
                </Card>
              )}
            </VStack>
          </Grid>

          <Card padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center">
                <Heading level={3}>Visitor Passes Register</Heading>
                <Badge label={`${visitorPasses.length} loaded`} variant="info" />
              </HStack>

              {visitorPasses.length === 0 ? (
                <EmptyState
                  title="No visitor passes issued yet"
                  description="Issued domestic, school, and escorted technical passes appear here."
                  isCompact
                />
              ) : (
                <Table hasHover density="compact">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Pass No</TableHeaderCell>
                      <TableHeaderCell>Visitor</TableHeaderCell>
                      <TableHeaderCell>Zone &amp; RFID</TableHeaderCell>
                      <TableHeaderCell>Host / Escort</TableHeaderCell>
                      <TableHeaderCell>Valid Until (IST)</TableHeaderCell>
                      <TableHeaderCell>Status</TableHeaderCell>
                      <TableHeaderCell>Actions</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {visitorPasses.map((vp) => (
                      <TableRow key={vp.id}>
                        <TableCell>
                          <Badge label={vp.pass_number} variant="info" />
                        </TableCell>
                        <TableCell>
                          <VStack gap={0}>
                            <Text weight="semibold">{vp.visitor_full_name}</Text>
                            <Text type="supporting" color="secondary">
                              {vp.id_redaction_status}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <HStack gap={1} vAlign="center">
                            <Badge
                              label={SECURITY_ZONE_META[vp.assigned_zone].label}
                              variant={SECURITY_ZONE_META[vp.assigned_zone].badgeVariant}
                            />
                            {vp.rfid_card_label && (
                              <Badge label={vp.rfid_card_label} variant="neutral" />
                            )}
                          </HStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={0}>
                            <Text type="supporting">
                              Host: {vp.host_full_name} ({vp.host_quarter_or_unit})
                            </Text>
                            {vp.escort_full_name && (
                              <Text type="supporting" color="secondary">
                                Escort: {vp.escort_full_name}
                              </Text>
                            )}
                          </VStack>
                        </TableCell>
                        <TableCell>{formatIstTimestamp(vp.valid_until)}</TableCell>
                        <TableCell>
                          <HStack gap={1} wrap="wrap">
                            <Badge
                              label={VISITOR_STATUS_LABELS[vp.status]}
                              variant={
                                vp.status === "CHECKED_IN_ACTIVE"
                                  ? "green"
                                  : vp.status === "OVERSTAY_ALERT"
                                  ? "red"
                                  : "neutral"
                              }
                            />
                            {vp.is_still_not_out && (
                              <Badge label="Still Not Out" variant="red" />
                            )}
                            {vp.biometric_verified_in && (
                              <Badge label="Bio IN" variant="green" />
                            )}
                          </HStack>
                        </TableCell>
                        <TableCell>
                          <HStack gap={1} wrap="wrap">
                            <Button
                              size="sm"
                              variant="ghost"
                              label="Slip"
                              onClick={() => setPrintablePass(vp)}
                            />
                            {!vp.checked_out_at &&
                              vp.status !== "REVOKED" &&
                              vp.status !== "EXPIRED" && (
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  label="FRT Bio"
                                  onClick={() => setFrtCaptureTarget(vp)}
                                />
                              )}
                            {onInspectEntity && (
                              <Button
                                size="sm"
                                variant="secondary"
                                label="Inspect"
                                onClick={() =>
                                  onInspectEntity({ kind: "VISITOR_PASS", data: vp })
                                }
                              />
                            )}
                            {(vp.status === "CHECKED_IN_ACTIVE" ||
                              vp.status === "OVERSTAY_ALERT" ||
                              Boolean(vp.is_still_not_out)) && (
                              <Button
                                size="sm"
                                variant="primary"
                                label="Check Out"
                                onClick={() => void handleCheckoutVisitor(vp)}
                              />
                            )}
                          </HStack>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </VStack>
          </Card>
        </VStack>
      )}

      {workspaceTab === "SENTRY_CHECKS" && (
        <Grid columns={{ minWidth: 380, max: 2 }} gap={4}>
          <Card padding={4}>
            <VStack gap={3}>
              <VStack gap={0.5}>
                <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                  <Heading level={3}>Fast 2-Click Breathalyzer (BA Check)</Heading>
                  {edgeHw?.capabilities.adb_ba_enabled && (
                    <HStack gap={1.5} vAlign="center">
                      <Badge
                        label={
                          adbBadgeMeta(
                            adbStatus?.state ?? edgeHw.capabilities.adb_ba_status,
                            adbStatus?.device_serial ??
                              edgeHw.capabilities.adb_device_serial
                          ).label
                        }
                        variant={
                          adbBadgeMeta(
                            adbStatus?.state ?? edgeHw.capabilities.adb_ba_status,
                            adbStatus?.device_serial ??
                              edgeHw.capabilities.adb_device_serial
                          ).variant
                        }
                      />
                      <Button
                        size="sm"
                        variant="ghost"
                        label="Check USB"
                        onClick={() => void handleRefreshAdbBaStatus()}
                      />
                    </HStack>
                  )}
                </HStack>
                <Text type="supporting" color="secondary">
                  A positive BAC or refused test immediately revokes and suspends gate access until Pass Section reinstatement
                </Text>
              </VStack>

              {edgeHw?.capabilities.adb_ba_enabled && (
                <Card padding={3} variant="blue">
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <VStack gap={0.5}>
                      <Text weight="semibold">
                        SC806 / ABA-2380A USB ADB Breathalyzer Bridge
                      </Text>
                      <Text type="supporting" color="secondary">
                        {adbStatus?.device_model
                          ? `Device ${adbStatus.device_model} (${adbStatus.device_serial ?? "USB"})${adbStatus.battery_level !== null && adbStatus.battery_level !== undefined ? ` · Battery ${adbStatus.battery_level}%` : ""}`
                          : "Pull latest BAC measurement directly over wired USB ADB and enforce gate rules"}
                      </Text>
                    </VStack>
                    <Button
                      variant="primary"
                      label="Fetch Live BA Reading via USB (ADB)"
                      isLoading={adbCaptureBusy}
                      isDisabled={adbCaptureBusy}
                      onClick={() => void handleCaptureAdbBa()}
                    />
                  </HStack>
                </Card>
              )}

              <Card padding={3} variant="muted">
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <Text weight="semibold">
                      Recently Punched FRT Users ({recentPunches.length})
                    </Text>
                    <Button
                      size="sm"
                      variant="ghost"
                      label="Reload Punches"
                      onClick={() => void loadAll()}
                    />
                  </HStack>
                  {recentPunches.length === 0 ? (
                    <Text type="supporting" color="secondary">
                      No FRT gate punches recorded yet. As soon as a user scans at FRT #1 or FRT #2, they appear here and on the SC806 BA screen.
                    </Text>
                  ) : (
                    <HStack gap={1.5} wrap="wrap">
                      {recentPunches.slice(0, 6).map((punch) => {
                        const selected =
                          baSubjectKind === "IDENTITY" &&
                          baIdentityId === punch.identity_id;
                        const label = punch.rank_or_title
                          ? `${punch.rank_or_title} ${punch.full_name}`
                          : punch.full_name;
                        return (
                          <Button
                            key={punch.tx_id}
                            size="sm"
                            variant={selected ? "primary" : "secondary"}
                            label={`${label} (${punch.display_pass_code} · ${humanGateLabel(punch.gate_id)})`}
                            onClick={() =>
                              void handleSelectRecentPunchForBa(punch)
                            }
                          />
                        );
                      })}
                    </HStack>
                  )}
                </VStack>
              </Card>

              <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
                <Selector
                  placement="below"
                  label="Gate Location"
                  value={baGateId}
                  onChange={setBaGateId}
                  options={STATION_GATES.map((g) => ({
                    label: humanGateLabel(g),
                    value: g,
                  }))}
                />
                <TextInput
                  label="Alcometer Serial No"
                  value={analyzerSerial}
                  onChange={setAnalyzerSerial}
                />
              </Grid>

              <SegmentedControl
                label="BA Check Subject Type"
                value={baSubjectKind}
                onChange={(v) =>
                  setBaSubjectKind(v as "IDENTITY" | "VISITOR_PASS")
                }
              >
                <SegmentedControlItem
                  value="IDENTITY"
                  label="Station Pass Holder"
                />
                <SegmentedControlItem
                  value="VISITOR_PASS"
                  label="Active Visitor Pass"
                />
              </SegmentedControl>

              {baSubjectKind === "IDENTITY" ? (
                <IdentityPickerField
                  label="Subject Identity UUID"
                  value={baIdentityId}
                  onChange={(idVal) => setBaIdentityId(idVal)}
                  token={token}
                  isRequired
                />
              ) : (
                <Selector
                  placement="below"
                  label="Active Visitor Pass"
                  value={baVisitorPassId}
                  onChange={setBaVisitorPassId}
                  options={
                    activeVisitors.length > 0
                      ? activeVisitors.map((vp) => ({
                          label: `${vp.pass_number} · ${vp.visitor_full_name}`,
                          value: vp.id,
                        }))
                      : [{ label: "No active visitor passes", value: "" }]
                  }
                />
              )}

              <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
                <NumberInput
                  label="Measured BAC (mg / 100 mL)"
                  value={baBacValue}
                  onChange={setBaBacValue}
                  min={0}
                  max={500}
                  step={0.01}
                />
                <TextInput
                  label="Sentry Duty Remarks"
                  value={baNotes}
                  onChange={setBaNotes}
                  isOptional
                  placeholder="Optional observation note"
                />
              </Grid>

              <HStack gap={2} wrap="wrap">
                <Button
                  variant="primary"
                  label="Log 0.00 PASS (Clear)"
                  onClick={() => void handleQuickBaSubmit("PASS_ZERO_BAC")}
                />
                <Button
                  variant="destructive"
                  label="Log POSITIVE FAIL (Auto-Suspend)"
                  onClick={() => void handleQuickBaSubmit("FAIL_POSITIVE_BAC")}
                />
                <Button
                  variant="secondary"
                  label="Log TEST REFUSED (Auto-Suspend)"
                  onClick={() => void handleQuickBaSubmit("REFUSED_TEST")}
                />
              </HStack>

              {lastBaResult && (
                <Card padding={3} variant="muted">
                  <MetadataList columns={2}>
                    <MetadataListItem label="Last BA Result">
                      {BA_RESULT_LABELS[lastBaResult.result]}
                    </MetadataListItem>
                    <MetadataListItem label="BAC Reading">
                      {lastBaResult.bac_mg_per_100ml} mg/100mL
                    </MetadataListItem>
                    <MetadataListItem label="Auto-Suspended">
                      {lastBaResult.auto_suspended_access ? "YES" : "NO"}
                    </MetadataListItem>
                    <MetadataListItem label="Recorded At">
                      {formatIstTimestamp(lastBaResult.checked_at)}
                    </MetadataListItem>
                  </MetadataList>
                </Card>
              )}
            </VStack>
          </Card>

          <Card padding={4}>
            <VStack gap={3}>
              <VStack gap={0.5}>
                <Heading level={3}>60-Second Cooldown Sentry Override</Heading>
                <Text type="supporting" color="secondary">
                  Authorizes an immediate second scan within the 60s duplicate protection window with Authorizer biometric approval
                </Text>
              </VStack>

              <IdentityPickerField
                label="Subject Identity UUID"
                value={overrideIdentityId}
                onChange={(idVal) => setOverrideIdentityId(idVal)}
                token={token}
                isRequired
              />

              <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
                <Selector
                  placement="below"
                  label="Target FRT Reader Serial"
                  value={overrideDeviceSerial}
                  onChange={setOverrideDeviceSerial}
                  options={
                    devices.length > 0
                      ? devices.map((d) => ({
                          label: `${d.serial_number} (${humanGateLabel(d.gate_id)})`,
                          value: d.serial_number,
                        }))
                      : [{ label: "No FRT terminals registered yet", value: "" }]
                  }
                />
                <Selector
                  placement="below"
                  label="Forced Direction"
                  value={overrideDirection}
                  onChange={(v) => setOverrideDirection(v as "IN" | "OUT")}
                  options={[
                    { label: "Force ENTRY (IN)", value: "IN" },
                    { label: "Force EXIT (OUT)", value: "OUT" },
                  ]}
                />
              </Grid>

              <TextInput
                label="Operational Reason Note"
                value={overrideReason}
                onChange={setOverrideReason}
                isRequired
                placeholder="e.g., Forgot item immediately inside gate"
              />

              <HStack hAlign="end">
                <Button
                  variant="primary"
                  label="Seal & Execute Cooldown Override"
                  isDisabled={
                    !overrideIdentityId.trim() ||
                    !overrideDeviceSerial.trim() ||
                    overrideReason.trim().length < 3
                  }
                  onClick={() => setPendingBioKind("COOLDOWN_OVERRIDE")}
                />
              </HStack>
            </VStack>
          </Card>
        </Grid>
      )}

      <BiometricApproverModal
        isOpen={pendingBioKind !== null}
        actionLabel={
          pendingBioKind === "COOLDOWN_OVERRIDE"
            ? `Override 60s Cooldown (${overrideDirection}) on ${overrideDeviceSerial}`
            : `Issue Visitor Pass (${SECURITY_ZONE_META[assignedZone].label})`
        }
        expectedAction="PASS_APPROVAL"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setPendingBioKind(null)}
      />

      <OfflineQrFetchDialog
        isOpen={qrScanDialogOpen}
        onClose={() => setQrScanDialogOpen(false)}
        token={token}
        onApplyDetails={(details) => {
          setOfflineQrPayload(details.rawQrPayload ?? "");
          setParsedQr({
            verified_offline_qr: Boolean(details.rawQrPayload),
            full_name: details.fullName,
            gender: details.gender,
            year_of_birth: details.yearOfBirth,
            locality_city_state: details.permanentAddress,
            id_redaction_marker: "[Aadhaar Redacted]",
            embedded_photo_b64: details.photoB64 ?? null,
          });
          setVisitorFullName(details.fullName);
          if (details.permanentAddress) {
            setLocalitySummary(details.permanentAddress);
            setPermanentAddress(details.permanentAddress);
          }
          if (details.gender) {
            setVisitorGender(details.gender);
          }
          if (details.photoB64) {
            setUploadedPhotoB64(details.photoB64);
          }
          setStatusMsg(
            `${details.redactionMarker} Loaded verified details for "${details.fullName}".`
          );
        }}
      />

      <WebcamPhotoCaptureDialog
        isOpen={photoCameraOpen}
        token={token}
        onClose={() => setPhotoCameraOpen(false)}
        onCapturePhoto={(b64) => {
          setUploadedPhotoB64(b64);
          setStatusMsg("Captured visitor photo from desk camera / USB scanner.");
        }}
      />

      {frtCaptureTarget && (
        <TimedFrtCaptureDialog
          isOpen={frtCaptureTarget !== null}
          token={token}
          subjectKind="VISITOR"
          subjectId={frtCaptureTarget.id}
          subjectLabel={`${frtCaptureTarget.pass_number} · ${frtCaptureTarget.visitor_full_name}`}
          subjectPin={frtCaptureTarget.device_pin ?? null}
          devices={devices}
          onClose={() => setFrtCaptureTarget(null)}
          onCredentialsChanged={loadAll}
        />
      )}
    </VStack>
  );
}
