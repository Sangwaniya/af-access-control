import { useCallback, useEffect, useRef, useState } from "react";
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
  buildEdgeHardwareWsUrl,
  edgeHardwareRequest,
  fetchEdgeHardwareCapabilities,
  getStoredOperatorToken,
  setStoredOperatorToken,
  type EdgeHardwareEndpoint,
} from "./api/client";
import type {
  ActiveGovernanceBootstrapResponse,
  AdbBreathalyzerStatusResponse,
  DeviceResponse,
  EdgeHardwareLiveEvent,
  FormTemplateResponse,
  GateAccessWindowResponse,
  OperatorLoginResponse,
  OperatorMeResponse,
} from "./api/types";
import { BaGatePunchPopupDialog } from "./components/BaGatePunchPopupDialog";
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
import { AuditLogsTab } from "./pages/AuditLogsTab";
import { BaMachineTab } from "./pages/BaMachineTab";
import { CommandDashboardTab } from "./pages/CommandDashboardTab";
import { DevicesAndQueuesTab } from "./pages/DevicesAndQueuesTab";
import { EnrollmentAndQrRenewTab } from "./pages/EnrollmentAndQrRenewTab";
import { FormBuilderTab } from "./pages/FormBuilderTab";
import { GateTvWallScreen } from "./pages/GateTvWallScreen";
import { LoginScreen } from "./pages/LoginScreen";
import { PassCardStudioTab } from "./pages/PassCardStudioTab";
import { PolicyAndRuleStudioTab } from "./pages/PolicyAndRuleStudioTab";
import { StationDocsPage } from "./pages/StationDocsPage";
import { StationLogsPage } from "./pages/StationLogsPage";
import { SystemHaAndUpgradeTab } from "./pages/SystemHaAndUpgradeTab";
import { UniversalSearchTab } from "./pages/UniversalSearchTab";
import { UsersAndRolesTab } from "./pages/UsersAndRolesTab";
import { VehicleComplianceTab } from "./pages/VehicleComplianceTab";
import { VisitorRfidAndBaTab } from "./pages/VisitorRfidAndBaTab";
import { WorkstationHomePage } from "./pages/WorkstationHomePage";

export type AppTabId =
  | "command"
  | "enrollment"
  | "visitors"
  | "ba_machine"
  | "vehicles"
  | "search"
  | "devices"
  | "users"
  | "policy"
  | "forms"
  | "pass_cards"
  | "audit"
  | "system";

type ParsedRoute =
  | { kind: "WALL"; gateId: string; kioskTokenFromUrl: string | null }
  | { kind: "HOME" }
  | { kind: "DOCS" }
  | { kind: "LOGS" }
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
  if (cleanPath === "/home" || cleanPath === "/setup") {
    return { kind: "HOME" };
  }
  if (cleanPath === "/docs" || cleanPath === "/help") {
    return { kind: "DOCS" };
  }
  if (cleanPath === "/logs") {
    return { kind: "LOGS" };
  }
  if (cleanPath === "/login") {
    return { kind: "LOGIN" };
  }
  const appMatch =
    /^\/app\/(command|enrollment|visitors|ba_machine|vehicles|search|devices|users|policy|forms|pass_cards|audit|system)$/i.exec(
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
    me.role === "DATA_FEEDER" ||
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

  const canBaMachine =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY" ||
    me.role === "COMMAND_VIEWER" ||
    caps.has("ISSUE_VISITOR_PASS") ||
    caps.has("RUN_WATCHDOG_AND_ACK_ALERTS");

  if (canBaMachine) {
    tabs.push({
      id: "ba_machine",
      label: "BA Machine",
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

  tabs.push({
    id: "search",
    label: "Universal Search",
    section: "OPERATIONS",
  });

  if (me.role === "MASTER_ADMIN" || me.role === "PASS_AUTHORIZER") {
    tabs.push({
      id: "devices",
      label: "Devices & Workstations",
      section: "ADMIN",
    });
  }

  if (me.role === "MASTER_ADMIN") {
    tabs.push({
      id: "users",
      label: "Users, Roles & Access",
      section: "ADMIN",
    });
    tabs.push({
      id: "policy",
      label: "Policy & Rule Studio",
      section: "ADMIN",
    });
    tabs.push({
      id: "forms",
      label: "Form Builder Studio",
      section: "ADMIN",
    });
    tabs.push({
      id: "pass_cards",
      label: "Pass Card Studio",
      section: "ADMIN",
    });
    tabs.push({
      id: "audit",
      label: "Audit Logs",
      section: "ADMIN",
    });
  }

  if (me.role === "MASTER_ADMIN" || me.role === "COMMAND_VIEWER") {
    tabs.push({
      id: "system",
      label: "System HA, Backups & USB Upgrade",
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
  const [formTemplates, setFormTemplates] = useState<FormTemplateResponse[]>([]);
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
  const [globalEdgeHw, setGlobalEdgeHw] = useState<EdgeHardwareEndpoint | null>(null);
  const [globalAdbStatus, setGlobalAdbStatus] =
    useState<AdbBreathalyzerStatusResponse | null>(null);
  const [globalBaGateId, setGlobalBaGateId] = useState<string>("G2_MAIN");
  const [globalBaPopupOpen, setGlobalBaPopupOpen] = useState(false);
  const globalAutoPopupKeyRef = useRef<string | null>(null);
  const activeTabRef = useRef<AppTabId | null>(null);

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
      const [meResp, govResp, winResp, devResp, tplResp] = await Promise.all([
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
        apiRequest<FormTemplateResponse[]>(
          "/api/v1/forms/templates?active_only=true",
          { token: tok }
        ).catch(() => []),
      ]);
      setMe(meResp);
      setGovernance(govResp);
      setWindows(winResp);
      setDevices(devResp);
      setFormTemplates(Array.isArray(tplResp) ? tplResp : []);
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

  const canOperateBaWorkstation =
    me?.role === "MASTER_ADMIN" ||
    me?.role === "PASS_AUTHORIZER" ||
    me?.role === "GATE_SENTRY";
  const activeTabSlugForHook = route.kind === "APP" ? route.tab : null;
  activeTabRef.current = activeTabSlugForHook;

  useEffect(() => {
    if (!token || !me || !canOperateBaWorkstation || route.kind !== "APP") {
      setGlobalEdgeHw(null);
      setGlobalAdbStatus(null);
      return;
    }
    let cancelled = false;
    let ws: WebSocket | null = null;
    async function initWorkstationBaWatch() {
      const hw = await fetchEdgeHardwareCapabilities(token);
      if (cancelled || !hw || !hw.capabilities.adb_ba_enabled) {
        return;
      }
      setGlobalEdgeHw(hw);
      setGlobalBaGateId(
        hw.capabilities.ba_gate_id || hw.capabilities.assigned_gate_id
      );
      try {
        const st = await edgeHardwareRequest<AdbBreathalyzerStatusResponse>(
          hw.baseUrl,
          "/api/v1/edge/hardware/ba/status",
          { token }
        );
        if (!cancelled) {
          setGlobalAdbStatus(st);
          if (st.state === "CONNECTED_READY") {
            const devKey = st.device_serial ?? "USB";
            if (
              hw.capabilities.ba_first_time_setup_required === true &&
              activeTabRef.current !== "ba_machine" &&
              globalAutoPopupKeyRef.current !== devKey
            ) {
              globalAutoPopupKeyRef.current = devKey;
              setGlobalBaPopupOpen(true);
            }
          }
        }
      } catch {
        // Ignore transient status error
      }
      if (typeof WebSocket === "undefined") {
        return;
      }
      try {
        ws = new WebSocket(buildEdgeHardwareWsUrl(hw.baseUrl, token));
        ws.onmessage = (evt) => {
          try {
            const parsed = JSON.parse(String(evt.data)) as EdgeHardwareLiveEvent;
            if (
              parsed.event_kind === "ADB_BA_STATUS_CHANGED" &&
              parsed.adb_ba_status
            ) {
              setGlobalAdbStatus(parsed.adb_ba_status);
              if (parsed.ba_gate_id) {
                setGlobalBaGateId(parsed.ba_gate_id);
              }
              if (parsed.adb_ba_status.state === "CONNECTED_READY") {
                const devKey = parsed.adb_ba_status.device_serial ?? "USB";
                if (
                  parsed.ba_first_time_setup_required === true &&
                  activeTabRef.current !== "ba_machine" &&
                  globalAutoPopupKeyRef.current !== devKey
                ) {
                  globalAutoPopupKeyRef.current = devKey;
                  setGlobalBaPopupOpen(true);
                }
              } else {
                globalAutoPopupKeyRef.current = null;
              }
            } else if (parsed.event_kind === "ADB_BA_CHECK_CAPTURED") {
              setRefreshSignal((prev) => prev + 1);
            }
          } catch {
            // Ignore malformed WS events
          }
        };
      } catch {
        // Ignore WS connection error
      }
    }
    void initWorkstationBaWatch();
    return () => {
      cancelled = true;
      ws?.close();
    };
  }, [token, me, canOperateBaWorkstation, route.kind]);

  function handleLoginSuccess(loginData: OperatorLoginResponse) {
    setToken(loginData.access_token);
    if (route.kind === "HOME" || route.kind === "LOGS" || route.kind === "DOCS") {
      return;
    }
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

  async function refreshFormTemplatesOnly() {
    if (!token) return;
    try {
      const tpls = await apiRequest<FormTemplateResponse[]>(
        "/api/v1/forms/templates?active_only=true",
        { token }
      );
      if (Array.isArray(tpls)) {
        setFormTemplates(tpls);
      }
    } catch {
      // Keep prior templates on transient error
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

  async function refreshDevicesOnly() {
    if (!token) return;
    try {
      const devs = await apiRequest<DeviceResponse[]>("/api/v1/devices", {
        token,
      });
      setDevices(devs);
    } catch {
      // Keep prior devices on transient error
    }
  }

  async function handleInspectorDataChanged() {
    setRefreshSignal((prev) => prev + 1);
    await Promise.all([refreshWindowsOnly(), refreshDevicesOnly()]);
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

  if (route.kind === "HOME") {
    return (
      <ConsoleProviders mode={colorMode}>
        <WorkstationHomePage
          me={me}
          token={token}
          onLoginSuccess={handleLoginSuccess}
          onLogout={handleLogout}
          onNavigatePath={navigateTo}
          colorMode={colorMode}
          onToggleColorMode={handleToggleColorMode}
        />
      </ConsoleProviders>
    );
  }

  if (route.kind === "DOCS") {
    return (
      <ConsoleProviders mode={colorMode}>
        <StationDocsPage
          isAuthenticated={Boolean(token && me)}
          onNavigatePath={navigateTo}
          colorMode={colorMode}
          onToggleColorMode={handleToggleColorMode}
        />
      </ConsoleProviders>
    );
  }

  if (!token || route.kind === "LOGIN") {
    return (
      <ConsoleProviders mode={colorMode}>
        <LoginScreen
          onLoginSuccess={handleLoginSuccess}
          colorMode={colorMode}
          onToggleColorMode={handleToggleColorMode}
          redirectNotice={
            route.kind === "LOGS"
              ? "Sign in with an authorized account to open Station Audit & Live System Logs (/logs)."
              : undefined
          }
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

  if (route.kind === "LOGS") {
    return (
      <ConsoleProviders mode={colorMode}>
        <StationLogsPage
          me={me}
          token={token}
          onNavigatePath={navigateTo}
          onLogout={handleLogout}
          colorMode={colorMode}
          onToggleColorMode={handleToggleColorMode}
        />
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
        onNavigatePath={navigateTo}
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
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "enrollment" && (
          <EnrollmentAndQrRenewTab
            me={me}
            token={token}
            activePolicy={activePolicy}
            formTemplates={formTemplates}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "visitors" && (
          <VisitorRfidAndBaTab
            me={me}
            token={token}
            activePolicy={activePolicy}
            formTemplates={formTemplates}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "ba_machine" && (
          <BaMachineTab
            me={me}
            token={token}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "vehicles" && (
          <VehicleComplianceTab
            me={me}
            token={token}
            formTemplates={formTemplates}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
          />
        )}

        {effectiveTab === "search" && (
          <UniversalSearchTab
            me={me}
            token={token}
            formTemplates={formTemplates}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
            onNavigateTab={(tab) => navigateTo(`/app/${tab}`)}
          />
        )}

        {effectiveTab === "devices" && (
          <DevicesAndQueuesTab
            me={me}
            token={token}
            refreshSignal={refreshSignal}
            onDevicesChanged={refreshDevicesOnly}
          />
        )}

        {effectiveTab === "users" && me.role === "MASTER_ADMIN" && (
          <UsersAndRolesTab
            me={me}
            token={token}
            windows={windows}
            devices={devices}
            formTemplates={formTemplates}
            refreshSignal={refreshSignal}
            onInspectEntity={setInspectedEntity}
            onDataChanged={handleInspectorDataChanged}
            onWindowsChanged={refreshWindowsOnly}
          />
        )}

        {effectiveTab === "policy" && (
          <PolicyAndRuleStudioTab
            me={me}
            token={token}
            onGovernanceUpdated={refreshGovernanceOnly}
          />
        )}

        {effectiveTab === "forms" && me.role === "MASTER_ADMIN" && (
          <FormBuilderTab
            me={me}
            token={token}
            onTemplatesUpdated={refreshFormTemplatesOnly}
          />
        )}

        {effectiveTab === "pass_cards" && me.role === "MASTER_ADMIN" && (
          <PassCardStudioTab me={me} token={token} />
        )}

        {effectiveTab === "audit" && me.role === "MASTER_ADMIN" && (
          <AuditLogsTab me={me} token={token} refreshSignal={refreshSignal} />
        )}

        {effectiveTab === "system" && (
          <SystemHaAndUpgradeTab
            me={me}
            token={token}
            refreshSignal={refreshSignal}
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

      {globalEdgeHw?.capabilities.adb_ba_enabled && effectiveTab !== "ba_machine" && (
        <BaGatePunchPopupDialog
          isOpen={globalBaPopupOpen}
          onOpenChange={setGlobalBaPopupOpen}
          token={token}
          edgeHw={globalEdgeHw}
          adbStatus={globalAdbStatus}
          assignedGateId={
            globalBaGateId ||
            globalEdgeHw.capabilities.ba_gate_id ||
            globalEdgeHw.capabilities.assigned_gate_id
          }
          punchDirection={globalEdgeHw.capabilities.ba_punch_direction}
          deviceSerials={globalEdgeHw.capabilities.ba_device_serials}
          disconnectGraceSec={globalEdgeHw.capabilities.ba_disconnect_grace_sec}
          stationDevices={devices}
          workstationCode={globalEdgeHw.capabilities.workstation_code}
          canRecordTests={canOperateBaWorkstation}
          onGateConfigured={(nextGate) => setGlobalBaGateId(nextGate)}
          onCapturedReading={() => {
            setRefreshSignal((prev) => prev + 1);
          }}
          onOpenBaMachineTab={() => {
            navigateTo("/app/ba_machine");
          }}
        />
      )}
    </ConsoleProviders>
  );
}
export default App;
