export const STATION_GATES = [
  "G1_TRICHY",
  "G2_MAIN",
  "G3_KADAMPADI",
  "G4_KV_SCHOOL",
  "G5_TECH",
  "G6_WELFARE",
  "G7_TARANG",
] as const;

export const PASS_SECTION_DESK_ID = "PASS_SECTION";

export const ALL_ASSIGNABLE_GATES = [
  "PASS_SECTION",
  ...STATION_GATES,
] as const;

export type WorkstationRole =
  | "PASS_SECTION_WORKSTATION"
  | "MAIN_GATE_WORKSTATION"
  | "TECH_GATE_WORKSTATION"
  | "DATA_FEEDING_WORKSTATION";

export type DeviceOperationalMode =
  | "BIDIRECTIONAL_GATE"
  | "DEDICATED_ENTRY"
  | "DEDICATED_EXIT"
  | "PASS_GATE_ENROLL_IN"
  | "ENROLLMENT_DESK"
  | "HANDHELD_ROAMING"
  | "DORMANT_STANDBY";

export type DeviceDockState =
  | "OUTDOOR_MOUNTED"
  | "GUMTI_DOCKED_SYNC"
  | "OFFLINE_ROAMING";

export type LaneType =
  | "PEDESTRIAN"
  | "TWO_WHEELER"
  | "FOUR_WHEELER"
  | "HEAVY_VEHICLE"
  | "PASS_COUNTER"
  | "QRT_MOBILE";

export type PresenceState = "INSIDE" | "OUTSIDE";

export type PunchDecision =
  | "ACCEPTED_IN"
  | "ACCEPTED_OUT"
  | "DUPLICATE_IGNORED"
  | "DENIED_TIME_WINDOW"
  | "DENIED_GATE_UNAUTHORIZED"
  | "DENIED_EXPIRED"
  | "DENIED_SUSPENDED"
  | "APPROVER_BIOMETRIC_STAMP";

export type VerificationMethod =
  | "FACE"
  | "FINGERPRINT"
  | "RFID_CARD"
  | "SENTRY_OVERRIDE_BIO";

export type SystemRole =
  | "MASTER_ADMIN"
  | "PASS_AUTHORIZER"
  | "DATA_FEEDER"
  | "GATE_SENTRY"
  | "COMMAND_VIEWER";

export type EnrollmentModule =
  | "MASTER_PERSONNEL"
  | "DEPENDENT_FAMILY"
  | "DOMESTIC_AND_GUEST"
  | "CONTRACTOR_INSTITUTIONAL"
  | "SCHOOL_AND_VETERAN";

export type StationCategory =
  | "IAF_SERVING"
  | "DEFENCE_CIVILIAN"
  | "ALLIED_FORCE_DRDO"
  | "DSC_PERSONNEL"
  | "FAMILY_DEPENDENT"
  | "DOMESTIC_SERVANT"
  | "DOMESTIC_SERVANT_FAMILY_GUEST"
  | "QUARTER_GUEST"
  | "MES_WORKER"
  | "PARTNER_AGENCY"
  | "COMMERCIAL_SHOP_MESS"
  | "SERVICE_VISITOR"
  | "SCHOOL_GUARDIAN_STUDENT"
  | "EX_SERVICEMAN";

export type SponsorType =
  | "AF_PERSONNEL"
  | "ALLIED_DRDO"
  | "DSC_MES"
  | "SHOPKEEPER"
  | "DHABA_OWNER"
  | "LABOUR_SUPERVISOR"
  | "MESS_ADMIN"
  | "PARTNER_ORG"
  | "SCHOOL_ADMIN";

export type IdentityStatus =
  | "ACTIVE"
  | "PENDING_APPROVAL"
  | "SUSPENDED"
  | "POSTED_OUT"
  | "EXPIRED"
  | "SOFT_DELETED";

export type ResidencyType =
  | "INSIDE_QUARTER"
  | "OUTSIDE_CIVIL"
  | "INSTITUTIONAL_ENCLAVE"
  | "LIVING_IN_CPL_BELOW"
  | (string & {});

export type PoliceVerificationStatus =
  | "NOT_REQUIRED"
  | "VERIFIED"
  | "PROVISIONAL_ONLINE"
  | "EXPIRED";

export type SecurityZone =
  | "DOMESTIC_GREEN"
  | "SCHOOL_AMBER"
  | "TECHNICAL_RED";

export type RfidCardColorBatch =
  | "PINK_DOMESTIC"
  | "AMBER_SCHOOL"
  | "RED_TECHNICAL"
  | "BLUE_SPECIAL";

export type RfidCardStatus =
  | "AVAILABLE"
  | "ISSUED"
  | "LOST_BLACKLISTED"
  | "DAMAGED_RETIRED";

export type VisitorPassStatus =
  | "CHECKED_IN_ACTIVE"
  | "CHECKED_OUT_CLOSED"
  | "OVERSTAY_ALERT"
  | "EXPIRED"
  | "REVOKED";

export type BreathalyzerResult =
  | "PASS_ZERO_BAC"
  | "FAIL_POSITIVE_BAC"
  | "REFUSED_TEST";

export type PlateFormat =
  | "CIVILIAN_HSRP"
  | "BHARAT_SERIES"
  | "MILITARY_BROAD_ARROW"
  | "SPECIAL_INSTITUTIONAL";

export type VehicleCategory =
  | "TWO_WHEELER"
  | "FOUR_WHEELER"
  | "HEAVY_COMMERCIAL"
  | "SCHOOL_BUS"
  | "MILITARY_SERVICE_VEHICLE"
  | "EMERGENCY_CONVOY";

export type VehicleStatus = "ACTIVE" | "SUSPENDED" | "EXPIRED" | "BLACKLISTED";

export type VehicleDocKind =
  | "RC"
  | "DL"
  | "INSURANCE"
  | "PUC"
  | "STATION_PERMIT";

export type ComplianceAlertTier = "GREEN" | "YELLOW" | "RED";

export type WatchdogAlertKind =
  | "PERSONNEL_SHIFT_OVERSTAY"
  | "PERSONNEL_MAX_HOURS_OVERSTAY"
  | "VISITOR_PASS_OVERSTAY"
  | "VEHICLE_OVERSTAY"
  | "LATE_EXIT_ATTEMPT";

export type AlertSeverity = "INFO" | "WARNING" | "CRITICAL";

export type AlertStatus = "OPEN" | "ACKNOWLEDGED" | "RESOLVED";

export type WallEventKind =
  | "PERSONNEL_PUNCH"
  | "VEHICLE_ANPR_DECISION"
  | "WATCHDOG_ALERT"
  | "HEARTBEAT_STATE";

export type ManualCheckoutSubjectKind = "IDENTITY" | "VISITOR_PASS" | "VEHICLE";

export type GatePostureLevel =
  | "LEVEL_4_HIGH_ALERT"
  | "LEVEL_3_STANDARD"
  | "LEVEL_2_DEGRADED_HARDWARE"
  | "LEVEL_1_EMERGENCY_SCRAMBLE";

export type LateExitActionMode = "ALLOW_WITH_ALERT" | "HARD_DENY_EXIT";

export type CustomFieldType =
  | "TEXT"
  | "INTEGER"
  | "BOOLEAN"
  | "DATE_ISO"
  | "SELECT_ENUM";

export type RuleTargetScope = "PERSONNEL_PUNCH" | "VEHICLE_ANPR";

export type RuleEffectKind =
  | "DENY_ACCESS"
  | "ALLOW_TEMPORARY_WINDOW_BYPASS"
  | "OVERRIDE_COOLDOWN_SEC"
  | "REQUIRE_BA_CHECK_PROMPT";

export type RoleCapabilityKey =
  | "ENROLL_MASTER_PERSONNEL"
  | "ENROLL_DEPENDENT_AND_DOMESTIC"
  | "ENROLL_CONTRACTOR_AND_SCHOOL"
  | "ISSUE_VISITOR_PASS"
  | "REGISTER_AND_UPDATE_VEHICLE"
  | "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET"
  | "RUN_WATCHDOG_AND_ACK_ALERTS"
  | "EXPORT_EVACUATION_AND_DAILY_REPORTS";

export const ALL_ROLE_CAPABILITIES: readonly RoleCapabilityKey[] = [
  "ENROLL_MASTER_PERSONNEL",
  "ENROLL_DEPENDENT_AND_DOMESTIC",
  "ENROLL_CONTRACTOR_AND_SCHOOL",
  "ISSUE_VISITOR_PASS",
  "REGISTER_AND_UPDATE_VEHICLE",
  "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET",
  "RUN_WATCHDOG_AND_ACK_ALERTS",
  "EXPORT_EVACUATION_AND_DAILY_REPORTS",
];

export const MODULE_CATEGORY_OPTIONS: Record<
  EnrollmentModule,
  readonly StationCategory[]
> = {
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

export interface ApproverStampRecord {
  approver_identity_id: string;
  approver_service_no: string;
  approver_rank: string;
  approver_full_name: string;
  verify_method: VerificationMethod;
  device_serial: string;
  device_display_name: string;
  approved_at: string;
}

export interface SponsorSummaryView {
  link_id: string;
  sponsor_identity_id: string;
  sponsor_display_pass_code: string;
  sponsor_service_or_emp_no: string | null;
  sponsor_full_name: string;
  sponsor_rank_or_title: string | null;
  sponsor_type: SponsorType;
  relationship_label: string;
  quarter_no: string | null;
  is_primary_sponsor: boolean;
  is_active: boolean;
  linked_at: string;
}

export interface ApprovalLineageSummary {
  created_approval: ApproverStampRecord;
  last_renewal_approval: ApproverStampRecord | null;
  sponsor_service_no: string | null;
  sponsor_full_name: string | null;
  active_sponsors: SponsorSummaryView[];
  linked_dependents?: SponsorSummaryView[];
}

export interface OperatorPublicView {
  id: string;
  service_no: string;
  rank: string;
  full_name: string;
  role: SystemRole;
  can_approve_passes: boolean;
  is_active: boolean;
}

export interface OperatorLoginResponse {
  access_token: string;
  token_type: string;
  expires_at: string;
  operator: OperatorPublicView;
}

export interface OperatorMeResponse {
  operator_id: string;
  service_no: string;
  rank: string;
  full_name: string;
  role: SystemRole;
  can_approve_passes: boolean;
  effective_capabilities: RoleCapabilityKey[];
}

export interface KioskDisplayTokenRequest {
  gate_id: string;
  ttl_days: number;
  workstation_label: string;
}

export interface KioskDisplayTokenResponse {
  kiosk_token: string;
  token_kind: "WALL_KIOSK";
  gate_id: string;
  workstation_label: string;
  expires_at: string;
}

export interface ApproverTicketResponse {
  ticket: string;
  expires_at: string;
  ttl_sec: number;
  action: string;
  approver_stamp: ApproverStampRecord;
}

export interface DeskLatestApproverTicketResponse {
  serial_number: string;
  available: boolean;
  ticket: string | null;
  approver_stamp: ApproverStampRecord | null;
  expires_in_sec: number;
}

export interface ApproverBiometricStatusResponse {
  enrolled_officer_count: number;
  enrolled_service_nos: string[];
  bootstrap_password_allowed: boolean;
}

export interface ApproverBootstrapPasswordRequest {
  service_no: string;
  password: string;
  action: string;
}

export interface AuditChainVerifyResponse {
  valid: boolean;
  checked_count: number;
  corrupted_seq_no: number | null;
  latest_entry_hash: string | null;
}

export interface AuditLedgerEntryResponse {
  id: string;
  seq_no: number;
  created_at: string;
  actor_type: string;
  actor_id: string | null;
  action_type: string;
  target_type: string;
  target_id: string;
  before_state: Record<string, unknown> | null;
  after_state: Record<string, unknown> | null;
  approver_stamp: Record<string, unknown> | null;
  entry_hash: string;
}

export interface AuditLedgerPageResponse {
  items: AuditLedgerEntryResponse[];
  total_count: number;
  limit: number;
  offset: number;
}

export interface GateTransactionResponse {
  id: string;
  event_time: string;
  event_uid: string;
  device_serial: string;
  device_display_name: string;
  gate_id: string;
  device_pin: number;
  identity_id: string | null;
  service_no_snapshot: string | null;
  full_name_snapshot: string | null;
  category_snapshot: string | null;
  verify_method: VerificationMethod;
  decision: PunchDecision;
  resulting_presence: PresenceState | null;
  approver_lineage_snapshot: Record<string, unknown> | null;
  manual_action_by?: string | null;
}

export interface GatePermissionInput {
  gate_id: string;
  window_code: string | null;
  is_allowed: boolean;
}

export interface GatePermissionView {
  id: string;
  identity_id: string;
  gate_id: string;
  window_code: string | null;
  is_allowed: boolean;
  updated_by_service_no: string;
  updated_at: string;
}

export interface GatePermissionsSyncPlanResponse {
  identity_id: string;
  device_pin: number | null;
  display_pass_code: string;
  gate_permissions: GatePermissionView[];
  gates_to_upsert_userinfo: string[];
  gates_to_delete_userinfo: string[];
  adms_commands_by_gate: Record<string, string[]>;
}

export interface SchoolStudentGuardianView {
  id: string;
  student_identity_id: string;
  guardian_identity_id: string;
  school_name: string;
  student_class_section: string;
  relation_to_student: string;
  student_biometric_verification_enabled: boolean;
  created_at: string;
}

export type IdentitySortBy =
  | "recent_added"
  | "recent_updated"
  | "pass_code"
  | "expiry_soon";

export interface IdentityUpdateRequest {
  full_name?: string;
  rank_or_title?: string | null;
  unit_or_org?: string | null;
  trade_or_branch?: string | null;
  service_or_emp_no?: string | null;
  residency_type?: ResidencyType;
  quarter_or_address?: string | null;
  phone?: string | null;
  father_name?: string | null;
  gender?: string | null;
  id_card_number_masked?: string | null;
  date_of_birth?: string | null;
  height_cm?: number | null;
  eye_color?: string | null;
  hair_color?: string | null;
  visible_identification_mark?: string | null;
  work_type?: string | null;
  work_place?: string | null;
  purpose_or_place?: string | null;
  rfid_card_no?: string | null;
  is_govt_employee?: boolean;
  gov_id_verified_offline?: boolean;
  gov_id_type?: string | null;
  pv_status?: PoliceVerificationStatus;
  pv_reference_no?: string | null;
  pv_reference_date?: string | null;
  pv_valid_until?: string | null;
  valid_from?: string;
  valid_from_time?: string;
  valid_until?: string;
  valid_until_time?: string;
  custom_metadata?: Record<string, unknown>;
}

export interface LinkSpouseRequest {
  spouse_identity_id: string;
  quarter_no?: string | null;
  relationship_label?: string;
}

export interface IdentityDetailResponse {
  id: string;
  device_pin: number | null;
  display_pass_code: string;
  enrollment_module: EnrollmentModule;
  category: StationCategory;
  status: IdentityStatus;
  service_or_emp_no: string | null;
  rank_or_title: string | null;
  full_name: string;
  unit_or_org: string | null;
  trade_or_branch: string | null;
  residency_type: ResidencyType;
  quarter_or_address: string | null;
  phone: string | null;
  father_name?: string | null;
  gender?: string | null;
  id_card_number_masked?: string | null;
  date_of_birth?: string | null;
  height_cm?: number | null;
  eye_color?: string | null;
  hair_color?: string | null;
  visible_identification_mark?: string | null;
  work_type?: string | null;
  work_place?: string | null;
  purpose_or_place?: string | null;
  rfid_card_no: string | null;
  is_govt_employee: boolean;
  pv_status: PoliceVerificationStatus;
  pv_reference_no: string | null;
  pv_reference_date?: string | null;
  pv_valid_until: string | null;
  has_profile_photo?: boolean;
  leave_ignored_from?: string | null;
  leave_ignored_until?: string | null;
  leave_reason?: string | null;
  gov_id_verified_offline: boolean;
  gov_id_type: string | null;
  valid_from: string;
  valid_from_time?: string;
  valid_until: string;
  valid_until_time?: string;
  presence_state: PresenceState;
  last_accepted_punch_at: string | null;
  last_gate_id: string | null;
  last_device_serial: string | null;
  enrolled_at_device_serial: string;
  enrolled_at_device_name: string;
  form_template_key?: string | null;
  custom_metadata: Record<string, unknown>;
  approval_lineage: ApprovalLineageSummary;
  gate_permissions: GatePermissionView[];
  school_links: SchoolStudentGuardianView[];
  created_at: string;
  updated_at: string;
}

export interface QrStickySlipResponse {
  identity_id: string;
  display_pass_code: string;
  device_pin: number;
  qr_slip_version: number;
  valid_until: string;
  qr_token: string;
}

export interface BatchQrRenewResponse {
  renewed_count: number;
  renewed_pass_codes: string[];
  approver_stamp: ApproverStampRecord;
}

export interface TriggerRemoteEnrollResponse {
  serial_number: string;
  identity_id: string;
  device_pin: number;
  bio_type: 1 | 9;
  slot_no: number;
  queued_commands: number;
  cmd_ids: number[];
}

export interface GateAccessWindowResponse {
  id: string;
  window_code: string;
  adms_timezone_id: number;
  display_name: string;
  start_time_ist: string;
  end_time_ist: string;
  allowed_weekdays: number[];
  allowed_gate_ids: string[];
  is_active: boolean;
  updated_by_service_no: string;
  updated_at: string;
  adms_command_preview: string;
}

export interface ParsedOfflineVisitorDemographics {
  full_name: string;
  year_of_birth: number | null;
  gender: string | null;
  locality_city_state: string | null;
  embedded_photo_b64: string | null;
  id_redaction_marker: "[Aadhaar Redacted]";
  verified_offline_qr: boolean;
}

export interface RfidCardResponse {
  card_number: number;
  card_label: string;
  hardware_rfid_uid: string;
  color_batch: RfidCardColorBatch;
  allowed_zone: SecurityZone;
  status: RfidCardStatus;
  current_visitor_pass_id: string | null;
  updated_at: string;
}

export interface RfidPoolSeedResponse {
  total_cards: number;
  newly_seeded_count: number;
  already_existing_count: number;
}

export interface VisitorPrintableSummary {
  pass_number: string;
  visitor_full_name: string;
  visitor_gender?: string | null;
  assigned_zone: SecurityZone;
  granular_subzones: string[];
  host_summary: string;
  escort_summary: string | null;
  rfid_card_label: string | null;
  valid_from_ist: string;
  valid_until_ist: string;
  valid_from_time?: string | null;
  valid_until_time?: string | null;
  visit_kind?: string | null;
  place_of_visit?: string | null;
  has_visitor_photo?: boolean;
  device_pin?: number | null;
  biometric_verified_in?: boolean;
  biometric_face_enrolled?: boolean;
  biometric_finger_enrolled?: boolean;
  permanent_address?: string | null;
  remarks?: string | null;
  id_redaction_status: string;
  approved_by: string;
}

export interface VisitorPassResponse {
  id: string;
  pass_number: string;
  visitor_full_name: string;
  visitor_phone: string | null;
  locality_summary: string | null;
  visitor_gender?: string | null;
  permanent_address?: string | null;
  id_card_number_masked?: string | null;
  visit_kind?: string | null;
  place_of_visit?: string | null;
  rc_dl_verified?: boolean;
  nationality?: string | null;
  remarks?: string | null;
  id_verification_source: string;
  id_redaction_status: string;
  has_visitor_photo: boolean;
  assigned_zone: SecurityZone;
  granular_subzones: string[];
  host_identity_id: string;
  host_display_pass_code: string;
  host_service_or_emp_no: string | null;
  host_full_name: string;
  host_rank_or_title: string | null;
  host_quarter_or_unit: string;
  escort_identity_id: string | null;
  escort_display_pass_code: string | null;
  escort_service_or_emp_no: string | null;
  escort_full_name: string | null;
  escort_rank_or_title: string | null;
  rfid_card_number: number | null;
  rfid_card_label: string | null;
  rfid_card_color_batch: RfidCardColorBatch | null;
  purpose_of_visit: string;
  checked_in_gate_id: string;
  valid_from: string;
  valid_from_time?: string | null;
  valid_until: string;
  valid_until_time?: string | null;
  checked_out_at: string | null;
  checked_out_gate_id: string | null;
  status: VisitorPassStatus;
  device_pin?: number | null;
  biometric_verified_in?: boolean;
  biometric_face_enrolled?: boolean;
  biometric_finger_enrolled?: boolean;
  is_still_not_out?: boolean;
  approval_lineage: ApprovalLineageSummary;
  printable_pass_summary: VisitorPrintableSummary;
  form_template_key?: string | null;
  custom_metadata?: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface AttachedVehicleEnrollInput {
  plate_number: string;
  plate_format?: PlateFormat | null;
  vehicle_category: VehicleCategory;
  make_model?: string | null;
  color?: string | null;
  station_permit_no?: string | null;
  rfid_tag_uid?: string | null;
  rc_number?: string | null;
  rc_expiry?: string | null;
  dl_number?: string | null;
  dl_holder_name?: string | null;
  dl_expiry?: string | null;
  insurance_policy_no?: string | null;
  insurance_provider?: string | null;
  insurance_expiry?: string | null;
  puc_number?: string | null;
  puc_expiry?: string | null;
  exempt_documents?: VehicleDocKind[] | null;
  permit_valid_from: string;
  permit_valid_from_time?: string;
  permit_valid_until?: string | null;
  permit_valid_until_time?: string;
  form_template_key?: string | null;
  custom_metadata?: Record<string, unknown>;
}

export interface BreathalyzerCheckResponse {
  id: string;
  checked_at: string;
  gate_id: string;
  device_serial: string | null;
  analyzer_serial_no: string;
  subject_identity_id: string | null;
  subject_visitor_pass_id: string | null;
  bac_mg_per_100ml: number;
  result: BreathalyzerResult;
  auto_suspended_access: boolean;
  conducted_by_service_no: string;
  notes: string | null;
  subject_new_status: string | null;
  subject_status_reason: string | null;
}

export interface CertificateComplianceItem {
  doc_kind: VehicleDocKind;
  document_number: string | null;
  expiry_date: string | null;
  days_remaining: number | null;
  is_exempt: boolean;
  tier: ComplianceAlertTier;
}

export interface VehicleComplianceReport {
  as_of_date: string;
  horizon_date: string;
  alert_tier: ComplianceAlertTier;
  primary_reason: string;
  sentry_halt_required: boolean;
  certificate_statuses: CertificateComplianceItem[];
}

export interface VehicleDetailResponse {
  id: string;
  vehicle_pass_code: string;
  plate_number_normalized: string;
  plate_format: PlateFormat;
  owner_identity_id: string;
  owner_display_pass_code: string;
  owner_service_or_emp_no: string | null;
  owner_full_name: string;
  owner_rank_or_title: string | null;
  owner_status: IdentityStatus;
  vehicle_category: VehicleCategory;
  make_model: string;
  color: string;
  station_permit_no: string | null;
  rfid_tag_uid: string | null;
  rc_number: string | null;
  rc_expiry: string | null;
  dl_number: string | null;
  dl_holder_name: string | null;
  dl_expiry: string | null;
  insurance_policy_no: string | null;
  insurance_provider: string | null;
  insurance_expiry: string | null;
  puc_number: string | null;
  puc_expiry: string | null;
  exempt_documents: string[];
  permit_valid_from: string;
  permit_valid_from_time?: string;
  permit_valid_until: string;
  permit_valid_until_time?: string;
  status: VehicleStatus;
  status_reason: string | null;
  is_blacklisted: boolean;
  blacklist_reason: string | null;
  presence_state: PresenceState;
  last_accepted_scan_at: string | null;
  last_gate_id: string | null;
  approval_lineage: ApprovalLineageSummary;
  compliance_report: VehicleComplianceReport;
  form_template_key?: string | null;
  custom_metadata?: Record<string, unknown>;
  created_at: string;
  updated_at: string;
}

export interface AttachedVehicleEnrollInput {
  plate_number: string;
  plate_format?: PlateFormat | null;
  vehicle_category: VehicleCategory;
  make_model?: string | null;
  color?: string | null;
  station_permit_no?: string | null;
  rfid_tag_uid?: string | null;
  rc_number?: string | null;
  rc_expiry?: string | null;
  dl_number?: string | null;
  dl_holder_name?: string | null;
  dl_expiry?: string | null;
  insurance_policy_no?: string | null;
  insurance_provider?: string | null;
  insurance_expiry?: string | null;
  puc_number?: string | null;
  puc_expiry?: string | null;
  exempt_documents?: VehicleDocKind[] | null;
  permit_valid_from: string;
  permit_valid_from_time?: string;
  permit_valid_until?: string | null;
  permit_valid_until_time?: string;
  form_template_key?: string | null;
  custom_metadata?: Record<string, unknown>;
}

export interface GateLedVehicleBannerPayload {
  gate_id: string;
  scanned_at: string;
  plate_display: string;
  plate_format: PlateFormat;
  alert_tier: ComplianceAlertTier;
  primary_reason: string;
  headline_banner: string;
  owner_summary: string | null;
  vehicle_pass_code: string | null;
  certificate_badges: CertificateComplianceItem[];
  movement_decision: PunchDecision;
  resulting_presence: PresenceState | null;
  sentry_halt_required: boolean;
  ba_check_prompt_required: boolean;
}

export interface AnprVehicleDetailsSummary {
  vehicle_pass_code: string;
  vehicle_category: VehicleCategory;
  make_model: string;
  color: string;
  station_permit_no: string | null;
  permit_valid_from: string;
  permit_valid_until: string;
  rc_number: string | null;
  rc_expiry: string | null;
  dl_number: string | null;
  dl_holder_name: string | null;
  dl_expiry: string | null;
  insurance_policy_no: string | null;
  insurance_provider: string | null;
  insurance_expiry: string | null;
  puc_number: string | null;
  puc_expiry: string | null;
  status: VehicleStatus;
  status_reason: string | null;
  is_blacklisted: boolean;
  blacklist_reason: string | null;
  presence_state: PresenceState;
  owner_display_pass_code: string | null;
  owner_service_or_emp_no: string | null;
  owner_full_name: string | null;
  owner_rank_or_title: string | null;
  owner_status: IdentityStatus | null;
}

export interface AnprGateDecisionResponse {
  log_id: string | null;
  scanned_at: string;
  gate_id: string;
  lane_type: LaneType;
  camera_id: string | null;
  direction_requested?: "IN" | "OUT" | "AUTO";
  source_mode: string;
  plate_number_normalized: string;
  plate_format: PlateFormat;
  ocr_confidence: number;
  vehicle_id: string | null;
  owner_identity_id: string | null;
  persisted?: boolean;
  is_registered?: boolean;
  alert_tier: ComplianceAlertTier;
  primary_reason: string;
  movement_decision: PunchDecision;
  resulting_presence: PresenceState | null;
  sentry_halt_required: boolean;
  ba_check_prompt_required: boolean;
  compliance_report: VehicleComplianceReport;
  led_banner: GateLedVehicleBannerPayload;
  vehicle_details?: AnprVehicleDetailsSummary | null;
}

export interface GateWallPersonnelBanner {
  gate_id: string;
  device_display_name: string;
  display_pass_code: string;
  full_name: string;
  rank_or_title: string | null;
  category: StationCategory | string;
  unit_or_org: string | null;
  decision: PunchDecision;
  resulting_presence: PresenceState | null;
  alert_tier: ComplianceAlertTier;
  headline_text: string;
  ba_check_prompt_required: boolean;
  event_time: string;
}

export interface WatchdogAlertResponse {
  id: string;
  alert_kind: WatchdogAlertKind;
  severity: AlertSeverity;
  status: AlertStatus;
  subject_kind: ManualCheckoutSubjectKind;
  subject_id: string;
  subject_code: string;
  subject_display_name: string;
  gate_id: string;
  triggered_at: string;
  detail_message: string;
  acknowledged_by: string | null;
  resolved_at: string | null;
}

export interface GateWallLiveEvent {
  event_id: string;
  event_kind: WallEventKind;
  gate_id: string;
  emitted_at: string;
  personnel_banner: GateWallPersonnelBanner | null;
  vehicle_banner: GateLedVehicleBannerPayload | null;
  watchdog_alert: WatchdogAlertResponse | null;
}

export interface GateWallStateSnapshotResponse {
  gate_id: string;
  updated_at: string;
  latest_vehicle_banner: GateLedVehicleBannerPayload | null;
  latest_personnel_banner: GateWallPersonnelBanner | null;
  recent_events: GateWallLiveEvent[];
}

export interface ZoneOccupancyItem {
  zone_id: string;
  label: string;
  tone: string;
  people_inside: number;
  visitors_inside: number;
  vehicles_inside: number;
  total_inside: number;
  overstays: number;
}

export interface GateLiveTelemetryItem {
  gate_id: string;
  entries_today: number;
  exits_today: number;
  inside_now: number;
  vehicles_today: number;
  active_frts: number;
  online_frts: number;
}

export interface LivePresenceSummaryResponse {
  as_of_utc: string;
  total_identities_inside: number;
  quarter_residents_inside: number;
  outside_workers_inside: number;
  living_in_total?: number;
  living_in_inside?: number;
  living_in_outside?: number;
  living_in_book_out?: number;
  living_in_overdue_outside?: number;
  living_in_on_leave_outside?: number;
  living_in_cutoff_time_ist?: string;
  tech_area_still_not_out_count?: number;
  by_category_inside: Record<string, number>;
  by_residency_inside?: Record<string, number>;
  by_residency_total?: Record<string, number>;
  active_visitors_inside: number;
  visitors_by_zone: Record<string, number>;
  vehicles_inside: number;
  open_watchdog_alerts: number;
  critical_watchdog_alerts: number;
  zone_occupancy?: Record<string, ZoneOccupancyItem>;
  gate_occupancy?: Record<string, GateLiveTelemetryItem>;
}

export interface EnteredNotExitedItem {
  subject_kind: ManualCheckoutSubjectKind;
  subject_id: string;
  identifier_code: string;
  display_name: string;
  category_or_zone: string;
  unit_or_host: string | null;
  residency_type: ResidencyType | null;
  phone?: string | null;
  quarter_or_address?: string | null;
  rank_or_title?: string | null;
  presence_state?: PresenceState | null;
  is_on_leave?: boolean;
  leave_ignored_until?: string | null;
  entered_at: string;
  gate_id: string;
  duration_inside_minutes: number;
  is_overstay: boolean;
  is_still_not_out?: boolean;
  approved_by_summary: string;
}

export interface UnitAttendanceBucket {
  unit_or_org: string;
  accepted_in_count: number;
  accepted_out_count: number;
  denied_count: number;
  currently_inside_count: number;
}

export interface DailyInOutReportResponse {
  report_date_ist: string;
  total_accepted_in: number;
  total_accepted_out: number;
  total_duplicate_ignored: number;
  total_denied: number;
  unique_personnel_seen: number;
  unit_breakdown: UnitAttendanceBucket[];
}

export interface CommandLogSearchItem {
  id: string;
  event_time: string;
  event_uid: string;
  device_serial: string;
  device_display_name: string;
  gate_id: string;
  device_pin: number;
  identity_id: string | null;
  service_no_snapshot: string | null;
  full_name_snapshot: string | null;
  category_snapshot: string | null;
  unit_or_org: string | null;
  residency_type?: string | null;
  verify_method: VerificationMethod;
  decision: PunchDecision;
  resulting_presence: PresenceState | null;
  approver_lineage_snapshot: Record<string, unknown> | null;
  manual_action_by?: string | null;
}

export interface ManualCheckoutResponse {
  subject_kind: ManualCheckoutSubjectKind;
  subject_id: string;
  identifier_code: string;
  previous_state: string;
  resulting_state: string;
  gate_id: string;
  checked_out_at: string;
  resolved_alert_ids: string[];
  rfid_card_released: number | null;
  audit_id: string;
}

export interface DeviceResponse {
  id: string;
  serial_number: string;
  mac_address: string | null;
  display_name: string;
  gate_id: string;
  lane_type: LaneType;
  operational_mode: DeviceOperationalMode;
  dock_state: DeviceDockState;
  duplicate_cooldown_sec: number;
  last_known_ip: string | null;
  last_seen_at: string | null;
  attlog_stamp: string;
  operlog_stamp: string;
  is_enabled: boolean;
  sync_pending_gate_purge?: boolean;
  sync_updated_at?: string | null;
  created_at: string;
  updated_at: string;
}

export interface PendingAdmsDeviceResponse {
  id: string;
  serial_number: string;
  mac_address: string | null;
  last_known_ip: string | null;
  first_seen_at: string;
  last_seen_at: string;
  seen_count: number;
  rejected_reason: string;
}

export interface DeviceIpProbeResponse {
  ip_address: string;
  mac_address: string | null;
  reachable: boolean;
  interface: string | null;
  serial_number?: string | null;
  pending_approval?: boolean;
  already_registered?: boolean;
  detail: string;
}

export interface DeviceDeleteResponse {
  serial_number: string;
  removed: boolean;
  superseded_commands: number;
  detail: string;
}

export interface DeviceQueueStatusResponse {
  serial_number: string;
  display_name: string;
  gate_id: string;
  operational_mode: DeviceOperationalMode;
  dock_state: DeviceDockState;
  last_seen_at: string | null;
  pending_count: number;
  sent_inflight_count: number;
  acked_ok_count: number;
  failed_count: number;
  last_error_code?: number | null;
  last_error_verb?: string | null;
  last_error_detail?: string | null;
  last_error_at?: string | null;
}

export interface DeviceQueueLogEntryResponse {
  cmd_id: number;
  device_serial: string;
  command_verb: string;
  status: string;
  attempt_count: number;
  max_attempts: number;
  last_return_code?: number | null;
  error_detail?: string | null;
  queued_at: string;
  sent_at?: string | null;
  acked_at?: string | null;
}

export interface DeviceQueueClearResponse {
  serial_number: string;
  cleared_failed_commands: number;
}

export interface DeviceResyncResponse {
  serial_number: string;
  gate_id: string;
  queued_commands: number;
}

export interface SentryCooldownOverrideResponse {
  identity_id: string;
  display_pass_code: string;
  device_serial: string;
  gate_id: string;
  previous_presence: PresenceState;
  resulting_presence: PresenceState;
  decision: PunchDecision;
  verify_method: VerificationMethod;
  transaction_id: string;
  approver_stamp: ApproverStampRecord;
}

export interface CustomFieldDefinition {
  field_key: string;
  label: string;
  field_type: CustomFieldType;
  applies_to_modules: EnrollmentModule[];
  allowed_options: string[];
  required: boolean;
  is_active: boolean;
}

export interface StationPolicyPayload {
  school_student_biometric_required: boolean;
  visitor_escort_zones: SecurityZone[];
  provisional_pv_allowed: boolean;
  provisional_pv_grace_days: number;
  veteran_fast_track_enabled: boolean;
  veteran_fast_track_gates: string[];
  default_duplicate_cooldown_sec: number;
  category_cooldown_overrides: Record<string, number>;
  max_validity_days_by_category: Record<string, number>;
  vehicle_yellow_warning_days: number;
  vehicle_include_month_end_horizon: boolean;
  late_exit_action_mode: LateExitActionMode;
  watchdog_shift_grace_minutes: number;
  watchdog_max_outsider_hours: number;
  watchdog_max_vehicle_hours: number;
  living_in_cutoff_time_ist?: string;
  custom_field_definitions: CustomFieldDefinition[];
}

export interface StationPolicyVersionResponse {
  version_no: number;
  policy_id: string;
  is_active: boolean;
  change_summary: string;
  policy_payload: StationPolicyPayload;
  created_by_service_no: string;
  approver_stamp: ApproverStampRecord | null;
  created_at: string;
}

export interface GateCapabilityProfileResponse {
  gate_id: string;
  posture_level: GatePostureLevel;
  biometric_face_enabled: boolean;
  biometric_finger_enabled: boolean;
  rfid_card_enabled: boolean;
  anpr_enforcement_enabled: boolean;
  block_yellow_vehicles: boolean;
  tv_wall_broadcast_enabled: boolean;
  time_window_check_enabled: boolean;
  random_ba_check_pct: number;
  degraded_reason: string | null;
  auto_restore_at: string | null;
  is_auto_restored: boolean;
  updated_by_service_no: string;
  approver_stamp: ApproverStampRecord | null;
  updated_at: string;
}

export interface RuleConditionSpec {
  categories: StationCategory[];
  gate_ids: string[];
  verify_methods: VerificationMethod[];
  vehicle_categories: VehicleCategory[];
  weekdays: number[];
  start_time_ist: string | null;
  end_time_ist: string | null;
  residency_types: ResidencyType[];
  pv_statuses: PoliceVerificationStatus[];
  custom_metadata_equals: Record<string, unknown>;
}

export interface CustomAccessRuleResponse {
  id: string;
  rule_code: string;
  display_name: string;
  priority: number;
  is_enabled: boolean;
  target_scope: RuleTargetScope;
  conditions: RuleConditionSpec;
  effect_kind: RuleEffectKind;
  effect_value_int: number | null;
  rule_message: string;
  valid_from: string | null;
  valid_until: string | null;
  created_by_service_no: string;
  approver_stamp: ApproverStampRecord | null;
  updated_at: string;
}

export interface RoleCapabilityGrantResponse {
  role: SystemRole;
  capability_key: RoleCapabilityKey;
  is_allowed: boolean;
  requires_approver_ticket: boolean;
  updated_by_service_no: string;
  updated_at: string;
}

export interface RoleCapabilitiesResponse {
  role: SystemRole;
  grants: RoleCapabilityGrantResponse[];
}

export interface TarangShaktiToggleResponse {
  activated: boolean;
  gate_id: string;
  posture_level: GatePostureLevel;
  operational_mode: DeviceOperationalMode;
  affected_device_serials: string[];
  queued_commands: number;
  reason: string;
  toggled_at: string;
  audit_id: string;
}

export interface ActiveGovernanceBootstrapResponse {
  active_policy: StationPolicyVersionResponse;
  gate_capabilities: GateCapabilityProfileResponse[];
  custom_rules: CustomAccessRuleResponse[];
  role_capability_grants: RoleCapabilityGrantResponse[];
  role_capability_matrix: Record<
    string,
    Record<string, RoleCapabilityGrantResponse>
  >;
}

export type BiometricCredentialKind =
  | "VISIBLE_FACE_BIODATA"
  | "VISIBLE_FACE_BIOPHOTO"
  | "FINGERPRINT_TMP"
  | "USER_REFERENCE_PIC";

export interface BiometricCredentialSummary {
  id: string;
  identity_id: string;
  credential_kind: BiometricCredentialKind;
  slot_no: number;
  bio_type_code: number;
  major_ver: number;
  minor_ver: number;
  is_duress: boolean;
  payload_sha256: string;
  byte_size: number;
  captured_by_device_serial: string;
  captured_at: string;
  updated_at: string;
}

export interface CancelRemoteEnrollResponse {
  serial_number: string;
  cancelled_queue_rows: number;
  cancel_cmd_id: number | null;
  status: string;
}

export interface RemoteEnrollStatusResponse {
  serial_number: string;
  subject_id: string;
  subject_kind: "IDENTITY" | "OPERATOR" | "VISITOR";
  visitor_pass_id?: string | null;
  device_pin: number | null;
  face_enrolled: boolean;
  fingerprint_enrolled: boolean;
  captured_since_start: boolean;
  captured_kinds: BiometricCredentialKind[];
  queue_status: string | null;
  last_error: string | null;
  credentials: BiometricCredentialSummary[];
}

export interface BiometricClearResponse {
  subject_id: string;
  device_pin: number | null;
  cleared_count: number;
  cleared_kinds: BiometricCredentialKind[];
  queued_delete_commands: number;
}

export interface OperatorBiometricCredentialSummary {
  id: string;
  operator_id: string;
  credential_kind: BiometricCredentialKind;
  slot_no: number;
  bio_type_code: number;
  major_ver: number;
  minor_ver: number;
  is_duress: boolean;
  payload_sha256: string;
  byte_size: number;
  captured_by_device_serial: string;
  captured_at: string;
  updated_at: string;
}

export interface OperatorDetailResponse {
  id: string;
  service_no: string;
  rank: string;
  full_name: string;
  role: SystemRole;
  can_approve_passes: boolean;
  device_pin: number | null;
  is_active: boolean;
  is_device_super_admin?: boolean;
  linked_identity_id?: string | null;
  device_admin_valid_until?: string | null;
  face_enrolled: boolean;
  fingerprint_enrolled: boolean;
  biometric_count: number;
  credentials: OperatorBiometricCredentialSummary[];
  form_template_key?: string | null;
  custom_metadata?: Record<string, unknown>;
  created_at: string;
}

export interface OperatorDeleteResponse {
  id: string;
  service_no: string;
  removed: boolean;
  cleared_biometrics_count: number;
  queued_device_deletes: number;
  detail: string;
}

export interface OperatorCreateRequest {
  service_no: string;
  rank?: string;
  full_name: string;
  role: SystemRole;
  password: string;
  can_approve_passes: boolean;
  enroll_on_frt: boolean;
  is_device_super_admin?: boolean;
  linked_identity_id?: string | null;
  device_admin_valid_until?: string | null;
  form_template_key?: string | null;
  custom_metadata?: Record<string, unknown>;
}

export interface OperatorUpdateRequest {
  rank?: string;
  full_name?: string;
  role?: SystemRole;
  can_approve_passes?: boolean;
  is_active?: boolean;
  new_password?: string;
  enroll_on_frt?: boolean;
  is_device_super_admin?: boolean;
  linked_identity_id?: string | null;
  device_admin_valid_until?: string | null;
  custom_metadata?: Record<string, unknown>;
}

export interface IdentityDocumentUploadRequest {
  doc_title: string;
  doc_kind: string;
  original_filename: string;
  mime_type: string;
  content_b64: string;
}

export interface IdentityDocumentSummaryResponse {
  id: string;
  identity_id: string;
  doc_title: string;
  doc_kind: string;
  original_filename: string;
  mime_type: string;
  byte_size: number;
  payload_sha256: string;
  uploaded_by_service_no: string;
  uploaded_at: string;
}

export type EdgeHardwareDeviceState =
  | "CONNECTED_READY"
  | "DEVICE_UNAUTHORIZED"
  | "DISCONNECTED"
  | "DISABLED_ON_THIS_WORKSTATION";

export type EdgeOperatingMode =
  | "ONLINE_SYNCED"
  | "ISLAND_AUTONOMOUS"
  | "DEGRADED_BOOTSTRAPPING";

export type EdgeHardwareEventKind =
  | "LOCAL_QR_DECODED"
  | "ADB_BA_STATUS_CHANGED"
  | "ADB_BA_CHECK_CAPTURED"
  | "EDGE_ANPR_DETECTED"
  | "HEARTBEAT";

export interface EdgeAnprCameraHealth {
  camera_id: string;
  status: "IDLE" | "ONLINE" | "DEGRADED";
  last_seen_at: string | null;
  events_seen: number;
}

export type BaPunchDirection = "IN" | "OUT" | "BOTH";

export interface EdgeScannerDeviceItem {
  device_id: string;
  display_name: string;
  vendor: string | null;
  model: string | null;
  backend: "SANE" | "WIA" | "ESCL" | "MOCK";
  is_ready: boolean;
}

export interface EdgePrinterDeviceItem {
  queue_name: string;
  display_name: string;
  port_or_uri: string | null;
  is_default: boolean;
  state: "IDLE" | "PRINTING" | "PAUSED" | "UNKNOWN";
}

export interface EdgeDocumentScannerStatusResponse {
  enabled: boolean;
  state: EdgeHardwareDeviceState;
  devices: EdgeScannerDeviceItem[];
  default_device_id: string | null;
  detail: string | null;
}

export interface EdgePrinterStatusResponse {
  enabled: boolean;
  state: EdgeHardwareDeviceState;
  printers: EdgePrinterDeviceItem[];
  default_printer_name: string | null;
  detail: string | null;
}

export interface EdgeDocumentScanRequest {
  device_id?: string | null;
  dpi?: number;
  color_mode?: "COLOR" | "GRAY";
  output_format?: "JPEG" | "PNG" | "PDF";
}

export interface EdgeDocumentScanResponse {
  device_id: string;
  device_name: string;
  mime_type: "image/jpeg" | "image/png" | "application/pdf";
  filename: string;
  byte_size: number;
  dpi: number;
  content_b64: string;
  scanned_at: string;
}

export interface EdgeDocumentPrintRequest {
  printer_name?: string | null;
  job_title?: string;
  mime_type?: "image/png" | "image/jpeg" | "application/pdf";
  content_b64: string;
  copies?: number;
  page_size?: "A4" | "LETTER" | "CARD_CR80" | "AUTO";
}

export interface EdgeDocumentPrintResponse {
  printer_name: string;
  job_id: string;
  job_title: string;
  copies: number;
  printed_at: string;
  detail: string;
}

export interface EdgeHardwareCapabilitiesResponse {
  workstation_code: string;
  assigned_gate_id: string;
  ba_gate_id?: string | null;
  ba_punch_direction?: BaPunchDirection;
  ba_device_serials?: string[];
  ba_disconnect_grace_sec?: number;
  operating_mode: EdgeOperatingMode;
  qr_reader_enabled: boolean;
  qr_serial_device_path: string | null;
  adb_ba_enabled: boolean;
  adb_ba_status: EdgeHardwareDeviceState;
  adb_device_serial: string | null;
  adb_device_model: string | null;
  ba_first_time_setup_required?: boolean;
  anpr_enabled: boolean;
  anpr_cameras: EdgeAnprCameraHealth[];
  document_scanner_enabled?: boolean;
  document_scanner_status?: EdgeHardwareDeviceState;
  document_scanner_devices?: EdgeScannerDeviceItem[];
  printer_enabled?: boolean;
  printer_status?: EdgeHardwareDeviceState;
  printer_devices?: EdgePrinterDeviceItem[];
}

export interface WorkstationBaConfigResponse {
  workstation_code: string;
  assigned_gate_id: string;
  ba_gate_id: string;
  punch_direction?: BaPunchDirection;
  device_serials?: string[];
  disconnect_grace_sec?: number;
  ba_device_serial?: string | null;
  ba_first_time_setup_required?: boolean;
  armed_active: boolean;
  armed_employee_name: string | null;
  armed_pass_code: string | null;
  armed_identity_id: string | null;
}

export interface LocalQrDecodeResponse {
  qr_kind:
    | "VISITOR_AADHAAR"
    | "VISITOR_PAN"
    | "VISITOR_GENERIC"
    | "STATION_STICKY_SLIP";
  demographics: ParsedOfflineVisitorDemographics | null;
  sticky_slip_verified: boolean;
  sticky_slip_identity_id: string | null;
  sticky_slip_device_pin: number | null;
  sticky_slip_display_pass_code: string | null;
  sticky_slip_version: number | null;
  signature_verified: boolean | null;
  signature_algo: string | null;
  id_redaction_marker: "[Aadhaar Redacted]";
  decoded_at: string;
}

export interface AdbBreathalyzerStatusResponse {
  enabled: boolean;
  state: EdgeHardwareDeviceState;
  device_serial: string | null;
  device_model: string | null;
  battery_level: number | null;
  usb_powered: boolean | null;
  ac_powered: boolean | null;
  clock_offset_sec: number | null;
  last_reading_at: string | null;
  detail: string | null;
}

export interface EdgeAnprIngestResponse {
  decision: AnprGateDecisionResponse;
  deduplicated: boolean;
  upstream_synced: boolean;
  outbox_queued: boolean;
  operating_mode: EdgeOperatingMode;
}

export interface EdgeHardwareLiveEvent {
  event_id: string;
  event_kind: EdgeHardwareEventKind;
  workstation_code: string;
  gate_id: string;
  emitted_at: string;
  qr_decoded: LocalQrDecodeResponse | null;
  adb_ba_status: AdbBreathalyzerStatusResponse | null;
  ba_check_result: BreathalyzerCheckResponse | null;
  anpr_decision: AnprGateDecisionResponse | null;
  ba_gate_id?: string | null;
  ba_punch_direction?: BaPunchDirection | null;
  ba_device_serials?: string[] | null;
  ba_disconnect_grace_sec?: number | null;
  ba_first_time_setup_required?: boolean | null;
  ba_armed_active?: boolean | null;
  ba_armed_name?: string | null;
  ba_armed_pass_code?: string | null;
  ba_event_note?: string | null;
}

export type BackupSnapshotStatus =
  | "AVAILABLE"
  | "DRILL_VERIFIED"
  | "CORRUPTED"
  | "EXPIRED_PRUNED";

export type HaNodeRole =
  | "PRIMARY_SERVER"
  | "HOT_STANDBY"
  | "EDGE_WORKSTATION";

export interface BackupSnapshotResponse {
  id: string;
  snapshot_code: string;
  created_at: string;
  retain_until: string;
  status: BackupSnapshotStatus;
  archive_filename: string;
  byte_size: number;
  ciphertext_sha256: string;
  row_counts_json: Record<string, number>;
  audit_tip_seq_no: number;
  audit_tip_hash: string;
  last_drill_verified_at: string | null;
  created_by_service_no: string;
}

export interface BackupRestoreDrillResponse {
  backup_id: string;
  snapshot_code: string;
  valid: boolean;
  status: BackupSnapshotStatus;
  verified_tables: Record<string, number>;
  verified_audit_entries: number;
  audit_tip_hash: string | null;
  drill_duration_ms: number;
  verified_at_utc: string;
  failure_reason: string | null;
}

export interface HaWorkstationMirrorStatus {
  node_id: string;
  workstation_code: string;
  display_name: string;
  assigned_gate_id: string;
  ha_role: HaNodeRole;
  is_hot_standby: boolean;
  operating_mode: EdgeOperatingMode;
  replication_lag_ms: number | null;
  last_mirrored_backup_id: string | null;
  last_mirrored_at: string | null;
  ssd_free_gb: number | null;
  hdd_free_gb: number | null;
  last_heartbeat_at: string | null;
  is_mirror_current: boolean;
}

export interface HaClusterStatusResponse {
  generated_at_utc: string;
  station_code: string;
  primary_role: HaNodeRole;
  primary_postgres_connected: boolean;
  primary_valkey_connected: boolean;
  backup_retention_days: number;
  six_month_retention_compliant: boolean;
  total_available_backups: number;
  latest_backup: BackupSnapshotResponse | null;
  latest_backup_age_hours: number | null;
  hot_standby_nodes: HaWorkstationMirrorStatus[];
  workstations: HaWorkstationMirrorStatus[];
  mirrored_workstations_count: number;
  total_workstations_count: number;
}

export interface WorkstationNodeResponse {
  id: string;
  workstation_code: string;
  display_name: string;
  assigned_gate_id: string;
  lan_ip_address: string | null;
  mac_address?: string | null;
  workstation_role?: WorkstationRole | null;
  is_enabled: boolean;
  is_archived?: boolean;
  is_hot_standby: boolean;
  operating_mode: EdgeOperatingMode;
  software_version: string;
  outbox_pending_count: number;
  last_heartbeat_at: string | null;
  registered_by_service_no?: string;
  created_at?: string;
  updated_at?: string;
  adb_ba_enabled?: boolean;
  adb_ba_state?: EdgeHardwareDeviceState | null;
  adb_ba_serial?: string | null;
  adb_ba_model?: string | null;
  adb_ba_battery_level?: number | null;
  adb_ba_usb_powered?: boolean | null;
  adb_ba_detail?: string | null;
  qr_reader_enabled?: boolean;
  anpr_enabled?: boolean;
}

export interface RecentFrtPunchItem {
  tx_id: string;
  event_time: string;
  gate_id: string;
  device_serial: string;
  device_display_name: string;
  device_pin: number;
  identity_id: string | null;
  display_pass_code: string;
  full_name: string;
  rank_or_title: string | null;
  category: string | null;
  decision: PunchDecision;
  resulting_presence: PresenceState | null;
  employee_id: string;
}

export interface RecentFrtPunchesResponse {
  items: RecentFrtPunchItem[];
  server_time_utc: string;
  gate_id?: string | null;
  punch_direction?: BaPunchDirection;
  device_serials?: string[];
  limit?: number;
  offset?: number;
  total_count?: number;
  has_more?: boolean;
}

export interface WorkstationNodeTokenResponse {
  node_id: string;
  workstation_code: string;
  display_name: string;
  assigned_gate_id: string;
  workstation_role: WorkstationRole;
  mac_address: string | null;
  is_hot_standby: boolean;
  token_kind: "EDGE_NODE";
  edge_node_token: string;
  expires_at: string;
}

export interface WorkstationNodeDeleteResponse {
  workstation_code: string;
  removed: boolean;
  archived_for_history: boolean;
  detail: string;
}

export type ReleaseRolloutStatus =
  | "STAGED_VERIFIED"
  | "ACTIVE_LIVE"
  | "ROLLED_BACK"
  | "FAILED_SMOKE_GATE"
  | "SUPERSEDED_PREVIOUS";

export interface AfsReleaseManifest {
  package_format: "AFSPKG-V1";
  version: string;
  build_timestamp_utc: string;
  min_compatible_version: string;
  alembic_head_revision: string;
  payload_tar_sha256: string;
  payload_byte_size: number;
  target_nodes: Array<"CORE_SERVER" | "EDGE_WORKSTATION">;
  release_notes: string;
  signer_key_id: string;
}

export interface AfspkgInspectionResponse {
  filename: string;
  package_sha256: string;
  package_byte_size: number;
  signature_valid: boolean;
  signature_algo: "Ed25519";
  manifest: AfsReleaseManifest;
  current_active_version: string;
  downgrade_blocked: boolean;
  compatibility_ok: boolean;
  payload_entries_count: number;
  payload_entries_preview: string[];
  warnings: string[];
}

export interface SmokeGateCheckItem {
  check_name: string;
  passed: boolean;
  detail: string;
}

export interface SoftwareReleaseRecordResponse {
  id: string;
  version: string;
  min_compatible_version: string;
  alembic_head_revision: string;
  package_filename: string;
  package_sha256: string;
  payload_tar_sha256: string;
  package_byte_size: number;
  signer_key_id: string;
  signature_algo: string;
  status: ReleaseRolloutStatus;
  release_notes: string;
  pre_upgrade_backup_id: string | null;
  pre_upgrade_backup_code: string | null;
  smoke_checks_passed: boolean;
  rolled_back_from_version: string | null;
  rollback_reason: string | null;
  installed_by_service_no: string;
  approver_service_no: string | null;
  installed_at: string;
  activated_at: string | null;
  rolled_back_at: string | null;
}

export interface ReleaseApplyResponse {
  applied: boolean;
  auto_rolled_back: boolean;
  active_version: string;
  previous_version: string;
  pre_upgrade_backup: BackupSnapshotResponse;
  smoke_checks: SmokeGateCheckItem[];
  release_record: SoftwareReleaseRecordResponse;
  detail: string;
}

export interface ActiveReleaseInfoResponse {
  active_version: string;
  previous_version: string | null;
  release_record: SoftwareReleaseRecordResponse | null;
  pinned_pubkey_fingerprint_sha256: string;
  can_rollback: boolean;
}

export interface SbomComponentItem {
  type: "library" | "application" | "framework";
  name: string;
  version: string;
  ecosystem: "pypi" | "npm" | "station-artifact";
  purl: string | null;
  sha256: string | null;
}

export interface SbomSecurityPosture {
  air_gapped_mode: boolean;
  encryption_at_rest: string;
  release_signing_algo: string;
  audit_chain_algo: string;
  audit_chain_valid: boolean;
  audit_chain_entries_checked: number;
  dpdp_23_redaction_enforced: boolean;
  pinned_pubkey_fingerprint_sha256: string;
  external_cdn_count: number;
}

export interface CycloneDxSbomResponse {
  bomFormat: "CycloneDX";
  specVersion: "1.5";
  serialNumber: string;
  version: number;
  generated_at: string;
  station_code: string;
  active_software_version: string;
  components: SbomComponentItem[];
  ui_bundle_digests: Record<string, string>;
  security_posture: SbomSecurityPosture;
}

export type FormTargetScope =
  | "PASS_MASTER_PERSONNEL"
  | "PASS_DEPENDENT_FAMILY"
  | "PASS_DOMESTIC_AND_GUEST"
  | "PASS_CONTRACTOR_INSTITUTIONAL"
  | "PASS_SCHOOL_AND_VETERAN"
  | "VEHICLE_ENROLLMENT"
  | "VISITOR_PASS"
  | "OPERATOR_REGISTRATION";

export type FormFieldInputType =
  | "TEXT"
  | "ALPHABETIC"
  | "ALPHANUMERIC"
  | "NUMBER_INT"
  | "NUMBER_DECIMAL"
  | "DATE"
  | "TIME"
  | "DATETIME"
  | "PHONE"
  | "BOOLEAN"
  | "DROPDOWN"
  | "FILE_UPLOAD"
  | "CAMERA_CAPTURE";

export type FormFieldSource = "BUILTIN" | "CUSTOM";

export interface FormFieldOption {
  value: string;
  label: string;
}

export interface FormSectionConfig {
  section_id: string;
  title: string;
  description: string | null;
  order: number;
}

export interface FormFieldConfig {
  field_key: string;
  source: FormFieldSource;
  label: string;
  field_type: FormFieldInputType;
  section_id: string;
  order: number;
  is_required: boolean;
  is_visible: boolean;
  is_core_locked: boolean;
  placeholder: string | null;
  help_text: string | null;
  options: FormFieldOption[];
  min_value: number | null;
  max_value: number | null;
  max_length: number | null;
  regex_pattern: string | null;
  default_value: string | boolean | number | null;
}

export interface FormTemplateSchemaPayload {
  sections: FormSectionConfig[];
  fields: FormFieldConfig[];
}

export interface FormTemplateResponse {
  id: string;
  template_key: string;
  base_target: FormTargetScope;
  is_builtin_default: boolean;
  title: string;
  form_type_label: string;
  description: string | null;
  default_station_category: StationCategory | null;
  is_active: boolean;
  version_no: number;
  schema_payload: FormTemplateSchemaPayload;
  updated_by_service_no: string;
  created_at: string;
  updated_at: string;
}

export interface FormTemplateVersionResponse {
  id: string;
  template_key: string;
  version_no: number;
  title: string;
  form_type_label: string;
  description: string | null;
  schema_payload: FormTemplateSchemaPayload;
  change_summary: string;
  created_by_service_no: string;
  created_at: string;
}

export interface FormAttachmentSummaryResponse {
  id: string;
  target_scope: FormTargetScope;
  entity_id: string | null;
  field_key: string;
  capture_source: "FILE_UPLOAD" | "CAMERA_CAPTURE";
  original_filename: string;
  mime_type: string;
  byte_size: number;
  payload_sha256: string;
  uploaded_by_service_no: string;
  uploaded_at: string;
}

export interface ExcelImportRowResult {
  row_number: number;
  status: "CREATED" | "ERROR";
  identifier: string | null;
  entity_id: string | null;
  error_detail: string | null;
}

export interface ExcelBulkImportResponse {
  template_key: string;
  base_target: FormTargetScope;
  total_rows: number;
  created_count: number;
  error_count: number;
  rows: ExcelImportRowResult[];
}

export interface BreathalyzerCheckLogItem {
  id: string;
  checked_at: string;
  gate_id: string;
  device_serial: string | null;
  analyzer_serial_no: string;
  subject_kind: "IDENTITY" | "VISITOR_PASS";
  subject_identity_id: string | null;
  subject_visitor_pass_id: string | null;
  subject_code: string;
  subject_name: string;
  subject_rank_or_title: string | null;
  subject_category_or_zone: string;
  subject_current_status: string | null;
  bac_mg_per_100ml: number;
  result: BreathalyzerResult;
  auto_suspended_access: boolean;
  conducted_by_service_no: string;
  notes: string | null;
}

export interface BreathalyzerGateSummary {
  gate_id: string;
  total_checks: number;
  pass_count: number;
  fail_positive_count: number;
  refused_count: number;
}

export interface BreathalyzerRegisterResponse {
  items: BreathalyzerCheckLogItem[];
  total_count: number;
  pass_count: number;
  fail_positive_count: number;
  refused_count: number;
  auto_suspended_count: number;
  highest_bac_observed: number;
  known_analyzer_serials: string[];
  by_gate: BreathalyzerGateSummary[];
}

export type UniversalSearchCategory =
  | "IDENTITY"
  | "VEHICLE"
  | "VISITOR_PASS"
  | "FORM_TEMPLATE"
  | "FORM_FIELD"
  | "BA_CHECK"
  | "DEVICE"
  | "OPERATOR"
  | "AUDIT_EVENT";

export interface UniversalSearchMatchHighlight {
  field_key: string;
  field_label: string;
  matched_value: string;
  source: "BUILTIN" | "CUSTOM_FORM_FIELD" | "FORM_SCHEMA" | "SYSTEM";
}

export interface UniversalSearchHit {
  hit_id: string;
  category: UniversalSearchCategory;
  entity_id: string;
  primary_code: string;
  title: string;
  subtitle: string;
  status_label: string;
  status_tone: "green" | "yellow" | "red" | "blue" | "neutral";
  form_template_key: string | null;
  form_template_title: string | null;
  timestamp_utc: string | null;
  relevance_score: number;
  highlights: UniversalSearchMatchHighlight[];
  metadata_preview: Record<string, string>;
}

export interface UniversalSearchResponse {
  query: string;
  template_key: string | null;
  field_key: string | null;
  field_value: string | null;
  total_hits: number;
  counts_by_category: Record<string, number>;
  hits: UniversalSearchHit[];
}

export interface FormConfigBundleItem {
  template_key: string;
  base_target: FormTargetScope;
  is_builtin_default: boolean;
  title: string;
  form_type_label: string;
  description: string | null;
  default_station_category: StationCategory | null;
  is_active: boolean;
  version_no: number;
  schema_payload: FormTemplateSchemaPayload;
}

export interface FormConfigBundleExport {
  bundle_format: "AFS_SULUR_FORM_CONFIG_V1";
  exported_at_utc: string;
  station_code: string;
  templates: FormConfigBundleItem[];
}

export interface FormConfigRestoreResponse {
  restored_count: number;
  created_count: number;
  updated_count: number;
  restored_keys: string[];
  templates: FormTemplateResponse[];
}

export interface LivingInPersonItem {
  identity_id: string;
  display_pass_code: string;
  service_or_emp_no: string | null;
  rank_or_title: string | null;
  full_name: string;
  unit_or_org: string | null;
  quarter_or_address: string | null;
  phone: string | null;
  presence_state: PresenceState;
  last_accepted_punch_at: string | null;
  last_gate_id: string | null;
  minutes_outside: number | null;
  is_overdue_outside: boolean;
  is_on_leave_ignored: boolean;
  leave_ignored_from: string | null;
  leave_ignored_until: string | null;
  leave_reason: string | null;
}

export interface LivingInTrackerResponse {
  as_of_utc: string;
  cutoff_time_ist: string;
  total_living_in: number;
  inside_count: number;
  outside_count: number;
  book_out_count?: number;
  overdue_outside_count: number;
  on_leave_outside_count: number;
  items: LivingInPersonItem[];
}

export interface LivingInLeaveRequest {
  leave_from: string;
  leave_until: string;
  reason: string;
}

export interface LivingInManualPresenceRequest {
  target_presence: PresenceState;
  gate_id?: string;
  reason_note?: string;
}

export interface LivingInCutoffUpdateRequest {
  cutoff_time_ist: string;
  change_summary?: string;
}

export type CommandKpiBoxKey =
  | "TOTAL_IDENTITIES_INSIDE"
  | "QUARTER_RESIDENTS_INSIDE"
  | "OUTSIDE_WORKERS_INSIDE"
  | "LIVING_IN_ALL"
  | "LIVING_IN_OUTSIDE"
  | "LIVING_IN_BOOK_OUT"
  | "ACTIVE_VISITORS_INSIDE"
  | "VEHICLES_INSIDE"
  | "TECH_AREA_STILL_NOT_OUT"
  | "OPEN_ALERTS";

export interface CommandKpiDrilldownResponse {
  box_key: CommandKpiBoxKey;
  title: string;
  total_count: number;
  items: EnteredNotExitedItem[];
  living_in_items?: LivingInPersonItem[];
  alerts?: WatchdogAlertResponse[];
}

export interface StationUnitCreateRequest {
  unit_code: string;
  display_name: string;
  parent_group?: string | null;
}

export interface StationUnitResponse {
  id: string;
  unit_code: string;
  display_name: string;
  parent_group: string | null;
  is_active: boolean;
  created_by_service_no: string;
  created_at: string;
}

export interface RfidDailyResetResponse {
  released_count: number;
  released_card_numbers: number[];
  expired_passes_closed: number;
  as_of_utc: string;
}

export interface PassCardFieldPlacement {
  field_key: string;
  label: string;
  side: "FRONT" | "BACK";
  x_pct: number;
  y_pct: number;
  width_pct?: number | null;
  height_pct?: number | null;
  font_size_px: number;
  font_weight: "400" | "600" | "700" | "800";
  color: string;
  text_align: "left" | "center" | "right";
  show_label: boolean;
  is_visible: boolean;
}

export interface PassCardLayoutConfig {
  card_width_mm: number;
  card_height_mm: number;
  front_bg_color: string;
  front_accent_color: string;
  back_bg_color: string;
  back_accent_color: string;
  front_bg_image_b64?: string | null;
  back_bg_image_b64?: string | null;
  header_title: string;
  header_subtitle: string;
  back_terms: string[];
  fields: PassCardFieldPlacement[];
}

export interface PassCardTemplateCreateRequest {
  template_key: string;
  title: string;
  target_category?: string | null;
  description?: string | null;
  layout_config: PassCardLayoutConfig;
}

export interface PassCardTemplateUpdateRequest {
  title?: string | null;
  target_category?: string | null;
  description?: string | null;
  is_active?: boolean | null;
  layout_config?: PassCardLayoutConfig | null;
}

export interface PassCardTemplateResponse {
  id: string;
  template_key: string;
  title: string;
  target_category: string | null;
  description: string | null;
  is_builtin_default: boolean;
  is_active: boolean;
  version_no: number;
  layout_config: PassCardLayoutConfig;
  updated_by_service_no: string;
  created_at: string;
  updated_at: string;
}

export interface StationSponsorTypeResponse {
  id: string;
  sponsor_code: string;
  display_name: string;
  description: string | null;
  is_builtin_default: boolean;
  is_active: boolean;
  created_at: string;
  updated_at: string;
}

export interface StationSponsorTypeCreateRequest {
  sponsor_code: string;
  display_name: string;
  description?: string | null;
}

export interface StationSponsorTypeUpdateRequest {
  display_name?: string | null;
  description?: string | null;
  is_active?: boolean | null;
}

export interface DeviceBulkCooldownResponse {
  updated_device_count: number;
  queued_commands_count: number;
  duplicate_cooldown_sec: number;
  device_serials: string[];
}

export interface BreathalyzerRemarksUpdateRequest {
  notes: string | null;
}
