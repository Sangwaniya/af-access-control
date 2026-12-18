import React, { useEffect, useState } from "react";
import { HashRouter, Link, NavLink, Route, Routes, useLocation, useNavigate } from "react-router-dom";
import { QueryClient, QueryClientProvider } from "@tanstack/react-query";
import { Activity, ChevronRight, Search, ShieldCheck } from "lucide-react";
import { GatePage } from "./pages/GatePage";
import { HistoryPage } from "./pages/HistoryPage";
import { CamerasPage } from "./pages/CamerasPage";
import { SettingsPage } from "./pages/SettingsPage";
import { SystemPage } from "./pages/SystemPage";
import { UserRole, useUiStore } from "./state/uiStore";
import "./styles/app.css";

const queryClient = new QueryClient();

interface BrandingPayload {
  theme?: "iaf" | "default" | "light" | "dark";
  station_name?: string;
  gate_name?: string;
  assets?: {
    iaf_crest?: { url: string | null; official: boolean };
  };
}

function Breadcrumbs({ stationName }: { stationName: string }): React.ReactElement {
  const loc = useLocation();
  const seg = loc.pathname.replace(/^\//, "") || "gate";
  const label = seg.charAt(0).toUpperCase() + seg.slice(1);
  return (
    <nav className="breadcrumb" aria-label="Breadcrumb">
      <span>{stationName}</span>
      <ChevronRight size={14} strokeWidth={1.75} aria-hidden="true" />
      <span style={{ fontWeight: 600, color: "var(--text)" }}>{label}</span>
    </nav>
  );
}

export function AppShell(): React.ReactElement {
  const { role, setRole, stationName, gateName, theme, setSettings } = useUiStore();
  const [crest, setCrest] = useState<{ url: string | null; official: boolean } | null>(null);
  const navigate = useNavigate();

  useEffect(() => {
    const params = new URLSearchParams(window.location.search);
    const r = params.get("role") as UserRole | null;
    if (r === "operator" || r === "supervisor" || r === "admin") setRole(r);
    const resolveTheme = (mode: string): string => {
      if (mode === "auto") {
        const hr = new Date().getHours();
        return hr >= 19 || hr < 6 ? "dark" : "light";
      }
      return mode === "dark" ? "dark" : "light";
    };
    fetch("/api/v1/branding")
      .then((res) => res.json())
      .then((b: BrandingPayload) => {
        const paramTheme = params.get("theme");
        const domTheme = paramTheme ? resolveTheme(paramTheme) : "light";
        document.documentElement.setAttribute("data-theme", domTheme);
        setSettings({
          theme: domTheme === "dark" ? "dark" : "light",
          stationName: b.station_name || "Air Force Station Sulur",
          gateName: b.gate_name || "Main Gate",
        });
        if (b.assets?.iaf_crest) setCrest(b.assets.iaf_crest);
      })
      .catch(() => {
        document.documentElement.setAttribute("data-theme", resolveTheme(theme));
      });
  }, [setRole, setSettings, theme]);

  return (
    <div className="shell">
      <header className="sky-header">
        <div className="row">
          {crest?.url ? (
            <div style={{ position: "relative", display: "inline-flex", alignItems: "center", padding: "4px 8px" }}>
              <img className="insignia-img insignia-crest" src={crest.url} alt="IAF Crest" />
              {!crest.official && <span className="dev-asset-tag">DEV ASSET</span>}
            </div>
          ) : (
            <span className="logo-placeholder">IAF CREST</span>
          )}
          <div>
            <h1 style={{ fontFamily: "var(--font-display)", fontSize: "1.5rem", letterSpacing: "0.04em" }}>
              {stationName}
            </h1>
            <div className="mono muted">{gateName} &bull; {role.toUpperCase()}</div>
          </div>
        </div>

        <nav className="nav-bar" aria-label="Main navigation">
          <NavLink to="/gate" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>Gate</NavLink>
          <NavLink to="/history" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>History</NavLink>
          {role === "admin" && (
            <NavLink to="/cameras" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>Cameras</NavLink>
          )}
          {role !== "operator" && (
            <NavLink to="/settings" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>Settings</NavLink>
          )}
          {role === "admin" && (
            <NavLink to="/system" className={({ isActive }) => `nav-item ${isActive ? "active" : ""}`}>System</NavLink>
          )}
        </nav>

        <div className="row">
          <button
            type="button"
            className="btn btn-sec"
            aria-label="Search vehicle history"
            onClick={() => navigate("/history")}
          >
            <Search size={18} strokeWidth={1.75} aria-hidden="true" />
          </button>
          <button
            type="button"
            className="btn btn-cta"
            onClick={() => navigate("/history")}
          >
            Check a vehicle
          </button>
        </div>
      </header>
      <div className="tricolour-rule" />

      <Breadcrumbs stationName={stationName} />

      <div className="quick-strip" aria-label="Quick actions">
        <Link to="/gate" className="quick-card">
          <span><b>Live Gate</b><div className="muted">Watch feed &amp; verdicts</div></span>
          <ShieldCheck size={20} strokeWidth={1.75} color="var(--accent)" aria-hidden="true" />
        </Link>
        <Link to="/history" className="quick-card">
          <span><b>Check Status</b><div className="muted">Verify plate &amp; permit</div></span>
          <Search size={20} strokeWidth={1.75} color="var(--accent)" aria-hidden="true" />
        </Link>
        {role === "admin" && (
          <Link to="/system" className="quick-card">
            <span><b>System Health</b><div className="muted">Engine, registry &amp; sync</div></span>
            <Activity size={20} strokeWidth={1.75} color="var(--accent)" aria-hidden="true" />
          </Link>
        )}
      </div>

      <main>
        <Routes>
          <Route path="/gate" element={<GatePage />} />
          <Route path="/history" element={<HistoryPage />} />
          <Route path="/cameras" element={<CamerasPage />} />
          <Route path="/settings" element={<SettingsPage />} />
          <Route path="/system" element={<SystemPage />} />
          <Route path="*" element={<GatePage />} />
        </Routes>
      </main>

      <footer className="iaf-footer">
        <div>
          <b>{stationName}</b>
          <div style={{ color: "#cbd5e1", marginTop: 4 }}>Nabha Sparsham Deeptam &bull; Gate ANPR Portal</div>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <b>Quick Links</b>
          <Link to="/gate">Live Gate</Link>
          <Link to="/history">Vehicle History</Link>
        </div>
        <div style={{ display: "flex", flexDirection: "column", gap: 4 }}>
          <b>Official Notice</b>
          <span style={{ color: "#cbd5e1" }}>Authorized station personnel only. Official insignia requires unit approval.</span>
        </div>
      </footer>
    </div>
  );
}

export function App(): React.ReactElement {
  return (
    <QueryClientProvider client={queryClient}>
      <HashRouter>
        <AppShell />
      </HashRouter>
    </QueryClientProvider>
  );
}
