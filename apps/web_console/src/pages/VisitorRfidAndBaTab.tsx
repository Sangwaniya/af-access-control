import { useCallback, useEffect, useState, type FormEvent } from "react";
import { ApiError, apiRequest } from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type BreathalyzerCheckResponse,
  type BreathalyzerResult,
  type OperatorMeResponse,
  type ParsedOfflineVisitorDemographics,
  type PresenceState,
  type RfidCardResponse,
  type RfidPoolSeedResponse,
  type SecurityZone,
  type SentryCooldownOverrideResponse,
  type StationPolicyPayload,
  type VisitorPassResponse,
} from "../api/types";
import { ApprovalLineageCard } from "../components/ApprovalLineageCard";
import { BiometricApproverModal } from "../components/BiometricApproverModal";

interface VisitorRfidAndBaTabProps {
  me: OperatorMeResponse;
  token: string;
  activePolicy: StationPolicyPayload | null;
}

type PendingModal = "ISSUE_VISITOR" | "SENTRY_OVERRIDE" | null;

export function VisitorRfidAndBaTab({
  me,
  token,
  activePolicy,
}: VisitorRfidAndBaTabProps) {
  const [passes, setPasses] = useState<VisitorPassResponse[]>([]);
  const [selectedPass, setSelectedPass] = useState<VisitorPassResponse | null>(
    null
  );
  const [availableCards, setAvailableCards] = useState<RfidCardResponse[]>([]);

  // Offline QR Parser
  const [rawQrPayload, setRawQrPayload] = useState("");
  const [parsedQr, setParsedQr] =
    useState<ParsedOfflineVisitorDemographics | null>(null);

  // Visitor Issue Form
  const [visitorName, setVisitorName] = useState("");
  const [visitorLocality, setVisitorLocality] = useState("");
  const [assignedZone, setAssignedZone] =
    useState<SecurityZone>("DOMESTIC_GREEN");
  const [subzones, setSubzones] = useState<string[]>([]);
  const [hostId, setHostId] = useState("");
  const [hostQuarterOrUnit, setHostQuarterOrUnit] = useState("QTR-P1");
  const [escortId, setEscortId] = useState("");
  const [rfidCardNo, setRfidCardNo] = useState<string>("");
  const [purpose, setPurpose] = useState("Official station duty visit");
  const [gateId, setGateId] = useState("G1_PASS");

  // BA Check Form
  const [baGateId, setBaGateId] = useState("G2_MAIN");
  const [analyzerSerial, setAnalyzerSerial] = useState("BA-SULUR-01");
  const [baSubjectIdentityId, setBaSubjectIdentityId] = useState("");
  const [baSubjectVisitorId, setBaSubjectVisitorId] = useState("");
  const [bacReading, setBacReading] = useState("0.0");
  const [baResult, setBaResult] =
    useState<BreathalyzerResult>("PASS_ZERO_BAC");
  const [baNotes, setBaNotes] = useState("");

  // Sentry Cooldown Override Form
  const [overrideIdentityId, setOverrideIdentityId] = useState("");
  const [overrideDeviceSerial, setOverrideDeviceSerial] =
    useState("ESSL-SULUR-003");
  const [overrideDirection, setOverrideDirection] =
    useState<PresenceState>("OUTSIDE");
  const [overrideReason, setOverrideReason] = useState(
    "Verified dual sentry visual clearance"
  );

  const [pendingModal, setPendingModal] = useState<PendingModal>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const canIssueVisitor =
    (me.role === "MASTER_ADMIN" ||
      me.role === "PASS_AUTHORIZER" ||
      me.role === "DATA_FEEDER") &&
    me.effective_capabilities.includes("ISSUE_VISITOR_PASS");

  const canSentryActions =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY";

  const escortRequired = (
    activePolicy?.visitor_escort_zones ?? ["TECHNICAL_RED"]
  ).includes(assignedZone);

  const loadVisitorData = useCallback(async () => {
    try {
      const [passList, cards] = await Promise.all([
        apiRequest<VisitorPassResponse[]>("/api/v1/visitors/passes", {
          token,
          params: { limit: 40 },
        }),
        apiRequest<RfidCardResponse[]>("/api/v1/visitors/rfid-cards", {
          token,
          params: { status: "AVAILABLE" },
        }),
      ]);
      setPasses(passList);
      setAvailableCards(cards);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Failed to load visitor pool"
      );
    }
  }, [token]);

  useEffect(() => {
    void loadVisitorData();
  }, [loadVisitorData]);

  async function handleParseOfflineQr() {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const parsed = await apiRequest<ParsedOfflineVisitorDemographics>(
        "/api/v1/visitors/parse-offline-qr",
        {
          method: "POST",
          token,
          body: { raw_qr_payload: rawQrPayload.trim() },
        }
      );
      setParsedQr(parsed);
      setVisitorName(parsed.full_name);
      setVisitorLocality(parsed.locality_city_state ?? "");
      setStatusMsg(
        `Offline QR parsed in RAM: ${parsed.full_name} (${parsed.id_redaction_marker})`
      );
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Offline QR parsing failed"
      );
    }
  }

  async function handleSeedRfidPool() {
    setErrorMsg(null);
    try {
      const res = await apiRequest<RfidPoolSeedResponse>(
        "/api/v1/visitors/rfid-cards/seed",
        { method: "POST", token }
      );
      setStatusMsg(
        `RFID Pool synced: ${res.total_cards} total (${res.newly_seeded_count} newly seeded)`
      );
      await loadVisitorData();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "RFID seed failed");
    }
  }

  async function handleCheckoutPass(passId: string) {
    setErrorMsg(null);
    try {
      const closed = await apiRequest<VisitorPassResponse>(
        `/api/v1/visitors/passes/${passId}/checkout`,
        {
          method: "POST",
          token,
          body: { checked_out_gate_id: gateId },
        }
      );
      setStatusMsg(
        `Checked out ${closed.pass_number} · RFID ${closed.rfid_card_label ?? "none"} returned`
      );
      setSelectedPass(closed);
      await loadVisitorData();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Checkout failed");
    }
  }

  async function handleRecordBaCheck(e: FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await apiRequest<BreathalyzerCheckResponse>(
        "/api/v1/visitors/ba-checks",
        {
          method: "POST",
          token,
          body: {
            gate_id: baGateId,
            analyzer_serial_no: analyzerSerial.trim(),
            subject_identity_id: baSubjectIdentityId.trim() || null,
            subject_visitor_pass_id: baSubjectVisitorId.trim() || null,
            bac_mg_per_100ml: Number(bacReading),
            result: baResult,
            notes: baNotes.trim() || null,
          },
        }
      );
      setStatusMsg(
        res.auto_suspended_access
          ? `BA CHECK FAILED (${res.result}) — Subject automatically suspended (${res.subject_new_status})`
          : `BA Check PASSED (${res.bac_mg_per_100ml} mg/100ml)`
      );
      await loadVisitorData();
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "BA Check submission failed"
      );
    }
  }

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (pendingModal === "ISSUE_VISITOR") {
      const created = await apiRequest<VisitorPassResponse>(
        "/api/v1/visitors/passes",
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            offline_qr_payload: rawQrPayload.trim() || null,
            visitor_full_name: visitorName.trim() || null,
            locality_summary: visitorLocality.trim() || null,
            assigned_zone: assignedZone,
            granular_subzones: subzones,
            host_identity_id: hostId.trim(),
            host_quarter_or_unit: hostQuarterOrUnit.trim(),
            escort_identity_id: escortId.trim() || null,
            rfid_card_number: rfidCardNo ? Number(rfidCardNo) : null,
            purpose_of_visit: purpose.trim(),
            checked_in_gate_id: gateId,
          },
        }
      );
      setStatusMsg(
        `Issued visitor pass ${created.pass_number} (${created.id_redaction_status})`
      );
      setSelectedPass(created);
    } else if (pendingModal === "SENTRY_OVERRIDE") {
      const ov = await apiRequest<SentryCooldownOverrideResponse>(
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
        `Cooldown Override executed for ${ov.display_pass_code} -> ${ov.resulting_presence}`
      );
    }
    setPendingModal(null);
    await loadVisitorData();
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1.1rem" }}>
      {statusMsg && <div className="alert-banner alert-success">{statusMsg}</div>}
      {errorMsg && <div className="alert-banner alert-error">{errorMsg}</div>}

      {/* Offline QR & Issue Pass */}
      {canIssueVisitor && (
        <div className="card">
          <div className="card-header">
            <div>
              <h2 className="card-title">
                Visitor Pass Gate &amp; 001–200 Serialized RFID Pool
              </h2>
              <p className="topbar-subtitle">
                DPDP-23 RAM-only QR parsing — raw national ID digits are never persisted or echoed
              </p>
            </div>
            {me.role === "MASTER_ADMIN" && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => void handleSeedRfidPool()}
              >
                Seed 200 RFID Pool ({availableCards.length} available)
              </button>
            )}
          </div>

          <div className="card" style={{ background: "var(--bg-elevated)", marginBottom: "0.9rem" }}>
            <div className="card-header" style={{ marginBottom: "0.45rem" }}>
              <h4 className="card-title">Offline 2D QR Scanner (RAM-Only Redaction)</h4>
              {parsedQr && (
                <span className="badge badge-green">
                  {parsedQr.id_redaction_marker}
                </span>
              )}
            </div>
            <div className="row-actions">
              <input
                className="input mono"
                style={{ flex: 1, minWidth: "240px" }}
                placeholder="Paste offline QR scanner payload (JSON / XML / numeric)"
                value={rawQrPayload}
                onChange={(e) => setRawQrPayload(e.target.value)}
              />
              <button
                type="button"
                className="btn btn-secondary"
                onClick={() => void handleParseOfflineQr()}
              >
                Parse Offline QR
              </button>
            </div>
            {parsedQr && (
              <div style={{ marginTop: "0.5rem", fontSize: "0.84rem" }}>
                Parsed: <strong>{parsedQr.full_name}</strong> · YOB:{" "}
                {parsedQr.year_of_birth ?? "—"} · Locality:{" "}
                {parsedQr.locality_city_state ?? "—"}
              </div>
            )}
          </div>

          <form
            onSubmit={(e) => {
              e.preventDefault();
              setPendingModal("ISSUE_VISITOR");
            }}
            className="form-grid"
          >
            <div className="field-group">
              <label htmlFor="vis-name">Visitor Full Name</label>
              <input
                id="vis-name"
                className="input"
                value={visitorName}
                onChange={(e) => setVisitorName(e.target.value)}
                required={!rawQrPayload.trim()}
              />
            </div>
            <div className="field-group">
              <label htmlFor="vis-locality">City / Locality</label>
              <input
                id="vis-locality"
                className="input"
                value={visitorLocality}
                onChange={(e) => setVisitorLocality(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="vis-zone">Assigned Security Zone</label>
              <select
                id="vis-zone"
                className="select"
                value={assignedZone}
                onChange={(e) => setAssignedZone(e.target.value as SecurityZone)}
              >
                <option value="DOMESTIC_GREEN">DOMESTIC_GREEN</option>
                <option value="SCHOOL_AMBER">SCHOOL_AMBER</option>
                <option value="TECHNICAL_RED">TECHNICAL_RED</option>
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="vis-host">Host Identity UUID</label>
              <input
                id="vis-host"
                className="input mono"
                value={hostId}
                onChange={(e) => setHostId(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="vis-qtr">Host Quarter / Unit</label>
              <input
                id="vis-qtr"
                className="input"
                value={hostQuarterOrUnit}
                onChange={(e) => setHostQuarterOrUnit(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="vis-escort">
                Escort Identity UUID{escortRequired ? " (MANDATORY)" : " (Optional)"}
              </label>
              <input
                id="vis-escort"
                className="input mono"
                value={escortId}
                onChange={(e) => setEscortId(e.target.value)}
                required={escortRequired}
              />
            </div>
            <div className="field-group">
              <label htmlFor="vis-rfid">001–200 Physical RFID Card</label>
              <select
                id="vis-rfid"
                className="select mono"
                value={rfidCardNo}
                onChange={(e) => setRfidCardNo(e.target.value)}
              >
                <option value="">No RFID Card</option>
                {availableCards.map((c) => (
                  <option key={c.card_number} value={c.card_number}>
                    {c.card_label} ({c.color_batch} · {c.allowed_zone})
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="vis-purpose">Purpose</label>
              <input
                id="vis-purpose"
                className="input"
                value={purpose}
                onChange={(e) => setPurpose(e.target.value)}
                required
              />
            </div>
            <div className="field-group">
              <label htmlFor="vis-gate">Check-In Gate</label>
              <select
                id="vis-gate"
                className="select mono"
                value={gateId}
                onChange={(e) => setGateId(e.target.value)}
              >
                {STATION_GATES.map((g) => (
                  <option key={g} value={g}>
                    {g}
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label>Subzones (COE / COM / V2M / HT)</label>
              <div className="row-actions">
                {(["COE", "COM", "V2M", "HT"] as const).map((sz) => (
                  <label key={sz} className="row-actions" style={{ fontSize: "0.78rem" }}>
                    <input
                      type="checkbox"
                      checked={subzones.includes(sz)}
                      onChange={(e) =>
                        setSubzones((prev) =>
                          e.target.checked
                            ? [...prev, sz]
                            : prev.filter((item) => item !== sz)
                        )
                      }
                    />
                    {sz}
                  </label>
                ))}
              </div>
            </div>
            <div style={{ display: "flex", alignItems: "flex-end" }}>
              <button type="submit" className="btn btn-primary">
                Approve Biometrically &amp; Issue Pass
              </button>
            </div>
          </form>
        </div>
      )}

      {/* Active Visitor Passes + Printable Preview */}
      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Visitor Passes ({passes.length})</h3>
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Pass #</th>
                  <th>Visitor</th>
                  <th>Zone / RFID</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {passes.map((vp) => (
                  <tr key={vp.id}>
                    <td className="mono">{vp.pass_number}</td>
                    <td>
                      <div>
                        <strong>{vp.visitor_full_name}</strong>
                      </div>
                      <span className="badge badge-green">
                        {vp.id_redaction_status}
                      </span>
                    </td>
                    <td>
                      <div>{vp.assigned_zone}</div>
                      <div className="mono" style={{ fontSize: "0.76rem" }}>
                        {vp.rfid_card_label ?? "NO RFID"}
                      </div>
                    </td>
                    <td>
                      <span className="badge badge-sky">{vp.status}</span>
                    </td>
                    <td>
                      <div className="row-actions">
                        <button
                          type="button"
                          className="btn btn-secondary btn-sm"
                          onClick={() => setSelectedPass(vp)}
                        >
                          Inspect
                        </button>
                        {(vp.status === "CHECKED_IN_ACTIVE" ||
                          vp.status === "OVERSTAY_ALERT") &&
                          (canIssueVisitor || canSentryActions) && (
                            <button
                              type="button"
                              className="btn btn-warning btn-sm"
                              onClick={() => void handleCheckoutPass(vp.id)}
                            >
                              Checkout
                            </button>
                          )}
                      </div>
                    </td>
                  </tr>
                ))}
              </tbody>
            </table>
          </div>
        </div>

        <div className="card">
          <div className="card-header">
            <h3 className="card-title">
              Visitor Pass Preview &amp; ApprovalLineage
            </h3>
            {selectedPass && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => window.print()}
              >
                Print Slip
              </button>
            )}
          </div>
          {selectedPass ? (
            <div style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}>
              <ApprovalLineageCard lineage={selectedPass.approval_lineage} />
              <div className="printable-slip">
                <div
                  style={{
                    display: "flex",
                    justifyContent: "space-between",
                    fontWeight: 800,
                    marginBottom: "0.4rem",
                  }}
                >
                  <span>AFS SULUR VISITOR PASS</span>
                  <span className="mono">
                    {selectedPass.printable_pass_summary.pass_number}
                  </span>
                </div>
                <div>
                  Visitor:{" "}
                  <strong>
                    {selectedPass.printable_pass_summary.visitor_full_name}
                  </strong>
                </div>
                <div>
                  Zone: {selectedPass.printable_pass_summary.assigned_zone}{" "}
                  {selectedPass.printable_pass_summary.granular_subzones.join(", ")}
                </div>
                <div>
                  Host: {selectedPass.printable_pass_summary.host_summary}
                </div>
                {selectedPass.printable_pass_summary.escort_summary && (
                  <div>
                    Escort: {selectedPass.printable_pass_summary.escort_summary}
                  </div>
                )}
                <div>
                  RFID Card:{" "}
                  {selectedPass.printable_pass_summary.rfid_card_label ?? "None"}
                </div>
                <div>
                  Valid: {selectedPass.printable_pass_summary.valid_from_ist} →{" "}
                  {selectedPass.printable_pass_summary.valid_until_ist}
                </div>
                <div>
                  Privacy:{" "}
                  <strong>
                    {selectedPass.printable_pass_summary.id_redaction_status}
                  </strong>{" "}
                  · Approved By: {selectedPass.printable_pass_summary.approved_by}
                </div>
              </div>
            </div>
          ) : (
            <p style={{ color: "var(--text-muted)" }}>
              Select any visitor pass to inspect its ApprovalLineage and printable slip.
            </p>
          )}
        </div>
      </div>

      {/* Sentry BA Check & Cooldown Override */}
      {canSentryActions && (
        <div className="grid-2">
          <div className="card">
            <div className="card-header">
              <h3 className="card-title">Sentry Breathalyzer (BA Check)</h3>
              <span className="badge badge-red">Auto-Suspends on Positive/Refusal</span>
            </div>
            <form
              onSubmit={(e) => void handleRecordBaCheck(e)}
              className="form-grid"
            >
              <div className="field-group">
                <label htmlFor="ba-gate">Gate</label>
                <select
                  id="ba-gate"
                  className="select mono"
                  value={baGateId}
                  onChange={(e) => setBaGateId(e.target.value)}
                >
                  {STATION_GATES.map((g) => (
                    <option key={g} value={g}>
                      {g}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="ba-analyzer">Analyzer Serial</label>
                <input
                  id="ba-analyzer"
                  className="input mono"
                  value={analyzerSerial}
                  onChange={(e) => setAnalyzerSerial(e.target.value)}
                  required
                />
              </div>
              <div className="field-group">
                <label htmlFor="ba-id-uuid">Subject Identity UUID</label>
                <input
                  id="ba-id-uuid"
                  className="input mono"
                  value={baSubjectIdentityId}
                  onChange={(e) => setBaSubjectIdentityId(e.target.value)}
                  placeholder="Optional if visitor pass UUID set"
                />
              </div>
              <div className="field-group">
                <label htmlFor="ba-vis-uuid">Or Visitor Pass UUID</label>
                <input
                  id="ba-vis-uuid"
                  className="input mono"
                  value={baSubjectVisitorId}
                  onChange={(e) => setBaSubjectVisitorId(e.target.value)}
                />
              </div>
              <div className="field-group">
                <label htmlFor="ba-bac">BAC (mg / 100ml)</label>
                <input
                  id="ba-bac"
                  className="input mono"
                  type="number"
                  step="0.1"
                  value={bacReading}
                  onChange={(e) => setBacReading(e.target.value)}
                  required
                />
              </div>
              <div className="field-group">
                <label htmlFor="ba-res">Result</label>
                <select
                  id="ba-res"
                  className="select"
                  value={baResult}
                  onChange={(e) =>
                    setBaResult(e.target.value as BreathalyzerResult)
                  }
                >
                  <option value="PASS_ZERO_BAC">PASS_ZERO_BAC</option>
                  <option value="FAIL_POSITIVE_BAC">FAIL_POSITIVE_BAC</option>
                  <option value="REFUSED_TEST">REFUSED_TEST</option>
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="ba-notes">Sentry Notes</label>
                <input
                  id="ba-notes"
                  className="input"
                  value={baNotes}
                  onChange={(e) => setBaNotes(e.target.value)}
                />
              </div>
              <div style={{ display: "flex", alignItems: "flex-end" }}>
                <button type="submit" className="btn btn-danger">
                  Record Breathalyzer Check
                </button>
              </div>
            </form>
          </div>

          <div className="card">
            <div className="card-header">
              <h3 className="card-title">Sentry 60s Cooldown Override</h3>
            </div>
            <form
              onSubmit={(e) => {
                e.preventDefault();
                setPendingModal("SENTRY_OVERRIDE");
              }}
              className="form-grid"
            >
              <div className="field-group">
                <label htmlFor="ov-id">Identity UUID</label>
                <input
                  id="ov-id"
                  className="input mono"
                  value={overrideIdentityId}
                  onChange={(e) => setOverrideIdentityId(e.target.value)}
                  required
                />
              </div>
              <div className="field-group">
                <label htmlFor="ov-dev">Gate Terminal Serial</label>
                <input
                  id="ov-dev"
                  className="input mono"
                  value={overrideDeviceSerial}
                  onChange={(e) => setOverrideDeviceSerial(e.target.value)}
                  required
                />
              </div>
              <div className="field-group">
                <label htmlFor="ov-dir">Forced Direction</label>
                <select
                  id="ov-dir"
                  className="select"
                  value={overrideDirection}
                  onChange={(e) =>
                    setOverrideDirection(e.target.value as PresenceState)
                  }
                >
                  <option value="OUTSIDE">OUTSIDE</option>
                  <option value="INSIDE">INSIDE</option>
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="ov-reason">Audit Reason</label>
                <input
                  id="ov-reason"
                  className="input"
                  value={overrideReason}
                  onChange={(e) => setOverrideReason(e.target.value)}
                  required
                />
              </div>
              <div style={{ display: "flex", alignItems: "flex-end" }}>
                <button type="submit" className="btn btn-warning">
                  Override 60s Cooldown (Biometric)
                </button>
              </div>
            </form>
          </div>
        </div>
      )}

      <BiometricApproverModal
        isOpen={pendingModal !== null}
        actionLabel={
          pendingModal === "ISSUE_VISITOR"
            ? `Issue Visitor Pass (${assignedZone})`
            : "Sentry 60s Cooldown Override"
        }
        expectedAction="PASS_APPROVAL"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setPendingModal(null)}
      />
    </div>
  );
}
