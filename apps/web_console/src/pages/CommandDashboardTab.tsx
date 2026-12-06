import { useCallback, useEffect, useState } from "react";
import {
  ApiError,
  apiRequest,
  apiRequestText,
  formatIstTimestamp,
} from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type CommandLogSearchItem,
  type DailyInOutReportResponse,
  type EnteredNotExitedItem,
  type LivePresenceSummaryResponse,
  type OperatorMeResponse,
  type PunchDecision,
  type WatchdogAlertResponse,
} from "../api/types";
import { AuditIntegrityBadge } from "../components/AuditIntegrityBadge";
import { BiometricApproverModal } from "../components/BiometricApproverModal";

interface CommandDashboardTabProps {
  me: OperatorMeResponse;
  token: string;
  manualCheckoutRequiresTicket: boolean;
  onOpenWall: (gateId: string) => void;
}

export function CommandDashboardTab({
  me,
  token,
  manualCheckoutRequiresTicket,
  onOpenWall,
}: CommandDashboardTabProps) {
  const [summary, setSummary] = useState<LivePresenceSummaryResponse | null>(null);
  const [insideRows, setInsideRows] = useState<EnteredNotExitedItem[]>([]);
  const [alerts, setAlerts] = useState<WatchdogAlertResponse[]>([]);
  const [dailyReport, setDailyReport] = useState<DailyInOutReportResponse | null>(
    null
  );
  const [logItems, setLogItems] = useState<CommandLogSearchItem[]>([]);

  const [excludeResidents, setExcludeResidents] = useState(true);
  const [overstayOnly, setOverstayOnly] = useState(false);
  const [reportDate, setReportDate] = useState<string>("");

  const [searchName, setSearchName] = useState("");
  const [searchGate, setSearchGate] = useState("");
  const [searchUnit, setSearchUnit] = useState("");
  const [searchDecision, setSearchDecision] = useState<string>("");

  const [checkoutTarget, setCheckoutTarget] =
    useState<EnteredNotExitedItem | null>(null);
  const [checkoutGate, setCheckoutGate] = useState<string>("G2_MAIN");
  const [checkoutReason, setCheckoutReason] = useState<string>(
    "Manual workstation checkout verified at sentry gate"
  );
  const [pendingTicketModal, setPendingTicketModal] = useState(false);

  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [loading, setLoading] = useState(false);

  const canWatchdog =
    me.effective_capabilities.includes("RUN_WATCHDOG_AND_ACK_ALERTS") &&
    me.role !== "DATA_FEEDER" &&
    me.role !== "COMMAND_VIEWER";

  const canManualCheckout =
    (me.role === "MASTER_ADMIN" ||
      me.role === "PASS_AUTHORIZER" ||
      me.role === "GATE_SENTRY") &&
    me.effective_capabilities.includes("SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET");

  const canExportReports =
    (me.role === "MASTER_ADMIN" ||
      me.role === "PASS_AUTHORIZER" ||
      me.role === "COMMAND_VIEWER") &&
    me.effective_capabilities.includes("EXPORT_EVACUATION_AND_DAILY_REPORTS");

  const canVerifyAudit =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "COMMAND_VIEWER";

  const loadCommandData = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const [sumResp, insideResp, alertResp, dailyResp, logsResp] =
        await Promise.all([
          apiRequest<LivePresenceSummaryResponse>(
            "/api/v1/command/presence-summary",
            { token }
          ),
          apiRequest<EnteredNotExitedItem[]>(
            "/api/v1/command/entered-not-exited",
            {
              token,
              params: {
                exclude_quarter_residents: excludeResidents,
                overstay_only: overstayOnly,
              },
            }
          ),
          apiRequest<WatchdogAlertResponse[]>(
            "/api/v1/command/watchdog/alerts",
            { token, params: { limit: 50 } }
          ),
          apiRequest<DailyInOutReportResponse>(
            "/api/v1/command/reports/daily-summary",
            {
              token,
              params: reportDate ? { report_date: reportDate } : undefined,
            }
          ),
          apiRequest<CommandLogSearchItem[]>("/api/v1/command/reports/search", {
            token,
            params: {
              name: searchName.trim() || undefined,
              gate_id: searchGate || undefined,
              unit_or_org: searchUnit.trim() || undefined,
              decision: (searchDecision as PunchDecision) || undefined,
              limit: 25,
            },
          }),
        ]);
      setSummary(sumResp);
      setInsideRows(insideResp);
      setAlerts(alertResp);
      setDailyReport(dailyResp);
      setLogItems(logsResp);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Failed to load command telemetry"
      );
    } finally {
      setLoading(false);
    }
  }, [
    excludeResidents,
    overstayOnly,
    reportDate,
    searchDecision,
    searchGate,
    searchName,
    searchUnit,
    token,
  ]);

  useEffect(() => {
    void loadCommandData();
  }, [loadCommandData]);

  async function executeManualCheckout(
    ticket?: string,
    _stamp?: ApproverStampRecord | null
  ) {
    if (!checkoutTarget) {
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const resp = await apiRequest<{
        identifier_code: string;
        resulting_state: string;
      }>("/api/v1/command/manual-checkout", {
        method: "POST",
        token,
        approverTicket: ticket,
        body: {
          subject_kind: checkoutTarget.subject_kind,
          subject_id: checkoutTarget.subject_id,
          gate_id: checkoutGate,
          reason_note: checkoutReason.trim(),
        },
      });
      setStatusMsg(
        `Checked out ${resp.identifier_code} (${resp.resulting_state}) at ${checkoutGate}`
      );
      setCheckoutTarget(null);
      setPendingTicketModal(false);
      await loadCommandData();
    } catch (err) {
      const msg =
        err instanceof ApiError ? err.detail : "Manual checkout failed";
      setErrorMsg(msg);
      throw err;
    }
  }

  async function handleRunSweep() {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const created = await apiRequest<WatchdogAlertResponse[]>(
        "/api/v1/command/watchdog/sweep",
        { method: "POST", token, body: {} }
      );
      setStatusMsg(
        `Watchdog sweep finished: ${created.length} new alert(s) triggered`
      );
      await loadCommandData();
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Watchdog sweep failed"
      );
    }
  }

  async function handleAlertAction(
    alertId: string,
    action: "acknowledge" | "resolve"
  ) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await apiRequest<WatchdogAlertResponse>(
        `/api/v1/command/watchdog/alerts/${alertId}/${action}`,
        {
          method: "POST",
          token,
          body: { resolve: action === "resolve" },
        }
      );
      setStatusMsg(`Watchdog alert ${action}d cleanly`);
      await loadCommandData();
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : `Alert ${action} failed`
      );
    }
  }

  async function handleDownloadEvacuationCsv() {
    setErrorMsg(null);
    try {
      const csvText = await apiRequestText(
        "/api/v1/command/reports/evacuation-roll.csv",
        { token }
      );
      const blob = new Blob([csvText], { type: "text/csv;charset=utf-8;" });
      const url = URL.createObjectURL(blob);
      const link = document.createElement("a");
      link.href = url;
      link.download = "afs_sulur_evacuation_roll.csv";
      document.body.appendChild(link);
      link.click();
      document.body.removeChild(link);
      URL.revokeObjectURL(url);
      setStatusMsg("Evacuation Roll CSV exported locally");
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Evacuation CSV export failed"
      );
    }
  }

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1.1rem" }}>
      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">Station Command &amp; Watchdog Center</h2>
            <p className="topbar-subtitle">
              Real-time base headcounts, Entered-Not-Exited ledger &amp; 55&quot; Smart TV links
            </p>
          </div>
          <div className="row-actions">
            <AuditIntegrityBadge token={token} canVerify={canVerifyAudit} />
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => onOpenWall("G2_MAIN")}
            >
              Launch G2_MAIN TV
            </button>
            <button
              type="button"
              className="btn btn-secondary btn-sm"
              onClick={() => onOpenWall("G5_TECH")}
            >
              Launch G5_TECH TV
            </button>
            {canExportReports && (
              <button
                type="button"
                className="btn btn-success btn-sm"
                onClick={() => void handleDownloadEvacuationCsv()}
              >
                Export Evacuation Roll CSV
              </button>
            )}
            <button
              type="button"
              className="btn btn-primary btn-sm"
              onClick={() => void loadCommandData()}
              disabled={loading}
            >
              {loading ? "Refreshing..." : "Refresh"}
            </button>
          </div>
        </div>

        {statusMsg && <div className="alert-banner alert-success">{statusMsg}</div>}
        {errorMsg && <div className="alert-banner alert-error">{errorMsg}</div>}

        {summary && (
          <div className="grid-4" style={{ marginTop: "0.75rem" }}>
            <div className="stat-card">
              <div className="stat-label">Identities Inside</div>
              <div className="stat-value">{summary.total_identities_inside}</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">Outside Workers Inside</div>
              <div className="stat-value">{summary.outside_workers_inside}</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">Active Visitors Inside</div>
              <div className="stat-value">{summary.active_visitors_inside}</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">Vehicles Inside</div>
              <div className="stat-value">{summary.vehicles_inside}</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">Quarter Residents Inside</div>
              <div className="stat-value">{summary.quarter_residents_inside}</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">Open Watchdog Alerts</div>
              <div className="stat-value">{summary.open_watchdog_alerts}</div>
            </div>
            <div className="stat-card">
              <div className="stat-label">Critical Alerts</div>
              <div
                className="stat-value"
                style={{
                  color:
                    summary.critical_watchdog_alerts > 0
                      ? "var(--tier-red-bright)"
                      : "var(--tier-green-bright)",
                }}
              >
                {summary.critical_watchdog_alerts}
              </div>
            </div>
          </div>
        )}
      </div>

      {/* Entered But Not Exited */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">Entered But Not Exited ({insideRows.length})</h3>
          <div className="row-actions">
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={excludeResidents}
                onChange={(e) => setExcludeResidents(e.target.checked)}
              />
              Exclude Quarter Residents
            </label>
            <label className="row-actions" style={{ fontSize: "0.82rem" }}>
              <input
                type="checkbox"
                checked={overstayOnly}
                onChange={(e) => setOverstayOnly(e.target.checked)}
              />
              Overstay Only
            </label>
          </div>
        </div>

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Kind</th>
                <th>Pass / Plate</th>
                <th>Name</th>
                <th>Category / Zone</th>
                <th>Unit / Host</th>
                <th>Gate</th>
                <th>Duration</th>
                <th>Approved By</th>
                <th>Action</th>
              </tr>
            </thead>
            <tbody>
              {insideRows.length === 0 ? (
                <tr>
                  <td colSpan={9} style={{ color: "var(--text-muted)" }}>
                    No matching subjects currently awaiting exit.
                  </td>
                </tr>
              ) : (
                insideRows.map((row) => (
                  <tr key={`${row.subject_kind}-${row.subject_id}`}>
                    <td>
                      <span className="badge badge-neutral">{row.subject_kind}</span>
                    </td>
                    <td className="mono">{row.identifier_code}</td>
                    <td>{row.display_name}</td>
                    <td>{row.category_or_zone}</td>
                    <td>{row.unit_or_host ?? "—"}</td>
                    <td className="mono">{row.gate_id}</td>
                    <td>
                      <span
                        className={
                          row.is_overstay ? "badge badge-red" : "badge badge-green"
                        }
                      >
                        {row.duration_inside_minutes}m
                        {row.is_overstay ? " OVERSTAY" : ""}
                      </span>
                    </td>
                    <td>{row.approved_by_summary}</td>
                    <td>
                      {canManualCheckout ? (
                        <button
                          type="button"
                          className="btn btn-warning btn-sm"
                          onClick={() => {
                            setCheckoutTarget(row);
                            setCheckoutGate(row.gate_id || "G2_MAIN");
                          }}
                        >
                          Manual Checkout
                        </button>
                      ) : (
                        <span className="badge badge-neutral">View Only</span>
                      )}
                    </td>
                  </tr>
                ))
              )}
            </tbody>
          </table>
        </div>

        {checkoutTarget && (
          <div
            className="card"
            style={{ marginTop: "0.9rem", borderColor: "var(--tier-yellow-bright)" }}
          >
            <div className="card-header">
              <h4 className="card-title">
                Manual Workstation Checkout: {checkoutTarget.identifier_code} (
                {checkoutTarget.display_name})
              </h4>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setCheckoutTarget(null)}
              >
                Close
              </button>
            </div>
            <div className="form-grid">
              <div className="field-group">
                <label htmlFor="manual-checkout-gate">Exit Gate</label>
                <select
                  id="manual-checkout-gate"
                  className="select mono"
                  value={checkoutGate}
                  onChange={(e) => setCheckoutGate(e.target.value)}
                >
                  {STATION_GATES.map((g) => (
                    <option key={g} value={g}>
                      {g}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label htmlFor="manual-checkout-reason">Audit Reason (DPDP-Safe)</label>
                <input
                  id="manual-checkout-reason"
                  className="input"
                  value={checkoutReason}
                  onChange={(e) => setCheckoutReason(e.target.value)}
                />
              </div>
            </div>
            <div className="row-actions" style={{ marginTop: "0.75rem" }}>
              <button
                type="button"
                className="btn btn-warning"
                onClick={() => {
                  if (manualCheckoutRequiresTicket) {
                    setPendingTicketModal(true);
                  } else {
                    void executeManualCheckout();
                  }
                }}
              >
                {manualCheckoutRequiresTicket
                  ? "Authorize with Biometric Stamp & Checkout"
                  : "Confirm Manual Checkout"}
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Watchdog Alerts & Sweeps */}
      <div className="grid-2">
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Overstay &amp; Late-Exit Watchdog Alerts</h3>
            {canWatchdog && (
              <button
                type="button"
                className="btn btn-danger btn-sm"
                onClick={() => void handleRunSweep()}
              >
                Run Overstay Sweep
              </button>
            )}
          </div>
          <div className="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Subject</th>
                  <th>Alert</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                {alerts.length === 0 ? (
                  <tr>
                    <td colSpan={4} style={{ color: "var(--text-muted)" }}>
                      No watchdog alerts recorded.
                    </td>
                  </tr>
                ) : (
                  alerts.map((al) => (
                    <tr key={al.id}>
                      <td>
                        <div className="mono">{al.subject_code}</div>
                        <div style={{ fontSize: "0.78rem", color: "var(--text-muted)" }}>
                          {al.subject_display_name} · {al.gate_id}
                        </div>
                      </td>
                      <td>
                        <span
                          className={
                            al.severity === "CRITICAL"
                              ? "badge badge-red"
                              : "badge badge-yellow"
                          }
                        >
                          {al.alert_kind}
                        </span>
                        <div style={{ fontSize: "0.78rem", marginTop: "0.2rem" }}>
                          {al.detail_message}
                        </div>
                      </td>
                      <td>
                        <span className="badge badge-neutral">{al.status}</span>
                      </td>
                      <td>
                        {canWatchdog && al.status !== "RESOLVED" ? (
                          <div className="row-actions">
                            {al.status === "OPEN" && (
                              <button
                                type="button"
                                className="btn btn-secondary btn-sm"
                                onClick={() =>
                                  void handleAlertAction(al.id, "acknowledge")
                                }
                              >
                                Ack
                              </button>
                            )}
                            <button
                              type="button"
                              className="btn btn-success btn-sm"
                              onClick={() =>
                                void handleAlertAction(al.id, "resolve")
                              }
                            >
                              Resolve
                            </button>
                          </div>
                        ) : (
                          "—"
                        )}
                      </td>
                    </tr>
                  ))
                )}
              </tbody>
            </table>
          </div>
        </div>

        {/* Daily IST Summary */}
        <div className="card">
          <div className="card-header">
            <h3 className="card-title">Daily IST Attendance Summary</h3>
            <input
              type="date"
              className="input"
              style={{ width: "auto" }}
              value={reportDate}
              onChange={(e) => setReportDate(e.target.value)}
            />
          </div>
          {dailyReport && (
            <>
              <div className="grid-4" style={{ marginBottom: "0.85rem" }}>
                <div className="stat-card">
                  <div className="stat-label">IN</div>
                  <div className="stat-value">{dailyReport.total_accepted_in}</div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">OUT</div>
                  <div className="stat-value">{dailyReport.total_accepted_out}</div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">60s Dup</div>
                  <div className="stat-value">
                    {dailyReport.total_duplicate_ignored}
                  </div>
                </div>
                <div className="stat-card">
                  <div className="stat-label">Denied</div>
                  <div className="stat-value">{dailyReport.total_denied}</div>
                </div>
              </div>
              <div className="table-wrap">
                <table>
                  <thead>
                    <tr>
                      <th>Unit / Org</th>
                      <th>IN</th>
                      <th>OUT</th>
                      <th>Denied</th>
                      <th>Inside</th>
                    </tr>
                  </thead>
                  <tbody>
                    {dailyReport.unit_breakdown.map((u) => (
                      <tr key={u.unit_or_org}>
                        <td>{u.unit_or_org}</td>
                        <td className="mono">{u.accepted_in_count}</td>
                        <td className="mono">{u.accepted_out_count}</td>
                        <td className="mono">{u.denied_count}</td>
                        <td className="mono">{u.currently_inside_count}</td>
                      </tr>
                    ))}
                  </tbody>
                </table>
              </div>
            </>
          )}
        </div>
      </div>

      {/* Multi-Parameter Gate Log Search */}
      <div className="card">
        <div className="card-header">
          <h3 className="card-title">Gate Transaction Log Search</h3>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void loadCommandData()}
          >
            Search Logs
          </button>
        </div>
        <div className="form-grid" style={{ marginBottom: "0.85rem" }}>
          <div className="field-group">
            <label htmlFor="log-search-name">Name / Pass</label>
            <input
              id="log-search-name"
              className="input"
              value={searchName}
              onChange={(e) => setSearchName(e.target.value)}
              placeholder="Search name"
            />
          </div>
          <div className="field-group">
            <label htmlFor="log-search-gate">Gate</label>
            <select
              id="log-search-gate"
              className="select"
              value={searchGate}
              onChange={(e) => setSearchGate(e.target.value)}
            >
              <option value="">ALL GATES</option>
              {STATION_GATES.map((g) => (
                <option key={g} value={g}>
                  {g}
                </option>
              ))}
            </select>
          </div>
          <div className="field-group">
            <label htmlFor="log-search-unit">Unit / Org</label>
            <input
              id="log-search-unit"
              className="input"
              value={searchUnit}
              onChange={(e) => setSearchUnit(e.target.value)}
              placeholder="e.g. 43 WING"
            />
          </div>
          <div className="field-group">
            <label htmlFor="log-search-decision">Decision</label>
            <select
              id="log-search-decision"
              className="select"
              value={searchDecision}
              onChange={(e) => setSearchDecision(e.target.value)}
            >
              <option value="">ALL</option>
              <option value="ACCEPTED_IN">ACCEPTED_IN</option>
              <option value="ACCEPTED_OUT">ACCEPTED_OUT</option>
              <option value="DUPLICATE_IGNORED">DUPLICATE_IGNORED</option>
              <option value="DENIED_TIME_WINDOW">DENIED_TIME_WINDOW</option>
              <option value="DENIED_GATE_UNAUTHORIZED">
                DENIED_GATE_UNAUTHORIZED
              </option>
              <option value="DENIED_EXPIRED">DENIED_EXPIRED</option>
              <option value="DENIED_SUSPENDED">DENIED_SUSPENDED</option>
            </select>
          </div>
        </div>

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Time (IST)</th>
                <th>Pass / Name</th>
                <th>Gate / FRT</th>
                <th>Decision</th>
                <th>Method</th>
              </tr>
            </thead>
            <tbody>
              {logItems.map((item) => (
                <tr key={item.id}>
                  <td className="mono">{formatIstTimestamp(item.event_time)}</td>
                  <td>
                    <strong className="mono">
                      {item.service_no_snapshot ?? item.device_pin}
                    </strong>{" "}
                    {item.full_name_snapshot ?? ""}
                  </td>
                  <td>
                    {item.gate_id} · {item.device_display_name}
                  </td>
                  <td>
                    <span className="badge badge-neutral">{item.decision}</span>
                  </td>
                  <td>{item.verify_method}</td>
                </tr>
              ))}
            </tbody>
          </table>
        </div>
      </div>

      <BiometricApproverModal
        isOpen={pendingTicketModal}
        actionLabel={`Manual Checkout: ${checkoutTarget?.identifier_code ?? ""}`}
        expectedAction="PASS_APPROVAL"
        operatorRole={me.role}
        token={token}
        onConfirm={executeManualCheckout}
        onCancel={() => setPendingTicketModal(false)}
      />
    </div>
  );
}
