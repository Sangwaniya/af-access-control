import React, { useState } from "react";
import { GateDirection, GateId, STATION_GATES } from "../config/stationGates";
import { DetailLevel, MotionLevel, ThemeMode, useUiStore } from "../state/uiStore";

export function SettingsPage(): React.ReactElement {
  const s = useUiStore();
  const [testMsg, setTestMsg] = useState("");

  const testRegistry = async (): Promise<void> => {
    setTestMsg("Testing registry API...");
    try {
      const r = await fetch(`${s.registryUrl}?plate=TN37DQ4318`);
      setTestMsg(r.ok ? "Registry reachable (HTTP 200)" : `Registry returned HTTP ${r.status}`);
    } catch {
      setTestMsg("Registry unreachable");
    }
  };

  return (
    <section className="card">
      <h2>Settings</h2>
      <div style={{ display: "grid", gridTemplateColumns: "repeat(auto-fit, minmax(240px, 1fr))", gap: 12 }}>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Station Name</span>
          <input value={s.stationName} onChange={(e) => s.setSettings({ stationName: e.target.value })} />
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Station Gate</span>
          <select
            value={s.gateId}
            onChange={(e) => {
              const id = e.target.value as GateId;
              const meta = STATION_GATES.find((g) => g.id === id);
              const name = meta?.name ?? id;
              s.setSettings({
                gateId: id,
                gateName: name,
                blockYellowVehicles: Boolean(meta?.strictDefault),
              });
              void fetch("/api/control/gate", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ gate_id: id, gate_name: name, direction: s.gateDirection }),
              }).catch(() => {});
            }}
          >
            {STATION_GATES.map((g) => (
              <option key={g.id} value={g.id}>
                {g.name} ({g.id})
              </option>
            ))}
          </select>
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Direction (Entry / Exit)</span>
          <select
            value={s.gateDirection}
            onChange={(e) => {
              const dir = e.target.value as GateDirection;
              s.setSettings({ gateDirection: dir });
              void fetch("/api/control/gate", {
                method: "POST",
                headers: { "Content-Type": "application/json" },
                body: JSON.stringify({ gate_id: s.gateId, gate_name: s.gateName, direction: dir }),
              }).catch(() => {});
            }}
          >
            <option value="ENTRY">Entry</option>
            <option value="EXIT">Exit</option>
          </select>
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Front/rear camera dedup window (sec)</span>
          <input
            type="number"
            min={0}
            max={300}
            value={s.duplicateCooldownSec}
            onChange={(e) => s.setSettings({ duplicateCooldownSec: Math.max(0, Number(e.target.value) || 0) })}
          />
        </label>
        <label style={{ display: "flex", alignItems: "center", gap: 8, paddingTop: 22 }}>
          <input
            type="checkbox"
            checked={s.blockYellowVehicles}
            onChange={(e) => s.setSettings({ blockYellowVehicles: e.target.checked })}
            style={{ minHeight: 20, width: 20 }}
          />
          <span>Strict gate: hold yellow warnings at barrier (G5_TECH)</span>
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Registry API Address</span>
          <div className="row">
            <input style={{ flex: 1 }} value={s.registryUrl} onChange={(e) => s.setSettings({ registryUrl: e.target.value })} />
            <button type="button" className="btn btn-sec" onClick={() => void testRegistry()}>Test</button>
          </div>
          {testMsg && <span className="mono muted">{testMsg}</span>}
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Privacy Detail Level</span>
          <select value={s.detailLevel} onChange={(e) => s.setSettings({ detailLevel: e.target.value as DetailLevel })}>
            <option value="minimal">Minimal (Verdict &amp; reason only)</option>
            <option value="standard">Standard (Name &amp; vehicle)</option>
            <option value="full">Full (All IDs &amp; documents)</option>
          </select>
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Motion Level</span>
          <select value={s.motionLevel} onChange={(e) => s.setSettings({ motionLevel: e.target.value as MotionLevel })}>
            <option value="cinematic">Cinematic</option>
            <option value="balanced">Balanced</option>
            <option value="minimal">Minimal</option>
            <option value="off">Off</option>
          </select>
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Expiring soon threshold (days)</span>
          <input
            type="number"
            min={7}
            max={180}
            value={s.expiringSoonDays}
            onChange={(e) => s.setSettings({ expiringSoonDays: Number(e.target.value) || 60 })}
          />
        </label>
        <label style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <span className="muted">Theme</span>
          <select
            value={s.theme}
            onChange={(e) => {
              const t = e.target.value as ThemeMode;
              s.setSettings({ theme: t });
              const resolved = t === "auto"
                ? (new Date().getHours() >= 19 || new Date().getHours() < 6 ? "dark" : "light")
                : t;
              document.documentElement.setAttribute("data-theme", resolved);
            }}
          >
            <option value="light">Light (White + IAF)</option>
            <option value="dark">Dark (Night Navy)</option>
            <option value="auto">Auto (Dark at night)</option>
          </select>
        </label>
      </div>

      <details style={{ marginTop: 12 }}>
        <summary style={{ cursor: "pointer", fontWeight: 700, color: "var(--gold)" }}>
          Advanced (Camera tuning, Ignore areas &amp; Local override lists)
        </summary>
        <div className="card" style={{ marginTop: 10, background: "var(--surface)" }}>
          <div>
            <b>Ignore areas (optional):</b> Draw boxes on a camera in <a href="/cameras-ui" target="_blank" rel="noreferrer" style={{ color: "var(--gold)" }}>Camera ROI &amp; Ignore Tool</a> to skip stationary signs or reflections.
          </div>
          <div className="muted">
            Local override lists and engine tuning remain available via config.yaml; the Station Registry API is the primary source of truth.
          </div>
        </div>
      </details>
    </section>
  );
}
