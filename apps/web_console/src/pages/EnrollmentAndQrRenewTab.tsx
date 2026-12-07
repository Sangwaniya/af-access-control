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
import { NumberInput } from "@astryxdesign/core/NumberInput";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { SelectableCard } from "@astryxdesign/core/SelectableCard";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Step, Stepper } from "@astryxdesign/core/Stepper";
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
import { apiRequest } from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type BatchQrRenewResponse,
  type CustomFieldDefinition,
  type DeviceResponse,
  type EnrollmentModule,
  type GateAccessWindowResponse,
  type GatePermissionInput,
  type IdentityDetailResponse,
  type OperatorMeResponse,
  type PoliceVerificationStatus,
  type ResidencyType,
  type SponsorType,
  type StationCategory,
  type StationPolicyPayload,
} from "../api/types";
import { ApprovalLineageCard } from "../components/ApprovalLineageCard";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  CameraIcon,
  ClockIcon,
  IdBadgeIcon,
  QrCodeIcon,
  RefreshIcon,
} from "../components/Icons";
import { IdentityPickerField } from "../components/IdentityPickerField";
import { OfflineQrFetchDialog } from "../components/OfflineQrFetchDialog";
import { ShiftManagerDialog } from "../components/ShiftManagerDialog";
import {
  SupportingDocsPanel,
  type StagedSupportingDocument,
} from "../components/SupportingDocsPanel";
import { TimedFrtCaptureDialog } from "../components/TimedFrtCaptureDialog";
import { VerifyingOfficersModal } from "../components/VerifyingOfficersModal";
import {
  buildGateShiftOptions,
  getAllAvailableLocalShifts,
  LOCAL_PREFIX,
  resolvePermissionsAndLocalSchedules,
  type SavedShiftDefinition,
} from "../utils/shiftWindows";
import {
  ENROLLMENT_MODULE_META,
  formatDaysUntil,
  humanCategoryLabel,
  humanGateDescription,
  humanGateLabel,
  IDENTITY_STATUS_LABELS,
  PV_STATUS_LABELS,
  RESIDENCY_LABELS,
  SPONSOR_TYPE_LABELS,
  toIsoDateString,
} from "../utils/humanLabels";

interface EnrollmentAndQrRenewTabProps {
  me: OperatorMeResponse;
  token: string;
  activePolicy: StationPolicyPayload | null;
  refreshSignal?: number;
  onInspectEntity?: (entity: InspectedEntity) => void;
}

type WorkspaceMode = "WIZARD" | "QR_RENEWAL" | "DIRECTORY";

interface QueuedQrSlip {
  qr_token: string;
  identity: IdentityDetailResponse;
}

type PendingBioAction =
  | { kind: "CREATE_IDENTITY" }
  | { kind: "BATCH_QR_RENEW" };

const ALL_MODULES: EnrollmentModule[] = [
  "MASTER_PERSONNEL",
  "DEPENDENT_FAMILY",
  "DOMESTIC_AND_GUEST",
  "CONTRACTOR_INSTITUTIONAL",
  "SCHOOL_AND_VETERAN",
];

const MODULE_CATEGORIES: Record<EnrollmentModule, StationCategory[]> = {
  MASTER_PERSONNEL: [
    "IAF_SERVING",
    "DEFENCE_CIVILIAN",
    "ALLIED_FORCE_DRDO",
    "DSC_PERSONNEL",
  ],
  DEPENDENT_FAMILY: ["FAMILY_DEPENDENT"],
  DOMESTIC_AND_GUEST: ["DOMESTIC_SERVANT", "QUARTER_GUEST"],
  CONTRACTOR_INSTITUTIONAL: [
    "MES_WORKER",
    "PARTNER_AGENCY",
    "COMMERCIAL_SHOP_MESS",
  ],
  SCHOOL_AND_VETERAN: ["SCHOOL_GUARDIAN_STUDENT", "EX_SERVICEMAN"],
};

const FAMILY_RELATION_PRESETS = [
  { value: "SPOUSE", label: "Spouse (Husband / Wife)" },
  { value: "SON", label: "Son" },
  { value: "DAUGHTER", label: "Daughter" },
  { value: "FATHER", label: "Father" },
  { value: "MOTHER", label: "Mother" },
  { value: "OTHER_DEPENDENT", label: "Other Dependent / Relative" },
] as const;

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

function addDaysIso(days: number): string {
  const dt = new Date();
  dt.setUTCDate(dt.getUTCDate() + days);
  return dt.toISOString().slice(0, 10);
}

function endOfMonthIso(): string {
  const now = new Date();
  const lastDay = new Date(Date.UTC(now.getUTCFullYear(), now.getUTCMonth() + 1, 0));
  return lastDay.toISOString().slice(0, 10);
}

function defaultGatesForModule(mod: EnrollmentModule): Record<string, GatePermissionInput> {
  const map: Record<string, GatePermissionInput> = {};
  const defaults =
    mod === "MASTER_PERSONNEL"
      ? new Set(["G2_MAIN", "G3_KADAMPADI", "G5_TECH"])
      : mod === "SCHOOL_AND_VETERAN"
      ? new Set(["G2_MAIN", "G4_KV_SCHOOL", "G6_WELFARE"])
      : new Set(["G2_MAIN", "G3_KADAMPADI"]);
  for (const gateId of STATION_GATES) {
    map[gateId] = {
      gate_id: gateId,
      window_code: null,
      is_allowed: defaults.has(gateId),
    };
  }
  return map;
}

export function EnrollmentAndQrRenewTab({
  me,
  token,
  activePolicy,
  refreshSignal = 0,
  onInspectEntity,
}: EnrollmentAndQrRenewTabProps) {
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>("WIZARD");
  const [wizardStep, setWizardStep] = useState<number>(0);

  const [windows, setWindows] = useState<GateAccessWindowResponse[]>([]);
  const [devices, setDevices] = useState<DeviceResponse[]>([]);
  const [localShifts, setLocalShifts] = useState<SavedShiftDefinition[]>(() =>
    getAllAvailableLocalShifts()
  );
  const [shiftManagerOpen, setShiftManagerOpen] = useState(false);
  const [bulkShiftCode, setBulkShiftCode] = useState("");

  const [module, setModule] = useState<EnrollmentModule>("MASTER_PERSONNEL");
  const [category, setCategory] = useState<StationCategory>("IAF_SERVING");
  const [fullName, setFullName] = useState("");
  const [serviceNo, setServiceNo] = useState("");
  const [rankOrTitle, setRankOrTitle] = useState("");
  const [unitOrOrg, setUnitOrOrg] = useState("");
  const [tradeOrBranch, setTradeOrBranch] = useState("");
  const [residencyType, setResidencyType] = useState<ResidencyType>("INSIDE_QUARTER");
  const [quarterOrAddress, setQuarterOrAddress] = useState("");
  const [phone, setPhone] = useState("");
  const [rfidCardNo, setRfidCardNo] = useState("");
  const [govIdVerifiedOffline, setGovIdVerifiedOffline] = useState(true);
  const [govIdType, setGovIdType] = useState("Station ID / Offline Verification");
  const [validFrom, setValidFrom] = useState<string>(() => todayIso());
  const [validUntil, setValidUntil] = useState<string>(() => addDaysIso(1827));

  const [sponsorId, setSponsorId] = useState("");
  const [selectedSponsor, setSelectedSponsor] =
    useState<IdentityDetailResponse | null>(null);
  const [sponsorType, setSponsorType] = useState<SponsorType>("AF_PERSONNEL");
  const [familyRelationPreset, setFamilyRelationPreset] =
    useState<string>("SPOUSE");
  const [relationshipLabel, setRelationshipLabel] = useState("SPOUSE");
  const [quarterNo, setQuarterNo] = useState("");
  const [isGovtEmployee, setIsGovtEmployee] = useState(false);
  const [qrFetchOpen, setQrFetchOpen] = useState(false);

  const [pvStatus, setPvStatus] = useState<PoliceVerificationStatus>("VERIFIED");
  const [pvReferenceNo, setPvReferenceNo] = useState("");
  const [pvValidUntil, setPvValidUntil] = useState<string>(() => addDaysIso(365));
  const [orgPrefix, setOrgPrefix] = useState("");

  const [echsOrPpoNo, setEchsOrPpoNo] = useState("");
  const [schoolCode, setSchoolCode] = useState("KVS-SULUR");
  const [studentRoll, setStudentRoll] = useState("");
  const [dormantStudent, setDormantStudent] = useState(false);
  const [relationToStudent, setRelationToStudent] = useState("PARENT");
  const [studentClassSection, setStudentClassSection] = useState("");

  const [customValues, setCustomValues] = useState<Record<string, unknown>>({});

  const [gatePerms, setGatePerms] = useState<Record<string, GatePermissionInput>>(() =>
    defaultGatesForModule("MASTER_PERSONNEL")
  );

  const [selectedDeskSerial, setSelectedDeskSerial] = useState<string>("ESSL-SULUR-001");
  const [lastCreatedIdentity, setLastCreatedIdentity] =
    useState<IdentityDetailResponse | null>(null);
  const [stagedDocs, setStagedDocs] = useState<StagedSupportingDocument[]>([]);
  const [frtModalFactor, setFrtModalFactor] = useState<"FACE" | "FINGERPRINT" | null>(null);
  const [frtModalOpen, setFrtModalOpen] = useState(false);
  const [officersModalOpen, setOfficersModalOpen] = useState(false);

  const [qrScanInput, setQrScanInput] = useState("");
  const [qrResolving, setQrResolving] = useState(false);
  const [scannedQueue, setScannedQueue] = useState<QueuedQrSlip[]>([]);
  const [batchNewValidUntil, setBatchNewValidUntil] = useState<string>(() => addDaysIso(180));

  const [dirNameQuery, setDirNameQuery] = useState("");
  const [dirPassQuery, setDirPassQuery] = useState("");
  const [dirCatFilter, setDirCatFilter] = useState<string>("");
  const [directoryRows, setDirectoryRows] = useState<IdentityDetailResponse[]>([]);
  const [dirLoading, setDirLoading] = useState(false);

  const [bioAction, setBioAction] = useState<PendingBioAction | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [warningMsg, setWarningMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const policyMaxDays = useMemo(() => {
    const fromPolicy = activePolicy?.max_validity_days_by_category?.[category];
    if (typeof fromPolicy === "number" && fromPolicy > 0) {
      return fromPolicy;
    }
    return ENROLLMENT_MODULE_META[module].defaultValidityDays;
  }, [activePolicy, category, module]);

  const activeCustomFields: CustomFieldDefinition[] = useMemo(() => {
    return (activePolicy?.custom_field_definitions ?? []).filter(
      (f) => f.is_active && f.applies_to_modules.includes(module)
    );
  }, [activePolicy, module]);

  const deskOptions = useMemo(() => {
    const enrollDevs = devices.filter(
      (d) =>
        d.is_enabled &&
        (d.operational_mode === "ENROLLMENT_DESK" ||
          d.operational_mode === "PASS_GATE_ENROLL_IN")
    );
    const list = enrollDevs.length > 0 ? enrollDevs : devices;
    if (list.length === 0) {
      return [{ label: "ESSL-SULUR-001 (Pass Gate Desk)", value: "ESSL-SULUR-001" }];
    }
    return list.map((d) => ({
      label: `${d.serial_number} · ${d.display_name}`,
      value: d.serial_number,
    }));
  }, [devices]);

  const loadReferenceData = useCallback(async () => {
    try {
      const [wins, devs] = await Promise.all([
        apiRequest<GateAccessWindowResponse[]>("/api/v1/access-windows", { token }).catch(
          () => []
        ),
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }).catch(() => []),
      ]);
      setWindows(wins);
      setDevices(devs);
      const firstDesk = devs.find(
        (d) =>
          d.is_enabled &&
          (d.operational_mode === "ENROLLMENT_DESK" ||
            d.operational_mode === "PASS_GATE_ENROLL_IN")
      );
      if (firstDesk) {
        setSelectedDeskSerial((prev) => prev || firstDesk.serial_number);
      }
    } catch {
      // Non-fatal reference fetch
    }
  }, [token]);

  const loadDirectory = useCallback(async () => {
    setDirLoading(true);
    try {
      const rows = await apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
        token,
        params: {
          full_name: dirNameQuery.trim() || undefined,
          display_pass_code: dirPassQuery.trim().toUpperCase() || undefined,
          category: dirCatFilter || undefined,
          limit: 100,
        },
      });
      setDirectoryRows(rows);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load Pass Directory"));
    } finally {
      setDirLoading(false);
    }
  }, [token, dirNameQuery, dirPassQuery, dirCatFilter]);

  useEffect(() => {
    void loadReferenceData();
  }, [loadReferenceData]);

  useEffect(() => {
    void loadDirectory();
  }, [loadDirectory, refreshSignal]);

  function handleSelectModule(nextMod: EnrollmentModule) {
    setModule(nextMod);
    const cats = MODULE_CATEGORIES[nextMod];
    const nextCat = cats[0] ?? "IAF_SERVING";
    setCategory(nextCat);

    const days =
      activePolicy?.max_validity_days_by_category?.[nextCat] ??
      ENROLLMENT_MODULE_META[nextMod].defaultValidityDays;
    setValidUntil(addDaysIso(days));

    if (nextMod === "MASTER_PERSONNEL" || nextMod === "DEPENDENT_FAMILY") {
      setResidencyType("INSIDE_QUARTER");
    } else if (nextMod === "CONTRACTOR_INSTITUTIONAL") {
      setResidencyType("OUTSIDE_CIVIL");
      setSponsorType("LABOUR_SUPERVISOR");
      setRelationshipLabel("CONTRACT_WORKER");
      setPvStatus(activePolicy?.provisional_pv_allowed ? "PROVISIONAL_ONLINE" : "VERIFIED");
    } else if (nextMod === "DOMESTIC_AND_GUEST") {
      setResidencyType("OUTSIDE_CIVIL");
      setSponsorType("AF_PERSONNEL");
      setRelationshipLabel("DOMESTIC_HELPER");
      setPvStatus("VERIFIED");
    } else {
      setResidencyType("OUTSIDE_CIVIL");
    }

    if (nextMod === "DEPENDENT_FAMILY") {
      setRankOrTitle("");
      setUnitOrOrg("");
      setTradeOrBranch("");
      setSponsorType("AF_PERSONNEL");
      setFamilyRelationPreset("SPOUSE");
      setRelationshipLabel("SPOUSE");
    }

    setGatePerms(defaultGatesForModule(nextMod));
  }

  function handleSelectCategory(nextCat: StationCategory) {
    setCategory(nextCat);
    const days =
      activePolicy?.max_validity_days_by_category?.[nextCat] ??
      ENROLLMENT_MODULE_META[module].defaultValidityDays;
    setValidUntil(addDaysIso(days));
    if (nextCat === "QUARTER_GUEST") {
      setRelationshipLabel("QUARTER_GUEST");
    }
  }

  function handleValidateStep0(): string | null {
    if (module === "DEPENDENT_FAMILY" && !sponsorId.trim()) {
      return "Search and select the linked Sponsor Employee before continuing.";
    }
    if (module === "DEPENDENT_FAMILY" && !relationshipLabel.trim()) {
      return "Select or specify how the dependent is connected with the employee.";
    }
    if (!fullName.trim()) {
      return "Enter the pass holder's full name before continuing.";
    }
    if (module === "DEPENDENT_FAMILY" && !quarterOrAddress.trim()) {
      return "Enter or fetch the dependent's Permanent Address before continuing.";
    }
    if (module === "MASTER_PERSONNEL" && !serviceNo.trim()) {
      return "Service Number or Employee ID is mandatory for Station Personnel.";
    }
    if (module === "CONTRACTOR_INSTITUTIONAL" && !serviceNo.trim()) {
      return "Contractor Worker ID / Permit Reference is required for Contractors.";
    }
    if (module === "SCHOOL_AND_VETERAN" && category === "EX_SERVICEMAN" && !echsOrPpoNo.trim() && !serviceNo.trim()) {
      return "Provide ECHS Card / PPO Number or Service Number for Ex-Servicemen.";
    }
    if (
      module === "SCHOOL_AND_VETERAN" &&
      category === "SCHOOL_GUARDIAN_STUDENT" &&
      (!schoolCode.trim() || !studentRoll.trim())
    ) {
      return "School Code and Student Roll Number are required for KV School passes.";
    }
    for (const cf of activeCustomFields) {
      if (cf.required) {
        const val = customValues[cf.field_key];
        if (val === undefined || val === null || String(val).trim() === "") {
          return `Station policy requires custom field "${cf.label}".`;
        }
      }
    }
    return null;
  }

  function handleAdvanceToStep1() {
    setErrorMsg(null);
    const issue = handleValidateStep0();
    if (issue) {
      setErrorMsg(issue);
      return;
    }
    setWizardStep(1);
  }

  function handleAdvanceToStep2() {
    setErrorMsg(null);
    if (
      (module === "DEPENDENT_FAMILY" || module === "DOMESTIC_AND_GUEST") &&
      !sponsorId.trim()
    ) {
      setErrorMsg("Link a valid Sponsor Identity UUID before advancing to biometric seal.");
      return;
    }
    setWizardStep(2);
  }

  function buildEnrollPayload(): Record<string, unknown> {
    const cleanedCustom: Record<string, unknown> = {};
    for (const cf of activeCustomFields) {
      const val = customValues[cf.field_key];
      if (val !== undefined && val !== null && String(val).trim() !== "") {
        cleanedCustom[cf.field_key] = val;
      }
    }

    const { backendPermissions, localSchedules } =
      resolvePermissionsAndLocalSchedules(
        Object.values(gatePerms),
        windows,
        localShifts
      );
    if (Object.keys(localSchedules).length > 0) {
      cleanedCustom.local_shift_schedules = localSchedules;
    }

    const base: Record<string, unknown> = {
      full_name: fullName.trim(),
      rank_or_title: rankOrTitle.trim() || null,
      unit_or_org: unitOrOrg.trim() || null,
      trade_or_branch: tradeOrBranch.trim() || null,
      residency_type: residencyType,
      quarter_or_address: quarterOrAddress.trim() || null,
      phone: phone.trim() || null,
      rfid_card_no: rfidCardNo.trim() || null,
      gov_id_verified_offline: govIdVerifiedOffline,
      gov_id_type: govIdType.trim() || null,
      valid_from: validFrom,
      valid_until: validUntil,
      gate_permissions: backendPermissions,
      custom_metadata: cleanedCustom,
    };

    if (module === "MASTER_PERSONNEL") {
      return {
        ...base,
        enrollment_module: module,
        category,
        service_or_emp_no: serviceNo.trim().toUpperCase(),
      };
    }

    if (module === "DEPENDENT_FAMILY") {
      return {
        ...base,
        rank_or_title: null,
        unit_or_org: null,
        trade_or_branch: null,
        enrollment_module: module,
        category: "FAMILY_DEPENDENT",
        sponsor_identity_id: sponsorId.trim(),
        sponsor_type: sponsorType,
        relationship_label: relationshipLabel.trim() || "DEPENDENT",
        quarter_no: quarterNo.trim() || null,
        service_or_emp_no: null,
        is_govt_employee: isGovtEmployee,
      };
    }

    if (module === "DOMESTIC_AND_GUEST") {
      return {
        ...base,
        enrollment_module: module,
        category,
        service_or_emp_no: serviceNo.trim() || null,
        pv_status: pvStatus,
        pv_reference_no: pvReferenceNo.trim() || null,
        pv_valid_until: pvStatus === "NOT_REQUIRED" ? null : pvValidUntil || null,
        sponsors: [
          {
            sponsor_identity_id: sponsorId.trim(),
            sponsor_type: sponsorType,
            relationship_label: relationshipLabel.trim() || "DOMESTIC_HELPER",
            quarter_no: quarterNo.trim() || null,
            is_primary_sponsor: true,
          },
        ],
      };
    }

    if (module === "CONTRACTOR_INSTITUTIONAL") {
      return {
        ...base,
        enrollment_module: module,
        category,
        org_prefix: orgPrefix.trim().toUpperCase() || null,
        service_or_emp_no: serviceNo.trim().toUpperCase() || null,
        sponsor_type: sponsorType,
        relationship_label: relationshipLabel.trim() || "CONTRACT_WORKER",
        pv_status: pvStatus,
        pv_reference_no: pvReferenceNo.trim() || null,
        pv_valid_until: pvStatus === "NOT_REQUIRED" ? null : pvValidUntil || null,
      };
    }

    return {
      ...base,
      enrollment_module: "SCHOOL_AND_VETERAN",
      category,
      echs_or_ppo_no: echsOrPpoNo.trim() || null,
      service_or_emp_no: serviceNo.trim() || null,
      school_code: schoolCode.trim() || null,
      student_roll: studentRoll.trim() || null,
      dormant_student: category === "SCHOOL_GUARDIAN_STUDENT" && dormantStudent,
      relation_to_student:
        category === "SCHOOL_GUARDIAN_STUDENT" ? relationToStudent.trim() || null : null,
      student_class_section:
        category === "SCHOOL_GUARDIAN_STUDENT" ? studentClassSection.trim() || null : null,
    };
  }

  async function handleConfirmBiometricAction(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!bioAction) return;
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      if (bioAction.kind === "CREATE_IDENTITY") {
        const created = await apiRequest<IdentityDetailResponse>("/api/v1/identities", {
          method: "POST",
          token,
          approverTicket: ticket,
          body: buildEnrollPayload(),
        });
        for (const doc of stagedDocs) {
          await apiRequest(`/api/v1/identities/${created.id}/documents`, {
            method: "POST",
            token,
            body: {
              doc_title: doc.doc_title,
              doc_kind: doc.doc_kind,
              original_filename: doc.original_filename,
              mime_type: doc.mime_type,
              content_b64: doc.content_b64,
            },
          });
        }
        setStagedDocs([]);
        setLastCreatedIdentity(created);
        setStatusMsg(
          `Pass ${created.display_pass_code} (${created.full_name}) enrolled & counted INSIDE at Pass Section (PIN ${created.device_pin ?? "Pending"}). Timed FRT Capture ready below.`
        );
        setBioAction(null);
        if (created.device_pin !== null) {
          setFrtModalFactor("FACE");
          setFrtModalOpen(true);
        }
        void loadDirectory();
        return;
      }

      if (bioAction.kind === "BATCH_QR_RENEW") {
        const resp = await apiRequest<BatchQrRenewResponse>(
          "/api/v1/lifecycle/batch-renew",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              qr_tokens: scannedQueue.map((item) => item.qr_token),
              new_valid_until: batchNewValidUntil,
            },
          }
        );
        setStatusMsg(
          `Batch renewed ${resp.renewed_count} pass(es) until ${batchNewValidUntil}: ${resp.renewed_pass_codes.join(", ")}`
        );
        setScannedQueue([]);
        setBioAction(null);
        void loadDirectory();
      }
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Biometric sealed operation failed"));
    }
  }

  async function handleResolveQrToken() {
    const raw = qrScanInput.trim();
    if (!raw) return;
    setQrResolving(true);
    setErrorMsg(null);
    setWarningMsg(null);
    try {
      const resolved = await apiRequest<IdentityDetailResponse>(
        "/api/v1/lifecycle/qr-slip/resolve",
        {
          method: "POST",
          token,
          body: { qr_token: raw },
        }
      );
      setScannedQueue((prev) => {
        if (prev.some((q) => q.identity.id === resolved.id)) {
          setWarningMsg(
            `${resolved.display_pass_code} (${resolved.full_name}) is already in the renewal queue.`
          );
          return prev;
        }
        if (prev.length >= 100) {
          setWarningMsg("Batch queue reached 100-pass maximum per seal.");
          return prev;
        }
        return [...prev, { qr_token: raw, identity: resolved }];
      });
      setQrScanInput("");
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to decode signed QR slip token"));
    } finally {
      setQrResolving(false);
    }
  }

  const permittedGateCount = Object.values(gatePerms).filter((g) => g.is_allowed).length;
  const globalShiftOptions = useMemo(
    () => buildGateShiftOptions("G2_MAIN", windows, localShifts),
    [windows, localShifts]
  );

  function handleApplyBulkShift(shiftVal: string) {
    setBulkShiftCode(shiftVal);
    setGatePerms((prev) => {
      const next: Record<string, GatePermissionInput> = {};
      for (const g of STATION_GATES) {
        const cur = prev[g] ?? {
          gate_id: g,
          window_code: null,
          is_allowed: false,
        };
        next[g] = {
          ...cur,
          window_code: cur.is_allowed ? shiftVal || null : cur.window_code,
        };
      }
      return next;
    });
  }

  return (
    <VStack gap={4}>
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <HStack gap={2} vAlign="center" wrap="wrap">
            <Heading level={2}>Pass Section &amp; Enrollment</Heading>
            <Badge
              variant="blue"
              label="Inside G2 Main Gate · Auto-IN Desk"
            />
          </HStack>
          <Text type="supporting" color="secondary">
            Zero-training guided enrollment inside Main Gate with Verifying Officer FRT custody, supporting docs vault, and timed biometric capture
          </Text>
        </VStack>
        <HStack gap={2} wrap="wrap" vAlign="center">
          <Button
            size="sm"
            variant="secondary"
            label="Verifying Officers (Face & Finger)"
            onClick={() => setOfficersModalOpen(true)}
          />
          <SegmentedControl
            label="Enrollment workspace view"
            value={workspaceMode}
            onChange={(v) => setWorkspaceMode(v as WorkspaceMode)}
            size="md"
          >
            <SegmentedControlItem
              value="WIZARD"
              label="Guided Wizard"
              icon={<IdBadgeIcon width={14} height={14} />}
            />
            <SegmentedControlItem
              value="QR_RENEWAL"
              label={`QR Scanner Mode (${scannedQueue.length})`}
              icon={<QrCodeIcon width={14} height={14} />}
            />
            <SegmentedControlItem
              value="DIRECTORY"
              label="Pass Directory"
            />
          </SegmentedControl>
        </HStack>
      </HStack>

      <FeedbackBanner
        statusMsg={statusMsg}
        warningMsg={warningMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissWarning={() => setWarningMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      {workspaceMode === "WIZARD" && (
        <VStack gap={3}>
          <Card padding={4}>
            <Stepper
              activeStep={wizardStep}
              onStepClick={(stepIdx) => {
                if (stepIdx < wizardStep) {
                  setWizardStep(stepIdx);
                } else if (stepIdx === 1) {
                  handleAdvanceToStep1();
                } else if (stepIdx === 2) {
                  const err = handleValidateStep0();
                  if (err) {
                    setErrorMsg(err);
                    return;
                  }
                  handleAdvanceToStep2();
                }
              }}
              label="Pass Enrollment Steps"
            >
              <Step
                step={0}
                label={
                  module === "DEPENDENT_FAMILY"
                    ? "Sponsor & Dependent Details"
                    : "Category & Identity"
                }
                description={
                  module === "DEPENDENT_FAMILY"
                    ? "Link employee, relationship & address"
                    : "Select module & pass holder"
                }
              />
              <Step
                step={1}
                label={
                  module === "DEPENDENT_FAMILY"
                    ? "Gate & Shift Matrix"
                    : "Sponsor & Gate Matrix"
                }
                description={
                  module === "DEPENDENT_FAMILY"
                    ? "Permitted gates & shift timings"
                    : "Quarter link & shift hours"
                }
              />
              <Step
                step={2}
                label="FRT Camera & Seal"
                description="Authorizer biometric stamp"
              />
            </Stepper>
          </Card>

          {wizardStep === 0 && (
            <VStack gap={3}>
              <Card padding={4}>
                <VStack gap={3}>
                  <Text weight="semibold">1. Choose Pass Category Group</Text>
                  <Grid columns={{ minWidth: 230, max: 3 }} gap={2}>
                    {ALL_MODULES.map((mod) => {
                      const meta = ENROLLMENT_MODULE_META[mod];
                      return (
                        <SelectableCard
                          key={mod}
                          label={meta.label}
                          isSelected={module === mod}
                          onChange={() => handleSelectModule(mod)}
                          variant={module === mod ? "blue" : "default"}
                          padding={3}
                        >
                          <VStack gap={1}>
                            <HStack hAlign="between" vAlign="center">
                              <Text weight="semibold">{meta.label}</Text>
                              <Badge
                                label={`${meta.defaultValidityDays}d`}
                                variant={module === mod ? "info" : "neutral"}
                              />
                            </HStack>
                            <Text type="supporting" color="secondary">
                              {meta.description}
                            </Text>
                          </VStack>
                        </SelectableCard>
                      );
                    })}
                  </Grid>
                </VStack>
              </Card>

              {module === "DEPENDENT_FAMILY" && (
                <Card padding={4}>
                  <VStack gap={3}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <VStack gap={0.5}>
                        <Text weight="semibold">
                          2. Link to Station Employee (Sponsor Lookup)
                        </Text>
                        <Text type="supporting" color="secondary">
                          Type the employee&apos;s Service / ID No or name to search live and select who this family member is linked with
                        </Text>
                      </VStack>
                      <Badge
                        label="Rank / Unit / Trade Auto-Inherited"
                        variant="info"
                      />
                    </HStack>

                    <IdentityPickerField
                      searchFirstMode
                      label="Search Employee by ID No or Name"
                      value={sponsorId}
                      selectedIdentity={selectedSponsor}
                      onChange={(v, picked) => {
                        setSponsorId(v);
                        if (picked) {
                          setSelectedSponsor(picked);
                          if (picked.quarter_or_address && !quarterNo) {
                            setQuarterNo(picked.quarter_or_address);
                          }
                        } else if (!v) {
                          setSelectedSponsor(null);
                        }
                      }}
                      token={token}
                      isRequired
                      placeholder="Enter Service / Employee ID No (e.g. 11111, IAF-31892) or Name..."
                    />

                    <Grid columns={{ minWidth: 230, max: 3 }} gap={3}>
                      <Selector
                        label="Relationship with Selected Employee"
                        isRequired
                        value={familyRelationPreset}
                        onChange={(v) => {
                          const nextPreset = v || "SPOUSE";
                          setFamilyRelationPreset(nextPreset);
                          if (nextPreset === "OTHER_DEPENDENT") {
                            setRelationshipLabel("");
                          } else {
                            setRelationshipLabel(nextPreset);
                          }
                        }}
                        options={FAMILY_RELATION_PRESETS.map((opt) => ({
                          label: opt.label,
                          value: opt.value,
                        }))}
                      />
                      {familyRelationPreset === "OTHER_DEPENDENT" && (
                        <TextInput
                          label="Specify Connection / Relationship"
                          value={relationshipLabel}
                          onChange={setRelationshipLabel}
                          isRequired
                          placeholder="e.g., SISTER, DEPENDENT GUARDIAN"
                        />
                      )}
                      <TextInput
                        label="Station Quarter Number"
                        value={quarterNo}
                        onChange={setQuarterNo}
                        isOptional
                        placeholder="e.g., 14-B (auto-filled if linked)"
                      />
                    </Grid>
                  </VStack>
                </Card>
              )}

              <Card padding={4}>
                <VStack gap={3}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <Text weight="semibold">
                      {module === "DEPENDENT_FAMILY"
                        ? "3. Dependent Personal Details & Validity"
                        : "2. Identity Details & Validity"}
                    </Text>
                    <HStack gap={2} vAlign="center" wrap="wrap">
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={<QrCodeIcon width={14} height={14} />}
                        label="Fetch Details from Card / QR"
                        onClick={() => setQrFetchOpen(true)}
                      />
                      <Badge
                        label={`Station Policy Max: ${policyMaxDays} days`}
                        variant="cyan"
                      />
                    </HStack>
                  </HStack>

                  {module === "DEPENDENT_FAMILY" ? (
                    <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                      <TextInput
                        label="Full Legal Name"
                        value={fullName}
                        onChange={setFullName}
                        isRequired
                        placeholder="As printed on Card / Offline QR"
                      />
                      <TextInput
                        label="Permanent Address"
                        value={quarterOrAddress}
                        onChange={setQuarterOrAddress}
                        isRequired
                        placeholder="Permanent home address (or Fetch from Card/QR)"
                      />
                      <TextInput
                        label="Contact Phone"
                        value={phone}
                        onChange={setPhone}
                        isOptional
                        placeholder="10-digit station/mobile number"
                      />
                      <DateInput
                        label="Valid From"
                        value={toIsoDateString(validFrom)}
                        onChange={(v) => v && setValidFrom(v)}
                        format="system_date"
                        presentation="native"
                        isRequired
                      />
                      <DateInput
                        label="Valid Until (Auto-calculated from Policy)"
                        value={toIsoDateString(validUntil)}
                        onChange={(v) => v && setValidUntil(v)}
                        format="system_date"
                        presentation="native"
                        isRequired
                      />
                      <TextInput
                        label="Assigned RFID Token (if any)"
                        value={rfidCardNo}
                        onChange={setRfidCardNo}
                        isOptional
                        placeholder="Card serial"
                      />
                    </Grid>
                  ) : (
                    <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                      <Selector
                        label="Station Category"
                        value={category}
                        onChange={(v) => handleSelectCategory(v as StationCategory)}
                        options={MODULE_CATEGORIES[module].map((cat) => ({
                          label: humanCategoryLabel(cat),
                          value: cat,
                        }))}
                      />
                      <TextInput
                        label="Full Legal Name"
                        value={fullName}
                        onChange={setFullName}
                        isRequired
                        placeholder="As verified on offline ID / service record"
                      />
                      <TextInput
                        label={
                          module === "CONTRACTOR_INSTITUTIONAL"
                            ? "Contractor / Permit No"
                            : "Service / Employee No"
                        }
                        value={serviceNo}
                        onChange={setServiceNo}
                        isRequired={
                          module === "MASTER_PERSONNEL" ||
                          module === "CONTRACTOR_INSTITUTIONAL"
                        }
                        isOptional={
                          module !== "MASTER_PERSONNEL" &&
                          module !== "CONTRACTOR_INSTITUTIONAL"
                        }
                        placeholder="e.g., IAF-31892 or MES-4421"
                      />
                      <TextInput
                        label="Rank or Role Title"
                        value={rankOrTitle}
                        onChange={setRankOrTitle}
                        isOptional
                        placeholder="e.g., Sqn Ldr, Helper, Mason"
                      />
                      <TextInput
                        label="Unit / Squadron / Organization"
                        value={unitOrOrg}
                        onChange={setUnitOrOrg}
                        isOptional
                        placeholder="e.g., 43 WING OPS, MES SULUR"
                      />
                      <TextInput
                        label="Trade / Branch / Skill"
                        value={tradeOrBranch}
                        onChange={setTradeOrBranch}
                        isOptional
                        placeholder="e.g., F(P), Electrician, Cook"
                      />
                      <Selector
                        label="Residency Classification"
                        value={residencyType}
                        onChange={(v) => setResidencyType(v as ResidencyType)}
                        options={(Object.keys(RESIDENCY_LABELS) as ResidencyType[]).map(
                          (rt) => ({
                            label: RESIDENCY_LABELS[rt],
                            value: rt,
                          })
                        )}
                      />
                      <TextInput
                        label="Quarter No or Local Locality"
                        value={quarterOrAddress}
                        onChange={setQuarterOrAddress}
                        isOptional
                        placeholder="e.g., Qtr 14-B or Sulur Town"
                      />
                      <TextInput
                        label="Contact Phone"
                        value={phone}
                        onChange={setPhone}
                        isOptional
                        placeholder="10-digit station/mobile number"
                      />
                      <DateInput
                        label="Valid From"
                        value={toIsoDateString(validFrom)}
                        onChange={(v) => v && setValidFrom(v)}
                        format="system_date"
                        presentation="native"
                        isRequired
                      />
                      <DateInput
                        label="Valid Until (Auto-calculated from Policy)"
                        value={toIsoDateString(validUntil)}
                        onChange={(v) => v && setValidUntil(v)}
                        format="system_date"
                        presentation="native"
                        isRequired
                      />
                      <TextInput
                        label="Assigned RFID Token (if any)"
                        value={rfidCardNo}
                        onChange={setRfidCardNo}
                        isOptional
                        placeholder="Card serial"
                      />
                    </Grid>
                  )}

                  <Divider />

                  <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                    <Switch
                      label="Offline Govt / Service ID Visually Checked"
                      value={govIdVerifiedOffline}
                      onChange={setGovIdVerifiedOffline}
                    />
                    <TextInput
                      label="Checked Document Label"
                      value={govIdType}
                      onChange={setGovIdType}
                      isOptional
                      placeholder="e.g., Voter Card / Station ID"
                    />
                    {module === "DEPENDENT_FAMILY" && (
                      <Switch
                        label="Government-Employed Spouse"
                        value={isGovtEmployee}
                        onChange={setIsGovtEmployee}
                      />
                    )}
                    {(module === "DOMESTIC_AND_GUEST" ||
                      module === "CONTRACTOR_INSTITUTIONAL") && (
                      <>
                        <Selector
                          label="Police Verification (PV) Status"
                          value={pvStatus}
                          onChange={(v) => setPvStatus(v as PoliceVerificationStatus)}
                          options={(
                            Object.keys(PV_STATUS_LABELS) as PoliceVerificationStatus[]
                          ).map((k) => ({
                            label: PV_STATUS_LABELS[k],
                            value: k,
                          }))}
                        />
                        <TextInput
                          label="PV File Reference"
                          value={pvReferenceNo}
                          onChange={setPvReferenceNo}
                          isOptional
                          placeholder="e.g., CBE-PV-2026-102"
                        />
                        <DateInput
                          label="PV Valid Until"
                          value={toIsoDateString(pvValidUntil)}
                          onChange={(v) => v && setPvValidUntil(v)}
                          format="system_date"
                          presentation="native"
                          isDisabled={pvStatus === "NOT_REQUIRED"}
                        />
                      </>
                    )}
                    {module === "CONTRACTOR_INSTITUTIONAL" && (
                      <TextInput
                        label="Contractor Firm / Prefix Code"
                        value={orgPrefix}
                        onChange={setOrgPrefix}
                        isOptional
                        placeholder="e.g., APEX, MES-B"
                      />
                    )}
                    {module === "SCHOOL_AND_VETERAN" && category === "EX_SERVICEMAN" && (
                      <TextInput
                        label="ECHS / PPO Card Number"
                        value={echsOrPpoNo}
                        onChange={setEchsOrPpoNo}
                        isRequired
                        placeholder="e.g., ECHS-CB-8812"
                      />
                    )}
                    {module === "SCHOOL_AND_VETERAN" &&
                      category === "SCHOOL_GUARDIAN_STUDENT" && (
                        <>
                          <TextInput
                            label="School Code"
                            value={schoolCode}
                            onChange={setSchoolCode}
                            isRequired
                          />
                          <TextInput
                            label="Student Roll Number"
                            value={studentRoll}
                            onChange={setStudentRoll}
                            isRequired
                          />
                          <TextInput
                            label="Relation & Class Section"
                            value={studentClassSection}
                            onChange={(v) => {
                              setStudentClassSection(v);
                              setRelationToStudent("GUARDIAN");
                            }}
                            isOptional
                            placeholder="e.g., Class 9-B"
                          />
                          <Switch
                            label="Dormant Student Profile (Guardian Pass Only)"
                            value={dormantStudent}
                            onChange={setDormantStudent}
                          />
                        </>
                      )}
                  </Grid>

                  {activeCustomFields.length > 0 && (
                    <>
                      <Divider />
                      <Text weight="semibold">Station Policy Custom Fields</Text>
                      <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                        {activeCustomFields.map((cf) => {
                          const raw = customValues[cf.field_key];
                          if (cf.field_type === "BOOLEAN") {
                            return (
                              <Switch
                                key={cf.field_key}
                                label={cf.label}
                                value={Boolean(raw)}
                                onChange={(chk) =>
                                  setCustomValues((prev) => ({
                                    ...prev,
                                    [cf.field_key]: chk,
                                  }))
                                }
                              />
                            );
                          }
                          if (cf.field_type === "INTEGER") {
                            return (
                              <NumberInput
                                key={cf.field_key}
                                label={cf.label}
                                value={typeof raw === "number" ? raw : null}
                                onChange={(num) =>
                                  setCustomValues((prev) => ({
                                    ...prev,
                                    [cf.field_key]: num,
                                  }))
                                }
                                isIntegerOnly
                                isRequired={cf.required}
                              />
                            );
                          }
                          if (cf.field_type === "DATE_ISO") {
                            return (
                              <DateInput
                                key={cf.field_key}
                                label={cf.label}
                                value={toIsoDateString(
                                  typeof raw === "string" ? raw : todayIso()
                                )}
                                onChange={(d) =>
                                  setCustomValues((prev) => ({
                                    ...prev,
                                    [cf.field_key]: d ?? "",
                                  }))
                                }
                                format="system_date"
                                presentation="native"
                                isRequired={cf.required}
                              />
                            );
                          }
                          if (cf.field_type === "SELECT_ENUM" && cf.allowed_options.length > 0) {
                            return (
                              <Selector
                                key={cf.field_key}
                                label={cf.label}
                                value={typeof raw === "string" ? raw : ""}
                                onChange={(v) =>
                                  setCustomValues((prev) => ({
                                    ...prev,
                                    [cf.field_key]: v,
                                  }))
                                }
                                options={cf.allowed_options.map((opt) => ({
                                  label: opt,
                                  value: opt,
                                }))}
                              />
                            );
                          }
                          return (
                            <TextInput
                              key={cf.field_key}
                              label={cf.label}
                              value={typeof raw === "string" ? raw : ""}
                              onChange={(txt) =>
                                setCustomValues((prev) => ({
                                  ...prev,
                                  [cf.field_key]: txt,
                                }))
                              }
                              isRequired={cf.required}
                            />
                          );
                        })}
                      </Grid>
                    </>
                  )}

                  <HStack hAlign="end">
                    <Button
                      variant="primary"
                      label="Next: Sponsor & Gate Matrix"
                      onClick={handleAdvanceToStep1}
                    />
                  </HStack>
                </VStack>
              </Card>
            </VStack>
          )}

          {wizardStep === 1 && (
            <VStack gap={3}>
              {module === "DEPENDENT_FAMILY" && (
                <Banner
                  status="info"
                  collapsible={false}
                  title={`Linked Sponsor: ${
                    selectedSponsor
                      ? `${selectedSponsor.rank_or_title ? `${selectedSponsor.rank_or_title} ` : ""}${selectedSponsor.full_name} (${selectedSponsor.service_or_emp_no ?? selectedSponsor.display_pass_code})`
                      : sponsorId
                  } · Relationship: ${relationshipLabel}`}
                  description={`Permanent Address: ${quarterOrAddress || "Not specified"}${quarterNo ? ` · Station Quarter: ${quarterNo}` : ""}`}
                />
              )}
              {(module === "DOMESTIC_AND_GUEST" ||
                module === "CONTRACTOR_INSTITUTIONAL") && (
                <Card padding={4}>
                  <VStack gap={3}>
                    <Text weight="semibold">Sponsor Linkage</Text>
                    {module === "DOMESTIC_AND_GUEST" && (
                      <IdentityPickerField
                        label="Primary Quarter / Personnel Sponsor"
                        value={sponsorId}
                        selectedIdentity={selectedSponsor}
                        onChange={(v, picked) => {
                          setSponsorId(v);
                          if (picked) {
                            setSelectedSponsor(picked);
                            if (picked.quarter_or_address && !quarterNo) {
                              setQuarterNo(picked.quarter_or_address);
                            }
                          } else if (!v) {
                            setSelectedSponsor(null);
                          }
                        }}
                        token={token}
                        isRequired
                      />
                    )}
                    <Grid columns={{ minWidth: 230, max: 3 }} gap={3}>
                      <Selector
                        label="Sponsor Type"
                        value={sponsorType}
                        onChange={(v) => setSponsorType(v as SponsorType)}
                        options={(Object.keys(SPONSOR_TYPE_LABELS) as SponsorType[]).map(
                          (st) => ({
                            label: SPONSOR_TYPE_LABELS[st],
                            value: st,
                          })
                        )}
                      />
                      <TextInput
                        label="Relationship / Engagement Label"
                        value={relationshipLabel}
                        onChange={setRelationshipLabel}
                        isRequired
                      />
                      {module === "DOMESTIC_AND_GUEST" && (
                        <TextInput
                          label="Quarter Number"
                          value={quarterNo}
                          onChange={setQuarterNo}
                          isOptional
                          placeholder="e.g., 14-B"
                        />
                      )}
                    </Grid>
                  </VStack>
                </Card>
              )}

              <Card padding={4}>
                <VStack gap={3}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <VStack gap={0.5}>
                      <Text weight="semibold">
                        Gate &amp; Shift-Window Permission Matrix
                      </Text>
                      <Text type="supporting" color="secondary">
                        Choose permitted gates and shift windows synced automatically to eSSL 38-FRT readers
                      </Text>
                    </VStack>
                    <HStack gap={2} wrap="wrap" vAlign="end">
                      <Selector
                        label="Apply Shift to All Permitted"
                        value={bulkShiftCode}
                        onChange={handleApplyBulkShift}
                        options={globalShiftOptions}
                      />
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={<ClockIcon width={14} height={14} />}
                        label="+ New Custom Shift"
                        onClick={() => setShiftManagerOpen(true)}
                      />
                      <Button
                        size="sm"
                        variant="secondary"
                        label="Allow All Gates"
                        onClick={() =>
                          setGatePerms((prev) => {
                            const next: Record<string, GatePermissionInput> = {};
                            for (const g of STATION_GATES) {
                              next[g] = {
                                gate_id: g,
                                window_code: prev[g]?.window_code ?? null,
                                is_allowed: true,
                              };
                            }
                            return next;
                          })
                        }
                      />
                      <Button
                        size="sm"
                        variant="ghost"
                        label="Reset Defaults"
                        onClick={() => setGatePerms(defaultGatesForModule(module))}
                      />
                    </HStack>
                  </HStack>

                  <Table hasHover density="compact">
                    <TableHeader>
                      <TableRow>
                        <TableHeaderCell>Station Gate Corridor</TableHeaderCell>
                        <TableHeaderCell>Allowed</TableHeaderCell>
                        <TableHeaderCell>Shift Time Window</TableHeaderCell>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {STATION_GATES.map((gateId) => {
                        const perm = gatePerms[gateId] ?? {
                          gate_id: gateId,
                          window_code: null,
                          is_allowed: false,
                        };
                        return (
                          <TableRow key={gateId}>
                            <TableCell>
                              <VStack gap={0.5}>
                                <Text weight="semibold">{humanGateLabel(gateId)}</Text>
                                <Text type="supporting" color="secondary">
                                  {humanGateDescription(gateId)}
                                </Text>
                              </VStack>
                            </TableCell>
                            <TableCell>
                              <CheckboxInput
                                label={`Permit ${gateId}`}
                                isLabelHidden
                                value={perm.is_allowed}
                                onChange={(chk) =>
                                  setGatePerms((prev) => ({
                                    ...prev,
                                    [gateId]: { ...perm, is_allowed: chk },
                                  }))
                                }
                              />
                            </TableCell>
                            <TableCell>
                              <VStack gap={1}>
                                <Selector
                                  label={`Shift window for ${gateId}`}
                                  isLabelHidden
                                  value={perm.window_code ?? ""}
                                  onChange={(val) =>
                                    setGatePerms((prev) => ({
                                      ...prev,
                                      [gateId]: {
                                        ...perm,
                                        window_code: val || null,
                                      },
                                    }))
                                  }
                                  options={buildGateShiftOptions(
                                    gateId,
                                    windows,
                                    localShifts
                                  )}
                                  isDisabled={!perm.is_allowed}
                                />
                                {perm.is_allowed &&
                                  perm.window_code?.startsWith(LOCAL_PREFIX) && (
                                    <Text type="supporting" color="secondary">
                                      Saved shift schedule attached to profile
                                    </Text>
                                  )}
                              </VStack>
                            </TableCell>
                          </TableRow>
                        );
                      })}
                    </TableBody>
                  </Table>

                  <HStack hAlign="between">
                    <Button
                      variant="secondary"
                      label={
                        module === "DEPENDENT_FAMILY"
                          ? "Back: Sponsor & Dependent Details"
                          : "Back: Category & Identity"
                      }
                      onClick={() => setWizardStep(0)}
                    />
                    <Button
                      variant="primary"
                      label="Next: Review & Biometric Seal"
                      onClick={handleAdvanceToStep2}
                    />
                  </HStack>
                </VStack>
              </Card>
            </VStack>
          )}

          {wizardStep === 2 && (
            <VStack gap={3}>
              <Card padding={4}>
                <VStack gap={3}>
                  <Heading level={3}>Review &amp; Authorizer Biometric Seal</Heading>
                  <MetadataList columns={2}>
                    <MetadataListItem label="Full Name">
                      {module !== "DEPENDENT_FAMILY" && rankOrTitle.trim()
                        ? `${rankOrTitle.trim()} ${fullName.trim()}`
                        : fullName.trim()}
                    </MetadataListItem>
                    <MetadataListItem label="Station Category">
                      {humanCategoryLabel(category)}
                    </MetadataListItem>
                    {module === "DEPENDENT_FAMILY" ? (
                      <>
                        <MetadataListItem label="Linked Employee">
                          {selectedSponsor
                            ? `${selectedSponsor.rank_or_title ? `${selectedSponsor.rank_or_title} ` : ""}${selectedSponsor.full_name} (${selectedSponsor.service_or_emp_no ?? selectedSponsor.display_pass_code})`
                            : sponsorId}
                        </MetadataListItem>
                        <MetadataListItem label="Relationship">
                          {relationshipLabel}
                        </MetadataListItem>
                        <MetadataListItem label="Permanent Address">
                          {quarterOrAddress.trim() || "Not specified"}
                        </MetadataListItem>
                      </>
                    ) : (
                      <>
                        <MetadataListItem label="Service / Ref No">
                          {serviceNo.trim() || echsOrPpoNo.trim() || "Assigned on save"}
                        </MetadataListItem>
                        <MetadataListItem label="Residency">
                          {RESIDENCY_LABELS[residencyType]}
                        </MetadataListItem>
                      </>
                    )}
                    <MetadataListItem label="Validity Period">
                      {`${validFrom} → ${validUntil}`}
                    </MetadataListItem>
                    <MetadataListItem label="Permitted Gates">
                      {`${permittedGateCount} of ${STATION_GATES.length} perimeter gates`}
                    </MetadataListItem>
                  </MetadataList>

                  <SupportingDocsPanel
                    token={token}
                    identityId={lastCreatedIdentity?.id ?? null}
                    stagedDocs={stagedDocs}
                    onStagedDocsChange={setStagedDocs}
                  />

                  <Divider />

                  <Grid columns={{ minWidth: 280, max: 2 }} gap={3}>
                    <Selector
                      label="Pass Gate FRT Terminal (for immediate capture)"
                      value={selectedDeskSerial}
                      onChange={setSelectedDeskSerial}
                      options={deskOptions}
                    />
                    <VStack gap={1} hAlign="start" vAlign="end">
                      <Text type="supporting" color="secondary">
                        Pass Operator: {me.rank ?? ""} {me.full_name} ({me.service_no})
                      </Text>
                      <Button
                        variant="primary"
                        size="lg"
                        label="Open Biometric Stamp & Create Pass"
                        onClick={() => setBioAction({ kind: "CREATE_IDENTITY" })}
                      />
                    </VStack>
                  </Grid>

                  <HStack hAlign="start">
                    <Button
                      variant="secondary"
                      label="Back: Sponsor & Gates"
                      onClick={() => setWizardStep(1)}
                    />
                  </HStack>
                </VStack>
              </Card>

              {lastCreatedIdentity && (
                <Card padding={4} variant="blue">
                  <VStack gap={3}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <VStack gap={0.5}>
                        <HStack gap={1.5} vAlign="center">
                          <Badge
                            label={lastCreatedIdentity.display_pass_code}
                            variant="info"
                          />
                          <Text weight="bold" size="lg">
                            {lastCreatedIdentity.full_name}
                          </Text>
                          <Badge
                            label={`PIN ${lastCreatedIdentity.device_pin ?? "Pending"}`}
                            variant="green"
                          />
                        </HStack>
                        <Text type="supporting" color="secondary">
                          Enrolled for immediate eSSL ADMS sync &amp; QR sticky slip printing
                        </Text>
                      </VStack>
                      <HStack gap={2} wrap="wrap">
                        <Button
                          size="sm"
                          variant="primary"
                          icon={<CameraIcon width={14} height={14} />}
                          label="Timed Face / Finger FRT Capture (60s)"
                          onClick={() => {
                            setFrtModalFactor("FACE");
                            setFrtModalOpen(true);
                          }}
                        />
                        <Button
                          size="sm"
                          variant="secondary"
                          label="Scan Fingerprint (60s)"
                          onClick={() => {
                            setFrtModalFactor("FINGERPRINT");
                            setFrtModalOpen(true);
                          }}
                        />
                        {onInspectEntity && (
                          <Button
                            size="sm"
                            variant="secondary"
                            label="Open Profile Inspector & QR Slip"
                            onClick={() =>
                              onInspectEntity({
                                kind: "IDENTITY",
                                data: lastCreatedIdentity,
                              })
                            }
                          />
                        )}
                      </HStack>
                    </HStack>

                    <ApprovalLineageCard
                      lineage={lastCreatedIdentity.approval_lineage}
                      title={`Pass Approval · ${lastCreatedIdentity.display_pass_code}`}
                    />
                  </VStack>
                </Card>
              )}
            </VStack>
          )}
        </VStack>
      )}

      {workspaceMode === "QR_RENEWAL" && (
        <VStack gap={3}>
          <Banner
            status="info"
            title="USB QR / Barcode Scanner Mode"
            description="Cursor stays focused here so clerks can scan dozens of contractor or domestic QR sticky slips continuously, set one new expiry date, and seal the batch with one Authorizer scan."
            collapsible={false}
          />

          <Card padding={4}>
            <VStack gap={3}>
              <HStack gap={2} vAlign="end" wrap="wrap">
                <div style={{ flex: "1 1 360px" }}>
                  <TextInput
                    label="Scan Signed QR Slip Token & Press Enter"
                    value={qrScanInput}
                    onChange={setQrScanInput}
                    hasAutoFocus
                    hasClear
                    onEnter={() => void handleResolveQrToken()}
                    placeholder="AFSSULUR:V1:... (Press Enter after scan)"
                  />
                </div>
                <Button
                  variant="primary"
                  label="Resolve & Queue Pass"
                  isLoading={qrResolving}
                  onClick={() => void handleResolveQrToken()}
                />
                {scannedQueue.length > 0 && (
                  <Button
                    variant="ghost"
                    label="Clear Queue"
                    onClick={() => setScannedQueue([])}
                  />
                )}
              </HStack>

              {scannedQueue.length === 0 ? (
                <EmptyState
                  title="QR Renewal Queue Empty"
                  description="Scan contractor, MES, shop staff, or domestic helper QR slips to queue up to 100 month-end renewals in one seal."
                  isCompact
                />
              ) : (
                <Table hasHover density="compact">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Pass Code</TableHeaderCell>
                      <TableHeaderCell>Name</TableHeaderCell>
                      <TableHeaderCell>Category</TableHeaderCell>
                      <TableHeaderCell>Unit / Firm</TableHeaderCell>
                      <TableHeaderCell>Current Expiry</TableHeaderCell>
                      <TableHeaderCell>Remove</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {scannedQueue.map((item) => (
                      <TableRow key={item.identity.id}>
                        <TableCell>
                          <Badge label={item.identity.display_pass_code} variant="info" />
                        </TableCell>
                        <TableCell>
                          <Text weight="semibold">{item.identity.full_name}</Text>
                        </TableCell>
                        <TableCell>
                          {humanCategoryLabel(item.identity.category)}
                        </TableCell>
                        <TableCell>{item.identity.unit_or_org ?? "—"}</TableCell>
                        <TableCell>{item.identity.valid_until}</TableCell>
                        <TableCell>
                          <Button
                            size="sm"
                            variant="ghost"
                            label="Remove"
                            onClick={() =>
                              setScannedQueue((prev) =>
                                prev.filter((q) => q.identity.id !== item.identity.id)
                              )
                            }
                          />
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}

              <Divider />

              <HStack hAlign="between" vAlign="end" wrap="wrap" gap={3}>
                <HStack gap={2} vAlign="end" wrap="wrap">
                  <DateInput
                    label="New Extended Expiry Date"
                    value={toIsoDateString(batchNewValidUntil)}
                    onChange={(v) => v && setBatchNewValidUntil(v)}
                    format="system_date"
                    presentation="native"
                    isRequired
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Month End"
                    onClick={() => setBatchNewValidUntil(endOfMonthIso())}
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    label="+30d"
                    onClick={() => setBatchNewValidUntil(addDaysIso(30))}
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    label="+180d"
                    onClick={() => setBatchNewValidUntil(addDaysIso(180))}
                  />
                </HStack>

                <Button
                  variant="primary"
                  size="lg"
                  label={`Biometric Batch Renew (${scannedQueue.length} Passes)`}
                  isDisabled={scannedQueue.length === 0}
                  onClick={() => setBioAction({ kind: "BATCH_QR_RENEW" })}
                />
              </HStack>
            </VStack>
          </Card>
        </VStack>
      )}

      {workspaceMode === "DIRECTORY" && (
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="end" wrap="wrap" gap={2}>
              <Grid columns={{ minWidth: 210, max: 3 }} gap={2}>
                <TextInput
                  label="Search Full Name"
                  value={dirNameQuery}
                  onChange={setDirNameQuery}
                  placeholder="Name filter..."
                  hasClear
                />
                <TextInput
                  label="Search Pass Code"
                  value={dirPassQuery}
                  onChange={setDirPassQuery}
                  placeholder="e.g., IAF-31892.S1"
                  hasClear
                />
                <Selector
                  label="Category Filter"
                  value={dirCatFilter}
                  onChange={setDirCatFilter}
                  options={[
                    { label: "All Categories", value: "" },
                    ...Object.values(MODULE_CATEGORIES)
                      .flat()
                      .map((cat) => ({
                        label: humanCategoryLabel(cat),
                        value: cat,
                      })),
                  ]}
                />
              </Grid>
              <Button
                variant="secondary"
                icon={<RefreshIcon width={14} height={14} />}
                label="Reload Directory"
                isLoading={dirLoading}
                onClick={() => void loadDirectory()}
              />
            </HStack>

            {directoryRows.length === 0 ? (
              <EmptyState
                title="No matching pass holders"
                description="Adjust your filters or switch to Guided Wizard to enroll a new person."
                isCompact
              />
            ) : (
              <Table hasHover density="compact">
                <TableHeader>
                  <TableRow>
                    <TableHeaderCell>Pass Code &amp; PIN</TableHeaderCell>
                    <TableHeaderCell>Holder</TableHeaderCell>
                    <TableHeaderCell>Category</TableHeaderCell>
                    <TableHeaderCell>Live Presence</TableHeaderCell>
                    <TableHeaderCell>Validity</TableHeaderCell>
                    <TableHeaderCell>Status</TableHeaderCell>
                    <TableHeaderCell>Actions</TableHeaderCell>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {directoryRows.map((row) => {
                    const daysInfo = formatDaysUntil(row.valid_until);
                    return (
                      <TableRow
                        key={row.id}
                        onClick={() =>
                          onInspectEntity?.({ kind: "IDENTITY", data: row })
                        }
                        style={{ cursor: onInspectEntity ? "pointer" : "default" }}
                      >
                        <TableCell>
                          <HStack gap={1} vAlign="center">
                            <Badge label={row.display_pass_code} variant="info" />
                            <Text type="code" color="secondary">
                              PIN {row.device_pin ?? "—"}
                            </Text>
                          </HStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={0}>
                            <Text weight="semibold">
                              {row.rank_or_title ? `${row.rank_or_title} ` : ""}
                              {row.full_name}
                            </Text>
                            <Text type="supporting" color="secondary">
                              {row.unit_or_org ?? row.quarter_or_address ?? "—"}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>{humanCategoryLabel(row.category)}</TableCell>
                        <TableCell>
                          <HStack gap={1} vAlign="center">
                            <StatusDot
                              variant={
                                row.presence_state === "INSIDE"
                                  ? "success"
                                  : "neutral"
                              }
                              label={
                                row.presence_state === "INSIDE"
                                  ? "Inside base"
                                  : "Outside base"
                              }
                            />
                            <Text type="supporting">
                              {row.presence_state === "INSIDE"
                                ? `Inside (${row.last_gate_id ? humanGateLabel(row.last_gate_id) : "Gate"})`
                                : "Outside"}
                            </Text>
                          </HStack>
                        </TableCell>
                        <TableCell>
                          <Badge
                            label={`${row.valid_until} (${daysInfo.text})`}
                            variant={
                              daysInfo.tier === "RED"
                                ? "red"
                                : daysInfo.tier === "YELLOW"
                                ? "yellow"
                                : "green"
                            }
                          />
                        </TableCell>
                        <TableCell>
                          <Badge
                            label={IDENTITY_STATUS_LABELS[row.status]}
                            variant={row.status === "ACTIVE" ? "green" : "red"}
                          />
                        </TableCell>
                        <TableCell>
                          <Button
                            size="sm"
                            variant="secondary"
                            label="Inspect"
                            onClick={(e) => {
                              e.stopPropagation();
                              onInspectEntity?.({ kind: "IDENTITY", data: row });
                            }}
                          />
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            )}
          </VStack>
        </Card>
      )}

      <BiometricApproverModal
        isOpen={bioAction !== null}
        actionLabel={
          bioAction?.kind === "BATCH_QR_RENEW"
            ? `Batch Renew ${scannedQueue.length} Pass(es) until ${batchNewValidUntil}`
            : `Create Pass for ${fullName.trim() || "Applicant"} (${humanCategoryLabel(category)})`
        }
        expectedAction={
          bioAction?.kind === "BATCH_QR_RENEW"
            ? "BATCH_QR_RENEW"
            : "PASS_APPROVAL"
        }
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometricAction}
        onCancel={() => setBioAction(null)}
      />

      <ShiftManagerDialog
        isOpen={shiftManagerOpen}
        onClose={() => setShiftManagerOpen(false)}
        me={me}
        token={token}
        serverWindows={windows}
        onShiftsUpdated={(updatedShifts, newCode) => {
          setLocalShifts(updatedShifts);
          if (newCode) {
            setBulkShiftCode(`${LOCAL_PREFIX}${newCode}`);
          }
        }}
        onServerWindowsChanged={loadReferenceData}
      />

      <OfflineQrFetchDialog
        isOpen={qrFetchOpen}
        onClose={() => setQrFetchOpen(false)}
        token={token}
        onApplyDetails={(details) => {
          setFullName(details.fullName);
          if (details.permanentAddress) {
            setQuarterOrAddress(details.permanentAddress);
          }
          setGovIdVerifiedOffline(true);
          setGovIdType("Offline Card / Aadhaar QR");
          setStatusMsg(
            `${details.redactionMarker} Loaded details for "${details.fullName}" from Card/QR.`
          );
        }}
      />

      {lastCreatedIdentity && (
        <TimedFrtCaptureDialog
          isOpen={frtModalOpen}
          token={token}
          subjectKind="IDENTITY"
          subjectId={lastCreatedIdentity.id}
          subjectLabel={`${lastCreatedIdentity.full_name} (${lastCreatedIdentity.display_pass_code})`}
          subjectPin={lastCreatedIdentity.device_pin}
          devices={devices}
          initialFactor={frtModalFactor}
          onClose={() => {
            setFrtModalOpen(false);
            setFrtModalFactor(null);
          }}
          onCredentialsChanged={loadDirectory}
        />
      )}

      <VerifyingOfficersModal
        isOpen={officersModalOpen}
        token={token}
        canCreateOperator={me.role === "MASTER_ADMIN"}
        devices={devices}
        onClose={() => setOfficersModalOpen(false)}
      />
    </VStack>
  );
}
