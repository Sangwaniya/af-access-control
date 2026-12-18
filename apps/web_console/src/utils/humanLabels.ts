import type { ISOTimeString } from "@astryxdesign/core/utils";
import type {
  BreathalyzerResult,
  ComplianceAlertTier,
  CustomFieldType,
  DeviceDockState,
  DeviceOperationalMode,
  EnrollmentModule,
  GatePostureLevel,
  HaNodeRole,
  IdentityStatus,
  LaneType,
  LateExitActionMode,
  PlateFormat,
  PoliceVerificationStatus,
  PunchDecision,
  ReleaseRolloutStatus,
  RfidCardColorBatch,
  RfidCardStatus,
  RoleCapabilityKey,
  RuleConditionSpec,
  RuleEffectKind,
  RuleTargetScope,
  SecurityZone,
  SponsorType,
  StationCategory,
  SystemRole,
  VehicleCategory,
  VehicleDocKind,
  VehicleStatus,
  VerificationMethod,
  VisitorPassStatus,
  WatchdogAlertKind,
  WorkstationRole,
} from "../api/types";

export interface LabelMeta {
  label: string;
  description: string;
}

export const GATE_META: Record<string, LabelMeta> = {
  ALL: {
    label: "All Station Gates",
    description: "Include recent punches across every station gate",
  },
  G1_TRICHY: {
    label: "G1 · Trichy Gate (Highway Entry)",
    description: "Outer highway intake funneling vehicles & personnel into G2 Main Gate",
  },
  PASS_SECTION: {
    label: "Pass Section Desk (Inside G2 Main Gate)",
    description: "Indoor pass issuance, renewals, biometric capture & document verification desk",
  },
  G1_PASS: {
    label: "Pass Section Desk (Inside G2 Main Gate)",
    description: "Indoor pass issuance, renewals, biometric capture & document verification desk",
  },
  G2_MAIN: {
    label: "Main Gate (G2)",
    description: "Primary 24×7 vehicle, personnel & visitor highway corridor",
  },
  G3_KADAMPADI: {
    label: "Kadampadi Gate (G3)",
    description: "Domestic quarters & local staff perimeter gate",
  },
  G4_KV_SCHOOL: {
    label: "KV School Gate (G4)",
    description: "Kendriya Vidyalaya school students & guardian entry lane",
  },
  G5_TECH: {
    label: "Technical Gate (G5)",
    description: "High-security technical area with mandatory escort enforcement",
  },
  G6_WELFARE: {
    label: "Welfare & Veteran Gate (G6)",
    description: "ECHS polyclinic & veteran fast-track access lane",
  },
  G7_TARANG: {
    label: "Tarang Shakti Gate — Tech Direct (G7)",
    description:
      "Normal highway-to-Technical Area gate (entry/exit updates both Tech Area & Base)",
  },
};

export function humanGateLabel(gateId: string): string {
  return GATE_META[gateId]?.label ?? gateId;
}

export function humanGateDescription(gateId: string): string {
  return GATE_META[gateId]?.description ?? "Station access corridor";
}

export const OPERATIONAL_MODE_META: Record<DeviceOperationalMode, LabelMeta> = {
  BIDIRECTIONAL_GATE: {
    label: "Bi-Directional In/Out Lane",
    description: "Toggles IN/OUT automatically after the duplicate scan cooldown",
  },
  DEDICATED_ENTRY: {
    label: "One-Way Entry Gate (IN Only)",
    description: "Punches always record INSIDE; repeat scans never flip presence to OUTSIDE",
  },
  DEDICATED_EXIT: {
    label: "One-Way Exit Gate (OUT Only)",
    description: "Punches record OUTSIDE (pair with Dedicated Entry on dual-FRT gates)",
  },
  PASS_GATE_ENROLL_IN: {
    label: "Pass Gate (Enroll + Auto-In)",
    description: "Issues passes under authorizer biometric scan and logs initial IN",
  },
  ENROLLMENT_DESK: {
    label: "Enrollment & Biometric Desk",
    description: "Captures face/fingerprint templates and authorizer tickets",
  },
  HANDHELD_ROAMING: {
    label: "Roaming QRT Patrol",
    description: "Mobile patrol unit assigned to a gate; syncs only users permitted at that gate",
  },
  DORMANT_STANDBY: {
    label: "Dormant Standby",
    description: "Disabled until activated (e.g., Tarang Shakti emergency scramble)",
  },
};

export const DOCK_STATE_LABELS: Record<DeviceDockState, string> = {
  OUTDOOR_MOUNTED: "Outdoor Mounted",
  GUMTI_DOCKED_SYNC: "Gumti Indoor Sync",
  OFFLINE_ROAMING: "Roaming Handheld",
};

export const POSTURE_META: Record<
  GatePostureLevel,
  LabelMeta & { tier: ComplianceAlertTier }
> = {
  LEVEL_4_HIGH_ALERT: {
    label: "Level 4 — High Alert (Biometric Only)",
    description:
      "RFID cards locked out; Yellow-tier vehicles halted for sentry verification",
    tier: "RED",
  },
  LEVEL_3_STANDARD: {
    label: "Level 3 — Standard Operations",
    description:
      "Face, Fingerprint, RFID & ANPR enforced against active shift windows",
    tier: "GREEN",
  },
  LEVEL_2_DEGRADED_HARDWARE: {
    label: "Level 2 — Degraded Hardware Bypass",
    description:
      "Temporary timed hardware/ANPR bypass active; auto-restores to Level 3",
    tier: "YELLOW",
  },
  LEVEL_1_EMERGENCY_SCRAMBLE: {
    label: "Level 1 — Emergency Scramble",
    description: "Tarang Shakti surge posture active on emergency corridor",
    tier: "RED",
  },
};

export const ENROLLMENT_MODULE_META: Record<
  EnrollmentModule,
  LabelMeta & { defaultValidityDays: number }
> = {
  MASTER_PERSONNEL: {
    label: "Station Personnel",
    description: "IAF Serving, Defence Civilian, DRDO/Allied & DSC staff",
    defaultValidityDays: 1827,
  },
  DEPENDENT_FAMILY: {
    label: "Family Dependents",
    description: "Spouse, children & parents linked to a quarter sponsor",
    defaultValidityDays: 1827,
  },
  DOMESTIC_AND_GUEST: {
    label: "Domestic Staff & Guests",
    description: "Multi-quarter helpers, cooks, drivers & quarter guests",
    defaultValidityDays: 365,
  },
  CONTRACTOR_INSTITUTIONAL: {
    label: "Contractors & Shops",
    description: "MES workers, partner agencies & commercial/mess staff",
    defaultValidityDays: 180,
  },
  SCHOOL_AND_VETERAN: {
    label: "School & Ex-Servicemen",
    description: "KV school guardians/students & ECHS veterans",
    defaultValidityDays: 365,
  },
};

export const CATEGORY_LABELS: Record<StationCategory, string> = {
  IAF_SERVING: "IAF Serving Personnel",
  DEFENCE_CIVILIAN: "Defence Civilian",
  ALLIED_FORCE_DRDO: "Allied Force / DRDO",
  DSC_PERSONNEL: "DSC Security Personnel",
  FAMILY_DEPENDENT: "Family Dependent",
  DOMESTIC_SERVANT: "Domestic Staff",
  DOMESTIC_SERVANT_FAMILY_GUEST: "Domestic Servant Family Guest",
  QUARTER_GUEST: "Quarter Guest",
  MES_WORKER: "MES Contractor Worker",
  PARTNER_AGENCY: "Partner Agency Staff",
  COMMERCIAL_SHOP_MESS: "Commercial Shop / Mess Staff",
  SERVICE_VISITOR: "Service Visitor (Official Work)",
  SCHOOL_GUARDIAN_STUDENT: "School Guardian / Student",
  EX_SERVICEMAN: "Ex-Serviceman / Veteran",
};

export function humanCategoryLabel(cat: string): string {
  return (CATEGORY_LABELS as Record<string, string>)[cat] ?? cat;
}

export const SPONSOR_TYPE_LABELS: Record<SponsorType, string> = {
  AF_PERSONNEL: "Air Force Personnel",
  ALLIED_DRDO: "Allied / DRDO Officer",
  DSC_MES: "DSC / MES Supervisor",
  SHOPKEEPER: "Station Shopkeeper",
  DHABA_OWNER: "Mess / Dhaba Operator",
  LABOUR_SUPERVISOR: "MES Labour Supervisor",
  MESS_ADMIN: "Mess Administrator",
  PARTNER_ORG: "Partner Organization",
  SCHOOL_ADMIN: "School Administration",
};

export const IDENTITY_STATUS_LABELS: Record<IdentityStatus, string> = {
  ACTIVE: "Active Pass",
  PENDING_APPROVAL: "Pending Biometric Approval",
  SUSPENDED: "Suspended",
  POSTED_OUT: "Posted Out / Closed",
  EXPIRED: "Expired",
  SOFT_DELETED: "Archived / Expired",
};

export const RESIDENCY_LABELS: Record<string, string> = {
  INSIDE_QUARTER: "Inside Station Quarters",
  OUTSIDE_CIVIL: "Outside Civil Area",
  INSTITUTIONAL_ENCLAVE: "Institutional Enclave",
  LIVING_IN_CPL_BELOW: "Living In (Cpl & Below)",
};

export function humanResidencyLabel(residency: string | null | undefined): string {
  if (!residency) return "Not Specified";
  return RESIDENCY_LABELS[residency] ?? residency.replace(/_/g, " ");
}

export const PV_STATUS_LABELS: Record<PoliceVerificationStatus, string> = {
  NOT_REQUIRED: "Not Required",
  VERIFIED: "Police Verified",
  PROVISIONAL_ONLINE: "Provisional Online PV (Grace)",
  EXPIRED: "PV Expired",
};

export const SECURITY_ZONE_META: Record<
  SecurityZone,
  LabelMeta & { rfidRange: string; badgeVariant: "green" | "yellow" | "red" }
> = {
  DOMESTIC_GREEN: {
    label: "Domestic Zone (Green)",
    description: "Quarters, welfare & shopping complex — Pink cards 001–120",
    rfidRange: "001–120",
    badgeVariant: "green",
  },
  SCHOOL_AMBER: {
    label: "School Zone (Amber)",
    description: "KV School & educational corridor — Amber cards 121–160",
    rfidRange: "121–160",
    badgeVariant: "yellow",
  },
  TECHNICAL_RED: {
    label: "Technical Zone (Red — Escort Mandatory)",
    description: "Airfield & tech hangars — Red cards 161–200 · Escort required",
    rfidRange: "161–200",
    badgeVariant: "red",
  },
};

export const RFID_BATCH_LABELS: Record<RfidCardColorBatch, string> = {
  PINK_DOMESTIC: "Pink Domestic (001–120)",
  AMBER_SCHOOL: "Amber School (121–160)",
  RED_TECHNICAL: "Red Technical (161–200)",
  BLUE_SPECIAL: "Blue Special Escort",
};

export const RFID_STATUS_LABELS: Record<RfidCardStatus, string> = {
  AVAILABLE: "Available",
  ISSUED: "Issued to Visitor",
  LOST_BLACKLISTED: "Lost / Blacklisted",
  DAMAGED_RETIRED: "Damaged / Retired",
};

export const VISITOR_STATUS_LABELS: Record<VisitorPassStatus, string> = {
  CHECKED_IN_ACTIVE: "Checked In (Active)",
  CHECKED_OUT_CLOSED: "Checked Out",
  OVERSTAY_ALERT: "Overstay Alert",
  EXPIRED: "Expired",
  REVOKED: "Revoked",
};

export const BA_RESULT_LABELS: Record<BreathalyzerResult, string> = {
  PASS_ZERO_BAC: "0.00 mg — PASS (Zero BAC)",
  FAIL_POSITIVE_BAC: "POSITIVE BAC — FAIL (Auto-Suspend)",
  REFUSED_TEST: "Refused Test (Auto-Suspend)",
};

export const PLATE_FORMAT_LABELS: Record<PlateFormat, string> = {
  CIVILIAN_HSRP: "Civilian HSRP",
  BHARAT_SERIES: "Bharat (BH) Series",
  MILITARY_BROAD_ARROW: "Military Broad Arrow (↑)",
  SPECIAL_INSTITUTIONAL: "Station / Institutional",
};

export const VEHICLE_CATEGORY_LABELS: Record<VehicleCategory, string> = {
  FOUR_WHEELER: "Four-Wheeler (Car / SUV)",
  TWO_WHEELER: "Two-Wheeler (Scooter / Bike)",
  HEAVY_COMMERCIAL: "Heavy Commercial / Supply Truck",
  SCHOOL_BUS: "School Bus / Transport",
  MILITARY_SERVICE_VEHICLE: "Military Service Vehicle (↑)",
  EMERGENCY_CONVOY: "Emergency / Convoy Vehicle",
};

export const VEHICLE_STATUS_LABELS: Record<VehicleStatus, string> = {
  ACTIVE: "Active Permit",
  SUSPENDED: "Suspended",
  EXPIRED: "Expired",
  BLACKLISTED: "Blacklisted",
};

export const VEHICLE_DOC_LABELS: Record<VehicleDocKind, string> = {
  RC: "Registration (RC)",
  DL: "Driving Licence (DL)",
  INSURANCE: "Insurance",
  PUC: "Emission (PUC)",
  STATION_PERMIT: "Station Permit",
};

export const PUNCH_DECISION_LABELS: Record<PunchDecision, string> = {
  ACCEPTED_IN: "Entered Base (IN)",
  ACCEPTED_OUT: "Exited Base (OUT)",
  DUPLICATE_IGNORED: "60s Duplicate Blocked",
  DENIED_TIME_WINDOW: "Denied — Outside Shift Hours",
  DENIED_GATE_UNAUTHORIZED: "Denied — Gate Not Permitted",
  DENIED_EXPIRED: "Denied — Pass / Doc Expired",
  DENIED_SUSPENDED: "Denied — Pass Suspended",
  APPROVER_BIOMETRIC_STAMP: "Authorizer Biometric Stamp",
};

export const VERIFY_METHOD_LABELS: Record<VerificationMethod, string> = {
  FACE: "Face Verification",
  FINGERPRINT: "Fingerprint Scan",
  RFID_CARD: "RFID Card Tap",
  SENTRY_OVERRIDE_BIO: "Sentry Biometric Override",
};

export const WATCHDOG_KIND_LABELS: Record<WatchdogAlertKind, string> = {
  PERSONNEL_SHIFT_OVERSTAY: "Shift Overstay",
  PERSONNEL_MAX_HOURS_OVERSTAY: "Max Hours Overstay",
  VISITOR_PASS_OVERSTAY: "Visitor Overstay",
  VEHICLE_OVERSTAY: "Vehicle Overstay",
  LATE_EXIT_ATTEMPT: "Late Exit Attempt",
};

export const ROLE_META: Record<SystemRole, LabelMeta> = {
  MASTER_ADMIN: {
    label: "Station Master Admin",
    description: "Full command, fleet configuration & policy studio control",
  },
  PASS_AUTHORIZER: {
    label: "Pass Section Authorizer",
    description: "Biometric sign-off for passes, renewals, vehicles & devices",
  },
  DATA_FEEDER: {
    label: "Pass Data Feeder",
    description: "Prepares enrollments & visitor passes for authorizer stamp",
  },
  GATE_SENTRY: {
    label: "Gate Duty Sentry",
    description: "Live gate monitoring, ANPR, Breathalyzer checks & checkouts",
  },
  COMMAND_VIEWER: {
    label: "Command & AOC Viewer",
    description: "Read-only headcount, reports, audit chain & evacuation muster",
  },
};

export const CAPABILITY_META: Record<RoleCapabilityKey, LabelMeta> = {
  ENROLL_MASTER_PERSONNEL: {
    label: "Enroll Station Personnel",
    description: "Register IAF, Defence Civilian, DRDO & DSC passes",
  },
  ENROLL_DEPENDENT_AND_DOMESTIC: {
    label: "Enroll Dependents & Domestic Staff",
    description: "Register family dependents, servants & quarter guests",
  },
  ENROLL_CONTRACTOR_AND_SCHOOL: {
    label: "Enroll Contractors & School Passes",
    description: "Register MES workers, shops, KV students & veterans",
  },
  ISSUE_VISITOR_PASS: {
    label: "Issue Visitor Passes",
    description: "Parse offline QR slips & assign 001–200 RFID visitor cards",
  },
  REGISTER_AND_UPDATE_VEHICLE: {
    label: "Register & Renew Vehicles",
    description: "Manage vehicle plates, RC/DL/Insurance/PUC & permits",
  },
  SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET: {
    label: "Manual Checkout (No Bio Stamp)",
    description: "Allow direct manual checkout without authorizer biometric ticket",
  },
  RUN_WATCHDOG_AND_ACK_ALERTS: {
    label: "Run Watchdog & Ack Alerts",
    description: "Trigger overstay sweeps and acknowledge/resolve alerts",
  },
  EXPORT_EVACUATION_AND_DAILY_REPORTS: {
    label: "Export Evacuation & Daily Reports",
    description: "Download RFC-4180 evacuation muster CSV & daily summaries",
  },
};

export const LATE_EXIT_LABELS: Record<LateExitActionMode, string> = {
  ALLOW_WITH_ALERT: "Allow Exit & Raise Watchdog Alert",
  HARD_DENY_EXIT: "Hard Block Exit Until Authorizer Override",
};

export const CUSTOM_FIELD_TYPE_LABELS: Record<CustomFieldType, string> = {
  TEXT: "Text Field",
  INTEGER: "Whole Number",
  BOOLEAN: "Yes / No Toggle",
  DATE_ISO: "Calendar Date",
  SELECT_ENUM: "Dropdown Choice",
};

export const RULE_SCOPE_LABELS: Record<RuleTargetScope, string> = {
  PERSONNEL_PUNCH: "Personnel Biometric Gate Scan",
  VEHICLE_ANPR: "Vehicle ANPR Lane Scan",
};

export const RULE_EFFECT_LABELS: Record<RuleEffectKind, string> = {
  REQUIRE_BA_CHECK_PROMPT: "Require Mandatory Breathalyzer (BA Check)",
  DENY_ACCESS: "Deny Gate Access",
  ALLOW_TEMPORARY_WINDOW_BYPASS: "Allow Temporary Overtime Window Bypass",
  OVERRIDE_COOLDOWN_SEC: "Override 60s Duplicate Cooldown",
};

export function translateErrorMessage(status: number, detail: string): string {
  const clean = detail.trim();
  if (status === 403) {
    if (clean.toLowerCase().includes("ticket")) {
      return `Authorizer Biometric Stamp required or expired — ask an Authorizer to scan Face/Fingerprint on the Pass Gate FRT (${clean}).`;
    }
    return `Permission denied for your current role or gate scope: ${clean}`;
  }
  if (status === 409) {
    if (clean.toLowerCase().includes("ticket")) {
      return "This single-use biometric scan was already used or expired — please scan your Face or Fingerprint again.";
    }
    return `Conflict with existing record: ${clean}`;
  }
  if (status === 422) {
    return `Please check the highlighted fields before submitting: ${clean}`;
  }
  if (status === 404) {
    return `Record not found on Core Server: ${clean}`;
  }
  return clean || "Operation could not be completed on Core Server.";
}

export function formatDaysUntil(dateIso: string | null | undefined): {
  text: string;
  days: number | null;
  tier: ComplianceAlertTier;
} {
  if (!dateIso) {
    return { text: "No expiry recorded", days: null, tier: "YELLOW" };
  }
  const target = new Date(`${dateIso.slice(0, 10)}T00:00:00Z`);
  if (Number.isNaN(target.getTime())) {
    return { text: dateIso, days: null, tier: "YELLOW" };
  }
  const now = new Date();
  const todayUtc = Date.UTC(
    now.getUTCFullYear(),
    now.getUTCMonth(),
    now.getUTCDate()
  );
  const diffDays = Math.round((target.getTime() - todayUtc) / 86_400_000);
  if (diffDays < 0) {
    return {
      text: `Expired ${Math.abs(diffDays)} day(s) ago`,
      days: diffDays,
      tier: "RED",
    };
  }
  if (diffDays === 0) {
    return { text: "Expires today", days: 0, tier: "YELLOW" };
  }
  if (diffDays <= 30) {
    return { text: `${diffDays} days left`, days: diffDays, tier: "YELLOW" };
  }
  return { text: `${diffDays} days left`, days: diffDays, tier: "GREEN" };
}

export type IsoDateString =
  `${number}${number}${number}${number}-${number}${number}-${number}${number}`;

export function toIsoDateString(
  val: string | null | undefined,
  fallback = "2026-01-01"
): IsoDateString {
  const clean = (val ?? "").slice(0, 10);
  if (/^\d{4}-\d{2}-\d{2}$/.test(clean)) {
    return clean as IsoDateString;
  }
  return fallback as IsoDateString;
}

export function toIsoTimeString(
  val: string | null | undefined,
  fallback = "00:00"
): ISOTimeString {
  const clean = (val ?? "").trim();
  const m = /^([01]\d|2[0-3]):([0-5]\d)(?::[0-5]\d)?$/.exec(clean);
  if (m) {
    return `${m[1]}:${m[2]}` as ISOTimeString;
  }
  return fallback as ISOTimeString;
}

export function formatRuleSentence(params: {
  targetScope: RuleTargetScope;
  conditions: Partial<RuleConditionSpec>;
  effectKind: RuleEffectKind;
  effectValueInt?: number | null;
  validUntilIso?: string | null;
}): string {
  const { targetScope, conditions, effectKind, effectValueInt, validUntilIso } =
    params;

  const subjectParts: string[] = [];
  if (conditions.categories && conditions.categories.length > 0) {
    subjectParts.push(
      conditions.categories.map((c) => humanCategoryLabel(c)).join(" or ")
    );
  }
  if (conditions.vehicle_categories && conditions.vehicle_categories.length > 0) {
    subjectParts.push(
      conditions.vehicle_categories
        .map((vc) => VEHICLE_CATEGORY_LABELS[vc] ?? vc)
        .join(" or ")
    );
  }
  if (subjectParts.length === 0) {
    subjectParts.push(
      targetScope === "VEHICLE_ANPR"
        ? "Any registered vehicle"
        : "Any pass holder"
    );
  }

  const gateClause =
    conditions.gate_ids && conditions.gate_ids.length > 0
      ? ` at ${conditions.gate_ids.map(humanGateLabel).join(", ")}`
      : " at any station gate";

  const methodClause =
    conditions.verify_methods && conditions.verify_methods.length > 0
      ? ` via ${conditions.verify_methods
          .map((m) => VERIFY_METHOD_LABELS[m] ?? m)
          .join(" / ")}`
      : "";

  const timeClause =
    conditions.start_time_ist && conditions.end_time_ist
      ? ` between ${conditions.start_time_ist}–${conditions.end_time_ist} IST`
      : "";

  let actionText = RULE_EFFECT_LABELS[effectKind];
  if (effectKind === "OVERRIDE_COOLDOWN_SEC" && effectValueInt) {
    actionText = `Set duplicate scan cooldown to ${effectValueInt}s`;
  }
  const expiryClause = validUntilIso
    ? ` until ${validUntilIso.slice(0, 10)}`
    : "";

  return `IF ${subjectParts.join(" ")} scans${gateClause}${methodClause}${timeClause} -> ${actionText}${expiryClause}`;
}

export const RELEASE_STATUS_LABELS: Record<
  ReleaseRolloutStatus,
  { label: string; variant: "green" | "blue" | "yellow" | "red" | "neutral" }
> = {
  STAGED_VERIFIED: { label: "Verified Staging", variant: "blue" },
  ACTIVE_LIVE: { label: "Active Live", variant: "green" },
  ROLLED_BACK: { label: "Rolled Back", variant: "yellow" },
  FAILED_SMOKE_GATE: { label: "Auto-Rolled Back (Smoke Fail)", variant: "red" },
  SUPERSEDED_PREVIOUS: { label: "Previous Verified", variant: "neutral" },
};

export const HA_ROLE_LABELS: Record<HaNodeRole, string> = {
  PRIMARY_SERVER: "ML110 Primary Server",
  HOT_STANDBY: "NVMe Hot Standby",
  EDGE_WORKSTATION: "Gate Edge Workstation",
};

export const WORKSTATION_ROLE_META: Record<WorkstationRole, LabelMeta> = {
  PASS_SECTION_WORKSTATION: {
    label: "Pass Section Workstation",
    description: "Pass counter enrollment desk with camera/FRT/USB scanner",
  },
  MAIN_GATE_WORKSTATION: {
    label: "Main Gate Workstation",
    description: "Main gate (G2) sentry workstation with USB BA, QR & ANPR",
  },
  TECH_GATE_WORKSTATION: {
    label: "Tech Gate Workstation",
    description: "Technical area gate (G5) sentry & perimeter ANPR node",
  },
  DATA_FEEDING_WORKSTATION: {
    label: "Data Feeding Workstation",
    description: "Back-office data entry, document scan & pass prep console",
  },
};

export const LANE_TYPE_LABELS: Record<LaneType, string> = {
  PEDESTRIAN: "Pedestrian Turnstile / Door",
  TWO_WHEELER: "Two-Wheeler Lane",
  FOUR_WHEELER: "Four-Wheeler Car Lane",
  HEAVY_VEHICLE: "Heavy / Commercial Vehicle Lane",
  PASS_COUNTER: "Indoor Pass Section Counter",
  QRT_MOBILE: "QRT Mobile Handheld",
};
