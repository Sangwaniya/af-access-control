import React from "react";
import { AlertTriangle, CheckCircle2, Clock, HelpCircle, ShieldAlert, XCircle } from "lucide-react";
import { LookupResult, Verdict } from "../api/registrySchema";
import { humanLabel } from "../i18n/labels";
import { DetailLevel } from "../state/uiStore";
import {
  DocDisplayStatus,
  formatDateHuman,
  formatTimeLeft,
  getDocumentDisplayStatus,
  sortDocumentsByUrgency,
} from "../utils/dateFormat";

interface VehicleRecordProps {
  record: LookupResult;
  detailLevel: DetailLevel;
  expiringSoonDays?: number;
  compact?: boolean;
  barrierAction?: string;
  gateLabel?: string;
}

function verdictWord(v: Verdict): string {
  switch (v) {
    case "ALLOWED":
      return "ALLOWED";
    case "DENIED":
      return "DENIED";
    case "REVIEW":
      return "NEEDS REVIEW";
    case "UNKNOWN":
      return "UNKNOWN";
    case "ERROR":
      return "ERROR";
  }
}

function VerdictIcon({ verdict }: { verdict: Verdict }): React.ReactElement {
  if (verdict === "ALLOWED") return <CheckCircle2 size={22} aria-hidden="true" />;
  if (verdict === "DENIED") return <XCircle size={22} aria-hidden="true" />;
  if (verdict === "REVIEW") return <AlertTriangle size={22} aria-hidden="true" />;
  if (verdict === "ERROR") return <ShieldAlert size={22} aria-hidden="true" />;
  return <HelpCircle size={22} aria-hidden="true" />;
}

function DocStatusCell({ status }: { status: DocDisplayStatus }): React.ReactElement {
  if (status === "Expired") {
    return (
      <span style={{ color: "var(--status-blocked-bg)", fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 6 }}>
        <XCircle size={18} aria-hidden="true" /> Expired
      </span>
    );
  }
  if (status === "Expiring soon") {
    return (
      <span style={{ color: "var(--status-unknown-bg)", fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 6 }}>
        <Clock size={18} aria-hidden="true" /> Expiring soon
      </span>
    );
  }
  return (
    <span style={{ color: "var(--status-allowed-bg)", fontWeight: 700, display: "inline-flex", alignItems: "center", gap: 6 }}>
      <CheckCircle2 size={18} aria-hidden="true" /> {status}
    </span>
  );
}

export function VehicleRecord({
  record,
  detailLevel,
  expiringSoonDays = 60,
  compact = false,
  barrierAction,
  gateLabel,
}: VehicleRecordProps): React.ReactElement {
  const [expanded, setExpanded] = React.useState(!compact);
  const sortedDocs = sortDocumentsByUrgency(record.documents, expiringSoonDays);
  const nextDoc = sortedDocs[0];
  const reasonText =
    record.reasons.length > 0
      ? record.reasons.map((r) => humanLabel(r.code, r.text) === r.code ? r.text : r.text || humanLabel(r.code)).join(" • ")
      : humanLabel("COMPLIANT");

  const ownerName = record.owner
    ? `${record.owner.rankOrDesignation ? record.owner.rankOrDesignation + " " : ""}${record.owner.name}`.trim()
    : "Not available";
  const vehicleDesc = record.vehicle
    ? `${record.vehicle.colour ? record.vehicle.colour + " " : ""}${record.vehicle.make} ${record.vehicle.model}`.trim() || "Not available"
    : "Not available";
  const vehicleType = record.vehicle?.type ? humanLabel(record.vehicle.type) : "Not available";
  const presenceText = record.presence ? humanLabel(record.presence) : "Not available";

  const presenceColor =
    record.presence === "INSIDE"
      ? { bg: "#E8F6EE", fg: "#15803D", border: "#86EFAC" }
      : { bg: "#EEF2F7", fg: "#475569", border: "#CBD5E1" };

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: 10 }}>
      {/* 1. Solid verdict banner + plate tile */}
      <div className="row" style={{ justifyContent: "space-between", alignItems: "stretch" }}>
        <div className={`verdict-banner v-${record.verdict}`} role="status" style={{ flex: "1 1 240px" }}>
          <VerdictIcon verdict={record.verdict} />
          <div>
            <div>{verdictWord(record.verdict)}</div>
            <div style={{ fontFamily: "var(--font-body)", fontSize: "13px", fontWeight: 500 }}>
              {reasonText}
            </div>
            {(barrierAction || gateLabel) && (
              <div style={{ fontFamily: "var(--font-body)", fontSize: "12px", fontWeight: 700, opacity: 0.95, marginTop: 2 }}>
                {barrierAction}{barrierAction && gateLabel ? " • " : ""}{gateLabel}
              </div>
            )}
          </div>
        </div>
        <div className="plate-tile" style={{ alignSelf: "center" }}>
          <span className="ind-strip" aria-hidden="true">IND</span>
          <span>{record.plate || "Not available"}</span>
        </div>
      </div>

      {detailLevel !== "minimal" && (
        <>
          {/* 2. Two color-accented columns: Owner & Vehicle */}
          <div className="kv-grid">
            <div className="kv-group" style={{ background: "#EBF4FF", borderColor: "#93C5FD", borderLeft: "4px solid #2B6CB0" }}>
              <div>
                <div className="kv-label" style={{ color: "#1E40AF" }}>Owner</div>
                <div className="kv-val" style={{ color: "#0A2240" }}>{ownerName}</div>
              </div>
              {detailLevel === "full" && (
                <>
                  <div>
                    <div className="kv-label" style={{ color: "#1E40AF" }}>Service number</div>
                    <div className="kv-val" style={{ color: "#0A2240" }}>{record.owner?.id || "Not available"}</div>
                  </div>
                  <div>
                    <div className="kv-label" style={{ color: "#1E40AF" }}>Pass / unit code</div>
                    <div className="kv-val" style={{ color: "#0A2240" }}>{record.owner?.unit || "Not available"}</div>
                  </div>
                </>
              )}
            </div>

            <div className="kv-group" style={{ background: "#F4F8FC", borderColor: "#CBD5E1", borderLeft: "4px solid #0A2240" }}>
              <div>
                <div className="kv-label">Vehicle</div>
                <div className="kv-val" style={{ color: "#0A2240" }}>{vehicleDesc}</div>
              </div>
              <div>
                <div className="kv-label">Type</div>
                <div className="kv-val">{vehicleType}</div>
              </div>
              <div>
                <div className="kv-label">Now</div>
                <div
                  style={{
                    display: "inline-block",
                    padding: "2px 8px",
                    borderRadius: 6,
                    fontWeight: 700,
                    fontSize: 13,
                    background: presenceColor.bg,
                    color: presenceColor.fg,
                    border: `1px solid ${presenceColor.border}`,
                  }}
                >
                  {presenceText}
                </div>
              </div>
            </div>
          </div>

          {/* 3. Pass and permit block */}
          <div className="kv-group" style={{ background: "#FFFBEB", borderColor: "#FCD34D", borderLeft: "4px solid #D97706" }}>
            <div className="kv-grid">
              <div>
                <div className="kv-label" style={{ color: "#92400E" }}>Pass and permit number</div>
                <div className="kv-val" style={{ color: "#0A2240" }}>{record.pass?.id || "Not available"}</div>
              </div>
              <div>
                <div className="kv-label" style={{ color: "#92400E" }}>Permit validity</div>
                <div className="kv-val" style={{ color: "#0A2240" }}>
                  {record.pass?.validTo
                    ? `Valid until ${formatDateHuman(record.pass.validTo)} (${formatTimeLeft(record.pass.validTo)})`
                    : "Not available"}
                </div>
              </div>
            </div>
          </div>

          {/* 4. Documents summary + urgency-sorted table */}
          {sortedDocs.length > 0 && (
            <div style={{ display: "flex", flexDirection: "column", gap: 8 }}>
              {nextDoc && (
                <div style={{ fontSize: 16, fontWeight: 600 }}>
                  Next to expire: {humanLabel(nextDoc.kind)}, {formatDateHuman(nextDoc.validTo)} ({formatTimeLeft(nextDoc.validTo)})
                </div>
              )}
              {compact && (
                <div>
                  <button
                    type="button"
                    className="btn btn-sec"
                    onClick={() => setExpanded((e) => !e)}
                  >
                    {expanded ? "Hide details" : "More details"}
                  </button>
                </div>
              )}
              {expanded && (
                <div style={{ overflowX: "auto" }}>
                  <table>
                    <thead>
                      <tr>
                        <th>Document</th>
                        <th>Valid until</th>
                        <th>Time left</th>
                        <th>Status</th>
                      </tr>
                    </thead>
                    <tbody>
                      {sortedDocs.map((doc) => {
                        const st = getDocumentDisplayStatus(doc, expiringSoonDays);
                        const rowBg =
                          st === "Expired"
                            ? "#FDECEA"
                            : st === "Expiring soon"
                              ? "#FFF4D6"
                              : st === "Valid"
                                ? "#E8F6EE"
                                : "transparent";
                        return (
                          <tr key={doc.kind} style={{ background: rowBg }}>
                            <td><b>{humanLabel(doc.kind)}</b></td>
                            <td>{formatDateHuman(doc.validTo)}</td>
                            <td style={{ fontWeight: 600 }}>{formatTimeLeft(doc.validTo)}</td>
                            <td><DocStatusCell status={st} /></td>
                          </tr>
                        );
                      })}
                    </tbody>
                  </table>
                </div>
              )}
            </div>
          )}
        </>
      )}
    </div>
  );
}
