import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiRequest } from "../api/client";
import {
  MODULE_CATEGORY_OPTIONS,
  STATION_GATES,
  type ApproverStampRecord,
  type BatchQrRenewResponse,
  type CustomFieldDefinition,
  type DeviceResponse,
  type EnrollmentModule,
  type GateAccessWindowResponse,
  type GatePermissionInput,
  type GatePermissionsSyncPlanResponse,
  type IdentityDetailResponse,
  type IdentityStatus,
  type OperatorMeResponse,
  type PoliceVerificationStatus,
  type QrStickySlipResponse,
  type ResidencyType,
  type RoleCapabilityKey,
  type SponsorType,
  type StationCategory,
  type StationPolicyPayload,
  type TriggerRemoteEnrollResponse,
} from "../api/types";
import { ApprovalLineageCard } from "../components/ApprovalLineageCard";
import { BiometricApproverModal } from "../components/BiometricApproverModal";

interface EnrollmentAndQrRenewTabProps {
  me: OperatorMeResponse;
  token: string;
  activePolicy: StationPolicyPayload | null;
}

type PendingBioAction =
  | { kind: "ENROLL" }
  | { kind: "RENEW" }
  | { kind: "GATE_MATRIX" }
  | { kind: "STATUS_CHANGE"; newStatus: IdentityStatus; reason: string }
  | { kind: "BATCH_QR_RENEW" };

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

function addDaysIso(days: number): string {
  const dt = new Date();
  dt.setDate(dt.getDate() + days);
  return dt.toISOString().slice(0, 10);
}

function capabilityForModule(mod: EnrollmentModule): RoleCapabilityKey {
  if (mod === "MASTER_PERSONNEL") {
    return "ENROLL_MASTER_PERSONNEL";
  }
  if (mod === "DEPENDENT_FAMILY" || mod === "DOMESTIC_AND_GUEST") {
    return "ENROLL_DEPENDENT_AND_DOMESTIC";
  }
  return "ENROLL_CONTRACTOR_AND_SCHOOL";
}

export function EnrollmentAndQrRenewTab({
  me,
  token,
  activePolicy,
}: EnrollmentAndQrRenewTabProps) {
  const [identities, setIdentities] = useState<IdentityDetailResponse[]>([]);
  const [selectedIdentity, setSelectedIdentity] =
    useState<IdentityDetailResponse | null>(null);
  const [windows, setWindows] = useState<GateAccessWindowResponse[]>([]);
  const [devices, setDevices] = useState<DeviceResponse[]>([]);

  const [searchQuery, setSearchQuery] = useState("");
  const [moduleFilter, setModuleFilter] = useState<EnrollmentModule>(
    "MASTER_PERSONNEL"
  );
  const [category, setCategory] = useState<StationCategory>("IAF_SERVING");
  const [fullName, setFullName] = useState("");
  const [rankOrTitle, setRankOrTitle] = useState("");
  const [serviceOrEmpNo, setServiceOrEmpNo] = useState("");
  const [unitOrOrg, setUnitOrOrg] = useState("43 WING");
  const [residencyType, setResidencyType] =
    useState<ResidencyType>("INSIDE_QUARTER");
  const [quarterOrAddress, setQuarterOrAddress] = useState("");
  const [phone, setPhone] = useState("");
  const [validFrom, setValidFrom] = useState(todayIso());
  const [validUntil, setValidUntil] = useState(addDaysIso(365));
  const [sponsorId, setSponsorId] = useState("");
  const [sponsorType, setSponsorType] = useState<SponsorType>("AF_PERSONNEL");
  const [relationshipLabel, setRelationshipLabel] = useState("SPOUSE");
  const [orgPrefix, setOrgPrefix] = useState("MES-SULUR");
  const [pvStatus, setPvStatus] =
    useState<PoliceVerificationStatus>("NOT_REQUIRED");
  const [pvValidUntil, setPvValidUntil] = useState("");
  const [schoolCode, setSchoolCode] = useState("KV-SULUR");
  const [studentRoll, setStudentRoll] = useState("");
  const [echsPpoNo, setEchsPpoNo] = useState("");
  const [customValues, setCustomValues] = useState<Record<string, unknown>>({});

  const [enrollGates, setEnrollGates] = useState<Record<string, GatePermissionInput>>({
    G2_MAIN: { gate_id: "G2_MAIN", window_code: null, is_allowed: true },
  });

  // Detail drawer states
  const [drawerGates, setDrawerGates] = useState<Record<string, GatePermissionInput>>({});
  const [renewValidUntil, setRenewValidUntil] = useState(addDaysIso(365));
  const [cameraDeviceSerial, setCameraDeviceSerial] =
    useState("ESSL-SULUR-001");
  const [cameraBioType, setCameraBioType] = useState<1 | 9>(9);
  const [qrSlip, setQrSlip] = useState<QrStickySlipResponse | null>(null);
  const [syncPlan, setSyncPlan] =
    useState<GatePermissionsSyncPlanResponse | null>(null);

  // Batch QR Renewal
  const [qrScanInput, setQrScanInput] = useState("");
  const [batchTokens, setBatchTokens] = useState<string[]>([]);
  const [batchNewValidUntil, setBatchNewValidUntil] = useState(addDaysIso(180));

  const [pendingAction, setPendingAction] = useState<PendingBioAction | null>(
    null
  );
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const permittedModules = useMemo(() => {
    const all: EnrollmentModule[] = [
      "MASTER_PERSONNEL",
      "DEPENDENT_FAMILY",
      "DOMESTIC_AND_GUEST",
      "CONTRACTOR_INSTITUTIONAL",
      "SCHOOL_AND_VETERAN",
    ];
    return all.filter((m) =>
      me.effective_capabilities.includes(capabilityForModule(m))
    );
  }, [me.effective_capabilities]);

  const activeCustomFields: CustomFieldDefinition[] = useMemo(() => {
    if (!activePolicy) {
      return [];
    }
    return activePolicy.custom_field_definitions.filter(
      (f) => f.is_active && f.applies_to_modules.includes(moduleFilter)
    );
  }, [activePolicy, moduleFilter]);

  const loadWorkspace = useCallback(async () => {
    try {
      const [idsResp, winResp, devResp] = await Promise.all([
        apiRequest<IdentityDetailResponse[]>("/api/v1/identities", {
          token,
          params: searchQuery.trim()
            ? { full_name: searchQuery.trim(), limit: 40 }
            : { limit: 40 },
        }),
        apiRequest<GateAccessWindowResponse[]>("/api/v1/access-windows", {
          token,
        }),
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }),
      ]);
      setIdentities(idsResp);
      setWindows(winResp);
      setDevices(devResp);
      const desk = devResp.find(
        (d) =>
          d.is_enabled &&
          (d.operational_mode === "PASS_GATE_ENROLL_IN" ||
            d.operational_mode === "ENROLLMENT_DESK")
      );
      if (desk) {
        setCameraDeviceSerial(desk.serial_number);
      }
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Failed to load enrollment data"
      );
    }
  }, [searchQuery, token]);

  useEffect(() => {
    void loadWorkspace();
  }, [loadWorkspace]);

  useEffect(() => {
    const firstAllowed = MODULE_CATEGORY_OPTIONS[moduleFilter][0];
    if (firstAllowed) {
      setCategory(firstAllowed);
    }
  }, [moduleFilter]);

  function selectIdentityForDrawer(person: IdentityDetailResponse) {
    setSelectedIdentity(person);
    setQrSlip(null);
    setSyncPlan(null);
    const map: Record<string, GatePermissionInput> = {};
    for (const perm of person.gate_permissions) {
      map[perm.gate_id] = {
        gate_id: perm.gate_id,
        window_code: perm.window_code,
        is_allowed: perm.is_allowed,
      };
    }
    setDrawerGates(map);
  }

  function buildEnrollPayload(): Record<string, unknown> {
    const gatePermissions = Object.values(enrollGates).filter(
      (g) => g.is_allowed
    );
    const cleanMeta: Record<string, unknown> = {};
    for (const def of activeCustomFields) {
      const rawVal = customValues[def.field_key];
      if (rawVal === undefined || rawVal === "") {
        continue;
      }
      if (def.field_type === "INTEGER") {
        cleanMeta[def.field_key] = Number(rawVal);
      } else if (def.field_type === "BOOLEAN") {
        cleanMeta[def.field_key] = Boolean(rawVal);
      } else {
        cleanMeta[def.field_key] = rawVal;
      }
    }

    const base = {
      full_name: fullName.trim(),
      rank_or_title: rankOrTitle.trim() || null,
      unit_or_org: unitOrOrg.trim() || null,
      residency_type: residencyType,
      quarter_or_address: quarterOrAddress.trim() || null,
      phone: phone.trim() || null,
      valid_from: validFrom,
      valid_until: validUntil,
      gate_permissions: gatePermissions,
      custom_metadata: cleanMeta,
    };

    if (moduleFilter === "MASTER_PERSONNEL") {
      return {
        ...base,
        enrollment_module: moduleFilter,
        category,
        service_or_emp_no: serviceOrEmpNo.trim(),
      };
    }
    if (moduleFilter === "DEPENDENT_FAMILY") {
      return {
        ...base,
        enrollment_module: moduleFilter,
        category: "FAMILY_DEPENDENT",
        sponsor_identity_id: sponsorId.trim(),
        sponsor_type: sponsorType,
        relationship_label: relationshipLabel.trim(),
        quarter_no: quarterOrAddress.trim() || null,
        service_or_emp_no: serviceOrEmpNo.trim() || null,
      };
    }
    if (moduleFilter === "DOMESTIC_AND_GUEST") {
      return {
        ...base,
        enrollment_module: moduleFilter,
        category,
        service_or_emp_no: serviceOrEmpNo.trim() || null,
        pv_status: pvStatus,
        pv_valid_until: pvValidUntil || null,
        sponsors: [
          {
            sponsor_identity_id: sponsorId.trim(),
            sponsor_type: sponsorType,
            relationship_label: relationshipLabel.trim() || "DOMESTIC_HELPER",
            quarter_no: quarterOrAddress.trim() || null,
            is_primary_sponsor: true,
          },
        ],
      };
    }
    if (moduleFilter === "CONTRACTOR_INSTITUTIONAL") {
      return {
        ...base,
        enrollment_module: moduleFilter,
        category,
        org_prefix: orgPrefix.trim() || null,
        service_or_emp_no: serviceOrEmpNo.trim() || null,
        pv_status: pvStatus,
        pv_valid_until: pvValidUntil || null,
      };
    }
    return {
      ...base,
      enrollment_module: moduleFilter,
      category,
      echs_or_ppo_no: echsPpoNo.trim() || null,
      service_or_emp_no: serviceOrEmpNo.trim() || null,
      school_code: schoolCode.trim() || null,
      student_roll: studentRoll.trim() || null,
      dormant_student: category === "SCHOOL_GUARDIAN_STUDENT",
    };
  }

  async function handleConfirmBiometricAction(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!pendingAction) {
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);
    if (pendingAction.kind === "ENROLL") {
      const created = await apiRequest<IdentityDetailResponse>(
        "/api/v1/identities",
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: buildEnrollPayload(),
        }
      );
      setStatusMsg(
        `Enrolled ${created.display_pass_code} (${created.full_name}) · Presence: ${created.presence_state}`
      );
      selectIdentityForDrawer(created);
      setFullName("");
      setServiceOrEmpNo("");
    } else if (pendingAction.kind === "RENEW" && selectedIdentity) {
      const updated = await apiRequest<IdentityDetailResponse>(
        `/api/v1/identities/${selectedIdentity.id}/renew`,
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: { valid_until: renewValidUntil },
        }
      );
      setStatusMsg(`Renewed ${updated.display_pass_code} until ${updated.valid_until}`);
      selectIdentityForDrawer(updated);
    } else if (pendingAction.kind === "GATE_MATRIX" && selectedIdentity) {
      const plan = await apiRequest<GatePermissionsSyncPlanResponse>(
        `/api/v1/identities/${selectedIdentity.id}/gate-permissions`,
        {
          method: "PUT",
          token,
          approverTicket: ticket,
          body: { permissions: Object.values(drawerGates) },
        }
      );
      setSyncPlan(plan);
      setStatusMsg(
        `Updated Gate x Time-Window matrix for ${plan.display_pass_code}`
      );
    } else if (pendingAction.kind === "STATUS_CHANGE" && selectedIdentity) {
      await apiRequest(`/api/v1/lifecycle/identities/${selectedIdentity.id}/status`, {
        method: "POST",
        token,
        approverTicket: ticket,
        body: {
          new_status: pendingAction.newStatus,
          reason_note: pendingAction.reason,
        },
      });
      setStatusMsg(
        `Transitioned ${selectedIdentity.display_pass_code} to ${pendingAction.newStatus}`
      );
    } else if (pendingAction.kind === "BATCH_QR_RENEW") {
      const res = await apiRequest<BatchQrRenewResponse>(
        "/api/v1/lifecycle/batch-renew",
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            qr_tokens: batchTokens,
            new_valid_until: batchNewValidUntil,
          },
        }
      );
      setStatusMsg(
        `Batch renewed ${res.renewed_count} pass(es): ${res.renewed_pass_codes.join(", ")}`
      );
      setBatchTokens([]);
    }
    setPendingAction(null);
    await loadWorkspace();
  }

  async function handleTriggerEnrollCamera() {
    if (!selectedIdentity) {
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await apiRequest<TriggerRemoteEnrollResponse>(
        `/api/v1/adms/devices/${encodeURIComponent(cameraDeviceSerial)}/trigger-enroll`,
        {
          method: "POST",
          token,
          body: {
            identity_id: selectedIdentity.id,
            bio_type: cameraBioType,
            slot_no: 0,
            overwrite: true,
          },
        }
      );
      setStatusMsg(
        `Queued ENROLL_BIO (${res.queued_commands} ADMS cmd) on ${res.serial_number} for PIN ${res.device_pin}`
      );
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Remote camera trigger failed"
      );
    }
  }

  async function handleLoadQrSlip() {
    if (!selectedIdentity) {
      return;
    }
    setErrorMsg(null);
    try {
      const slip = await apiRequest<QrStickySlipResponse>(
        `/api/v1/lifecycle/identities/${selectedIdentity.id}/qr-slip`,
        { token }
      );
      setQrSlip(slip);
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Unable to load QR slip");
    }
  }

  async function handleResolveAndQueueQr() {
    if (!qrScanInput.trim()) {
      return;
    }
    setErrorMsg(null);
    try {
      const resolved = await apiRequest<IdentityDetailResponse>(
        "/api/v1/lifecycle/qr-slip/resolve",
        {
          method: "POST",
          token,
          body: { qr_token: qrScanInput.trim() },
        }
      );
      setBatchTokens((prev) =>
        prev.includes(qrScanInput.trim()) ? prev : [...prev, qrScanInput.trim()]
      );
      setStatusMsg(
        `Queued ${resolved.display_pass_code} (${resolved.full_name}) for QR Batch Renewal`
      );
      setQrScanInput("");
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Invalid QR slip token");
    }
  }

  function renderCustomFieldInput(def: CustomFieldDefinition) {
    const val = customValues[def.field_key];
    if (def.field_type === "BOOLEAN") {
      return (
        <label className="row-actions" style={{ marginTop: "0.4rem" }}>
          <input
            type="checkbox"
            checked={Boolean(val)}
            onChange={(e) =>
              setCustomValues((prev) => ({
                ...prev,
                [def.field_key]: e.target.checked,
              }))
            }
          />
          {def.label}
        </label>
      );
    }
    if (def.field_type === "SELECT_ENUM") {
      return (
        <select
          className="select"
          value={typeof val === "string" ? val : ""}
          onChange={(e) =>
            setCustomValues((prev) => ({
              ...prev,
              [def.field_key]: e.target.value,
            }))
          }
          required={def.required}
        >
          <option value="">Select {def.label}</option>
          {def.allowed_options.map((opt) => (
            <option key={opt} value={opt}>
              {opt}
            </option>
          ))}
        </select>
      );
    }
    return (
      <input
        className="input"
        type={
          def.field_type === "INTEGER"
            ? "number"
            : def.field_type === "DATE_ISO"
              ? "date"
              : "text"
        }
        value={typeof val === "string" || typeof val === "number" ? String(val) : ""}
        onChange={(e) =>
          setCustomValues((prev) => ({
            ...prev,
            [def.field_key]: e.target.value,
          }))
        }
        required={def.required}
      />
    );
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1.1rem" }}>
      {statusMsg && <div className="alert-banner alert-success">{statusMsg}</div>}
      {errorMsg && <div className="alert-banner alert-error">{errorMsg}</div>}

      {/* 5-Module Enrollment Wizard */}
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">
              Pass Gate 360° Enrollment Wizard (Biometric Approver Locked)
            </h2>
            <p className="topbar-subtitle">
              Pass Gate approval atomically logs initial ACCEPTED_IN and arms 60s cooldown
            </p>
          </div>
          <div className="row-actions">
            {permittedModules.map((mod) => (
              <button
                key={mod}
                type="button"
                className={`btn btn-sm ${
                  moduleFilter === mod ? "btn-primary" : "btn-secondary"
                }`}
                onClick={() => setModuleFilter(mod)}
              >
                {mod}
              </button>
            ))}
          </div>
        </div>

        <form
          onSubmit={(e) => {
            e.preventDefault();
            setPendingAction({ kind: "ENROLL" });
          }}
          style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}
        >
          <div className="form-grid">
            <div className="field-group">
              <label htmlFor="enroll-category">Station Category</label>
              <select
                id="enroll-category"
                className="select"
                value={category}
                onChange={(e) => setCategory(e.target.value as StationCategory)}
              >
                {MODULE_CATEGORY_OPTIONS[moduleFilter].map((c) => (
                  <option key={c} value={c}>
                    {c}
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="enroll-fullname">Full Name</label>
              <input
                id="enroll-fullname"
                className="input"
                value={fullName}
                onChange={(e) => setFullName(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="enroll-rank">Rank / Title</label>
              <input
                id="enroll-rank"
                className="input"
                value={rankOrTitle}
                onChange={(e) => setRankOrTitle(e.target.value)}
                placeholder="e.g. Sqn Ldr"
              />
            </div>
            <div className="field-group">
              <label htmlFor="enroll-service-no">Service / Emp No</label>
              <input
                id="enroll-service-no"
                className="input mono"
                value={serviceOrEmpNo}
                onChange={(e) => setServiceOrEmpNo(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="enroll-unit">Unit / Org</label>
              <input
                id="enroll-unit"
                className="input"
                value={unitOrOrg}
                onChange={(e) => setUnitOrOrg(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="enroll-residency">Residency</label>
              <select
                id="enroll-residency"
                className="select"
                value={residencyType}
                onChange={(e) => setResidencyType(e.target.value as ResidencyType)}
              >
                <option value="INSIDE_QUARTER">INSIDE_QUARTER</option>
                <option value="OUTSIDE_CIVIL">OUTSIDE_CIVIL</option>
                <option value="INSTITUTIONAL_ENCLAVE">INSTITUTIONAL_ENCLAVE</option>
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="enroll-quarter">Quarter / Address</label>
              <input
                id="enroll-quarter"
                className="input"
                value={quarterOrAddress}
                onChange={(e) => setQuarterOrAddress(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="enroll-phone">Phone</label>
              <input
                id="enroll-phone"
                className="input"
                value={phone}
                onChange={(e) => setPhone(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="enroll-valid-from">Valid From</label>
              <input
                id="enroll-valid-from"
                className="input"
                type="date"
                value={validFrom}
                onChange={(e) => setValidFrom(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="enroll-valid-until">Valid Until</label>
              <input
                id="enroll-valid-until"
                className="input"
                type="date"
                value={validUntil}
                onChange={(e) => setValidUntil(e.target.value)}
                required
              />
            </div>

            {(moduleFilter === "DEPENDENT_FAMILY" ||
              moduleFilter === "DOMESTIC_AND_GUEST") && (
              <>
                <div className="field-group">
                  <label htmlFor="enroll-sponsor-id">Sponsor Identity UUID</label>
                  <input
                    id="enroll-sponsor-id"
                    className="input mono"
                    value={sponsorId}
                    onChange={(e) => setSponsorId(e.target.value)}
                    required
                  />
                </div>
                <div className="field-group">
                  <label htmlFor="enroll-sponsor-type">Sponsor Type</label>
                  <select
                    id="enroll-sponsor-type"
                    className="select"
                    value={sponsorType}
                    onChange={(e) =>
                      setSponsorType(e.target.value as SponsorType)
                    }
                  >
                    <option value="AF_PERSONNEL">AF_PERSONNEL</option>
                    <option value="ALLIED_DRDO">ALLIED_DRDO</option>
                    <option value="DSC_MES">DSC_MES</option>
                    <option value="SHOPKEEPER">SHOPKEEPER</option>
                    <option value="LABOUR_SUPERVISOR">LABOUR_SUPERVISOR</option>
                  </select>
                </div>
                <div className="field-group">
                  <label htmlFor="enroll-rel">Relationship Label</label>
                  <input
                    id="enroll-rel"
                    className="input"
                    value={relationshipLabel}
                    onChange={(e) => setRelationshipLabel(e.target.value)}
                  />
                </div>
              </>
            )}

            {moduleFilter === "CONTRACTOR_INSTITUTIONAL" && (
              <div className="field-group">
                <label htmlFor="enroll-org-prefix">Org Prefix</label>
                <input
                  id="enroll-org-prefix"
                  className="input mono"
                  value={orgPrefix}
                  onChange={(e) => setOrgPrefix(e.target.value)}
                />
              </div>
            )}

            {(moduleFilter === "DOMESTIC_AND_GUEST" ||
              moduleFilter === "CONTRACTOR_INSTITUTIONAL") && (
              <>
                <div className="field-group">
                  <label htmlFor="enroll-pv-status">Police Verification</label>
                  <select
                    id="enroll-pv-status"
                    className="select"
                    value={pvStatus}
                    onChange={(e) =>
                      setPvStatus(e.target.value as PoliceVerificationStatus)
                    }
                  >
                    <option value="NOT_REQUIRED">NOT_REQUIRED</option>
                    <option value="VERIFIED">VERIFIED</option>
                    <option value="PROVISIONAL_ONLINE">PROVISIONAL_ONLINE</option>
                  </select>
                </div>
                <div className="field-group">
                  <label htmlFor="enroll-pv-until">PV Valid Until</label>
                  <input
                    id="enroll-pv-until"
                    className="input"
                    type="date"
                    value={pvValidUntil}
                    onChange={(e) => setPvValidUntil(e.target.value)}
                  />
                </div>
              </>
            )}

            {moduleFilter === "SCHOOL_AND_VETERAN" && (
              <>
                <div className="field-group">
                  <label htmlFor="enroll-echs">ECHS / PPO No (Veteran)</label>
                  <input
                    id="enroll-echs"
                    className="input mono"
                    value={echsPpoNo}
                    onChange={(e) => setEchsPpoNo(e.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label htmlFor="enroll-school-code">School Code</label>
                  <input
                    id="enroll-school-code"
                    className="input mono"
                    value={schoolCode}
                    onChange={(e) => setSchoolCode(e.target.value)}
                  />
                </div>
                <div className="field-group">
                  <label htmlFor="enroll-student-roll">Student Roll</label>
                  <input
                    id="enroll-student-roll"
                    className="input mono"
                    value={studentRoll}
                    onChange={(e) => setStudentRoll(e.target.value)}
                  />
                </div>
              </>
            )}
          </div>

          {activeCustomFields.length > 0 && (
            <div className="card" style={{ background: "var(--bg-elevated)" }}>
              <div className="stat-label" style={{ marginBottom: "0.5rem" }}>
                Policy Custom Enrollment Fields ({moduleFilter})
              </div>
              <div className="form-grid">
                {activeCustomFields.map((def) => (
                  <div key={def.field_key} className="field-group">
                    <label>
                      {def.label}
                      {def.required ? " *" : ""}
                    </label>
                    {renderCustomFieldInput(def)}
                  </div>
                ))}
              </div>
            </div>
          )}

          {/* Gate x Time-Window Selector */}
          <div className="card" style={{ background: "var(--bg-elevated)" }}>
            <div className="stat-label" style={{ marginBottom: "0.5rem" }}>
              Gate × Time-Window Permissions
            </div>
            <div className="form-grid">
              {STATION_GATES.map((gate) => {
                const entry = enrollGates[gate];
                const allowed = Boolean(entry?.is_allowed);
                return (
                  <div
                    key={gate}
                    style={{
                      display: "flex",
                      flexDirection: "column",
                      gap: "0.35rem",
                      padding: "0.5rem",
                      border: "1px solid var(--border-subtle)",
                      borderRadius: "0.4rem",
                    }}
                  >
                    <label className="row-actions" style={{ fontSize: "0.82rem" }}>
                      <input
                        type="checkbox"
                        checked={allowed}
                        onChange={(e) =>
                          setEnrollGates((prev) => ({
                            ...prev,
                            [gate]: {
                              gate_id: gate,
                              window_code: entry?.window_code ?? null,
                              is_allowed: e.target.checked,
                            },
                          }))
                        }
                      />
                      <span className="mono">{gate}</span>
                    </label>
                    {allowed && (
                      <select
                        className="select"
                        value={entry?.window_code ?? ""}
                        onChange={(e) =>
                          setEnrollGates((prev) => ({
                            ...prev,
                            [gate]: {
                              gate_id: gate,
                              window_code: e.target.value || null,
                              is_allowed: true,
                            },
                          }))
                        }
                      >
                        <option value="">24x7 Unrestricted</option>
                        {windows.map((w) => (
                          <option key={w.window_code} value={w.window_code}>
                            {w.window_code}
                          </option>
                        ))}
                      </select>
                    )}
                  </div>
                );
              })}
            </div>
          </div>

          <div className="row-actions">
            <button
              type="submit"
              className="btn btn-primary"
              disabled={permittedModules.length === 0}
            >
              Approve Biometrically &amp; Enroll Identity
            </button>
          </div>
        </form>
      </div>

      {/* Identity Search & Detail Drawer */}
      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Identity Registry ({identities.length})</h3>
            <div className="row-actions">
              <input
                className="input"
                style={{ width: "180px" }}
                placeholder="Search full name"
                value={searchQuery}
                onChange={(e) => setSearchQuery(e.target.value)}
              />
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => void loadWorkspace()}
              >
                Search
              </button>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Pass Code</th>
                  <th>Name / Category</th>
                  <th>Status</th>
                  <th>Presence</th>
                  <th>Inspect</th>
                </tr>
              </thead>
              <tbody>
                {identities.map((id) => (
                  <tr key={id.id}>
                    <td className="mono">{id.display_pass_code}</td>
                    <td>
                      <div>
                        <strong>
                          {id.rank_or_title ? `${id.rank_or_title} ` : ""}
                          {id.full_name}
                        </strong>
                      </div>
                      <div style={{ fontSize: "0.76rem", color: "var(--text-muted)" }}>
                        {id.category} · PIN {id.device_pin ?? "DORMANT"}
                      </div>
                    </td>
                    <td>
                      <span
                        className={
                          id.status === "ACTIVE"
                            ? "badge badge-green"
                            : "badge badge-red"
                        }
                      >
                        {id.status}
                      </span>
                    </td>
                    <td>
                      <span className="badge badge-sky">{id.presence_state}</span>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() => selectIdentityForDrawer(id)}
                      >
                        Open Profile
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* Selected Identity Detail Drawer */}
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">
              {selectedIdentity
                ? `${selectedIdentity.display_pass_code} — ${selectedIdentity.full_name}`
                : "Select an Identity Profile"}
            </h3>
            {selectedIdentity && (
              <span className="badge badge-neutral mono">
                PIN: {selectedIdentity.device_pin ?? "NONE"}
              </span>
            )}
          </div>

          {selectedIdentity ? (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.9rem" }}>
              <ApprovalLineageCard lineage={selectedIdentity.approval_lineage} />

              {/* Remote Camera / Sensor Trigger */}
              <div className="card" style={{ background: "var(--bg-elevated)" }}>
                <div className="card-header" style={{ marginBottom: "0.4rem" }}>
                  <h4 className="card-title">Remote FRT Capture (ENROLL_BIO)</h4>
                </div>
                <div className="row-actions">
                  <select
                    className="select"
                    style={{ width: "auto" }}
                    value={cameraDeviceSerial}
                    onChange={(e) => setCameraDeviceSerial(e.target.value)}
                  >
                    {devices.length > 0 ? (
                      devices
                        .filter(
                          (d) =>
                            d.operational_mode === "PASS_GATE_ENROLL_IN" ||
                            d.operational_mode === "ENROLLMENT_DESK"
                        )
                        .map((d) => (
                          <option key={d.serial_number} value={d.serial_number}>
                            {d.display_name} ({d.serial_number})
                          </option>
                        ))
                    ) : (
                      <option value="ESSL-SULUR-001">ESSL-SULUR-001</option>
                    )}
                  </select>
                  <select
                    className="select"
                    style={{ width: "auto" }}
                    value={cameraBioType}
                    onChange={(e) =>
                      setCameraBioType(Number(e.target.value) as 1 | 9)
                    }
                  >
                    <option value={9}>Visible Face (Type 9)</option>
                    <option value={1}>Fingerprint (Type 1)</option>
                  </select>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={() => void handleTriggerEnrollCamera()}
                  >
                    Trigger Camera (ENROLL_BIO)
                  </button>
                </div>
              </div>

              {/* Gate x Time-Window Matrix */}
              <div className="card" style={{ background: "var(--bg-elevated)" }}>
                <div className="card-header" style={{ marginBottom: "0.5rem" }}>
                  <h4 className="card-title">Gate × Time-Window Matrix</h4>
                  <button
                    type="button"
                    className="btn btn-primary btn-sm"
                    onClick={() => setPendingAction({ kind: "GATE_MATRIX" })}
                  >
                    Save Gate Matrix
                  </button>
                </div>
                <div className="form-grid">
                  {STATION_GATES.map((gate) => {
                    const entry = drawerGates[gate];
                    const allowed = Boolean(entry?.is_allowed);
                    return (
                      <div key={gate} className="row-actions">
                        <label className="row-actions" style={{ fontSize: "0.8rem" }}>
                          <input
                            type="checkbox"
                            checked={allowed}
                            onChange={(e) =>
                              setDrawerGates((prev) => ({
                                ...prev,
                                [gate]: {
                                  gate_id: gate,
                                  window_code: entry?.window_code ?? null,
                                  is_allowed: e.target.checked,
                                },
                              }))
                            }
                          />
                          <span className="mono">{gate}</span>
                        </label>
                        {allowed && (
                          <select
                            className="select"
                            value={entry?.window_code ?? ""}
                            onChange={(e) =>
                              setDrawerGates((prev) => ({
                                ...prev,
                                [gate]: {
                                  gate_id: gate,
                                  window_code: e.target.value || null,
                                  is_allowed: true,
                                },
                              }))
                            }
                          >
                            <option value="">24x7</option>
                            {windows.map((w) => (
                              <option key={w.window_code} value={w.window_code}>
                                {w.window_code}
                              </option>
                            ))}
                          </select>
                        )}
                      </div>
                    );
                  })}
                </div>
                {syncPlan && (
                  <div className="alert-banner alert-info" style={{ marginTop: "0.5rem" }}>
                    ADMS Plan: Upsert [{syncPlan.gates_to_upsert_userinfo.join(", ")}] ·
                    Delete [{syncPlan.gates_to_delete_userinfo.join(", ")}]
                  </div>
                )}
              </div>

              {/* Renewal, QR Slip, & Lifecycle Controls */}
              <div className="row-actions">
                <input
                  type="date"
                  className="input"
                  style={{ width: "auto" }}
                  value={renewValidUntil}
                  onChange={(e) => setRenewValidUntil(e.target.value)}
                />
                <button
                  type="button"
                  className="btn btn-success btn-sm"
                  onClick={() => setPendingAction({ kind: "RENEW" })}
                >
                  Renew Pass Validity
                </button>
                <button
                  type="button"
                  className="btn btn-secondary btn-sm"
                  onClick={() => void handleLoadQrSlip()}
                >
                  Show QR Sticky-Slip
                </button>
                <button
                  type="button"
                  className="btn btn-danger btn-sm"
                  onClick={() =>
                    setPendingAction({
                      kind: "STATUS_CHANGE",
                      newStatus:
                        selectedIdentity.status === "ACTIVE"
                          ? "SUSPENDED"
                          : "ACTIVE",
                      reason: "Operator lifecycle status update from Console",
                    })
                  }
                >
                  {selectedIdentity.status === "ACTIVE"
                    ? "Suspend Pass"
                    : "Reinstate Pass"}
                </button>
              </div>

              {qrSlip && (
                <div className="alert-banner alert-info mono" style={{ wordBreak: "break-all" }}>
                  QR v{qrSlip.qr_slip_version} (Valid {qrSlip.valid_until}):{" "}
                  {qrSlip.qr_token}
                </div>
              )}
            </div>
          ) : (
            <p style={{ color: "var(--text-muted)" }}>
              Click &quot;Open Profile&quot; on any enrolled identity to view permanent
              ApprovalLineage, update Gate × Time-Window rules, or trigger camera capture.
            </p>
          )}
        </div>
      </div>

      {/* QR Sticky-Slip Batch Renewal Box */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">QR Sticky-Slip Batch Renewal</h3>
          <span className="badge badge-sky mono">
            {batchTokens.length} / 100 Queued
          </span>
        </div>
        <div className="form-grid">
          <div className="field-group">
            <label htmlFor="batch-qr-input">Scan / Paste Offline QR Sticky-Slip Token</label>
            <input
              id="batch-qr-input"
              className="input mono"
              value={qrScanInput}
              onChange={(e) => setQrScanInput(e.target.value)}
              placeholder="afsq1...."
            />
          </div>
          <div className="field-group">
            <label htmlFor="batch-renew-until">New Valid Until</label>
            <input
              id="batch-renew-until"
              className="input"
              type="date"
              value={batchNewValidUntil}
              onChange={(e) => setBatchNewValidUntil(e.target.value)}
            />
          </div>
        </div>
        <div className="row-actions" style={{ marginTop: "0.75rem" }}>
          <button
            type="button"
            className="btn btn-secondary"
            onClick={() => void handleResolveAndQueueQr()}
          >
            Resolve &amp; Add QR Token
          </button>
          <button
            type="button"
            className="btn btn-primary"
            disabled={batchTokens.length === 0}
            onClick={() => setPendingAction({ kind: "BATCH_QR_RENEW" })}
          >
            Approve &amp; Batch Renew ({batchTokens.length})
          </button>
        </div>
      </div>

      <BiometricApproverModal
        isOpen={pendingAction !== null}
        actionLabel={
          pendingAction?.kind === "ENROLL"
            ? `Enroll ${fullName || "Identity"}`
            : pendingAction?.kind === "RENEW"
              ? `Renew ${selectedIdentity?.display_pass_code ?? ""}`
              : pendingAction?.kind === "GATE_MATRIX"
                ? `Update Gate Matrix for ${selectedIdentity?.display_pass_code ?? ""}`
                : pendingAction?.kind === "BATCH_QR_RENEW"
                  ? `Batch Renew ${batchTokens.length} Passes`
                  : `Status Change (${selectedIdentity?.display_pass_code ?? ""})`
        }
        expectedAction="PASS_APPROVAL"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometricAction}
        onCancel={() => setPendingAction(null)}
      />
    </div>
  );
}
