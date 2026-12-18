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
import {
  apiRequest,
  createStationUnit,
  formatValidityWindow24h,
  listSponsorTypes,
  listStationUnits,
} from "../api/client";
import { Time24Input } from "../components/Time24Input";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type BatchQrRenewResponse,
  type CustomFieldDefinition,
  type DeviceResponse,
  type EnrollmentModule,
  type FormTargetScope,
  type FormTemplateResponse,
  type GateAccessWindowResponse,
  type GatePermissionInput,
  type IdentityDetailResponse,
  type IdentitySortBy,
  type OperatorMeResponse,
  type PoliceVerificationStatus,
  type ResidencyType,
  type SponsorType,
  type StationCategory,
  type StationPolicyPayload,
  type StationSponsorTypeResponse,
  type StationUnitResponse,
} from "../api/types";
import { ApprovalLineageCard } from "../components/ApprovalLineageCard";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import {
  DynamicCustomSections,
  SchemaAdaptableField,
} from "../components/DynamicFormFields";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";
import { ExcelTemplateToolbar } from "../components/ExcelTemplateToolbar";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  CameraIcon,
  ClockIcon,
  IdBadgeIcon,
  PrinterIcon,
  QrCodeIcon,
  RefreshIcon,
} from "../components/Icons";
import { IdentityPickerField } from "../components/IdentityPickerField";
import { OfflineQrFetchDialog } from "../components/OfflineQrFetchDialog";
import {
  PassAttachedVehicleSection,
  draftsToAttachedVehiclePayload,
  type AttachedVehicleDraft,
} from "../components/PassAttachedVehicleSection";
import { ShiftManagerDialog } from "../components/ShiftManagerDialog";
import { StationPassCardModal } from "../components/StationPassCardModal";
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
  toIsoTimeString,
} from "../utils/humanLabels";
import {
  collectDefaultCustomValues,
  getBuiltinFieldConfig,
  getBuiltinFieldLabel,
  getCustomFieldsFromSchema,
  isBuiltinFieldRequired,
  isBuiltinFieldVisible,
  sanitizeCustomMetadataForSubmit,
  validateSchemaCustomFields,
} from "../utils/formTemplates";

interface EnrollmentAndQrRenewTabProps {
  me: OperatorMeResponse;
  token: string;
  activePolicy: StationPolicyPayload | null;
  formTemplates?: FormTemplateResponse[];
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

const MODULE_TO_TARGET: Record<EnrollmentModule, FormTargetScope> = {
  MASTER_PERSONNEL: "PASS_MASTER_PERSONNEL",
  DEPENDENT_FAMILY: "PASS_DEPENDENT_FAMILY",
  DOMESTIC_AND_GUEST: "PASS_DOMESTIC_AND_GUEST",
  CONTRACTOR_INSTITUTIONAL: "PASS_CONTRACTOR_INSTITUTIONAL",
  SCHOOL_AND_VETERAN: "PASS_SCHOOL_AND_VETERAN",
};

const TARGET_TO_MODULE: Partial<Record<FormTargetScope, EnrollmentModule>> = {
  PASS_MASTER_PERSONNEL: "MASTER_PERSONNEL",
  PASS_DEPENDENT_FAMILY: "DEPENDENT_FAMILY",
  PASS_DOMESTIC_AND_GUEST: "DOMESTIC_AND_GUEST",
  PASS_CONTRACTOR_INSTITUTIONAL: "CONTRACTOR_INSTITUTIONAL",
  PASS_SCHOOL_AND_VETERAN: "SCHOOL_AND_VETERAN",
};

const MODULE_CATEGORIES: Record<EnrollmentModule, StationCategory[]> = {
  MASTER_PERSONNEL: [
    "IAF_SERVING",
    "DEFENCE_CIVILIAN",
    "ALLIED_FORCE_DRDO",
    "DSC_PERSONNEL",
  ],
  DEPENDENT_FAMILY: ["FAMILY_DEPENDENT"],
  DOMESTIC_AND_GUEST: [
    "DOMESTIC_SERVANT",
    "DOMESTIC_SERVANT_FAMILY_GUEST",
    "QUARTER_GUEST",
  ],
  CONTRACTOR_INSTITUTIONAL: [
    "MES_WORKER",
    "PARTNER_AGENCY",
    "COMMERCIAL_SHOP_MESS",
    "SERVICE_VISITOR",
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

const DOMESTIC_RELATION_PRESETS = [
  { value: "DOMESTIC_HELPER", label: "Domestic Helper / Maid" },
  { value: "COOK", label: "Cook / Caretaker" },
  { value: "DRIVER", label: "Driver / Chauffeur" },
  { value: "GARDENER", label: "Gardener / Maintenance" },
  { value: "SHOP_STAFF_HELPER", label: "Shop / Commercial Helper" },
  { value: "QUARTER_GUEST", label: "Quarter / Family Guest" },
] as const;

const CONTRACTOR_BRANCH_ROLES = [
  { value: "CONTRACT_WORKER", label: "Worker / Skilled Labour" },
  { value: "SITE_SUPERVISOR", label: "Site Supervisor / Foreman" },
  { value: "TECHNICIAN", label: "Technician / Electrician" },
  { value: "SHOP_HELPER", label: "Shop Counter / Canteen Helper" },
  { value: "MESS_STAFF", label: "Mess / Kitchen Staff" },
  { value: "DELIVERY_STAFF", label: "Supply / Delivery Staff" },
] as const;

function inferSponsorTypeFromCategory(cat: StationCategory): SponsorType {
  if (cat === "COMMERCIAL_SHOP_MESS") return "SHOPKEEPER";
  if (cat === "PARTNER_AGENCY") return "PARTNER_ORG";
  if (cat === "MES_WORKER") return "LABOUR_SUPERVISOR";
  if (cat === "DSC_PERSONNEL") return "DSC_MES";
  if (cat === "ALLIED_FORCE_DRDO") return "ALLIED_DRDO";
  if (cat === "SCHOOL_GUARDIAN_STUDENT") return "SCHOOL_ADMIN";
  return "AF_PERSONNEL";
}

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
  formTemplates,
  refreshSignal = 0,
  onInspectEntity,
}: EnrollmentAndQrRenewTabProps) {
  const [workspaceMode, setWorkspaceMode] = useState<WorkspaceMode>("WIZARD");
  const [wizardStep, setWizardStep] = useState<number>(0);

  const [fetchedFormTemplates, setFetchedFormTemplates] = useState<FormTemplateResponse[]>([]);
  const [selectedTemplateKey, setSelectedTemplateKey] = useState<string>("PASS_MASTER_PERSONNEL");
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
  const [govIdVerifiedOffline, setGovIdVerifiedOffline] = useState(false);
  const [govIdType, setGovIdType] = useState("Official ID Card");
  const [idCardNumber, setIdCardNumber] = useState("");
  const [fatherName, setFatherName] = useState("");
  const [gender, setGender] = useState("");
  const [dateOfBirth, setDateOfBirth] = useState("");
  const [heightCm, setHeightCm] = useState("");
  const [eyeColor, setEyeColor] = useState("");
  const [hairColor, setHairColor] = useState("");
  const [visibleIdentificationMark, setVisibleIdentificationMark] = useState("");
  const [workType, setWorkType] = useState("");
  const [workPlace, setWorkPlace] = useState("");
  const [purposeOrPlace, setPurposeOrPlace] = useState("");
  const [stationUnits, setStationUnits] = useState<StationUnitResponse[]>([]);
  const [addingUnitOpen, setAddingUnitOpen] = useState(false);
  const [newUnitCode, setNewUnitCode] = useState("");
  const [newUnitName, setNewUnitName] = useState("");
  const [validFrom, setValidFrom] = useState<string>(() => todayIso());
  const [validFromTime, setValidFromTime] = useState<string>("00:00");
  const [validUntil, setValidUntil] = useState<string>(() => addDaysIso(1827));
  const [validUntilTime, setValidUntilTime] = useState<string>("23:59");
  const [attachVehiclesEnabled, setAttachVehiclesEnabled] = useState(false);
  const [attachedVehicles, setAttachedVehicles] = useState<AttachedVehicleDraft[]>([]);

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
  const [pvReferenceDate, setPvReferenceDate] = useState("");
  const [pvValidUntil, setPvValidUntil] = useState<string>(() => addDaysIso(365));
  const [orgPrefix, setOrgPrefix] = useState("");
  const [contractorMode, setContractorMode] = useState<
    "LINK_WORKER" | "CREATE_MASTER"
  >("LINK_WORKER");
  const [contractorParentId, setContractorParentId] = useState("");
  const [selectedContractorParent, setSelectedContractorParent] =
    useState<IdentityDetailResponse | null>(null);
  const [contractorOrgAnchorOnly, setContractorOrgAnchorOnly] = useState(false);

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

  const [selectedDeskSerial, setSelectedDeskSerial] = useState<string>("");
  const [lastCreatedIdentity, setLastCreatedIdentity] =
    useState<IdentityDetailResponse | null>(null);
  const [passCardModalIdentity, setPassCardModalIdentity] =
    useState<IdentityDetailResponse | null>(null);
  const [stagedDocs, setStagedDocs] = useState<StagedSupportingDocument[]>([]);
  const [frtModalFactor, setFrtModalFactor] = useState<"FACE" | "FINGERPRINT" | null>(null);
  const [frtModalOpen, setFrtModalOpen] = useState(false);
  const [officersModalOpen, setOfficersModalOpen] = useState(false);

  const [qrScanInput, setQrScanInput] = useState("");
  const [qrResolving, setQrResolving] = useState(false);
  const [scannedQueue, setScannedQueue] = useState<QueuedQrSlip[]>([]);
  const [batchNewValidUntil, setBatchNewValidUntil] = useState<string>(() => addDaysIso(180));
  const [batchNewValidUntilTime, setBatchNewValidUntilTime] = useState<string>("23:59");

  const [dirSearchQuery, setDirSearchQuery] = useState("");
  const [dirNameQuery, setDirNameQuery] = useState("");
  const [dirPassQuery, setDirPassQuery] = useState("");
  const [dirCatFilter, setDirCatFilter] = useState<string>("");
  const [dirSortBy, setDirSortBy] = useState<IdentitySortBy>("recent_added");
  const [directoryRows, setDirectoryRows] = useState<IdentityDetailResponse[]>([]);
  const [dirLoading, setDirLoading] = useState(false);
  const [sponsorTypes, setSponsorTypes] = useState<StationSponsorTypeResponse[]>([]);

  const [bioAction, setBioAction] = useState<PendingBioAction | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [warningMsg, setWarningMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const isOrgAnchorOnly =
    module === "CONTRACTOR_INSTITUTIONAL" &&
    contractorMode === "CREATE_MASTER" &&
    contractorOrgAnchorOnly;

  const policyMaxDays = useMemo(() => {
    const fromPolicy = activePolicy?.max_validity_days_by_category?.[category];
    if (typeof fromPolicy === "number" && fromPolicy > 0) {
      return fromPolicy;
    }
    return ENROLLMENT_MODULE_META[module].defaultValidityDays;
  }, [activePolicy, category, module]);

  const effectiveTemplates = useMemo(
    () => (formTemplates !== undefined ? formTemplates : fetchedFormTemplates),
    [formTemplates, fetchedFormTemplates]
  );

  const passTemplates = useMemo(
    () =>
      effectiveTemplates.filter(
        (t) => t.is_active && t.base_target.startsWith("PASS_")
      ),
    [effectiveTemplates]
  );

  const vehicleTemplates = useMemo(
    () =>
      effectiveTemplates.filter(
        (t) => t.is_active && t.base_target === "VEHICLE_ENROLLMENT"
      ),
    [effectiveTemplates]
  );

  const activeVehicleTemplate = vehicleTemplates[0] ?? null;

  const customPassTemplates = useMemo(
    () => passTemplates.filter((t) => !t.is_builtin_default),
    [passTemplates]
  );

  const activePassTemplate = useMemo<FormTemplateResponse | null>(() => {
    if (passTemplates.length === 0) return null;
    const byKey = passTemplates.find((t) => t.template_key === selectedTemplateKey);
    if (byKey) return byKey;
    const byTarget = passTemplates.find(
      (t) => t.base_target === MODULE_TO_TARGET[module]
    );
    return byTarget ?? passTemplates[0] ?? null;
  }, [passTemplates, selectedTemplateKey, module]);

  const activeSchema = activePassTemplate?.schema_payload ?? null;

  const activeCustomFields: CustomFieldDefinition[] = useMemo(() => {
    const schemaCustomKeys = new Set(
      getCustomFieldsFromSchema(activeSchema).map((f) => f.field_key)
    );
    return (activePolicy?.custom_field_definitions ?? []).filter(
      (f) =>
        f.is_active &&
        f.applies_to_modules.includes(module) &&
        !schemaCustomKeys.has(f.field_key)
    );
  }, [activePolicy, activeSchema, module]);

  const deskOptions = useMemo(() => {
    const enrollDevs = devices.filter(
      (d) =>
        d.is_enabled &&
        (d.operational_mode === "ENROLLMENT_DESK" ||
          d.operational_mode === "PASS_GATE_ENROLL_IN")
    );
    const list = enrollDevs.length > 0 ? enrollDevs : devices;
    if (list.length === 0) {
      return [{ label: "No FRT terminals approved yet", value: "" }];
    }
    return list.map((d) => ({
      label: `${d.serial_number} · ${d.display_name}`,
      value: d.serial_number,
    }));
  }, [devices]);

  const loadReferenceData = useCallback(async () => {
    try {
      const [wins, devs, units, sponsorRows] = await Promise.all([
        apiRequest<GateAccessWindowResponse[]>("/api/v1/access-windows", { token }).catch(
          () => []
        ),
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }).catch(() => []),
        listStationUnits(token).catch(() => []),
        listSponsorTypes(true, token).catch(() => []),
      ]);
      setWindows(wins);
      setDevices(devs);
      if (Array.isArray(units)) {
        setStationUnits(units);
      }
      if (Array.isArray(sponsorRows)) {
        setSponsorTypes(sponsorRows);
      }
      const firstDesk =
        devs.find(
          (d) =>
            d.is_enabled &&
            (d.operational_mode === "ENROLLMENT_DESK" ||
              d.operational_mode === "PASS_GATE_ENROLL_IN")
        ) ?? devs[0];
      if (firstDesk) {
        setSelectedDeskSerial((prev) =>
          prev && devs.some((d) => d.serial_number === prev)
            ? prev
            : firstDesk.serial_number
        );
      } else {
        setSelectedDeskSerial("");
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
          search_text: dirSearchQuery.trim() || undefined,
          full_name: dirNameQuery.trim() || undefined,
          display_pass_code: dirPassQuery.trim().toUpperCase() || undefined,
          category: dirCatFilter || undefined,
          sort_by: dirSortBy,
          limit: 100,
        },
      });
      setDirectoryRows(rows);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load Pass Directory"));
    } finally {
      setDirLoading(false);
    }
  }, [token, dirSearchQuery, dirNameQuery, dirPassQuery, dirCatFilter, dirSortBy]);

  useEffect(() => {
    void loadReferenceData();
  }, [loadReferenceData]);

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
        // Fallback smoothly when running standalone or before form templates load
      });
    return () => {
      active = false;
    };
  }, [formTemplates, token, refreshSignal]);

  useEffect(() => {
    if (!activeSchema) return;
    setCustomValues((prev) => collectDefaultCustomValues(activeSchema, prev));
  }, [activeSchema]);

  useEffect(() => {
    void loadDirectory();
  }, [loadDirectory, refreshSignal]);

  function handleSelectModule(nextMod: EnrollmentModule, explicitTpl?: FormTemplateResponse) {
    setModule(nextMod);
    const targetKey = explicitTpl ? explicitTpl.template_key : MODULE_TO_TARGET[nextMod];
    setSelectedTemplateKey(targetKey);
    const cats = MODULE_CATEGORIES[nextMod];
    const nextCat =
      explicitTpl?.default_station_category &&
      cats.includes(explicitTpl.default_station_category)
        ? explicitTpl.default_station_category
        : cats[0] ?? "IAF_SERVING";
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
      setContractorMode("LINK_WORKER");
      setContractorParentId("");
      setSelectedContractorParent(null);
      setContractorOrgAnchorOnly(false);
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
      setIsGovtEmployee(false);
      setSponsorType("AF_PERSONNEL");
      setFamilyRelationPreset("SPOUSE");
      setRelationshipLabel("SPOUSE");
    }

    setGatePerms(defaultGatesForModule(nextMod));
  }

  function handleSelectPassTemplate(tpl: FormTemplateResponse) {
    const mappedModule = TARGET_TO_MODULE[tpl.base_target] ?? "MASTER_PERSONNEL";
    handleSelectModule(mappedModule, tpl);
  }

  function handleSelectCategory(nextCat: StationCategory) {
    setCategory(nextCat);
    const defaultDays =
      nextCat === "EX_SERVICEMAN" || nextCat === "SERVICE_VISITOR"
        ? 1
        : activePolicy?.max_validity_days_by_category?.[nextCat] ??
          ENROLLMENT_MODULE_META[module].defaultValidityDays;
    setValidUntil(addDaysIso(defaultDays));
    if (nextCat === "QUARTER_GUEST" || nextCat === "DOMESTIC_SERVANT_FAMILY_GUEST") {
      setRelationshipLabel(nextCat === "QUARTER_GUEST" ? "QUARTER_GUEST" : "DOMESTIC_FAMILY_GUEST");
    } else if (nextCat === "DOMESTIC_SERVANT") {
      setRelationshipLabel("DOMESTIC_HELPER");
    } else if (nextCat === "SERVICE_VISITOR") {
      setRelationshipLabel("SERVICE_VISITOR");
    }
  }

  function handleResetAfterPassCreated() {
    setLastCreatedIdentity(null);
    setFullName("");
    setServiceNo("");
    setRankOrTitle("");
    setUnitOrOrg("");
    setTradeOrBranch("");
    setQuarterOrAddress("");
    setPhone("");
    setRfidCardNo("");
    setGovIdVerifiedOffline(false);
    setIdCardNumber("");
    setFatherName("");
    setGender("");
    setDateOfBirth("");
    setHeightCm("");
    setEyeColor("");
    setHairColor("");
    setVisibleIdentificationMark("");
    setWorkType("");
    setWorkPlace("");
    setPurposeOrPlace("");
    setPvReferenceNo("");
    setPvReferenceDate("");
    setSponsorId("");
    setSelectedSponsor(null);
    setContractorParentId("");
    setSelectedContractorParent(null);
    setStagedDocs([]);
    setAttachedVehicles([]);
    setAttachVehiclesEnabled(false);
    setWizardStep(0);
  }

  async function handleAddStationUnit() {
    if (!newUnitCode.trim() || !newUnitName.trim()) {
      setErrorMsg("Enter both Unit Code and Display Name to add a station unit.");
      return;
    }
    try {
      const created = await createStationUnit(
        { unit_code: newUnitCode.trim(), display_name: newUnitName.trim() },
        token
      );
      setStationUnits((prev) => [...prev, created]);
      setUnitOrOrg(created.display_name);
      setAddingUnitOpen(false);
      setNewUnitCode("");
      setNewUnitName("");
      setStatusMsg(`Added Station Unit "${created.display_name}".`);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to add station unit"));
    }
  }

  function handleValidateStep0(): string | null {
    if (
      (module === "DEPENDENT_FAMILY" || module === "DOMESTIC_AND_GUEST") &&
      !sponsorId.trim()
    ) {
      return "Search and select the linked Sponsor (Employee, Contractor, or Shop) before continuing.";
    }
    if (module === "DEPENDENT_FAMILY" && !relationshipLabel.trim()) {
      return "Select or specify how the dependent is connected with the employee.";
    }
    if (
      module === "CONTRACTOR_INSTITUTIONAL" &&
      contractorMode === "LINK_WORKER" &&
      !contractorParentId.trim()
    ) {
      return "Search & select the existing Contractor / Shop Master, or click '+ Create New Contractor / Agency / Shop Master Instead'.";
    }
    if (!fullName.trim()) {
      return "Enter the pass holder's full name before continuing.";
    }
    if (
      module === "DEPENDENT_FAMILY" &&
      !isGovtEmployee &&
      isBuiltinFieldVisible(activeSchema, "quarter_or_address", true) &&
      !quarterOrAddress.trim()
    ) {
      return `Enter or fetch the dependent's ${getBuiltinFieldLabel(activeSchema, "quarter_or_address", "Permanent Address")} before continuing.`;
    }
    if (module === "MASTER_PERSONNEL" && !serviceNo.trim()) {
      return "Service Number or Employee ID is mandatory for Station Personnel.";
    }
    if (
      module === "SCHOOL_AND_VETERAN" &&
      category === "SCHOOL_GUARDIAN_STUDENT" &&
      (!schoolCode.trim() || !studentRoll.trim())
    ) {
      return "School Code and Student Roll Number are required for KV School passes.";
    }

    const builtinTextChecks: {
      key: string;
      val: string;
      applicable: boolean;
      fallbackRequired?: boolean;
    }[] = [
      { key: "rank_or_title", val: rankOrTitle, applicable: module !== "DEPENDENT_FAMILY" || isGovtEmployee },
      { key: "unit_or_org", val: unitOrOrg, applicable: module !== "DEPENDENT_FAMILY" || isGovtEmployee },
      { key: "trade_or_branch", val: tradeOrBranch, applicable: module !== "DEPENDENT_FAMILY" || isGovtEmployee },
      { key: "quarter_or_address", val: quarterOrAddress, applicable: true },
      { key: "phone", val: phone, applicable: true },
      { key: "rfid_card_no", val: rfidCardNo, applicable: true },
      { key: "gov_id_type", val: govIdType, applicable: true },
      {
        key: "quarter_no",
        val: quarterNo,
        applicable: module === "DEPENDENT_FAMILY" || module === "DOMESTIC_AND_GUEST",
      },
      {
        key: "pv_reference_no",
        val: pvReferenceNo,
        applicable:
          (module === "DOMESTIC_AND_GUEST" || module === "CONTRACTOR_INSTITUTIONAL") &&
          pvStatus !== "NOT_REQUIRED",
      },
      {
        key: "echs_or_ppo_no",
        val: echsOrPpoNo,
        applicable: module === "SCHOOL_AND_VETERAN" && category === "EX_SERVICEMAN",
      },
      {
        key: "student_class_section",
        val: studentClassSection,
        applicable: module === "SCHOOL_AND_VETERAN" && category === "SCHOOL_GUARDIAN_STUDENT",
      },
    ];
    for (const chk of builtinTextChecks) {
      if (
        chk.applicable &&
        isBuiltinFieldRequired(activeSchema, chk.key, chk.fallbackRequired ?? false) &&
        !chk.val.trim()
      ) {
        return `Form field "${getBuiltinFieldLabel(activeSchema, chk.key, chk.key)}" is marked mandatory.`;
      }
    }

    if (validUntil < validFrom) {
      return "Valid Until date must be on or after Valid From date.";
    }
    if (validUntil === validFrom && validUntilTime < validFromTime) {
      return "Until Time (24H) must be on or after From Time (24H) when dates match.";
    }
    if (attachVehiclesEnabled) {
      if (attachedVehicles.length === 0) {
        return "Add at least one vehicle or turn off Attach Vehicle.";
      }
      for (let i = 0; i < attachedVehicles.length; i += 1) {
        const veh = attachedVehicles[i]!;
        if (veh.plateNumber.trim().length < 4) {
          return `Attached Vehicle #${i + 1}: enter a valid License Plate Number (min 4 chars).`;
        }
        if (veh.permitValidUntil < veh.permitValidFrom) {
          return `Attached Vehicle #${i + 1}: Permit Valid Until cannot be earlier than Permit Valid From.`;
        }
        if (
          veh.permitValidUntil === veh.permitValidFrom &&
          veh.permitValidUntilTime < veh.permitValidFromTime
        ) {
          return `Attached Vehicle #${i + 1}: Permit Until Time (24H) must be on or after From Time (24H).`;
        }
      }
    }

    const schemaErr = validateSchemaCustomFields(activeSchema, customValues);
    if (schemaErr) return schemaErr;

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
    setWizardStep(isOrgAnchorOnly ? 2 : 1);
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
    const cleanedCustom = sanitizeCustomMetadataForSubmit(
      activeSchema,
      customValues,
      activeCustomFields
    );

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
      father_name: fatherName.trim() || null,
      gender: gender.trim() || null,
      id_card_number_masked: idCardNumber.trim() || null,
      date_of_birth: dateOfBirth.trim() || null,
      height_cm: heightCm.trim() ? Number(heightCm) : null,
      eye_color: eyeColor.trim() || null,
      hair_color: hairColor.trim() || null,
      visible_identification_mark: visibleIdentificationMark.trim() || null,
      work_type: workType.trim() || null,
      work_place: workPlace.trim() || null,
      purpose_or_place: purposeOrPlace.trim() || null,
      rfid_card_no: rfidCardNo.trim() || null,
      gov_id_verified_offline: govIdVerifiedOffline,
      gov_id_type: govIdType.trim() || null,
      valid_from: validFrom,
      valid_from_time: validFromTime || "00:00",
      valid_until: validUntil,
      valid_until_time: validUntilTime || "23:59",
      gate_permissions: backendPermissions,
      form_template_key: activePassTemplate?.template_key ?? null,
      custom_metadata: cleanedCustom,
      ...(attachVehiclesEnabled && attachedVehicles.length > 0
        ? {
            attached_vehicles: draftsToAttachedVehiclePayload(
              attachedVehicles,
              activeVehicleTemplate?.template_key ?? null,
              activeVehicleTemplate?.schema_payload ?? null
            ),
          }
        : {}),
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
        rank_or_title: isGovtEmployee ? rankOrTitle.trim() || null : null,
        unit_or_org: isGovtEmployee ? unitOrOrg.trim() || null : null,
        trade_or_branch: isGovtEmployee ? tradeOrBranch.trim() || null : null,
        enrollment_module: module,
        category: "FAMILY_DEPENDENT",
        sponsor_identity_id: sponsorId.trim(),
        sponsor_type: sponsorType,
        relationship_label: relationshipLabel.trim() || "DEPENDENT",
        quarter_no: quarterNo.trim() || null,
        service_or_emp_no: isGovtEmployee
          ? serviceNo.trim().toUpperCase() || null
          : null,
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
        pv_reference_date: pvReferenceDate.trim() || null,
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
      const anchorOnly = contractorMode === "CREATE_MASTER" && contractorOrgAnchorOnly;
      return {
        ...base,
        enrollment_module: module,
        category,
        gate_permissions: anchorOnly ? [] : backendPermissions,
        org_prefix: orgPrefix.trim().toUpperCase() || null,
        service_or_emp_no: null,
        parent_contractor_id:
          contractorMode === "LINK_WORKER"
            ? contractorParentId.trim() || null
            : null,
        is_org_anchor_only: anchorOnly,
        sponsor_type: sponsorType,
        relationship_label:
          relationshipLabel.trim() ||
          (contractorMode === "CREATE_MASTER"
            ? "CONTRACTOR_MASTER"
            : "CONTRACT_WORKER"),
        pv_status: pvStatus,
        pv_reference_no: pvReferenceNo.trim() || null,
        pv_reference_date: pvReferenceDate.trim() || null,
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
        const enrolledVehicleCount =
          attachVehiclesEnabled ? attachedVehicles.length : 0;
        setStagedDocs([]);
        setAttachedVehicles([]);
        setAttachVehiclesEnabled(false);
        setLastCreatedIdentity(created);
        setStatusMsg(
          created.device_pin !== null
            ? `Pass ${created.display_pass_code} (${created.full_name}) enrolled & counted INSIDE at Pass Section (PIN ${created.device_pin})${
                enrolledVehicleCount > 0
                  ? ` + ${enrolledVehicleCount} attached vehicle(s) registered`
                  : ""
              }. Timed FRT Capture ready below.`
            : `Organization anchor ${created.display_pass_code} (${created.full_name}) registered (No FRT Gate Access / PIN)${
                enrolledVehicleCount > 0
                  ? ` + ${enrolledVehicleCount} attached vehicle(s) registered`
                  : ""
              }.`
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
              new_valid_until_time: batchNewValidUntilTime || "23:59",
            },
          }
        );
        setStatusMsg(
          `Batch renewed ${resp.renewed_count} pass(es) until ${batchNewValidUntil} ${batchNewValidUntilTime || "23:59"}: ${resp.renewed_pass_codes.join(", ")}`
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
      <div className="iaf-page-banner">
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
      </div>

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
          {me.role === "DATA_FEEDER" && (
            <Banner
              status="info"
              collapsible={false}
              title="Data Feeder Mode (1-Day Ex-Serviceman & Demographic Prep)"
              description="As DATA_FEEDER, you can enroll 1-day Ex-Serviceman passes (MI Room / Canteen / ECHS), edit demographic fields, and issue visitor passes. Permanent, Dependent, Domestic, Contractor & KV School enrollments require PASS_AUTHORIZER or MASTER_ADMIN."
            />
          )}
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
                  module === "DEPENDENT_FAMILY" ||
                  module === "DOMESTIC_AND_GUEST" ||
                  module === "CONTRACTOR_INSTITUTIONAL"
                    ? "Sponsor / Firm & Identity"
                    : "Category & Identity"
                }
                description={
                  module === "DEPENDENT_FAMILY"
                    ? "Link employee, relationship & address"
                    : module === "DOMESTIC_AND_GUEST"
                      ? "Link sponsor (employee / shop) & ID"
                      : module === "CONTRACTOR_INSTITUTIONAL"
                        ? "Link branch worker or create firm master"
                        : "Select module & pass holder"
                }
              />
              <Step
                step={1}
                label="Gate & Shift Matrix"
                description="Permitted gates & shift timings"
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
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <VStack gap={0.5}>
                      <Text weight="semibold">1. Choose Pass Category Group</Text>
                      {activePassTemplate && (
                        <Text type="supporting" color="secondary">
                          Active Form: {activePassTemplate.title} · {activePassTemplate.form_type_label}
                        </Text>
                      )}
                    </VStack>
                    <ExcelTemplateToolbar
                      templateKey={activePassTemplate?.template_key ?? MODULE_TO_TARGET[module]}
                      templateTitle={activePassTemplate?.title ?? ENROLLMENT_MODULE_META[module].label}
                      token={token}
                      onImportCompleted={loadDirectory}
                    />
                  </HStack>
                  <Grid columns={{ minWidth: 230, max: 3 }} gap={2}>
                    {ALL_MODULES.map((mod) => {
                      const meta = ENROLLMENT_MODULE_META[mod];
                      const builtinKey = MODULE_TO_TARGET[mod];
                      const builtinTpl = passTemplates.find((t) => t.template_key === builtinKey);
                      const isSelected =
                        module === mod &&
                        (!activePassTemplate || activePassTemplate.is_builtin_default);
                      const cardLabel =
                        builtinTpl && builtinTpl.version_no > 1
                          ? builtinTpl.title
                          : meta.label;
                      const cardDesc =
                        builtinTpl && builtinTpl.version_no > 1 && builtinTpl.description
                          ? builtinTpl.description
                          : meta.description;
                      return (
                        <SelectableCard
                          key={mod}
                          label={cardLabel}
                          isSelected={isSelected}
                          onChange={() => handleSelectModule(mod)}
                          variant={isSelected ? "blue" : "default"}
                          padding={3}
                        >
                          <VStack gap={1}>
                            <HStack hAlign="between" vAlign="center">
                              <Text weight="semibold">{cardLabel}</Text>
                              <Badge
                                label={`${meta.defaultValidityDays}d`}
                                variant={isSelected ? "info" : "neutral"}
                              />
                            </HStack>
                            <Text type="supporting" color="secondary">
                              {cardDesc}
                            </Text>
                          </VStack>
                        </SelectableCard>
                      );
                    })}
                    {customPassTemplates.map((tpl) => {
                      const mappedMod = TARGET_TO_MODULE[tpl.base_target] ?? "MASTER_PERSONNEL";
                      const isSelected = activePassTemplate?.template_key === tpl.template_key;
                      return (
                        <SelectableCard
                          key={tpl.template_key}
                          label={tpl.title}
                          isSelected={isSelected}
                          onChange={() => handleSelectPassTemplate(tpl)}
                          variant={isSelected ? "blue" : "default"}
                          padding={3}
                        >
                          <VStack gap={1}>
                            <HStack hAlign="between" vAlign="center" gap={1}>
                              <Text weight="semibold">{tpl.title}</Text>
                              <Badge
                                label="Custom Form"
                                variant={isSelected ? "info" : "purple"}
                              />
                            </HStack>
                            <Text type="supporting" color="secondary">
                              {tpl.description || `${ENROLLMENT_MODULE_META[mappedMod].label} (${tpl.form_type_label})`}
                            </Text>
                          </VStack>
                        </SelectableCard>
                      );
                    })}
                  </Grid>
                </VStack>
              </Card>

              {(module === "DEPENDENT_FAMILY" || module === "DOMESTIC_AND_GUEST") && (
                <Card padding={4}>
                  <VStack gap={3}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <VStack gap={0.5}>
                        <Text weight="semibold">
                          2.{" "}
                          {module === "DEPENDENT_FAMILY"
                            ? "Link to Station Employee (Sponsor Lookup)"
                            : "Link Sponsor (Station Employee / Contractor / Shop)"}
                        </Text>
                        <Text type="supporting" color="secondary">
                          {module === "DEPENDENT_FAMILY"
                            ? "Search the employee by Service / ID No or name to link this family member"
                            : "Search any active Station Employee, Contractor Master, or Commercial Shop owner sponsoring this helper or guest"}
                        </Text>
                      </VStack>
                      <Badge
                        label={
                          module === "DEPENDENT_FAMILY"
                            ? "Rank / Unit / Trade Auto-Inherited"
                            : "Backend Unique Child Pass (.S / .G)"
                        }
                        variant="info"
                      />
                    </HStack>

                    <IdentityPickerField
                      searchFirstMode
                      label={
                        module === "DEPENDENT_FAMILY"
                          ? "Search Employee by ID No or Name"
                          : "Search Sponsor (Employee, Contractor, or Shop)"
                      }
                      value={sponsorId}
                      selectedIdentity={selectedSponsor}
                      onChange={(v, picked) => {
                        setSponsorId(v);
                        if (picked) {
                          setSelectedSponsor(picked);
                          setSponsorType(inferSponsorTypeFromCategory(picked.category));
                          if (picked.quarter_or_address && !quarterNo) {
                            setQuarterNo(picked.quarter_or_address);
                          }
                        } else if (!v) {
                          setSelectedSponsor(null);
                        }
                      }}
                      token={token}
                      isRequired
                      placeholder={
                        module === "DEPENDENT_FAMILY"
                          ? "Enter Service / Employee ID No (e.g. 11111, IAF-31892) or Name..."
                          : "Search Service No, Contractor Code (MES-0001 / SHP-0001), or Name..."
                      }
                    />

                    <Grid columns={{ minWidth: 230, max: 3 }} gap={3}>
                      {module === "DEPENDENT_FAMILY" ? (
                        <>
                          <Selector
                            placement="below"
                            label={getBuiltinFieldLabel(
                              activeSchema,
                              "relationship_label",
                              "Relationship with Selected Employee"
                            )}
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
                            options={(
                              getBuiltinFieldConfig(activeSchema, "relationship_label")
                                ?.options.length
                                ? getBuiltinFieldConfig(activeSchema, "relationship_label")!
                                    .options
                                : FAMILY_RELATION_PRESETS
                            ).map((opt) => ({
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
                          <SchemaAdaptableField
                            schema={activeSchema}
                            fieldKey="quarter_no"
                            fallbackLabel="Station Quarter Number"
                            fallbackPlaceholder="e.g., 14-B (auto-filled if linked)"
                            value={quarterNo}
                            onChange={setQuarterNo}
                          />
                        </>
                      ) : (
                        <>
                          {isBuiltinFieldVisible(activeSchema, "sponsor_type", true) && (
                            <Selector
                              placement="below"
                              label={getBuiltinFieldLabel(
                                activeSchema,
                                "sponsor_type",
                                "Sponsor Classification"
                              )}
                              value={sponsorType}
                              onChange={(v) => setSponsorType(v as SponsorType)}
                              options={
                                sponsorTypes.length > 0
                                  ? sponsorTypes.map((st) => ({
                                      label: st.display_name,
                                      value: st.sponsor_code,
                                    }))
                                  : [
                                      ...(
                                        Object.keys(SPONSOR_TYPE_LABELS) as SponsorType[]
                                      ).map((st) => ({
                                        label: SPONSOR_TYPE_LABELS[st],
                                        value: st,
                                      })),
                                      {
                                        label: "Other / Custom Classification",
                                        value: "OTHER",
                                      },
                                    ]
                              }
                            />
                          )}
                          {isBuiltinFieldVisible(activeSchema, "relationship_label", true) && (
                            <Selector
                              placement="below"
                              label={getBuiltinFieldLabel(
                                activeSchema,
                                "relationship_label",
                                "Engagement / Role Label"
                              )}
                              value={relationshipLabel}
                              onChange={(v) =>
                                setRelationshipLabel(v || "DOMESTIC_HELPER")
                              }
                              options={(
                                getBuiltinFieldConfig(activeSchema, "relationship_label")
                                  ?.options.length
                                  ? getBuiltinFieldConfig(activeSchema, "relationship_label")!
                                      .options
                                  : DOMESTIC_RELATION_PRESETS
                              ).map((opt) => ({
                                label: opt.label,
                                value: opt.value,
                              }))}
                            />
                          )}
                          <SchemaAdaptableField
                            schema={activeSchema}
                            fieldKey="quarter_no"
                            fallbackLabel="Quarter / Shop Location"
                            fallbackPlaceholder="e.g., Qtr 14-B or Shop #3"
                            value={quarterNo}
                            onChange={setQuarterNo}
                          />
                        </>
                      )}
                    </Grid>

                    {module === "DEPENDENT_FAMILY" &&
                      isBuiltinFieldVisible(activeSchema, "is_govt_employee", true) && (
                        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                          <Switch
                            label={getBuiltinFieldLabel(
                              activeSchema,
                              "is_govt_employee",
                              "Government-Employed Spouse"
                            )}
                            value={isGovtEmployee}
                            onChange={setIsGovtEmployee}
                          />
                          {isGovtEmployee && (
                            <Badge
                              variant="blue"
                              label="Full Station Personnel fields enabled below"
                            />
                          )}
                        </HStack>
                      )}
                  </VStack>
                </Card>
              )}

              {module === "CONTRACTOR_INSTITUTIONAL" && (
                <Card padding={4}>
                  <VStack gap={3}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <VStack gap={0.5}>
                        <Text weight="semibold">
                          2.{" "}
                          {contractorMode === "LINK_WORKER"
                            ? "Link Branch / Worker to Existing Contractor or Shop"
                            : "Create New Contractor / Agency / Commercial Shop Master"}
                        </Text>
                        <Text type="supporting" color="secondary">
                          {contractorMode === "LINK_WORKER"
                            ? "Search an enrolled firm or shopkeeper to generate a unique branch pass (.W1, .W2) automatically on the server."
                            : "Backend auto-assigns a globally unique contractor/shop ID (e.g., MES-0001, AGN-0001, SHP-0001) so workers can link under it."}
                        </Text>
                      </VStack>
                      <Button
                        size="sm"
                        variant={
                          contractorMode === "LINK_WORKER" ? "secondary" : "primary"
                        }
                        label={
                          contractorMode === "LINK_WORKER"
                            ? "+ Create New Contractor / Agency / Shop Master Instead"
                            : "Link Branch / Worker to Existing Firm Instead"
                        }
                        onClick={() => {
                          if (contractorMode === "LINK_WORKER") {
                            setContractorMode("CREATE_MASTER");
                            setContractorParentId("");
                            setSelectedContractorParent(null);
                            setRelationshipLabel("CONTRACTOR_MASTER");
                          } else {
                            setContractorMode("LINK_WORKER");
                            setContractorOrgAnchorOnly(false);
                            setRelationshipLabel("CONTRACT_WORKER");
                          }
                        }}
                      />
                    </HStack>

                    {contractorMode === "LINK_WORKER" ? (
                      <>
                        <IdentityPickerField
                          searchFirstMode
                          label="Search Existing Contractor / Agency / Shop"
                          value={contractorParentId}
                          selectedIdentity={selectedContractorParent}
                          onChange={(v, picked) => {
                            setContractorParentId(v);
                            if (picked) {
                              setSelectedContractorParent(picked);
                              setSponsorType(
                                inferSponsorTypeFromCategory(picked.category)
                              );
                              if (!unitOrOrg.trim()) {
                                setUnitOrOrg(
                                  picked.unit_or_org ?? picked.full_name
                                );
                              }
                            } else if (!v) {
                              setSelectedContractorParent(null);
                            }
                          }}
                          token={token}
                          isRequired
                          placeholder="Search by MES-0001, SHP-0001, firm name, or shopkeeper..."
                        />
                        <Grid columns={{ minWidth: 220, max: 2 }} gap={3}>
                          <Selector
                            placement="below"
                            label="Branch / Worker Role"
                            value={relationshipLabel}
                            onChange={(v) =>
                              setRelationshipLabel(v || "CONTRACT_WORKER")
                            }
                            options={CONTRACTOR_BRANCH_ROLES.map((opt) => ({
                              label: opt.label,
                              value: opt.value,
                            }))}
                          />
                          <TextInput
                            label="Custom Role Note (if applicable)"
                            value={rankOrTitle}
                            onChange={setRankOrTitle}
                            isOptional
                            placeholder="e.g., Electrician, Canteen Boy"
                          />
                        </Grid>
                      </>
                    ) : (
                      <Grid columns={{ minWidth: 230, max: 2 }} gap={3}>
                        <TextInput
                          label="Firm / Shop Short Prefix (Optional)"
                          value={orgPrefix}
                          onChange={setOrgPrefix}
                          isOptional
                          placeholder="e.g., APEX, MESB, SHP (Auto-ID assigned on save)"
                        />
                        <Switch
                          label="Org Anchor Only (No FRT Gate Access / PIN)"
                          value={contractorOrgAnchorOnly}
                          onChange={setContractorOrgAnchorOnly}
                        />
                      </Grid>
                    )}
                  </VStack>
                </Card>
              )}

              <Card padding={4}>
                <VStack gap={3}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <Text weight="semibold">
                      {module === "DEPENDENT_FAMILY" ||
                      module === "DOMESTIC_AND_GUEST" ||
                      module === "CONTRACTOR_INSTITUTIONAL"
                        ? isGovtEmployee && module === "DEPENDENT_FAMILY"
                          ? "3. Government-Employed Spouse — Full Station Personnel Fields"
                          : "3. Pass Holder Details & Validity"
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

                  {module === "DEPENDENT_FAMILY" && !isGovtEmployee ? (
                    <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                      <SchemaAdaptableField
                        schema={activeSchema}
                        fieldKey="full_name"
                        fallbackLabel="Full Legal Name"
                        fallbackPlaceholder="As printed on Card / Offline QR"
                        fallbackRequired
                        value={fullName}
                        onChange={setFullName}
                      />
                      <Selector
                        placement="below"
                        label="Gender"
                        hasClear
                        value={gender || null}
                        onChange={(v) => setGender(v ?? "")}
                        options={[
                          { value: "Male", label: "Male" },
                          { value: "Female", label: "Female" },
                          { value: "Other", label: "Other" },
                        ]}
                      />
                      <SchemaAdaptableField
                        schema={activeSchema}
                        fieldKey="quarter_or_address"
                        fallbackLabel="Permanent Address"
                        fallbackPlaceholder="Permanent home address (or Fetch from Card/QR)"
                        fallbackRequired
                        value={quarterOrAddress}
                        onChange={setQuarterOrAddress}
                      />
                      <SchemaAdaptableField
                        schema={activeSchema}
                        fieldKey="phone"
                        fallbackLabel="Contact Phone"
                        fallbackPlaceholder="10-digit station/mobile number"
                        value={phone}
                        onChange={setPhone}
                      />
                      <DateInput
                        label={getBuiltinFieldLabel(activeSchema, "valid_from", "Valid From")}
                        value={toIsoDateString(validFrom)}
                        onChange={(v) => v && setValidFrom(v)}
                        format="system_date"
                        presentation="native"
                        isRequired
                      />
                      <Time24Input
                        label="From Time (24H)"
                        value={toIsoTimeString(validFromTime, "00:00")}
                        onChange={(v) => setValidFromTime(v ?? "00:00")}
                        isRequired
                      />
                      <DateInput
                        label={getBuiltinFieldLabel(
                          activeSchema,
                          "valid_until",
                          "Valid Until (Auto-calculated from Policy)"
                        )}
                        value={toIsoDateString(validUntil)}
                        onChange={(v) => v && setValidUntil(v)}
                        format="system_date"
                        presentation="native"
                        isRequired
                      />
                      <Time24Input
                        label="Until Time (24H)"
                        value={toIsoTimeString(validUntilTime, "23:59")}
                        onChange={(v) => setValidUntilTime(v ?? "23:59")}
                        isRequired
                      />
                    </Grid>
                  ) : (
                    <>
                      <Card padding={3} variant="muted">
                        <VStack gap={2}>
                          <Grid columns={{ minWidth: 220, max: 3 }} gap={2}>
                            {isBuiltinFieldVisible(
                              activeSchema,
                              "gov_id_verified_offline",
                              true
                            ) && (
                              <Switch
                                label={getBuiltinFieldLabel(
                                  activeSchema,
                                  "gov_id_verified_offline",
                                  "Offline Govt / Service ID Visually Checked"
                                )}
                                value={govIdVerifiedOffline}
                                onChange={setGovIdVerifiedOffline}
                              />
                            )}
                            <Selector
                              placement="below"
                              label="Checked Document Label"
                              value={govIdType || "Official ID Card"}
                              onChange={(v) => setGovIdType(v || "Official ID Card")}
                              options={[
                                { value: "Official ID Card", label: "Official ID Card" },
                                {
                                  value: "Aadhaar Card",
                                  label: "Aadhaar Card (Masked Last 4 Stored)",
                                },
                                {
                                  value: "PAN / Driving Licence",
                                  label: "PAN / Driving Licence",
                                },
                                {
                                  value: "Service / ECHS Card",
                                  label: "Service / ECHS Card",
                                },
                                {
                                  value: "Passport / Voter ID",
                                  label: "Passport / Voter ID",
                                },
                                { value: "Other Document", label: "Other Document" },
                              ]}
                            />
                            <TextInput
                              label="Govt ID / Aadhaar No (Aadhaar auto-masked)"
                              value={idCardNumber}
                              onChange={setIdCardNumber}
                              isOptional
                              placeholder="12-digit Aadhaar stores last 4 digits only"
                            />
                          </Grid>
                        </VStack>
                      </Card>
                      <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                        {module !== "DEPENDENT_FAMILY" && (
                          <Selector
                            placement="below"
                            label={getBuiltinFieldLabel(
                              activeSchema,
                              "category",
                              "Station Category"
                            )}
                            value={category}
                            onChange={(v) => handleSelectCategory(v as StationCategory)}
                            options={MODULE_CATEGORIES[module].map((cat) => ({
                              label: humanCategoryLabel(cat),
                              value: cat,
                            }))}
                          />
                        )}
                        <SchemaAdaptableField
                          schema={activeSchema}
                          fieldKey="full_name"
                          fallbackLabel="Full Legal Name"
                          fallbackPlaceholder="As verified on offline ID / service record"
                          fallbackRequired
                          value={fullName}
                          onChange={setFullName}
                        />
                      {module === "CONTRACTOR_INSTITUTIONAL" ? (
                        <Card padding={2} variant="blue">
                          <VStack gap={0.5}>
                            <Text size="sm" weight="semibold">
                              Unique Contractor / Branch Pass ID
                            </Text>
                            <Text size="sm" color="secondary">
                              {contractorMode === "LINK_WORKER" &&
                              selectedContractorParent
                                ? `Auto-assigned on save: ${selectedContractorParent.display_pass_code}.W*`
                                : orgPrefix.trim()
                                  ? `Auto-assigned on save: ${orgPrefix.trim().toUpperCase()}-0001`
                                  : "Backend Auto-Assigned (MES / AGN / SHP) on save"}
                            </Text>
                          </VStack>
                        </Card>
                      ) : (
                        (module === "MASTER_PERSONNEL" ||
                          isBuiltinFieldVisible(activeSchema, "service_or_emp_no", true)) && (
                          <TextInput
                            label={getBuiltinFieldLabel(
                              activeSchema,
                              "service_or_emp_no",
                              module === "MASTER_PERSONNEL"
                                ? "Service / Employee No"
                                : "Government / Service Employee No (if any)"
                            )}
                            value={serviceNo}
                            onChange={setServiceNo}
                            isRequired={
                              module === "MASTER_PERSONNEL" ||
                              isBuiltinFieldRequired(activeSchema, "service_or_emp_no", false)
                            }
                            isOptional={
                              module !== "MASTER_PERSONNEL" &&
                              !isBuiltinFieldRequired(activeSchema, "service_or_emp_no", false)
                            }
                            placeholder={
                              module === "MASTER_PERSONNEL"
                                ? "e.g., IAF-31892 or 28491-F"
                                : "Optional Govt / Station Employee No"
                            }
                          />
                        )
                      )}
                        {module !== "CONTRACTOR_INSTITUTIONAL" && (
                          <SchemaAdaptableField
                            schema={activeSchema}
                            fieldKey="rank_or_title"
                            fallbackLabel="Rank or Role Title"
                            fallbackPlaceholder="e.g., Sqn Ldr, PGT, Section Officer"
                            value={rankOrTitle}
                            onChange={setRankOrTitle}
                          />
                        )}
                        <VStack gap={1}>
                          <SchemaAdaptableField
                            schema={activeSchema}
                            fieldKey="unit_or_org"
                            fallbackLabel={
                              module === "CONTRACTOR_INSTITUTIONAL"
                                ? "Firm / Contractor Organization"
                                : "Unit / Squadron / Organization"
                            }
                            fallbackPlaceholder="e.g., 43 WING OPS, MES SULUR"
                            value={unitOrOrg}
                            onChange={setUnitOrOrg}
                          />
                          {stationUnits.length > 0 && (
                            <HStack gap={1} vAlign="end">
                              <Selector
                                placement="below"
                                label="Quick Pick Station Unit"
                                isLabelHidden
                                size="sm"
                                hasClear
                                placeholder="Choose saved unit..."
                                value={
                                  stationUnits.some((u) => u.display_name === unitOrOrg)
                                    ? unitOrOrg
                                    : null
                                }
                                onChange={(v) => v && setUnitOrOrg(v)}
                                options={stationUnits.map((u) => ({
                                  value: u.display_name,
                                  label: `${u.unit_code} — ${u.display_name}`,
                                }))}
                              />
                              <Button
                                size="sm"
                                variant="ghost"
                                label={addingUnitOpen ? "Cancel" : "+ Add Unit"}
                                onClick={() => setAddingUnitOpen((prev) => !prev)}
                              />
                            </HStack>
                          )}
                          {addingUnitOpen && (
                            <HStack gap={1} vAlign="end">
                              <TextInput
                                label="New Unit Code"
                                isLabelHidden
                                size="sm"
                                placeholder="Code (e.g., 408-AF)"
                                value={newUnitCode}
                                onChange={setNewUnitCode}
                              />
                              <TextInput
                                label="New Unit Name"
                                isLabelHidden
                                size="sm"
                                placeholder="Full Unit Name"
                                value={newUnitName}
                                onChange={setNewUnitName}
                              />
                              <Button
                                size="sm"
                                variant="primary"
                                label="Save"
                                onClick={() => void handleAddStationUnit()}
                              />
                            </HStack>
                          )}
                        </VStack>
                        {module !== "CONTRACTOR_INSTITUTIONAL" && (
                          <SchemaAdaptableField
                            schema={activeSchema}
                            fieldKey="trade_or_branch"
                            fallbackLabel="Trade / Branch"
                            fallbackPlaceholder="e.g., F(P), Electrician, Admin"
                            value={tradeOrBranch}
                            onChange={setTradeOrBranch}
                          />
                        )}
                        {module !== "CONTRACTOR_INSTITUTIONAL" &&
                          isBuiltinFieldVisible(activeSchema, "residency_type", true) && (
                            <Selector
                              placement="below"
                              label={getBuiltinFieldLabel(
                                activeSchema,
                                "residency_type",
                                "Residency Classification"
                              )}
                              value={residencyType}
                              onChange={(v) => setResidencyType(v as ResidencyType)}
                              options={(
                                Object.keys(RESIDENCY_LABELS) as ResidencyType[]
                              ).map((rt) => ({
                                label: RESIDENCY_LABELS[rt],
                                value: rt,
                              }))}
                            />
                          )}
                        <SchemaAdaptableField
                          schema={activeSchema}
                          fieldKey="quarter_or_address"
                          fallbackLabel={
                            module === "DEPENDENT_FAMILY" ||
                            module === "CONTRACTOR_INSTITUTIONAL"
                              ? "Permanent Address / Local Residence"
                              : "Quarter No or Local Locality"
                          }
                          fallbackPlaceholder="e.g., Qtr 14-B or Sulur Town"
                          value={quarterOrAddress}
                          onChange={setQuarterOrAddress}
                        />
                        <SchemaAdaptableField
                          schema={activeSchema}
                          fieldKey="phone"
                          fallbackLabel="Contact Phone"
                          fallbackPlaceholder="10-digit station/mobile number"
                          value={phone}
                          onChange={setPhone}
                        />
                        <Selector
                          placement="below"
                          label="Gender"
                          hasClear
                          value={gender || null}
                          onChange={(v) => setGender(v ?? "")}
                          options={[
                            { value: "Male", label: "Male" },
                            { value: "Female", label: "Female" },
                            { value: "Other", label: "Other" },
                          ]}
                        />
                        {(module === "DOMESTIC_AND_GUEST" ||
                          module === "CONTRACTOR_INSTITUTIONAL") && (
                          <TextInput
                            label="Father / Husband Name"
                            value={fatherName}
                            onChange={setFatherName}
                            isOptional
                            placeholder="Father or spouse name"
                          />
                        )}
                        {module === "DOMESTIC_AND_GUEST" &&
                          category === "DOMESTIC_SERVANT" && (
                            <>
                              <DateInput
                                label="Date of Birth"
                                format="system_date"
                                presentation="native"
                                value={
                                  dateOfBirth
                                    ? toIsoDateString(dateOfBirth)
                                    : undefined
                                }
                                onChange={(v) => setDateOfBirth(v ?? "")}
                                hasClear
                                isOptional
                              />
                              <TextInput
                                label="Height (cm)"
                                value={heightCm}
                                onChange={setHeightCm}
                                isOptional
                                placeholder="e.g., 168"
                              />
                              <TextInput
                                label="Color of Eye"
                                value={eyeColor}
                                onChange={setEyeColor}
                                isOptional
                                placeholder="e.g., Dark Brown"
                              />
                              <TextInput
                                label="Color of Hair"
                                value={hairColor}
                                onChange={setHairColor}
                                isOptional
                                placeholder="e.g., Black"
                              />
                              <TextInput
                                label="Visible Identification Mark"
                                value={visibleIdentificationMark}
                                onChange={setVisibleIdentificationMark}
                                isOptional
                                placeholder="e.g., Mole on left cheek"
                              />
                            </>
                          )}
                        {module === "CONTRACTOR_INSTITUTIONAL" && (
                          <>
                            <TextInput
                              label="Type of Work / Occupation"
                              value={workType}
                              onChange={setWorkType}
                              isOptional
                              placeholder="e.g., Mason, Electrician, Catering"
                            />
                            <TextInput
                              label="Place of Work"
                              value={workPlace}
                              onChange={setWorkPlace}
                              isOptional
                              placeholder="e.g., Hangar-2 / Domestic SMQ"
                            />
                          </>
                        )}
                        {(category === "EX_SERVICEMAN" ||
                          category === "SERVICE_VISITOR") && (
                          <TextInput
                            label="Purpose / Facility (MI Room, Canteen, ECHS, Office)"
                            value={purposeOrPlace}
                            onChange={setPurposeOrPlace}
                            isOptional
                            placeholder="e.g., MI Room / ECHS / CSD Canteen"
                          />
                        )}
                        <DateInput
                          label={getBuiltinFieldLabel(
                            activeSchema,
                            "valid_from",
                            "Valid From"
                          )}
                          value={toIsoDateString(validFrom)}
                          onChange={(v) => v && setValidFrom(v)}
                          format="system_date"
                          presentation="native"
                          isRequired
                        />
                        <Time24Input
                          label="From Time (24H)"
                          value={toIsoTimeString(validFromTime, "00:00")}
                          onChange={(v) => setValidFromTime(v ?? "00:00")}
                          isRequired
                        />
                        <DateInput
                          label={getBuiltinFieldLabel(
                            activeSchema,
                            "valid_until",
                            "Valid Until (Auto-calculated from Policy)"
                          )}
                          value={toIsoDateString(validUntil)}
                          onChange={(v) => v && setValidUntil(v)}
                          format="system_date"
                          presentation="native"
                          isRequired
                        />
                        <Time24Input
                          label="Until Time (24H)"
                          value={toIsoTimeString(validUntilTime, "23:59")}
                          onChange={(v) => setValidUntilTime(v ?? "23:59")}
                          isRequired
                        />
                      </Grid>
                    </>
                  )}

                  <Divider />

                  <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                    {(module === "DOMESTIC_AND_GUEST" ||
                      module === "CONTRACTOR_INSTITUTIONAL") && (
                      <>
                        {isBuiltinFieldVisible(activeSchema, "pv_status", true) && (
                          <Selector
                            placement="below"
                            label={getBuiltinFieldLabel(
                              activeSchema,
                              "pv_status",
                              "Police Verification (PV) Status"
                            )}
                            value={pvStatus}
                            onChange={(v) =>
                              setPvStatus(v as PoliceVerificationStatus)
                            }
                            options={(
                              Object.keys(
                                PV_STATUS_LABELS
                              ) as PoliceVerificationStatus[]
                            ).map((k) => ({
                              label: PV_STATUS_LABELS[k],
                              value: k,
                            }))}
                          />
                        )}
                        <SchemaAdaptableField
                          schema={activeSchema}
                          fieldKey="pv_reference_no"
                          fallbackLabel="PV File Reference"
                          fallbackPlaceholder="e.g., CBE-PV-2026-102"
                          value={pvReferenceNo}
                          onChange={setPvReferenceNo}
                        />
                        <DateInput
                          label="PV Reference Date"
                          value={
                            pvReferenceDate
                              ? toIsoDateString(pvReferenceDate)
                              : undefined
                          }
                          onChange={(v) => setPvReferenceDate(v ?? "")}
                          format="system_date"
                          presentation="native"
                          hasClear
                          isDisabled={pvStatus === "NOT_REQUIRED"}
                        />
                        {isBuiltinFieldVisible(activeSchema, "pv_valid_until", true) && (
                          <DateInput
                            label={getBuiltinFieldLabel(
                              activeSchema,
                              "pv_valid_until",
                              "PV Valid Until"
                            )}
                            value={toIsoDateString(pvValidUntil)}
                            onChange={(v) => v && setPvValidUntil(v)}
                            format="system_date"
                            presentation="native"
                            isDisabled={pvStatus === "NOT_REQUIRED"}
                          />
                        )}
                      </>
                    )}
                    {module === "SCHOOL_AND_VETERAN" &&
                      category === "EX_SERVICEMAN" && (
                        <SchemaAdaptableField
                          schema={activeSchema}
                          fieldKey="echs_or_ppo_no"
                          fallbackLabel="ECHS / PPO Card Number"
                          fallbackPlaceholder="Optional — leave blank to auto-assign ESM-0001"
                          value={echsOrPpoNo}
                          onChange={setEchsOrPpoNo}
                        />
                      )}
                    {module === "SCHOOL_AND_VETERAN" &&
                      category === "SCHOOL_GUARDIAN_STUDENT" && (
                        <>
                          <SchemaAdaptableField
                            schema={activeSchema}
                            fieldKey="school_code"
                            fallbackLabel="School Code"
                            fallbackRequired
                            value={schoolCode}
                            onChange={setSchoolCode}
                          />
                          <SchemaAdaptableField
                            schema={activeSchema}
                            fieldKey="student_roll"
                            fallbackLabel="Student Roll Number"
                            fallbackRequired
                            value={studentRoll}
                            onChange={setStudentRoll}
                          />
                          <SchemaAdaptableField
                            schema={activeSchema}
                            fieldKey="student_class_section"
                            fallbackLabel="Relation & Class Section"
                            fallbackPlaceholder="e.g., Class 9-B"
                            value={studentClassSection}
                            onChange={(v) => {
                              setStudentClassSection(v);
                              setRelationToStudent("GUARDIAN");
                            }}
                          />
                          {isBuiltinFieldVisible(activeSchema, "dormant_student", true) && (
                            <Switch
                              label={getBuiltinFieldLabel(
                                activeSchema,
                                "dormant_student",
                                "Dormant Student Profile (Guardian Pass Only)"
                              )}
                              value={dormantStudent}
                              onChange={setDormantStudent}
                            />
                          )}
                        </>
                      )}
                  </Grid>

                  <PassAttachedVehicleSection
                    isEnabled={attachVehiclesEnabled}
                    onToggleEnabled={setAttachVehiclesEnabled}
                    drafts={attachedVehicles}
                    onChangeDrafts={setAttachedVehicles}
                    vehicleSchema={activeVehicleTemplate?.schema_payload ?? null}
                    passValidFrom={validFrom}
                    passHolderName={fullName}
                  />

                  <SupportingDocsPanel
                    token={token}
                    identityId={lastCreatedIdentity?.id ?? null}
                    stagedDocs={stagedDocs}
                    onStagedDocsChange={setStagedDocs}
                  />

                  <DynamicCustomSections
                    schema={activeSchema}
                    values={customValues}
                    onChangeValue={(fieldKey, nextVal) =>
                      setCustomValues((prev) => ({ ...prev, [fieldKey]: nextVal }))
                    }
                    token={token}
                    targetScope={activePassTemplate?.base_target ?? MODULE_TO_TARGET[module]}
                  />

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
                                placement="below"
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
              {(module === "DEPENDENT_FAMILY" ||
                module === "DOMESTIC_AND_GUEST") && (
                <Banner
                  status="info"
                  collapsible={false}
                  title={`Linked Sponsor: ${
                    selectedSponsor
                      ? `${selectedSponsor.rank_or_title ? `${selectedSponsor.rank_or_title} ` : ""}${selectedSponsor.full_name} (${selectedSponsor.service_or_emp_no ?? selectedSponsor.display_pass_code})`
                      : sponsorId
                  } · Relationship: ${relationshipLabel}`}
                  description={`Permanent Address: ${quarterOrAddress || "Not specified"}${quarterNo ? ` · Station Quarter / Firm: ${quarterNo}` : ""}`}
                />
              )}
              {module === "CONTRACTOR_INSTITUTIONAL" && (
                <Banner
                  status="info"
                  collapsible={false}
                  title={
                    contractorMode === "LINK_WORKER"
                      ? `Linked Firm Master: ${
                          selectedContractorParent
                            ? `${selectedContractorParent.full_name} (${selectedContractorParent.display_pass_code})`
                            : contractorParentId
                        } · Role: ${relationshipLabel}`
                      : contractorOrgAnchorOnly
                        ? "New Organization Anchor Only (No FRT Gate PIN Allocated)"
                        : `New Contractor / Agency / Shop Master (${orgPrefix.trim().toUpperCase() || "Auto-Prefixed"})`
                  }
                  description={
                    contractorOrgAnchorOnly
                      ? "Organization anchors act as parent records for linking workers (.W1, .W2) and do not need physical gate permissions."
                      : "Assign permitted perimeter gates and shift time windows below for eSSL 38-FRT synchronization."
                  }
                />
              )}

              <Card padding={4}>
                {isOrgAnchorOnly ? (
                  <VStack gap={3}>
                    <Banner
                      status="info"
                      collapsible={false}
                      title="Org Anchor Only · Gate & FRT Step Skipped"
                      description="This firm/shop master anchor has no FRT PIN or gate access. Proceed directly to review and authorizer seal."
                    />
                    <HStack hAlign="between">
                      <Button
                        variant="secondary"
                        label="Back: Category & Identity"
                        onClick={() => setWizardStep(0)}
                      />
                      <Button
                        variant="primary"
                        label="Next: Review Org Anchor & Create"
                        onClick={() => setWizardStep(2)}
                      />
                    </HStack>
                  </VStack>
                ) : (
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
                        placement="below"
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
                                  placement="below"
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
                )}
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
                      {isOrgAnchorOnly
                        ? "None (Org Anchor Only · No FRT Gate Access)"
                        : `${permittedGateCount} of ${STATION_GATES.length} perimeter gates`}
                    </MetadataListItem>
                    <MetadataListItem label="Supporting Documents Attached">
                      {`${stagedDocs.length} verification file(s) staged`}
                    </MetadataListItem>
                  </MetadataList>

                  <Divider />

                  {isOrgAnchorOnly ? (
                    <VStack gap={2}>
                      <Banner
                        status="info"
                        collapsible={false}
                        title="Organization Anchor Only · No FRT Hardware Registration"
                        description="No eSSL FRT PIN or gate biometric capture is needed for this anchor profile. Branch workers can be linked under this ID right after creation."
                      />
                      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                        <Text type="supporting" color="secondary">
                          Pass Operator: {me.rank ?? ""} {me.full_name} ({me.service_no})
                        </Text>
                        <Button
                          variant="primary"
                          size="lg"
                          label="Open Authorizer Seal & Save Org Anchor"
                          onClick={() => setBioAction({ kind: "CREATE_IDENTITY" })}
                        />
                      </HStack>
                    </VStack>
                  ) : (
                    <Grid columns={{ minWidth: 240, max: 3 }} gap={3}>
                      <Selector
                        placement="below"
                        label="Pass Gate FRT Terminal (for immediate capture)"
                        value={selectedDeskSerial}
                        onChange={setSelectedDeskSerial}
                        options={deskOptions}
                      />
                      <SchemaAdaptableField
                        schema={activeSchema}
                        fieldKey="rfid_card_no"
                        fallbackLabel="Assigned RFID Token (Tap / Scan Serial)"
                        fallbackPlaceholder="Tap RFID card on reader or enter serial..."
                        value={rfidCardNo}
                        onChange={setRfidCardNo}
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
                  )}

                  <HStack hAlign="start">
                    <Button
                      variant="secondary"
                      label={
                        isOrgAnchorOnly
                          ? "Back: Identity & Org Anchor"
                          : "Back: Sponsor & Gates"
                      }
                      onClick={() => setWizardStep(isOrgAnchorOnly ? 0 : 1)}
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
                            label={
                              lastCreatedIdentity.device_pin !== null
                                ? `PIN ${lastCreatedIdentity.device_pin}`
                                : "Registry Only · No FRT PIN"
                            }
                            variant={lastCreatedIdentity.device_pin !== null ? "green" : "blue"}
                          />
                        </HStack>
                        <Text type="supporting" color="secondary">
                          {lastCreatedIdentity.device_pin !== null
                            ? "Enrolled for immediate eSSL ADMS sync & QR sticky slip printing"
                            : "Organization anchor saved in station registry — ready for worker linking & QR pass card"}
                        </Text>
                      </VStack>
                      <HStack gap={2} wrap="wrap">
                        {lastCreatedIdentity.device_pin !== null && (
                          <>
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
                          </>
                        )}
                        <Button
                          size="sm"
                          variant="secondary"
                          icon={<PrinterIcon width={14} height={14} />}
                          label="Show / Print Pass & QR"
                          onClick={() =>
                            setPassCardModalIdentity(lastCreatedIdentity)
                          }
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
                        <Button
                          size="sm"
                          variant="ghost"
                          label="Close & Start New Pass"
                          onClick={handleResetAfterPassCreated}
                        />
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
                  <Time24Input
                    label="New Expiry Time (24H)"
                    value={toIsoTimeString(batchNewValidUntilTime, "23:59")}
                    onChange={(v) => setBatchNewValidUntilTime(v ?? "23:59")}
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
              <Grid columns={{ minWidth: 185, max: 5 }} gap={2}>
                <TextInput
                  label="Quick Search (Service No / Name / Pass / Phone)"
                  value={dirSearchQuery}
                  onChange={setDirSearchQuery}
                  placeholder="e.g., 941320 or name..."
                  hasClear
                />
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
                  placement="below"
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
                <Selector
                  placement="below"
                  label="Sort By"
                  value={dirSortBy}
                  onChange={(v) =>
                    setDirSortBy((v || "recent_added") as IdentitySortBy)
                  }
                  options={[
                    { label: "Recently Added First", value: "recent_added" },
                    { label: "Recently Updated First", value: "recent_updated" },
                    { label: "Pass Code (A → Z)", value: "pass_code" },
                    { label: "Expiring Soonest", value: "expiry_soon" },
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
                            label={`${formatValidityWindow24h(
                              row.valid_from,
                              row.valid_from_time,
                              row.valid_until,
                              row.valid_until_time
                            )} (${daysInfo.text})`}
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
        expectedAction="PASS_APPROVAL"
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

      {qrFetchOpen && (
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
      )}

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

      {passCardModalIdentity && (
        <StationPassCardModal
          isOpen={passCardModalIdentity !== null}
          onClose={() => setPassCardModalIdentity(null)}
          token={token}
          identity={passCardModalIdentity}
        />
      )}
    </VStack>
  );
}
