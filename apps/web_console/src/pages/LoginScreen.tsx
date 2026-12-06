import { useState, type FormEvent } from "react";
import { ApiError, apiRequest, setStoredKioskToken, setStoredOperatorToken } from "../api/client";
import { STATION_GATES, type OperatorLoginResponse } from "../api/types";

interface LoginScreenProps {
  onLoginSuccess: (loginData: OperatorLoginResponse) => void;
  onOpenWall: (gateId: string) => void;
}

export function LoginScreen({ onLoginSuccess, onOpenWall }: LoginScreenProps) {
  const [serviceNo, setServiceNo] = useState("");
  const [password, setPassword] = useState("");
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const [kioskGateId, setKioskGateId] = useState<string>("G2_MAIN");
  const [kioskTokenInput, setKioskTokenInput] = useState<string>("");

  async function handleSubmit(e: FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setLoading(true);
    try {
      const data = await apiRequest<OperatorLoginResponse>("/api/v1/auth/login", {
        method: "POST",
        token: null,
        body: {
          service_no: serviceNo.trim(),
          password,
        },
      });
      setStoredOperatorToken(data.access_token);
      onLoginSuccess(data);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError
          ? err.detail
          : "Authentication failed — check service number and password"
      );
    } finally {
      setLoading(false);
    }
  }

  function handleLaunchWall(e: FormEvent) {
    e.preventDefault();
    if (kioskTokenInput.trim()) {
      setStoredKioskToken(kioskGateId, kioskTokenInput.trim());
    }
    onOpenWall(kioskGateId);
  }

  return (
    <div className="login-shell">
      <div className="login-card">
        <div className="topbar-brand">
          <div className="brand-emblem">AFS</div>
          <div>
            <h1 className="topbar-title">Trident Access Management</h1>
            <p className="topbar-subtitle">
              Air Force Station Sulur — 100% Air-Gapped LAN Console
            </p>
          </div>
        </div>

        <form
          onSubmit={(e) => void handleSubmit(e)}
          style={{ display: "flex", flexDirection: "column", gap: "0.85rem" }}
        >
          <div className="field-group">
            <label htmlFor="login-service-no">Operator Service Number</label>
            <input
              id="login-service-no"
              className="input mono"
              type="text"
              value={serviceNo}
              onChange={(e) => setServiceNo(e.target.value)}
              placeholder="e.g. CMD-ADMIN"
              required
              autoComplete="username"
            />
          </div>

          <div className="field-group">
            <label htmlFor="login-password">Password</label>
            <input
              id="login-password"
              className="input"
              type="password"
              value={password}
              onChange={(e) => setPassword(e.target.value)}
              placeholder="Enter station password"
              required
              autoComplete="current-password"
            />
          </div>

          {errorMsg && <div className="alert-banner alert-error">{errorMsg}</div>}

          <button type="submit" className="btn btn-primary" disabled={loading}>
            {loading ? "Authenticating..." : "Sign In to Station Console"}
          </button>
        </form>

        <hr style={{ border: "none", borderTop: "1px solid var(--border-subtle)", width: "100%" }} />

        <form
          onSubmit={handleLaunchWall}
          style={{ display: "flex", flexDirection: "column", gap: "0.65rem" }}
        >
          <div style={{ fontSize: "0.82rem", fontWeight: 700, color: "var(--text-secondary)" }}>
            55&quot; HDMI-2 Smart TV Kiosk Launcher
          </div>
          <div className="form-grid">
            <div className="field-group">
              <label htmlFor="kiosk-gate-select">Gate Display</label>
              <select
                id="kiosk-gate-select"
                className="select mono"
                value={kioskGateId}
                onChange={(e) => setKioskGateId(e.target.value)}
              >
                {STATION_GATES.map((g) => (
                  <option key={g} value={g}>
                    {g}
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="kiosk-token-input">WALL_KIOSK Token (Optional)</label>
              <input
                id="kiosk-token-input"
                className="input mono"
                type="password"
                value={kioskTokenInput}
                onChange={(e) => setKioskTokenInput(e.target.value)}
                placeholder="afsk1...."
              />
            </div>
          </div>
          <button type="submit" className="btn btn-secondary btn-sm">
            Open Gate TV Wall (/wall/{kioskGateId})
          </button>
        </form>
      </div>
    </div>
  );
}
