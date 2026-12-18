import React from "react";
import { useUiStore } from "../state/uiStore";

export function SystemPage(): React.ReactElement {
  const { auditLog, motionLevel } = useUiStore();

  return (
    <section className="card">
      <div className="verdict-banner v-ALLOWED">All systems normal</div>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(210px, 1fr))", gap: 12 }}>
        <div className="card" style={{ background: "var(--surface)" }}>
          <b>Engine</b>
          <div className="muted">Detection &amp; OCR ready</div>
        </div>
        <div className="card" style={{ background: "var(--surface)" }}>
          <b>Registry API</b>
          <div className="muted">Configured &amp; fail-safe</div>
        </div>
        <div className="card" style={{ background: "var(--surface)" }}>
          <b>Motion Governor</b>
          <div className="muted">Profile: {motionLevel}</div>
        </div>
        <div className="card" style={{ background: "var(--surface)" }}>
          <b>Clock Sync</b>
          <div className="mono muted">{new Date().toISOString()}</div>
        </div>
      </div>

      <h3>Manual Action Audit Log</h3>
      {auditLog.length === 0 ? (
        <div className="muted">No manual operator actions recorded in this session.</div>
      ) : (
        <table>
          <thead><tr><th>Time</th><th>User</th><th>Action</th><th>Detail</th></tr></thead>
          <tbody>
            {auditLog.slice(0, 20).map((a, i) => (
              <tr key={i}>
                <td className="mono">{new Date(a.ts).toLocaleTimeString()}</td>
                <td>{a.user}</td>
                <td><b>{a.action}</b></td>
                <td className="mono">{a.detail}</td>
              </tr>
            ))}
          </tbody>
        </table>
      )}
    </section>
  );
}
