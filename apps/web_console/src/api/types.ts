export const STATION_GATES = [
  "G1_TRICHY",
  "G2_MAIN",
  "G3_KADAMPADI",
  "G4_KV_SCHOOL",
  "G5_TECH",
  "G6_WELFARE",
  "G7_TARANG",
  "QRT_HANDHELD",
] as const;

export const PASS_SECTION_DESK_ID = "PASS_SECTION";

export type DeviceOperationalMode =
  | "BIDIRECTIONAL_GATE"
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
  | "QUARTER_GUEST"
  | "MES_WORKER"
  | "PARTNER_AGENCY"
  | "COMMERCIAL_SHOP_MESS"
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
  | "INSTITUTIONAL_ENCLAVE";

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
  DOMESTIC_AND_GUEST: ["DOMESTIC_SERVANT", "QUARTER_GUEST"],
  CONTRACTOR_INSTITUTIONAL: [
    "MES_WORKER",
    "PARTNER_AGENCY",
    "COMMERCIAL_SHOP_MESS",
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

export interface AuditChainVerifyResponse {
  valid: boolean;
  checked_count: number;
  corrupted_seq_no: number | null;
  latest_entry_hash: string | null;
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
  rfid_card_no: string | null;
  is_govt_employee: boolean;
  pv_status: PoliceVerificationStatus;
  pv_reference_no: string | null;
  pv_valid_until: string | null;
  gov_id_verified_offline: boolean;
  gov_id_type: string | null;
  valid_from: string;
  valid_until: string;
  presence_state: PresenceState;
  last_accepted_punch_at: string | null;
  last_gate_id: string | null;
  last_device_serial: string | null;
  enrolled_at_device_serial: string;
  enrolled_at_device_name: string;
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
  assigned_zone: SecurityZone;
  granular_subzones: string[];
  host_summary: string;
  escort_summary: string | null;
  rfid_card_label: string | null;
  valid_from_ist: string;
  valid_until_ist: string;
  id_redaction_status: string;
  approved_by: string;
}

export interface VisitorPassResponse {
  id: string;
  pass_number: string;
  visitor_full_name: string;
  visitor_phone: string | null;
  locality_summary: string | null;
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
  valid_until: string;
  checked_out_at: string | null;
  checked_out_gate_id: string | null;
  status: VisitorPassStatus;
  approval_lineage: ApprovalLineageSummary;
  printable_pass_summary: VisitorPrintableSummary;
  created_at: string;
  updated_at: string;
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
  permit_valid_until: string;
  status: VehicleStatus;
  status_reason: string | null;
  is_blacklisted: boolean;
  blacklist_reason: string | null;
  presence_state: PresenceState;
  last_accepted_scan_at: string | null;
  last_gate_id: string | null;
  approval_lineage: ApprovalLineageSummary;
  compliance_report: VehicleComplianceReport;
  created_at: string;
  updated_at: string;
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

export interface AnprGateDecisionResponse {
  log_id: string;
  scanned_at: string;
  gate_id: string;
  lane_type: LaneType;
  camera_id: string | null;
  source_mode: string;
  plate_number_normalized: string;
  plate_format: PlateFormat;
  ocr_confidence: number;
  vehicle_id: string | null;
  owner_identity_id: string | null;
  alert_tier: ComplianceAlertTier;
  primary_reason: string;
  movement_decision: PunchDecision;
  resulting_presence: PresenceState | null;
  sentry_halt_required: boolean;
  ba_check_prompt_required: boolean;
  compliance_report: VehicleComplianceReport;
  led_banner: GateLedVehicleBannerPayload;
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
  by_category_inside: Record<string, number>;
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
  entered_at: string;
  gate_id: string;
  duration_inside_minutes: number;
  is_overstay: boolean;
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
  verify_method: VerificationMethod;
  decision: PunchDecision;
  resulting_presence: PresenceState | null;
  approver_lineage_snapshot: Record<string, unknown> | null;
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
  created_at: string;
  updated_at: string;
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
  subject_kind: "IDENTITY" | "OPERATOR";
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
  face_enrolled: boolean;
  fingerprint_enrolled: boolean;
  biometric_count: number;
  credentials: OperatorBiometricCredentialSummary[];
  created_at: string;
}

export interface OperatorCreateRequest {
  service_no: string;
  rank: string;
  full_name: string;
  role: SystemRole;
  password: string;
  can_approve_passes: boolean;
  enroll_on_frt: boolean;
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

export interface EdgeHardwareCapabilitiesResponse {
  workstation_code: string;
  assigned_gate_id: string;
  operating_mode: EdgeOperatingMode;
  qr_reader_enabled: boolean;
  qr_serial_device_path: string | null;
  adb_ba_enabled: boolean;
  adb_ba_status: EdgeHardwareDeviceState;
  adb_device_serial: string | null;
  adb_device_model: string | null;
  anpr_enabled: boolean;
  anpr_cameras: EdgeAnprCameraHealth[];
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
}
