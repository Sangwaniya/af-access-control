import { useCallback, useEffect, useMemo, useState } from "react";
import {
  ApiError,
  apiRequest,
  getStoredOperatorToken,
  setStoredKioskToken,
  setStoredOperatorToken,
} from "./api/client";
import type {
  ActiveGovernanceBootstrapResponse,
  OperatorLoginResponse,
  OperatorMeResponse,
  StationPolicyPayload,
} from "./api/types";
import { CommandDashboardTab } from "./pages/CommandDashboardTab";
import { DevicesAndQueuesTab } from "./pages/DevicesAndQueuesTab";
import { EnrollmentAndQrRenewTab } from "./pages/EnrollmentAndQrRenewTab";
import { GateTvWallScreen } from "./pages/GateTvWallScreen";
import { LoginScreen } from "./pages/LoginScreen";
import { PolicyAndRuleStudioTab } from "./pages/PolicyAndRuleStudioTab";
import { VehicleComplianceTab } from "./pages/VehicleComplianceTab";
import { VisitorRfidAndBaTab } from "./pages/VisitorRfidAndBaTab";

export type AppTabId =
  | "command"
  | "enrollment"
  | "visitors"
  | "vehicles"
  | "devices"
  | "policy";

interface TabDef {
  id: AppTabId;
  label: string;
}

function parseRoute(pathname: string):
  | { kind: "WALL"; gateId: string }
  | { kind: "LOGIN" }
  | { kind: "APP"; tab: AppTabId } {
  const clean = pathname.replace(/\/+$/, "") || "/";
  if (clean.startsWith("/wall/")) {
    const rawGate = decodeURIComponent(clean.slice("/wall/".length)).split("/")[0];
    if (rawGate) {
      return { kind: "WALL", gateId: rawGate.toUpperCase() };
    }
  }
  if (clean === "/login") {
    return { kind: "LOGIN" };
  }
  if (clean.startsWith("/app/")) {
    const seg = clean.slice("/app/".length).split("/")[0];
    if (
      seg === "command" ||
      seg === "enrollment" ||
      seg === "visitors" ||
      seg === "vehicles" ||
      seg === "devices" ||
      seg === "policy"
    ) {
      return { kind: "APP", tab: seg };
    }
  }
  return { kind: "APP", tab: "command" };
}

export function getPermittedTabs(me: OperatorMeResponse): TabDef[] {
  const caps = new Set(me.effective_capabilities);
  const tabs: TabDef[] = [{ id: "command", label: "Command & Watchdog" }];

  const hasAnyEnrollCap =
    caps.has("ENROLL_MASTER_PERSONNEL") ||
    caps.has("ENROLL_DEPENDENT_AND_DOMESTIC") ||
    caps.has("ENROLL_CONTRACTOR_AND_SCHOOL");

  if (
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    (me.role === "DATA_FEEDER" && hasAnyEnrollCap)
  ) {
    tabs.push({ id: "enrollment", label: "Pass Gate & 360° Enrollment" });
  }

  if (
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY" ||
    (me.role === "DATA_FEEDER" && caps.has("ISSUE_VISITOR_PASS"))
  ) {
    tabs.push({ id: "visitors", label: "Visitors, 200-RFID & BA Check" });
  }

  if (
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY" ||
    me.role === "COMMAND_VIEWER" ||
    (me.role === "DATA_FEEDER" && caps.has("REGISTER_AND_UPDATE_VEHICLE"))
  ) {
    tabs.push({ id: "vehicles", label: "Vehicles & ANPR" });
  }

  if (me.role === "MASTER_ADMIN" || me.role === "PASS_AUTHORIZER") {
    tabs.push({ id: "devices", label: "38-FRT Devices & Queues" });
  }

  if (me.role === "MASTER_ADMIN") {
    tabs.push({ id: "policy", label: "Policy & Rule Studio" });
  }

  return tabs;
}

export function App() {
  const [pathname, setPathname] = useState<string>(() => window.location.pathname);
  const [token, setToken] = useState<string | null>(() => getStoredOperatorToken());
  const [me, setMe] = useState<OperatorMeResponse | null>(null);
  const [governance, setGovernance] =
    useState<ActiveGovernanceBootstrapResponse | null>(null);
  const [authError, setAuthError] = useState<string | null>(null);
  const [hydrating, setHydrating] = useState<boolean>(false);

  const navigate = useCallback((nextPath: string) => {
    window.history.pushState({}, "", nextPath);
    setPathname(nextPath);
  }, []);

  useEffect(() => {
    function onPopState() {
      setPathname(window.location.pathname);
    }
    window.addEventListener("popstate", onPopState);
    return () => {
      window.removeEventListener("popstate", onPopState);
    };
  }, []);

  const route = useMemo(() => parseRoute(pathname), [pathname]);

  const hydrateOperatorSession = useCallback(
    async (activeToken: string) => {
      setHydrating(true);
      setAuthError(null);
      try {
        const [meResp, govResp] = await Promise.all([
          apiRequest<OperatorMeResponse>("/api/v1/auth/me", {
            token: activeToken,
          }),
          apiRequest<ActiveGovernanceBootstrapResponse>(
            "/api/v1/policies/active",
            { token: activeToken }
          ).catch(() => null),
        ]);
        setMe(meResp);
        setGovernance(govResp);
      } catch (err) {
        if (err instanceof ApiError && err.status === 401) {
          setStoredOperatorToken(null);
          setToken(null);
          setMe(null);
        } else {
          setAuthError(
            err instanceof ApiError
              ? err.detail
              : "Failed to hydrate operator workspace"
          );
        }
      } finally {
        setHydrating(false);
      }
    },
    []
  );

  useEffect(() => {
    if (route.kind === "WALL") {
      return;
    }
    if (!token) {
      setMe(null);
      return;
    }
    void hydrateOperatorSession(token);
  }, [hydrateOperatorSession, route.kind, token]);

  const permittedTabs = useMemo(() => (me ? getPermittedTabs(me) : []), [me]);

  const activeTab: AppTabId = useMemo(() => {
    if (route.kind !== "APP" || permittedTabs.length === 0) {
      return "command";
    }
    const allowed = permittedTabs.some((t) => t.id === route.tab);
    return allowed ? route.tab : permittedTabs[0]?.id ?? "command";
  }, [permittedTabs, route]);

  if (route.kind === "WALL") {
    return (
      <GateTvWallScreen
        gateId={route.gateId}
        onExitWall={() => navigate(token ? "/app/command" : "/login")}
      />
    );
  }

  function handleOpenWall(gateId: string, kioskToken?: string) {
    if (kioskToken) {
      setStoredKioskToken(gateId, kioskToken);
    }
    navigate(`/wall/${encodeURIComponent(gateId.trim().toUpperCase())}`);
  }

  function handleLoginSuccess(loginData: OperatorLoginResponse) {
    setToken(loginData.access_token);
    navigate("/app/command");
  }

  function handleLogout() {
    setStoredOperatorToken(null);
    setToken(null);
    setMe(null);
    setGovernance(null);
    navigate("/login");
  }

  if (!token || route.kind === "LOGIN") {
    return (
      <LoginScreen
        onLoginSuccess={handleLoginSuccess}
        onOpenWall={(g) => handleOpenWall(g)}
      />
    );
  }

  if (!me) {
    return (
      <div className="login-shell">
        <div className="login-card">
          <h2 className="card-title">
            {hydrating ? "Loading Station Workspace..." : "Session Error"}
          </h2>
          {authError && <div className="alert-banner alert-error">{authError}</div>}
          <button type="button" className="btn btn-secondary" onClick={handleLogout}>
            Return to Login
          </button>
        </div>
      </div>
    );
  }

  const activePolicy: StationPolicyPayload | null =
    governance?.active_policy.policy_payload ?? null;
  const manualCheckoutGrant =
    governance?.role_capability_matrix?.[me.role]?.SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET;
  const manualCheckoutRequiresTicket = Boolean(
    me.role !== "MASTER_ADMIN" && manualCheckoutGrant?.requires_approver_ticket
  );

  return (
    <div className="app-shell">
      <header className="topbar">
        <div className="topbar-brand">
          <div className="brand-emblem">AFS</div>
          <div>
            <h1 className="topbar-title">
              AFS Sulur — Trident Access Command Console
            </h1>
            <p className="topbar-subtitle">
              100% Air-Gapped LAN · Policy v
              {governance?.active_policy.version_no ?? 1}
            </p>
          </div>
        </div>

        <div className="topbar-meta">
          <span className="badge badge-sky">
            {me.rank} {me.full_name} ({me.service_no})
          </span>
          <span className="badge badge-green">{me.role}</span>
          {me.can_approve_passes && (
            <span className="badge badge-yellow">CAN_APPROVE_PASS</span>
          )}
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={handleLogout}
          >
            Sign Out
          </button>
        </div>
      </header>

      <nav className="nav-tabs" aria-label="Workspace Tabs">
        {permittedTabs.map((tab) => (
          <button
            key={tab.id}
            type="button"
            className={`nav-tab ${activeTab === tab.id ? "active" : ""}`}
            onClick={() => navigate(`/app/${tab.id}`)}
          >
            {tab.label}
          </button>
        ))}
      </nav>

      <main className="main-content">
        {activeTab === "command" && (
          <CommandDashboardTab
            me={me}
            token={token}
            manualCheckoutRequiresTicket={manualCheckoutRequiresTicket}
            onOpenWall={(g) => handleOpenWall(g)}
          />
        )}
        {activeTab === "enrollment" && (
          <EnrollmentAndQrRenewTab
            me={me}
            token={token}
            activePolicy={activePolicy}
          />
        )}
        {activeTab === "visitors" && (
          <VisitorRfidAndBaTab
            me={me}
            token={token}
            activePolicy={activePolicy}
          />
        )}
        {activeTab === "vehicles" && (
          <VehicleComplianceTab me={me} token={token} />
        )}
        {activeTab === "devices" && (
          <DevicesAndQueuesTab
            me={me}
            token={token}
            onOpenWall={(g, k) => handleOpenWall(g, k)}
          />
        )}
        {activeTab === "policy" && me.role === "MASTER_ADMIN" && (
          <PolicyAndRuleStudioTab
            me={me}
            token={token}
            onGovernanceChanged={() => hydrateOperatorSession(token)}
          />
        )}
      </main>
    </div>
  );
}
export default App;
