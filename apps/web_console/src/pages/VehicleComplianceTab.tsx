import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ApiError, apiRequest } from "../api/client";
import {
  STATION_GATES,
  type AnprGateDecisionResponse,
  type ApproverStampRecord,
  type ComplianceAlertTier,
  type OperatorMeResponse,
  type VehicleCategory,
  type VehicleDetailResponse,
  type VehicleDocKind,
} from "../api/types";
import { ApprovalLineageCard } from "../components/ApprovalLineageCard";
import { BiometricApproverModal } from "../components/BiometricApproverModal";

interface VehicleComplianceTabProps {
  me: OperatorMeResponse;
  token: string;
}

type PendingVehicleAction =
  | { kind: "ENROLL_VEHICLE" }
  | { kind: "RENEW_DOCS" }
  | { kind: "TOGGLE_BLACKLIST" };

function todayIso(): string {
  return new Date().toISOString().slice(0, 10);
}

function addDaysIso(days: number): string {
  const dt = new Date();
  dt.setDate(dt.getDate() + days);
  return dt.toISOString().slice(0, 10);
}

export function VehicleComplianceTab({ me, token }: VehicleComplianceTabProps) {
  const [vehicles, setVehicles] = useState<VehicleDetailResponse[]>([]);
  const [selectedVehicle, setSelectedVehicle] =
    useState<VehicleDetailResponse | null>(null);
  const [searchPlate, setSearchPlate] = useState("");
  const [tierFilter, setTierFilter] = useState<string>("");

  // Enroll Form
  const [ownerId, setOwnerId] = useState("");
  const [plateNumber, setPlateNumber] = useState("");
  const [vehicleCategory, setVehicleCategory] =
    useState<VehicleCategory>("FOUR_WHEELER");
  const [makeModel, setMakeModel] = useState("Maruti Swift");
  const [color, setColor] = useState("White");
  const [rcExpiry, setRcExpiry] = useState(addDaysIso(365));
  const [dlExpiry, setDlExpiry] = useState(addDaysIso(365));
  const [insuranceExpiry, setInsuranceExpiry] = useState(addDaysIso(365));
  const [pucExpiry, setPucExpiry] = useState(addDaysIso(180));
  const [permitFrom, setPermitFrom] = useState(todayIso());
  const [permitUntil, setPermitUntil] = useState(addDaysIso(365));
  const [exemptMilitaryDocs, setExemptMilitaryDocs] = useState<VehicleDocKind[]>(
    []
  );

  // Renew Docs Form
  const [renewInsuranceExpiry, setRenewInsuranceExpiry] = useState("");
  const [renewPucExpiry, setRenewPucExpiry] = useState("");
  const [renewRcExpiry, setRenewRcExpiry] = useState("");
  const [renewDlExpiry, setRenewDlExpiry] = useState("");
  const [renewPermitUntil, setRenewPermitUntil] = useState("");
  const [blacklistReason, setBlacklistReason] = useState(
    "Security compliance hold / Sentry verification"
  );

  // Edge ANPR Scan Simulator
  const [anprPlate, setAnprPlate] = useState("");
  const [anprGateId, setAnprGateId] = useState("G2_MAIN");
  const [anprResult, setAnprResult] =
    useState<AnprGateDecisionResponse | null>(null);

  const [pendingAction, setPendingAction] =
    useState<PendingVehicleAction | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const canRegisterVehicle =
    (me.role === "MASTER_ADMIN" ||
      me.role === "PASS_AUTHORIZER" ||
      me.role === "DATA_FEEDER") &&
    me.effective_capabilities.includes("REGISTER_AND_UPDATE_VEHICLE");

  const canBlacklistVehicle =
    me.role === "MASTER_ADMIN" || me.role === "PASS_AUTHORIZER";

  const canTriggerAnpr =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY";

  const loadVehicles = useCallback(async () => {
    try {
      const list = await apiRequest<VehicleDetailResponse[]>(
        "/api/v1/vehicles",
        {
          token,
          params: {
            plate_number: searchPlate.trim() || undefined,
            alert_tier: (tierFilter as ComplianceAlertTier) || undefined,
            limit: 40,
          },
        }
      );
      setVehicles(list);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Failed to load vehicles"
      );
    }
  }, [searchPlate, tierFilter, token]);

  useEffect(() => {
    void loadVehicles();
  }, [loadVehicles]);

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!pendingAction) {
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);

    if (pendingAction.kind === "ENROLL_VEHICLE") {
      const created = await apiRequest<VehicleDetailResponse>(
        "/api/v1/vehicles",
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            owner_identity_id: ownerId.trim(),
            plate_number: plateNumber.trim(),
            vehicle_category: vehicleCategory,
            make_model: makeModel.trim(),
            color: color.trim(),
            rc_expiry: rcExpiry || null,
            dl_expiry: dlExpiry || null,
            insurance_expiry: insuranceExpiry || null,
            puc_expiry: pucExpiry || null,
            exempt_documents:
              vehicleCategory === "MILITARY_SERVICE_VEHICLE"
                ? exemptMilitaryDocs
                : null,
            permit_valid_from: permitFrom,
            permit_valid_until: permitUntil,
          },
        }
      );
      setStatusMsg(
        `Registered vehicle ${created.plate_number_normalized} (${created.vehicle_pass_code})`
      );
      setSelectedVehicle(created);
      setPlateNumber("");
    } else if (pendingAction.kind === "RENEW_DOCS" && selectedVehicle) {
      const patchBody: Record<string, unknown> = {};
      if (renewRcExpiry) patchBody.rc_expiry = renewRcExpiry;
      if (renewDlExpiry) patchBody.dl_expiry = renewDlExpiry;
      if (renewInsuranceExpiry) patchBody.insurance_expiry = renewInsuranceExpiry;
      if (renewPucExpiry) patchBody.puc_expiry = renewPucExpiry;
      if (renewPermitUntil) patchBody.permit_valid_until = renewPermitUntil;

      const updated = await apiRequest<VehicleDetailResponse>(
        `/api/v1/vehicles/${selectedVehicle.id}/documents`,
        {
          method: "PATCH",
          token,
          approverTicket: ticket,
          body: patchBody,
        }
      );
      setStatusMsg(
        `Renewed certificates for ${updated.plate_number_normalized} (Tier: ${updated.compliance_report.alert_tier})`
      );
      setSelectedVehicle(updated);
    } else if (pendingAction.kind === "TOGGLE_BLACKLIST" && selectedVehicle) {
      const updated = await apiRequest<VehicleDetailResponse>(
        `/api/v1/vehicles/${selectedVehicle.id}/blacklist`,
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            is_blacklisted: !selectedVehicle.is_blacklisted,
            reason: blacklistReason.trim(),
          },
        }
      );
      setStatusMsg(
        `Updated blacklist state for ${updated.plate_number_normalized}: ${updated.status}`
      );
      setSelectedVehicle(updated);
    }

    setPendingAction(null);
    await loadVehicles();
  }

  async function handleEdgeAnprScan(e: FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    try {
      const decision = await apiRequest<AnprGateDecisionResponse>(
        "/api/v1/vehicles/edge/anpr-event",
        {
          method: "POST",
          token,
          body: {
            raw_plate_text: anprPlate.trim(),
            gate_id: anprGateId,
            source_mode: "SENTRY_MANUAL",
          },
        }
      );
      setAnprResult(decision);
      setStatusMsg(decision.led_banner.headline_banner);
      await loadVehicles();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "ANPR evaluation failed");
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1.1rem" }}>
      {statusMsg && <div className="alert-banner alert-success">{statusMsg}</div>}
      {errorMsg && <div className="alert-banner alert-error">{errorMsg}</div>}

      {canRegisterVehicle && (
        <div className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">
                Vehicle Registry (HSRP / BH / Military Broad Arrow ↑)
              </h2>
              <p className="topbar-subtitle">
                Preserves ↑ broad-arrow notation and tracks RC, DL, Insurance, PUC &amp; Station Permit
              </p>
            </div>
          </div>
          <form
            onSubmit={(e) => {
              e.preventDefault();
              setPendingAction({ kind: "ENROLL_VEHICLE" });
            }}
            className="form-grid"
          >
            <div className="field-group">
              <label htmlFor="veh-owner">Owner Identity UUID</label>
              <input
                id="veh-owner"
                className="input mono"
                value={ownerId}
                onChange={(e) => setOwnerId(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-plate">Plate (e.g. TN38BZ4512 / ↑22D123456A)</label>
              <input
                id="veh-plate"
                className="input mono"
                value={plateNumber}
                onChange={(e) => setPlateNumber(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-cat">Vehicle Category</label>
              <select
                id="veh-cat"
                className="select"
                value={vehicleCategory}
                onChange={(e) => {
                  const cat = e.target.value as VehicleCategory;
                  setVehicleCategory(cat);
                  if (cat === "MILITARY_SERVICE_VEHICLE") {
                    setExemptMilitaryDocs(["PUC", "INSURANCE"]);
                  } else {
                    setExemptMilitaryDocs([]);
                  }
                }}
              >
                <option value="FOUR_WHEELER">FOUR_WHEELER</option>
                <option value="TWO_WHEELER">TWO_WHEELER</option>
                <option value="HEAVY_COMMERCIAL">HEAVY_COMMERCIAL</option>
                <option value="SCHOOL_BUS">SCHOOL_BUS</option>
                <option value="MILITARY_SERVICE_VEHICLE">
                  MILITARY_SERVICE_VEHICLE
                </option>
                <option value="EMERGENCY_CONVOY">EMERGENCY_CONVOY</option>
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="veh-make">Make &amp; Model</label>
              <input
                id="veh-make"
                className="input"
                value={makeModel}
                onChange={(e) => setMakeModel(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-color">Color</label>
              <input
                id="veh-color"
                className="input"
                value={color}
                onChange={(e) => setColor(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-rc">RC Expiry</label>
              <input
                id="veh-rc"
                className="input"
                type="date"
                value={rcExpiry}
                onChange={(e) => setRcExpiry(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-dl">DL Expiry</label>
              <input
                id="veh-dl"
                className="input"
                type="date"
                value={dlExpiry}
                onChange={(e) => setDlExpiry(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-ins">Insurance Expiry</label>
              <input
                id="veh-ins"
                className="input"
                type="date"
                value={insuranceExpiry}
                onChange={(e) => setInsuranceExpiry(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-puc">PUC Expiry</label>
              <input
                id="veh-puc"
                className="input"
                type="date"
                value={pucExpiry}
                onChange={(e) => setPucExpiry(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-pfrom">Permit Valid From</label>
              <input
                id="veh-pfrom"
                className="input"
                type="date"
                value={permitFrom}
                onChange={(e) => setPermitFrom(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="veh-puntil">Permit Valid Until</label>
              <input
                id="veh-puntil"
                className="input"
                type="date"
                value={permitUntil}
                onChange={(e) => setPermitUntil(e.target.value)}
                required
              />
            </div>
            <div style={{ display: "flex", alignItems: "flex-end" }}>
              <button type="submit" className="btn btn-primary">
                Approve &amp; Enroll Vehicle
              </button>
            </div>
          </form>
        </div>
      )}

      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Registered Vehicles ({vehicles.length})</h3>
            <div className="row-actions">
              <input
                className="input mono"
                style={{ width: "160px" }}
                placeholder="Search plate"
                value={searchPlate}
                onChange={(e) => setSearchPlate(e.target.value)}
              />
              <select
                className="select"
                style={{ width: "auto" }}
                value={tierFilter}
                onChange={(e) => setTierFilter(e.target.value)}
              >
                <option value="">ALL TIERS</option>
                <option value="GREEN">GREEN</option>
                <option value="YELLOW">YELLOW</option>
                <option value="RED">RED</option>
              </select>
            </div>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Plate / Pass</th>
                  <th>Owner</th>
                  <th>Tier / Status</th>
                  <th>Inspect</th>
                </tr>
              </thead>
              <tbody>
                {vehicles.map((v) => (
                  <tr key={v.id}>
                    <td>
                      <div className="mono" style={{ fontWeight: 800 }}>
                        {v.plate_number_normalized}
                      </div>
                      <div style={{ fontSize: "0.75rem", color: "var(--text-muted)" }}>
                        {v.vehicle_pass_code} · {v.plate_format}
                      </div>
                    </td>
                    <td>
                      {v.owner_rank_or_title ? `${v.owner_rank_or_title} ` : ""}
                      {v.owner_full_name}
                    </td>
                    <td>
                      <span
                        className={`badge ${
                          v.compliance_report.alert_tier === "GREEN"
                            ? "badge-green"
                            : v.compliance_report.alert_tier === "YELLOW"
                              ? "badge-yellow"
                              : "badge-red"
                        }`}
                      >
                        {v.compliance_report.alert_tier} · {v.status}
                      </span>
                    </td>
                    <td>
                      <button
                        type="button"
                        className="btn btn-secondary btn-sm"
                        onClick={() => setSelectedVehicle(v)}
                      >
                        Open
                      </button>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        {/* Detail + 5-Cert Renewal + Blacklist */}
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">
              {selectedVehicle
                ? `${selectedVehicle.plate_number_normalized} (${selectedVehicle.vehicle_pass_code})`
                : "Select a Vehicle"}
            </h3>
            {selectedVehicle && (
              <span
                className={`badge ${
                  selectedVehicle.compliance_report.alert_tier === "GREEN"
                    ? "badge-green"
                    : selectedVehicle.compliance_report.alert_tier === "YELLOW"
                      ? "badge-yellow"
                      : "badge-red"
                }`}
              >
                {selectedVehicle.compliance_report.primary_reason}
              </span>
            )}
          </div>

          {selectedVehicle ? (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.9rem" }}>
              <ApprovalLineageCard lineage={selectedVehicle.approval_lineage} />

              <div className="grid-3">
                {selectedVehicle.compliance_report.certificate_statuses.map(
                  (cert) => (
                    <div
                      key={cert.doc_kind}
                      className={`tv-cert-card ${
                        cert.tier === "GREEN"
                          ? "tier-green"
                          : cert.tier === "YELLOW"
                            ? "tier-yellow"
                            : "tier-red"
                      }`}
                    >
                      <div className="row-actions" style={{ justifyContent: "space-between" }}>
                        <strong>{cert.doc_kind}</strong>
                        <span className="badge badge-neutral">{cert.tier}</span>
                      </div>
                      <div className="mono" style={{ fontSize: "0.8rem" }}>
                        {cert.is_exempt ? "EXEMPT" : cert.expiry_date ?? "MISSING"}
                      </div>
                    </div>
                  )
                )}
              </div>

              {canRegisterVehicle && (
                <div className="card" style={{ background: "var(--bg-elevated)" }}>
                  <div className="card-header" style={{ marginBottom: "0.5rem" }}>
                    <h4 className="card-title">Renew Vehicle Certificates</h4>
                  </div>
                  <div className="form-grid">
                    <div className="field-group">
                      <label>RC Expiry</label>
                      <input
                        type="date"
                        className="input"
                        value={renewRcExpiry}
                        onChange={(e) => setRenewRcExpiry(e.target.value)}
                      />
                    </div>
                    <div className="field-group">
                      <label>DL Expiry</label>
                      <input
                        type="date"
                        className="input"
                        value={renewDlExpiry}
                        onChange={(e) => setRenewDlExpiry(e.target.value)}
                      />
                    </div>
                    <div className="field-group">
                      <label>Insurance Expiry</label>
                      <input
                        type="date"
                        className="input"
                        value={renewInsuranceExpiry}
                        onChange={(e) => setRenewInsuranceExpiry(e.target.value)}
                      />
                    </div>
                    <div className="field-group">
                      <label>PUC Expiry</label>
                      <input
                        type="date"
                        className="input"
                        value={renewPucExpiry}
                        onChange={(e) => setRenewPucExpiry(e.target.value)}
                      />
                    </div>
                    <div className="field-group">
                      <label>Permit Valid Until</label>
                      <input
                        type="date"
                        className="input"
                        value={renewPermitUntil}
                        onChange={(e) => setRenewPermitUntil(e.target.value)}
                      />
                    </div>
                  </div>
                  <div className="row-actions" style={{ marginTop: "0.7rem" }}>
                    <button
                      type="button"
                      className="btn btn-primary btn-sm"
                      onClick={() => setPendingAction({ kind: "RENEW_DOCS" })}
                    >
                      Approve &amp; Renew Certificates
                    </button>
                  </div>
                </div>
              )}

              {canBlacklistVehicle && (
                <div className="row-actions">
                  <input
                    className="input"
                    style={{ flex: 1 }}
                    value={blacklistReason}
                    onChange={(e) => setBlacklistReason(e.target.value)}
                  />
                  <button
                    type="button"
                    className={
                      selectedVehicle.is_blacklisted
                        ? "btn btn-success btn-sm"
                        : "btn btn-danger btn-sm"
                    }
                    onClick={() => setPendingAction({ kind: "TOGGLE_BLACKLIST" })}
                  >
                    {selectedVehicle.is_blacklisted
                      ? "Clear Blacklist & Reinstate"
                      : "Blacklist Vehicle"}
                  </button>
                </div>
              )}
            </div>
          ) : (
            <p style={{ color: "var(--text-muted)" }}>
              Select a vehicle from the registry to inspect its 5 certificates and ApprovalLineage.
            </p>
          )}
        </div>
      </div>

      {canTriggerAnpr && (
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Sentry Manual Plate / Edge ANPR Verification</h3>
          </div>
          <form onSubmit={(e) => void handleEdgeAnprScan(e)} className="row-actions">
            <input
              className="input mono"
              style={{ maxWidth: "240px" }}
              placeholder="Plate (e.g. TN38BZ4512)"
              value={anprPlate}
              onChange={(e) => setAnprPlate(e.target.value)}
              required
            />
            <select
              className="select mono"
              style={{ maxWidth: "190px" }}
              value={anprGateId}
              onChange={(e) => setAnprGateId(e.target.value)}
            >
              {STATION_GATES.map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
            <button type="submit" className="btn btn-primary">
              Evaluate Plate &amp; Broadcast TV Wall
            </button>
          </form>
          {anprResult && (
            <div className="alert-banner alert-info" style={{ marginTop: "0.75rem" }}>
              {anprResult.led_banner.headline_banner} · Decision:{" "}
              <span className="mono">{anprResult.movement_decision}</span>
            </div>
          )}
        </div>
      )}

      <BiometricApproverModal
        isOpen={pendingAction !== null}
        actionLabel={
          pendingAction?.kind === "ENROLL_VEHICLE"
            ? `Enroll Vehicle ${plateNumber}`
            : pendingAction?.kind === "RENEW_DOCS"
              ? `Renew Certificates (${selectedVehicle?.plate_number_normalized ?? ""})`
              : `Blacklist Toggle (${selectedVehicle?.plate_number_normalized ?? ""})`
        }
        expectedAction="PASS_APPROVAL"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setPendingAction(null)}
      />
    </div>
  );
}
