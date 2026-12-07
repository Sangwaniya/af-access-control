import { useCallback, useEffect, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Center } from "@astryxdesign/core/Center";
import { HStack } from "@astryxdesign/core/HStack";
import { Spinner } from "@astryxdesign/core/Spinner";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  getStoredOperatorToken,
  setStoredOperatorToken,
} from "./api/client";
import type {
  ActiveGovernanceBootstrapResponse,
  DeviceResponse,
  GateAccessWindowResponse,
  OperatorLoginResponse,
  OperatorMeResponse,
} from "./api/types";
import {
  ConsoleProviders,
  readStoredColorMode,
  saveStoredColorMode,
  type ColorMode,
} from "./components/ConsoleProviders";
import {
  EntityInspectorDrawer,
  type InspectedEntity,
} from "./components/EntityInspectorDrawer";
import { formatOperatorError } from "./components/FeedbackBanner";
import { StationShell, type NavTabItem } from "./components/StationShell";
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

type ParsedRoute =
  | { kind: "WALL"; gateId: string; kioskTokenFromUrl: string | null }
  | { kind: "LOGIN" }
  | { kind: "APP"; tab: AppTabId };

function parseRoute(pathname: string, search: string): ParsedRoute {
  const cleanPath = pathname.replace(/\/+$/, "") || "/";
  const wallMatch = /^\/wall\/([A-Za-z0-9_-]+)$/i.exec(cleanPath);
  if (wallMatch && wallMatch[1]) {
    const qp = new URLSearchParams(search);
    return {
      kind: "WALL",
      gateId: decodeURIComponent(wallMatch[1]).toUpperCase(),
      kioskTokenFromUrl: qp.get("kiosk_token") || qp.get("token"),
    };
  }
  if (cleanPath === "/login") {
    return { kind: "LOGIN" };
  }
  const appMatch = /^\/app\/(command|enrollment|visitors|vehicles|devices|policy)$/i.exec(
    cleanPath
  );
  if (appMatch && appMatch[1]) {
    return {
      kind: "APP",
      tab: appMatch[1].toLowerCase() as AppTabId,
    };
  }
  return { kind: "APP", tab: "command" };
}

export function getPermittedTabs(me: OperatorMeResponse): NavTabItem[] {
  const caps = new Set(me.effective_capabilities ?? []);
  const tabs: NavTabItem[] = [
    {
      id: "command",
      label: "Station Live Command",
      section: "OPERATIONS",
    },
  ];

  const canEnroll =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    caps.has("ENROLL_MASTER_PERSONNEL") ||
    caps.has("ENROLL_DEPENDENT_AND_DOMESTIC") ||
    caps.has("ENROLL_CONTRACTOR_AND_SCHOOL");

  if (canEnroll) {
    tabs.push({
      id: "enrollment",
      label: "Pass Section & Enrollment",
      section: "OPERATIONS",
    });
  }

  const canVisitors =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY" ||
    caps.has("ISSUE_VISITOR_PASS");

  if (canVisitors) {
    tabs.push({
      id: "visitors",
      label: "Visitors, 200-RFID & BA Check",
      section: "OPERATIONS",
    });
  }

  const canVehicles =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY" ||
    me.role === "COMMAND_VIEWER" ||
    caps.has("REGISTER_AND_UPDATE_VEHICLE");

  if (canVehicles) {
    tabs.push({
      id: "vehicles",
      label: "Vehicles & ANPR",
      section: "OPERATIONS",
    });
  }

  if (me.role === "MASTER_ADMIN" || me.role === "PASS_AUTHORIZER") {
    tabs.push({
      id: "devices",
      label: "38-FRT Devices & Queues",
      section: "ADMIN",
    });
  }

  if (me.role === "MASTER_ADMIN") {
    tabs.push({
      id: "policy",
      label: "Policy & Rule Studio",
      section: "ADMIN",
    });
  }

  return tabs;
}

export function App() {
  const [route, setRoute] = useState<ParsedRoute>(() =>
    parseRoute(window.location.pathname, window.location.search)
  );
  const [token, setToken] = useState<string | null>(() =>
    getStoredOperatorToken()
  );
  const [me, setMe] = useState<OperatorMeResponse | null>(null);
  const [governance, setGovernance] =
    useState<ActiveGovernanceBootstrapResponse | null>(null);
  const [windows, setWindows] = useState<GateAccessWindowResponse[]>([]);
  const [devices, setDevices] = useState<DeviceResponse[]>([]);
  const [inspectedEntity, setInspectedEntity] =
    useState<InspectedEntity | null>(null);
  const [refreshSignal, setRefreshSignal] = useState(0);
  const [colorMode, setColorMode] = useState<ColorMode>(() =>
    readStoredColorMode()
  );

  function handleToggleColorMode() {
    setColorMode((prev) => {
      const next: ColorMode = prev === "dark" ? "light" : "dark";
      saveStoredColorMode(next);
      return next;
    });
  }

  const [loadingSession, setLoadingSession] = useState<boolean>(() =>
    Boolean(getStoredOperatorToken())
  );
  const [sessionError, setSessionError] = useState<string | null>(null);

  const navigateTo = useCallback((path: string) => {
    window.history.pushState(null, "", path);
    setRoute(parseRoute(window.location.pathname, window.location.search));
  }, []);

  useEffect(() => {
    const onPopState = () => {
      setRoute(parseRoute(window.location.pathname, window.location.search));
    };
    window.addEventListener("popstate", onPopState);
    return () => {
      window.removeEventListener("popstate", onPopState);
    };
  }, []);

  const hydrateSession = useCallback(async (tok: string) => {
    setLoadingSession(true);
    setSessionError(null);
    try {
      const [meResp, govResp, winResp, devResp] = await Promise.all([
        apiRequest<OperatorMeResponse>("/api/v1/auth/me", { token: tok }),
        apiRequest<ActiveGovernanceBootstrapResponse>(
          "/api/v1/policies/active/bootstrap",
          { token: tok }
        ).catch(() => null),
        apiRequest<GateAccessWindowResponse[]>("/api/v1/access-windows", {
          token: tok,
        }).catch(() => []),
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token: tok }).catch(
          () => []
        ),
      ]);
      setMe(meResp);
      setGovernance(govResp);
      setWindows(winResp);
      setDevices(devResp);
    } catch (err) {
      setSessionError(
        formatOperatorError(err, "Failed to validate operator session")
      );
      setMe(null);
      setGovernance(null);
    } finally {
      setLoadingSession(false);
    }
  }, []);

  useEffect(() => {
    if (route.kind === "WALL") {
      return;
    }
    if (!token) {
      setMe(null);
      setGovernance(null);
      setLoadingSession(false);
      return;
    }
    void hydrateSession(token);
  }, [token, route.kind, hydrateSession]);

  function handleLoginSuccess(loginData: OperatorLoginResponse) {
    setToken(loginData.access_token);
    navigateTo("/app/command");
  }

  function handleLogout() {
    setStoredOperatorToken(null);
    setToken(null);
    setMe(null);
    setGovernance(null);
    setInspectedEntity(null);
    navigateTo("/login");
  }

  async function refreshGovernanceOnly() {
    if (!token) return;
    try {
      const gov = await apiRequest<ActiveGovernanceBootstrapResponse>(
        "/api/v1/policies/active/bootstrap",
        { token }
      );
      setGovernance(gov);
    } catch {
      // Keep prior governance state on transient error
    }
  }

  async function refreshWindowsOnly() {
    if (!token) return;
    try {
      const wins = await apiRequest<GateAccessWindowResponse[]>(
        "/api/v1/access-windows",
        { token }
      );
      setWindows(wins);
    } catch {
      // Keep prior windows on transient error
    }
  }

  async function handleInspectorDataChanged() {
    setRefreshSignal((prev) => prev + 1);
    await refreshWindowsOnly();
  }

  // Dedicated 55" HDMI-2 Smart TV Kiosk Wall Screen
  if (route.kind === "WALL") {
    return (
      <GateTvWallScreen
        gateId={route.gateId}
        initialKioskToken={route.kioskTokenFromUrl}
        onExitWall={() => navigateTo("/app/command")}
      />
    );
  }

  if (!token || route.kind === "LOGIN") {
    return (
      <ConsoleProviders mode={colorMode}>
        <LoginScreen
          onLoginSuccess={handleLoginSuccess}
          onOpenWall={(gateId) =>
            navigateTo(`/wall/${encodeURIComponent(gateId)}`)
          }
          colorMode={colorMode}
          onToggleColorMode={handleToggleColorMode}
        />
      </ConsoleProviders>
    );
  }

  if (loadingSession) {
    return (
      <ConsoleProviders mode={colorMode}>
        <Center minHeight="100vh" padding={6}>
          <Card padding={6} maxWidth={420}>
            <VStack gap={3} hAlign="center">
              <Spinner size="lg" label="Authenticating session" />
              <Text weight="semibold">
                Hydrating Air Force Station Sulur Access Control...
              </Text>
              <Text type="supporting" color="secondary">
                Verifying JWT clearance and station governance posture
              </Text>
            </VStack>
          </Card>
        </Center>
      </ConsoleProviders>
    );
  }

  if (sessionError || !me) {
    return (
      <ConsoleProviders mode={colorMode}>
        <Center minHeight="100vh" padding={6}>
          <Card padding={5} maxWidth={480}>
            <VStack gap={3}>
              <Banner
                status="error"
                title="Operator Session Unavailable"
                description={sessionError ?? "Unable to load operator profile."}
                collapsible={false}
              />
              <HStack gap={2} hAlign="end">
                <Button
                  variant="secondary"
                  label="Retry Verification"
                  onClick={() => token && void hydrateSession(token)}
                />
                <Button
                  variant="primary"
                  label="Return to Sign In"
                  onClick={handleLogout}
                />
              </HStack>
            </VStack>
          </Card>
        </Center>
      </ConsoleProviders>
    );
  }

  const permittedTabs = getPermittedTabs(me);
  const requestedTab: AppTabId =
    route.kind === "APP" ? route.tab : "command";
  const effectiveTab: AppTabId = permittedTabs.some(
    (t) => t.id === requestedTab
  )
    ? requestedTab
    : permittedTabs[0]?.id ?? "command";

  const activePolicy = governance?.active_policy.policy_payload ?? null;
  const sentryNoTicketAllowed = Boolean(
    me.effective_capabilities?.includes(
      "SENTRY_MANUAL_CHECKOUT_WITHOUT_TICKET"
    )
  );
  const manualCheckoutRequiresTicket =
    me.role === "GATE_SENTRY" && !sentryNoTicketAllowed;

  return (
    <ConsoleProviders mode={colorMode}>
      <StationShell
        me={me}
        token={token}
        governance={governance}
        permittedTabs={permittedTabs}
        activeTab={effectiveTab}
        onNavigateTab={(tab) => navigateTo(`/app/${tab}`)}
        onInspectEntity={setInspectedEntity}
        onLogout={handleLogout}
        colorMode={colorMode}
        onToggleColorMode={handleToggleColorMode}
      >
        {effectiveTab === "command" && (
          <CommandDashboardTab
            me={me}
            token={token}
            manualCheckoutRequiresTicket={manualCheckoutRequiresTicket}
            refreshSignal={refreshSignal}
            onNavigateTab={(tab) => navigateTo(`/app/${tab}`)}
            onOpenWall={(gateId) =>
              navigateTo(`/wall/${encodeURIComponent(gateId)}`)
            }
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "enrollment" && (
          <EnrollmentAndQrRenewTab
            me={me}
            token={token}
            activePolicy={activePolicy}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "visitors" && (
          <VisitorRfidAndBaTab
            me={me}
            token={token}
            activePolicy={activePolicy}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "vehicles" && (
          <VehicleComplianceTab
            me={me}
            token={token}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "devices" && (
          <DevicesAndQueuesTab
            me={me}
            token={token}
            refreshSignal={refreshSignal}
            onOpenWall={(gateId) =>
              navigateTo(`/wall/${encodeURIComponent(gateId)}`)
            }
          />
        )}

        {effectiveTab === "policy" && (
          <PolicyAndRuleStudioTab
            me={me}
            token={token}
            onGovernanceUpdated={refreshGovernanceOnly}
          />
        )}
      </StationShell>

      <EntityInspectorDrawer
        entity={inspectedEntity}
        me={me}
        token={token}
        windows={windows}
        devices={devices}
        onClose={() => setInspectedEntity(null)}
        onEntityUpdated={setInspectedEntity}
        onDataChanged={handleInspectorDataChanged}
        onWindowsChanged={refreshWindowsOnly}
      />
    </ConsoleProviders>
  );
}
export default App;
