import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { DateInput } from "@astryxdesign/core/DateInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  apiRequestText,
  buildCommandLiveWsUrl,
  clearLivingInLeave,
  downloadCommandKpiDrilldown,
  downloadCommandReport,
  fetchCommandKpiDrilldown,
  fetchLivingInTracker,
  formatIstTimestamp,
  setLivingInLeave,
  setLivingInManualPresence,
  updateLivingInCutoff,
} from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type CommandKpiBoxKey,
  type CommandKpiDrilldownResponse,
  type CommandLogSearchItem,
  type DailyInOutReportResponse,
  type EnteredNotExitedItem,
  type IdentityDetailResponse,
  type LivePresenceSummaryResponse,
  type LivingInPersonItem,
  type LivingInTrackerResponse,
  type OperatorMeResponse,
  type PunchDecision,
  type VehicleDetailResponse,
  type VisitorPassResponse,
  type WatchdogAlertResponse,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";
import { PerimeterTopologyMap } from "../components/PerimeterTopologyMap";
import type { AppTabId } from "../App";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import { Time24Input } from "../components/Time24Input";
import {
  DownloadIcon,
  PlusIcon,
  RefreshIcon,
  SearchIcon,
  ShieldIcon,
  VehicleIcon,
  VisitorPassIcon,
} from "../components/Icons";
import {
  humanCategoryLabel,
  humanGateLabel,
  humanResidencyLabel,
  PUNCH_DECISION_LABELS,
  RESIDENCY_LABELS,
  toIsoDateString,
  toIsoTimeString,
  VERIFY_METHOD_LABELS,
  WATCHDOG_KIND_LABELS,
} from "../utils/humanLabels";

interface CommandDashboardTabProps {
  me: OperatorMeResponse;
  token: string;
  manualCheckoutRequiresTicket: boolean;
  refreshSignal?: number;
  onNavigateTab?: (tab: AppTabId) => void;
  onInspectEntity: (entity: InspectedEntity) => void;
}

type InsideFilterTab =
  | "EXTERNAL_STAFF"
  | "OVERSTAYS"
  | "ALL_INSIDE"
  | "VISITORS"
  | "VEHICLES";

const PROPORTION_COLORS = [
  "#38bdf8",
  "#10b981",
  "#f59e0b",
  "#a78bfa",
  "#f472b6",
  "#fb7185",
];

export function CommandDashboardTab({
  me,
  token,
  manualCheckoutRequiresTicket,
  refreshSignal = 0,
  onNavigateTab,
  onInspectEntity,
}: CommandDashboardTabProps) {
  const [summary, setSummary] = useState<LivePresenceSummaryResponse | null>(null);
  const [insideRows, setInsideRows] = useState<EnteredNotExitedItem[]>([]);
  const [alerts, setAlerts] = useState<WatchdogAlertResponse[]>([]);
  const [dailyReport, setDailyReport] = useState<DailyInOutReportResponse | null>(
    null
  );
  const [logItems, setLogItems] = useState<CommandLogSearchItem[]>([]);

  const [insideFilter, setInsideFilter] =
    useState<InsideFilterTab>("EXTERNAL_STAFF");
  const [residencyRosterFilter, setResidencyRosterFilter] = useState<string>("");
  const [gateRosterFilter, setGateRosterFilter] = useState<string>("");
  const [zoneRosterFilter, setZoneRosterFilter] = useState<string>("");
  const [reportDate, setReportDate] = useState<string>("");

  const [searchName, setSearchName] = useState("");
  const [searchGate, setSearchGate] = useState("");
  const [searchUnit, setSearchUnit] = useState("");
  const [searchDecision, setSearchDecision] = useState<string>("");
  const [searchResidency, setSearchResidency] = useState<string>("");
  const [searchFromTime, setSearchFromTime] = useState<string>("");
  const [searchToTime, setSearchToTime] = useState<string>("");

  const [kpiPopup, setKpiPopup] = useState<CommandKpiDrilldownResponse | null>(
    null
  );
  const [kpiLoading, setKpiLoading] = useState(false);
  const [kpiSearchFilter, setKpiSearchFilter] = useState("");
  const [kpiGateFilter, setKpiGateFilter] = useState("");
  const [kpiResidencyFilter, setKpiResidencyFilter] = useState("");
  const [kpiExporting, setKpiExporting] = useState(false);

  const [livingInOpen, setLivingInOpen] = useState(false);
  const [livingInTracker, setLivingInTracker] =
    useState<LivingInTrackerResponse | null>(null);
  const [livingInLoading, setLivingInLoading] = useState(false);
  const [livingInFilter, setLivingInFilter] = useState<string>("OUTSIDE");
  const [livingInCutoffInput, setLivingInCutoffInput] = useState("22:00");
  const [leaveTarget, setLeaveTarget] = useState<LivingInPersonItem | null>(null);
  const [leaveFromDate, setLeaveFromDate] = useState(() =>
    new Date().toISOString().slice(0, 10)
  );
  const [leaveUntilDate, setLeaveUntilDate] = useState(() =>
    new Date(Date.now() + 7 * 86_400_000).toISOString().slice(0, 10)
  );
  const [leaveReason, setLeaveReason] = useState("Annual Leave / Course");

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
  const [liveWsStatus, setLiveWsStatus] = useState<"connecting" | "connected" | "polling">(
    "connecting"
  );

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

  const excludeResidents = insideFilter !== "ALL_INSIDE";
  const overstayOnly = insideFilter === "OVERSTAYS";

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
              residency_type: searchResidency || undefined,
              from_time_ist: searchFromTime || undefined,
              to_time_ist: searchToTime || undefined,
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
      setErrorMsg(formatOperatorError(err, "Failed to load command telemetry"));
    } finally {
      setLoading(false);
    }
  }, [
    excludeResidents,
    overstayOnly,
    reportDate,
    searchDecision,
    searchFromTime,
    searchGate,
    searchName,
    searchResidency,
    searchToTime,
    searchUnit,
    token,
  ]);

  useEffect(() => {
    void loadCommandData();
  }, [loadCommandData, refreshSignal]);

  const loadCommandDataRef = useRef(loadCommandData);

  useEffect(() => {
    loadCommandDataRef.current = loadCommandData;
  }, [loadCommandData]);

  useEffect(() => {
    let cancelled = false;
    let socket: WebSocket | null = null;
    let reconnectTimer: number | null = null;
    let debounceTimer: number | null = null;

    const triggerLiveRefresh = () => {
      if (cancelled || debounceTimer !== null) {
        return;
      }
      debounceTimer = window.setTimeout(() => {
        debounceTimer = null;
        if (!cancelled) {
          void loadCommandDataRef.current();
        }
      }, 250);
    };

    const connectLiveWs = () => {
      if (cancelled) {
        return;
      }
      setLiveWsStatus("connecting");
      const ws = new WebSocket(buildCommandLiveWsUrl(token));
      socket = ws;

      ws.onopen = () => {
        if (!cancelled) {
          setLiveWsStatus("connected");
        }
      };

      ws.onmessage = (event) => {
        if (cancelled) {
          return;
        }
        try {
          const parsed = JSON.parse(String(event.data)) as {
            event_kind?: string;
            personnel_banner?: { decision?: string } | null;
          };
          if (parsed.event_kind === "HEARTBEAT_STATE") {
            return;
          }
          if (
            parsed.event_kind === "PERSONNEL_PUNCH" &&
            parsed.personnel_banner?.decision === "DUPLICATE_IGNORED"
          ) {
            return;
          }
          triggerLiveRefresh();
        } catch {
          triggerLiveRefresh();
        }
      };

      ws.onerror = () => {
        ws.close();
      };

      ws.onclose = () => {
        if (cancelled) {
          return;
        }
        setLiveWsStatus("polling");
        reconnectTimer = window.setTimeout(connectLiveWs, 3000);
      };
    };

    connectLiveWs();

    const fallbackPollTimer = window.setInterval(() => {
      if (!cancelled && document.visibilityState !== "hidden") {
        void loadCommandDataRef.current();
      }
    }, 15000);

    const handleVisibilityChange = () => {
      if (!cancelled && document.visibilityState === "visible") {
        void loadCommandDataRef.current();
      }
    };
    document.addEventListener("visibilitychange", handleVisibilityChange);

    return () => {
      cancelled = true;
      document.removeEventListener("visibilitychange", handleVisibilityChange);
      window.clearInterval(fallbackPollTimer);
      if (reconnectTimer !== null) {
        window.clearTimeout(reconnectTimer);
      }
      if (debounceTimer !== null) {
        window.clearTimeout(debounceTimer);
      }
      if (socket && socket.readyState !== WebSocket.CLOSED) {
        socket.close();
      }
    };
  }, [token]);

  const filteredInsideRows = useMemo(() => {
    let rows = insideRows;
    if (insideFilter === "VISITORS") {
      rows = rows.filter((r) => r.subject_kind === "VISITOR_PASS");
    } else if (insideFilter === "VEHICLES") {
      rows = rows.filter((r) => r.subject_kind === "VEHICLE");
    }
    if (gateRosterFilter) {
      rows = rows.filter((r) => r.gate_id === gateRosterFilter);
    }
    if (residencyRosterFilter) {
      rows = rows.filter((r) => r.residency_type === residencyRosterFilter);
    }
    if (zoneRosterFilter) {
      rows = rows.filter((r) => {
        const g = (r.gate_id || "PASS_SECTION").toUpperCase();
        if (zoneRosterFilter === "ZONE_BC_TECHNICAL") {
          return (
            g === "G5_TECH" ||
            g === "G6_WELFARE" ||
            g === "G7_TARANG" ||
            r.category_or_zone === "TECHNICAL_RED"
          );
        }
        if (zoneRosterFilter === "SCHOOL_AMBER") {
          return g === "G4_KV_SCHOOL" || r.category_or_zone === "SCHOOL_AMBER";
        }
        return (
          g !== "G5_TECH" &&
          g !== "G6_WELFARE" &&
          g !== "G7_TARANG" &&
          g !== "G4_KV_SCHOOL" &&
          r.category_or_zone !== "TECHNICAL_RED" &&
          r.category_or_zone !== "SCHOOL_AMBER"
        );
      });
    }
    return rows;
  }, [
    gateRosterFilter,
    insideFilter,
    insideRows,
    residencyRosterFilter,
    zoneRosterFilter,
  ]);

  const categoryBreakdown = useMemo(() => {
    if (!summary) return [];
    const entries = Object.entries(summary.by_category_inside ?? {}).filter(
      ([, count]) => count > 0
    );
    const total = entries.reduce((acc, [, count]) => acc + count, 0) || 1;
    return entries.map(([cat, count], idx) => ({
      cat,
      label: humanCategoryLabel(cat),
      count,
      pct: Math.max(4, Math.round((count / total) * 100)),
      color: PROPORTION_COLORS[idx % PROPORTION_COLORS.length] ?? "#38bdf8",
    }));
  }, [summary]);

  async function openRowInspector(row: EnteredNotExitedItem) {
    try {
      if (row.subject_kind === "IDENTITY") {
        const data = await apiRequest<IdentityDetailResponse>(
          `/api/v1/identities/${row.subject_id}`,
          { token }
        );
        onInspectEntity({ kind: "IDENTITY", data });
      } else if (row.subject_kind === "VISITOR_PASS") {
        const data = await apiRequest<VisitorPassResponse>(
          `/api/v1/visitors/passes/${row.subject_id}`,
          { token }
        );
        onInspectEntity({ kind: "VISITOR_PASS", data });
      } else {
        const data = await apiRequest<VehicleDetailResponse>(
          `/api/v1/vehicles/${row.subject_id}`,
          { token }
        );
        onInspectEntity({ kind: "VEHICLE", data });
      }
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to open entity inspector"));
    }
  }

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
        `Checked out ${resp.identifier_code} (${resp.resulting_state}) at ${humanGateLabel(checkoutGate)}`
      );
      setCheckoutTarget(null);
      setPendingTicketModal(false);
      await loadCommandData();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Manual checkout failed"));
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
        `Overstay sweep completed: ${created.length} new alert(s) raised`
      );
      await loadCommandData();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Watchdog sweep failed"));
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
      setStatusMsg(
        action === "acknowledge"
          ? "Watchdog alert acknowledged"
          : "Watchdog alert resolved"
      );
      await loadCommandData();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, `Alert ${action} failed`));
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
      setErrorMsg(formatOperatorError(err, "Evacuation CSV export failed"));
    }
  }

  async function handleExportCommandDoc(format: "pdf" | "docx" | "xlsx") {
    setErrorMsg(null);
    const activeDate = reportDate || new Date().toISOString().slice(0, 10);
    const fromTimeIso = searchFromTime
      ? `${activeDate}T${searchFromTime.slice(0, 5)}:00+05:30`
      : undefined;
    const toTimeIso = searchToTime
      ? `${activeDate}T${searchToTime.slice(0, 5)}:59+05:30`
      : undefined;
    try {
      await downloadCommandReport(
        format,
        {
          kind: "logs",
          gate_id: searchGate || undefined,
          unit_or_org: searchUnit.trim() || undefined,
          decision: searchDecision || undefined,
          residency_type: searchResidency || undefined,
          from_time: fromTimeIso,
          to_time: toTimeIso,
          name: searchName.trim() || undefined,
        },
        token
      );
      setStatusMsg(`Exported station gate log report (.${format.toUpperCase()}).`);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, `Failed to export .${format} report`));
    }
  }

  async function handleOpenKpiPopup(
    boxKey: CommandKpiBoxKey,
    overrides?: { search?: string; gate?: string; residency?: string }
  ) {
    setKpiLoading(true);
    setErrorMsg(null);
    const effSearch =
      overrides?.search !== undefined ? overrides.search : "";
    const effGate = overrides?.gate !== undefined ? overrides.gate : "";
    const effRes =
      overrides?.residency !== undefined
        ? overrides.residency
        : residencyRosterFilter;
    if (overrides === undefined) {
      setKpiSearchFilter("");
      setKpiGateFilter("");
      setKpiResidencyFilter(residencyRosterFilter || "");
    }
    try {
      const resp = await fetchCommandKpiDrilldown(
        boxKey,
        {
          residency_type: effRes || undefined,
          gate_id: effGate || undefined,
          search: effSearch.trim() || undefined,
        },
        token
      );
      setKpiPopup(resp);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to load KPI breakdown"));
    } finally {
      setKpiLoading(false);
    }
  }

  async function handleExportKpiPopup(format: "pdf" | "xlsx") {
    if (!kpiPopup) return;
    setKpiExporting(true);
    setErrorMsg(null);
    try {
      await downloadCommandKpiDrilldown(
        kpiPopup.box_key as CommandKpiBoxKey,
        format,
        {
          residency_type: kpiResidencyFilter || undefined,
          gate_id: kpiGateFilter || undefined,
          search: kpiSearchFilter.trim() || undefined,
        },
        token
      );
      setStatusMsg(`Exported ${kpiPopup.title} (.${format.toUpperCase()}).`);
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, `Failed to export .${format.toUpperCase()} roster`)
      );
    } finally {
      setKpiExporting(false);
    }
  }

  async function loadLivingInDialog(presenceFilter = livingInFilter) {
    setLivingInLoading(true);
    setErrorMsg(null);
    try {
      const resp = await fetchLivingInTracker(
        presenceFilter === "ALL" ? undefined : { presence_state: presenceFilter },
        token
      );
      setLivingInTracker(resp);
      setLivingInCutoffInput(resp.cutoff_time_ist);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to load Living-In tracker"));
    } finally {
      setLivingInLoading(false);
    }
  }

  async function handleOpenLivingInTracker() {
    setLivingInOpen(true);
    await loadLivingInDialog(livingInFilter);
  }

  async function handleLivingInPresenceToggle(
    item: LivingInPersonItem,
    targetState: "INSIDE" | "OUTSIDE"
  ) {
    setLivingInLoading(true);
    setErrorMsg(null);
    try {
      await setLivingInManualPresence(
        item.identity_id,
        {
          target_presence: targetState,
          gate_id: "PASS_SECTION",
          reason_note: `Living-In manual ${targetState} from Station Command`,
        },
        token
      );
      setStatusMsg(`Marked ${item.full_name} as ${targetState}.`);
      await Promise.all([loadLivingInDialog(livingInFilter), loadCommandData()]);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to update Living-In presence"));
    } finally {
      setLivingInLoading(false);
    }
  }

  async function handleSaveLivingInLeave() {
    if (!leaveTarget) return;
    setLivingInLoading(true);
    setErrorMsg(null);
    try {
      await setLivingInLeave(
        leaveTarget.identity_id,
        {
          leave_from: `${leaveFromDate}T00:00:00+05:30`,
          leave_until: `${leaveUntilDate}T23:59:59+05:30`,
          reason: leaveReason.trim() || "Station Leave / Holiday",
        },
        token
      );
      setStatusMsg(
        `Saved Leave/Holiday exemption for ${leaveTarget.full_name} (${leaveFromDate} to ${leaveUntilDate}).`
      );
      setLeaveTarget(null);
      await Promise.all([loadLivingInDialog(livingInFilter), loadCommandData()]);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to save leave exemption"));
    } finally {
      setLivingInLoading(false);
    }
  }

  async function handleClearLeave(item: LivingInPersonItem) {
    setLivingInLoading(true);
    setErrorMsg(null);
    try {
      await clearLivingInLeave(item.identity_id, token);
      setStatusMsg(`Cleared leave exemption for ${item.full_name}.`);
      await Promise.all([loadLivingInDialog(livingInFilter), loadCommandData()]);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to clear leave exemption"));
    } finally {
      setLivingInLoading(false);
    }
  }

  async function handleUpdateCutoff() {
    if (!livingInCutoffInput) return;
    setLivingInLoading(true);
    setErrorMsg(null);
    try {
      const updated = await updateLivingInCutoff(
        {
          cutoff_time_ist: livingInCutoffInput,
          change_summary: "Updated from Station Live Command",
        },
        token
      );
      setStatusMsg(`Updated Living-In night curfew cutoff to ${updated.cutoff_time_ist} IST.`);
      await Promise.all([loadLivingInDialog(livingInFilter), loadCommandData()]);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to update cutoff time"));
    } finally {
      setLivingInLoading(false);
    }
  }

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>Station Live Command</Heading>
          <Text type="supporting" color="secondary">
            Live base headcount, gate occupancy telemetry &amp; Entered-Not-Exited ledger
          </Text>
        </VStack>
        <HStack gap={2} wrap="wrap">
          {onNavigateTab && (
            <>
              <Button
                size="sm"
                variant="primary"
                icon={<PlusIcon width={14} height={14} />}
                label="Create / Renew Pass"
                onClick={() => onNavigateTab("enrollment")}
              />
              <Button
                size="sm"
                variant="secondary"
                icon={<VisitorPassIcon width={14} height={14} />}
                label="Visitors & 200-RFID"
                onClick={() => onNavigateTab("visitors")}
              />
              <Button
                size="sm"
                variant="secondary"
                icon={<VehicleIcon width={14} height={14} />}
                label="Vehicle Lookup"
                onClick={() => onNavigateTab("vehicles")}
              />
              <Button
                size="sm"
                variant="secondary"
                icon={<ShieldIcon width={14} height={14} />}
                label="Record BA Check"
                onClick={() => onNavigateTab("visitors")}
              />
            </>
          )}
          {canExportReports && (
            <HStack gap={1.5} wrap="wrap">
              <Button
                size="sm"
                variant="secondary"
                icon={<DownloadIcon width={14} height={14} />}
                label="Download Evacuation Roll CSV"
                onClick={() => void handleDownloadEvacuationCsv()}
              />
              <Button
                size="sm"
                variant="secondary"
                label="PDF"
                onClick={() => void handleExportCommandDoc("pdf")}
              />
              <Button
                size="sm"
                variant="secondary"
                label="Word"
                onClick={() => void handleExportCommandDoc("docx")}
              />
              <Button
                size="sm"
                variant="secondary"
                label="Excel"
                onClick={() => void handleExportCommandDoc("xlsx")}
              />
            </HStack>
          )}
          <HStack gap={1} vAlign="center">
            <StatusDot
              variant={liveWsStatus === "connected" ? "success" : "warning"}
              isPulsing={liveWsStatus === "connected"}
              label={
                liveWsStatus === "connected"
                  ? "Live WebSocket sync connected"
                  : "Auto-polling every 15 seconds"
              }
            />
            <Text type="supporting" color="secondary">
              {liveWsStatus === "connected" ? "Live Sync" : "Auto-Refresh (15s)"}
            </Text>
          </HStack>
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            isLoading={loading}
            label={loading ? "Refreshing..." : "Refresh"}
            onClick={() => void loadCommandData()}
          />
        </HStack>
      </HStack>
      </div>

      <FeedbackBanner
        statusMsg={statusMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      {summary && (
        <Card padding={4}>
          <VStack gap={3}>
            <Grid columns={{ minWidth: 200 }} gap={3}>
              <Card
                padding={3}
                variant="muted"
                className="afs-kpi-clickable"
                role="button"
                tabIndex={0}
                aria-label="Total Inside Base details"
                onClick={() => void handleOpenKpiPopup("TOTAL_IDENTITIES_INSIDE")}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    void handleOpenKpiPopup("TOTAL_IDENTITIES_INSIDE");
                  }
                }}
              >
                <VStack gap={1}>
                  <Text type="supporting" weight="bold">
                    TOTAL INSIDE BASE
                  </Text>
                  <Heading level={2}>{summary.total_identities_inside}</Heading>
                  <Text type="supporting" color="secondary">
                    {summary.quarter_residents_inside} Quarter Residents ·{" "}
                    {summary.outside_workers_inside} External Staff
                  </Text>
                </VStack>
              </Card>

              <Card
                padding={3}
                variant={
                  (summary.living_in_overdue_outside ?? 0) > 0
                    ? "yellow"
                    : "muted"
                }
                className="afs-kpi-clickable"
                role="button"
                tabIndex={0}
                aria-label="Living In Cpl and Below tracker and book out details"
                onClick={() => void handleOpenLivingInTracker()}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    void handleOpenLivingInTracker();
                  }
                }}
              >
                <VStack gap={1}>
                  <Text type="supporting" weight="bold">
                    LIVING IN (CPL &amp; BELOW)
                  </Text>
                  <Heading level={2}>
                    {summary.living_in_book_out ??
                      Math.max(
                        0,
                        (summary.living_in_outside ?? 0) -
                          (summary.living_in_on_leave_outside ?? 0)
                      )}{" "}
                    Book Out / {summary.living_in_total ?? 0} Total
                  </Heading>
                  <HStack gap={1} wrap="wrap">
                    <Badge
                      variant="green"
                      label={`In: ${summary.living_in_inside ?? 0}`}
                    />
                    <Badge
                      variant="blue"
                      label={`Leave (Excl.): ${summary.living_in_on_leave_outside ?? 0}`}
                    />
                    <Badge
                      variant={
                        (summary.living_in_overdue_outside ?? 0) > 0
                          ? "red"
                          : "neutral"
                      }
                      label={`Post-${summary.living_in_cutoff_time_ist ?? "20:00"}: ${summary.living_in_overdue_outside ?? 0}`}
                    />
                  </HStack>
                </VStack>
              </Card>

              <Card
                padding={3}
                variant="muted"
                className="afs-kpi-clickable"
                role="button"
                tabIndex={0}
                aria-label="External Workers and Staff inside details"
                onClick={() => void handleOpenKpiPopup("OUTSIDE_WORKERS_INSIDE")}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    void handleOpenKpiPopup("OUTSIDE_WORKERS_INSIDE");
                  }
                }}
              >
                <VStack gap={1}>
                  <Text type="supporting" weight="bold">
                    EXTERNAL WORKERS &amp; STAFF
                  </Text>
                  <Heading level={2}>{summary.outside_workers_inside}</Heading>
                  <Text type="supporting" color="secondary">
                    Contractors, Domestic &amp; Civil Enclave Inside
                  </Text>
                </VStack>
              </Card>

              <Card
                padding={3}
                variant="muted"
                className="afs-kpi-clickable"
                role="button"
                tabIndex={0}
                aria-label="Active Visitors by Zone details"
                onClick={() => void handleOpenKpiPopup("ACTIVE_VISITORS_INSIDE")}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    void handleOpenKpiPopup("ACTIVE_VISITORS_INSIDE");
                  }
                }}
              >
                <VStack gap={1}>
                  <Text type="supporting" weight="bold">
                    ACTIVE VISITORS BY ZONE
                  </Text>
                  <Heading level={2}>{summary.active_visitors_inside}</Heading>
                  <HStack gap={1} wrap="wrap">
                    <Badge
                      variant="green"
                      label={`Domestic: ${summary.visitors_by_zone.DOMESTIC_GREEN ?? 0}`}
                    />
                    <Badge
                      variant="yellow"
                      label={`School: ${summary.visitors_by_zone.SCHOOL_AMBER ?? 0}`}
                    />
                    <Badge
                      variant="red"
                      label={`Tech Red: ${summary.visitors_by_zone.TECHNICAL_RED ?? 0}`}
                    />
                  </HStack>
                </VStack>
              </Card>

              <Card
                padding={3}
                variant={summary.critical_watchdog_alerts > 0 ? "red" : "muted"}
                className="afs-kpi-clickable"
                role="button"
                tabIndex={0}
                aria-label="Vehicles and Watchdog Alerts details"
                onClick={() =>
                  void handleOpenKpiPopup(
                    summary.open_watchdog_alerts > 0 ? "OPEN_ALERTS" : "VEHICLES_INSIDE"
                  )
                }
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    void handleOpenKpiPopup(
                      summary.open_watchdog_alerts > 0 ? "OPEN_ALERTS" : "VEHICLES_INSIDE"
                    );
                  }
                }}
              >
                <VStack gap={1}>
                  <HStack hAlign="between" vAlign="center">
                    <Text type="supporting" weight="bold">
                      VEHICLES &amp; WATCHDOG ALERTS
                    </Text>
                    <StatusDot
                      variant={
                        summary.critical_watchdog_alerts > 0
                          ? "error"
                          : summary.open_watchdog_alerts > 0
                            ? "warning"
                            : "success"
                      }
                      isPulsing={summary.critical_watchdog_alerts > 0}
                      label="Watchdog status"
                    />
                  </HStack>
                  <Heading level={2}>
                    {summary.vehicles_inside} Vehicles ·{" "}
                    {summary.open_watchdog_alerts} Alerts
                  </Heading>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={1}>
                    <Text type="supporting" color="secondary">
                      {summary.critical_watchdog_alerts} Critical Overstays
                    </Text>
                    <Button
                      size="sm"
                      variant="ghost"
                      label="Vehicles"
                      onClick={(e) => {
                        e?.stopPropagation?.();
                        void handleOpenKpiPopup("VEHICLES_INSIDE");
                      }}
                    />
                  </HStack>
                </VStack>
              </Card>

              <Card
                padding={3}
                variant={(summary.tech_area_still_not_out_count ?? 0) > 0 ? "red" : "muted"}
                className="afs-kpi-clickable"
                role="button"
                tabIndex={0}
                aria-label="Technical Area Still Not Out details"
                onClick={() => void handleOpenKpiPopup("TECH_AREA_STILL_NOT_OUT")}
                onKeyDown={(e) => {
                  if (e.key === "Enter" || e.key === " ") {
                    e.preventDefault();
                    void handleOpenKpiPopup("TECH_AREA_STILL_NOT_OUT");
                  }
                }}
              >
                <VStack gap={1}>
                  <Text type="supporting" weight="bold">
                    TECHNICAL AREA — STILL NOT OUT
                  </Text>
                  <Heading level={2}>
                    {summary.tech_area_still_not_out_count ?? 0}
                  </Heading>
                  <Text type="supporting" color="secondary">
                    Shift / pass expired in Tech Area without exit (excl. 24h)
                  </Text>
                </VStack>
              </Card>
            </Grid>

            {categoryBreakdown.length > 0 && (
              <VStack gap={1.5}>
                <Text type="supporting" weight="semibold">
                  On-Base Category Composition
                </Text>
                <div className="afs-prop-bar" aria-label="On-base breakdown">
                  {categoryBreakdown.map((seg) => (
                    <div
                      key={seg.cat}
                      className="afs-prop-seg"
                      style={{
                        width: `${seg.pct}%`,
                        backgroundColor: seg.color,
                      }}
                      title={`${seg.label}: ${seg.count}`}
                    />
                  ))}
                </div>
                <HStack gap={2} wrap="wrap">
                  {categoryBreakdown.map((seg) => (
                    <Badge
                      key={seg.cat}
                      variant="neutral"
                      label={`${seg.label}: ${seg.count}`}
                    />
                  ))}
                </HStack>
              </VStack>
            )}
          </VStack>
        </Card>
      )}

      {/* Live Zone-Wise Occupancy */}
      {summary?.zone_occupancy && (
        <VStack gap={2}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <Heading level={3}>Live Zone-Wise Occupancy</Heading>
            {zoneRosterFilter && (
              <Button
                size="sm"
                variant="secondary"
                label={`Clear Zone Filter (${summary.zone_occupancy[zoneRosterFilter]?.label ?? zoneRosterFilter})`}
                onClick={() => setZoneRosterFilter("")}
              />
            )}
          </HStack>
          <Grid columns={{ minWidth: 220 }} gap={3}>
            {[
              "ZONE_A_DOMESTIC",
              "SCHOOL_AMBER",
              "ZONE_BC_TECHNICAL",
            ]
              .map((zid) => summary.zone_occupancy?.[zid])
              .filter((z): z is NonNullable<typeof z> => Boolean(z))
              .map((zone) => {
                const isSelected = zoneRosterFilter === zone.zone_id;
                const badgeVariant: "green" | "yellow" | "red" | "blue" =
                  zone.tone === "amber"
                    ? "yellow"
                    : zone.tone === "red"
                      ? "red"
                      : zone.tone === "blue"
                        ? "blue"
                        : "green";
                return (
                  <Card key={zone.zone_id} padding={3}>
                    <VStack gap={2}>
                      <HStack hAlign="between" vAlign="center" gap={2}>
                        <Badge variant={badgeVariant} label={zone.label} />
                        {zone.overstays > 0 && (
                          <Badge
                            variant="red"
                            label={`${zone.overstays} overstay${zone.overstays > 1 ? "s" : ""}`}
                          />
                        )}
                      </HStack>
                      <HStack hAlign="between" vAlign="end" gap={2}>
                        <Heading level={2}>{zone.total_inside}</Heading>
                        <Text type="supporting" color="secondary">
                          inside now
                        </Text>
                      </HStack>
                      <HStack gap={2} wrap="wrap">
                        <Badge
                          variant="neutral"
                          label={`Personnel: ${zone.people_inside}`}
                        />
                        <Badge
                          variant="neutral"
                          label={`Visitors: ${zone.visitors_inside}`}
                        />
                        <Badge
                          variant="neutral"
                          label={`Vehicles: ${zone.vehicles_inside}`}
                        />
                      </HStack>
                      <Button
                        size="sm"
                        variant={isSelected ? "primary" : "secondary"}
                        label={
                          isSelected
                            ? "Filtering Ledger (Click to Reset)"
                            : "Filter Ledger by Zone"
                        }
                        onClick={() =>
                          setZoneRosterFilter((prev) =>
                            prev === zone.zone_id ? "" : zone.zone_id
                          )
                        }
                      />
                    </VStack>
                  </Card>
                );
              })}
          </Grid>
        </VStack>
      )}

      {/* AFS Sulur Perimeter Topology & Gate Access Map */}
      <PerimeterTopologyMap
        summary={summary}
        selectedGateFilter={gateRosterFilter}
        onSelectGateFilter={(gid) => setGateRosterFilter(gid)}
      />

      {/* Entered But Not Exited */}
      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <HStack gap={2} vAlign="center" wrap="wrap">
              <Heading level={3}>
                Entered But Not Exited ({filteredInsideRows.length})
              </Heading>
              {gateRosterFilter && (
                <Button
                  size="sm"
                  variant="secondary"
                  label={`Gate: ${gateRosterFilter} ×`}
                  onClick={() => setGateRosterFilter("")}
                />
              )}
              {zoneRosterFilter && (
                <Button
                  size="sm"
                  variant="secondary"
                  label={`Zone: ${summary?.zone_occupancy?.[zoneRosterFilter]?.label ?? zoneRosterFilter} ×`}
                  onClick={() => setZoneRosterFilter("")}
                />
              )}
            </HStack>
            <HStack gap={2} wrap="wrap" vAlign="end">
              <Selector
                placement="below"
                label="Residency Filter"
                size="sm"
                value={residencyRosterFilter}
                options={[
                  { value: "", label: "All Residencies" },
                  ...Object.entries(RESIDENCY_LABELS).map(([k, lbl]) => ({
                    value: k,
                    label: lbl,
                  })),
                ]}
                onChange={(v) => setResidencyRosterFilter(v ?? "")}
              />
              <SegmentedControl
                label="Filter On-Base Subjects"
                size="sm"
                value={insideFilter}
                onChange={(v) => setInsideFilter(v as InsideFilterTab)}
              >
              <SegmentedControlItem
                value="OVERSTAYS"
                label="Overstays Only"
              />
              <SegmentedControlItem
                value="EXTERNAL_STAFF"
                label="External Staff Inside"
              />
              <SegmentedControlItem
                value="ALL_INSIDE"
                label="All Residents & Staff"
              />
              <SegmentedControlItem
                value="VISITORS"
                label="Active Visitors"
              />
              <SegmentedControlItem
                value="VEHICLES"
                label="Vehicles"
              />
            </SegmentedControl>
            </HStack>
          </HStack>

          <Table density="compact" hasHover>
            <TableHeader>
              <TableRow>
                <TableHeaderCell>Subject</TableHeaderCell>
                <TableHeaderCell>Pass / Plate</TableHeaderCell>
                <TableHeaderCell>Category / Zone</TableHeaderCell>
                <TableHeaderCell>Unit / Host</TableHeaderCell>
                <TableHeaderCell>Entry Gate</TableHeaderCell>
                <TableHeaderCell>Time Inside</TableHeaderCell>
                <TableHeaderCell>Approved By</TableHeaderCell>
                <TableHeaderCell>Actions</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {filteredInsideRows.length === 0 ? (
                <TableRow>
                  <TableCell>
                    <Text color="secondary">
                      No matching subjects currently awaiting exit.
                    </Text>
                  </TableCell>
                  <TableCell />
                  <TableCell />
                  <TableCell />
                  <TableCell />
                  <TableCell />
                  <TableCell />
                  <TableCell />
                </TableRow>
              ) : (
                filteredInsideRows.map((row) => (
                  <TableRow key={`${row.subject_kind}-${row.subject_id}`}>
                    <TableCell>
                      <Button
                        size="sm"
                        variant="ghost"
                        label={row.display_name}
                        onClick={() => void openRowInspector(row)}
                      />
                    </TableCell>
                    <TableCell>
                      <Text type="code" weight="bold">
                        {row.identifier_code}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant="neutral"
                        label={humanCategoryLabel(row.category_or_zone)}
                      />
                    </TableCell>
                    <TableCell>{row.unit_or_host ?? "—"}</TableCell>
                    <TableCell>{humanGateLabel(row.gate_id)}</TableCell>
                    <TableCell>
                      <Badge
                        variant={row.is_overstay ? "red" : "green"}
                        label={`${row.duration_inside_minutes}m${row.is_overstay ? " OVERSTAY" : ""}`}
                      />
                    </TableCell>
                    <TableCell>{row.approved_by_summary}</TableCell>
                    <TableCell>
                      <HStack gap={1.5}>
                        <Button
                          size="sm"
                          variant="secondary"
                          label="Inspect"
                          onClick={() => void openRowInspector(row)}
                        />
                        {canManualCheckout && (
                          <Button
                            size="sm"
                            variant="primary"
                            label="Manual Checkout"
                            onClick={() => {
                              setCheckoutTarget(row);
                              setCheckoutGate(row.gate_id || "G2_MAIN");
                            }}
                          />
                        )}
                      </HStack>
                    </TableCell>
                  </TableRow>
                ))
              )}
            </TableBody>
          </Table>
        </VStack>
      </Card>

      {/* Watchdog Alerts & Daily IST Summary */}
      <Grid columns={{ minWidth: 400 }} gap={4}>
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <Heading level={3}>Overstay &amp; Late-Exit Watchdog Alerts</Heading>
              {canWatchdog && (
                <Button
                  size="sm"
                  variant="destructive"
                  label="Run Watchdog Sweep"
                  onClick={() => void handleRunSweep()}
                />
              )}
            </HStack>

            <Table density="compact" hasHover>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Subject</TableHeaderCell>
                  <TableHeaderCell>Alert</TableHeaderCell>
                  <TableHeaderCell>Status</TableHeaderCell>
                  <TableHeaderCell>Actions</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {alerts.length === 0 ? (
                  <TableRow>
                    <TableCell>
                      <Text color="secondary">
                        No watchdog alerts recorded.
                      </Text>
                    </TableCell>
                    <TableCell />
                    <TableCell />
                    <TableCell />
                  </TableRow>
                ) : (
                  alerts.map((al) => (
                    <TableRow key={al.id}>
                      <TableCell>
                        <VStack gap={0.5}>
                          <Text type="code" weight="bold">
                            {al.subject_code}
                          </Text>
                          <Text type="supporting" color="secondary">
                            {al.subject_display_name} ·{" "}
                            {humanGateLabel(al.gate_id)}
                          </Text>
                        </VStack>
                      </TableCell>
                      <TableCell>
                        <VStack gap={0.5}>
                          <Badge
                            variant={
                              al.severity === "CRITICAL" ? "red" : "yellow"
                            }
                            label={
                              WATCHDOG_KIND_LABELS[al.alert_kind] ??
                              al.alert_kind
                            }
                          />
                          <Text type="supporting">{al.detail_message}</Text>
                        </VStack>
                      </TableCell>
                      <TableCell>
                        <HStack gap={1} vAlign="center">
                          <StatusDot
                            variant={
                              al.status === "RESOLVED"
                                ? "neutral"
                                : al.status === "ACKNOWLEDGED"
                                  ? "warning"
                                  : "error"
                            }
                            label={al.status}
                          />
                          <Text size="sm">{al.status}</Text>
                        </HStack>
                      </TableCell>
                      <TableCell>
                        {canWatchdog && al.status !== "RESOLVED" ? (
                          <HStack gap={1.5}>
                            {al.status === "OPEN" && (
                              <Button
                                size="sm"
                                variant="secondary"
                                label="Ack"
                                onClick={() =>
                                  void handleAlertAction(al.id, "acknowledge")
                                }
                              />
                            )}
                            <Button
                              size="sm"
                              variant="primary"
                              label="Resolve"
                              onClick={() =>
                                void handleAlertAction(al.id, "resolve")
                              }
                            />
                          </HStack>
                        ) : (
                          <Text color="secondary">—</Text>
                        )}
                      </TableCell>
                    </TableRow>
                  ))
                )}
              </TableBody>
            </Table>
          </VStack>
        </Card>

        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <Heading level={3}>Daily Unit Report (IST)</Heading>
              <DateInput
                label="Report Date"
                isLabelHidden
                size="sm"
                format="system_date"
                presentation="native"
                value={toIsoDateString(reportDate)}
                onChange={(v) => setReportDate(v ?? "")}
              />
            </HStack>
            {dailyReport && (
              <>
                <Grid columns={{ minWidth: 110 }} gap={2}>
                  <Card padding={2} variant="muted">
                    <Text type="supporting">IN</Text>
                    <Heading level={3}>{dailyReport.total_accepted_in}</Heading>
                  </Card>
                  <Card padding={2} variant="muted">
                    <Text type="supporting">OUT</Text>
                    <Heading level={3}>{dailyReport.total_accepted_out}</Heading>
                  </Card>
                  <Card padding={2} variant="muted">
                    <Text type="supporting">60s Dup</Text>
                    <Heading level={3}>
                      {dailyReport.total_duplicate_ignored}
                    </Heading>
                  </Card>
                  <Card padding={2} variant="muted">
                    <Text type="supporting">Denied</Text>
                    <Heading level={3}>{dailyReport.total_denied}</Heading>
                  </Card>
                </Grid>
                <Table density="compact">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Unit / Org</TableHeaderCell>
                      <TableHeaderCell>IN</TableHeaderCell>
                      <TableHeaderCell>OUT</TableHeaderCell>
                      <TableHeaderCell>Denied</TableHeaderCell>
                      <TableHeaderCell>Inside</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {(dailyReport.unit_breakdown ?? []).map((u) => (
                      <TableRow key={u.unit_or_org}>
                        <TableCell>{u.unit_or_org}</TableCell>
                        <TableCell>
                          <Text type="code">{u.accepted_in_count}</Text>
                        </TableCell>
                        <TableCell>
                          <Text type="code">{u.accepted_out_count}</Text>
                        </TableCell>
                        <TableCell>
                          <Text type="code">{u.denied_count}</Text>
                        </TableCell>
                        <TableCell>
                          <Text type="code">{u.currently_inside_count}</Text>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </>
            )}
          </VStack>
        </Card>
      </Grid>

      {/* Multi-Parameter Gate Log Search */}
      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <Heading level={3}>Gate Transaction Log Search</Heading>
            <Button
              size="sm"
              variant="secondary"
              icon={<SearchIcon width={14} height={14} />}
              label="Search Logs"
              onClick={() => void loadCommandData()}
            />
          </HStack>
          <Grid columns={{ minWidth: 190 }} gap={2}>
            <TextInput
              label="Name / Pass"
              value={searchName}
              onChange={setSearchName}
              placeholder="Search name"
              hasClear
            />
            <Selector
              placement="below"
              label="Gate"
              value={searchGate}
              options={[
                { value: "", label: "All Station Gates" },
                ...STATION_GATES.map((g) => ({
                  value: g,
                  label: humanGateLabel(g),
                })),
              ]}
              onChange={(v) => setSearchGate(v ?? "")}
            />
            <TextInput
              label="Unit / Org"
              value={searchUnit}
              onChange={setSearchUnit}
              placeholder="e.g. 43 WING"
              hasClear
            />
            <Selector
              placement="below"
              label="Residency Classification"
              value={searchResidency}
              options={[
                { value: "", label: "All Residencies" },
                ...Object.entries(RESIDENCY_LABELS).map(([k, lbl]) => ({
                  value: k,
                  label: lbl,
                })),
              ]}
              onChange={(v) => setSearchResidency(v ?? "")}
            />
            <Time24Input
              label="From Time IST (24H)"
              value={searchFromTime || undefined}
              onChange={(v) => setSearchFromTime(v ? v.slice(0, 5) : "")}
              hasClear
            />
            <Time24Input
              label="To Time IST (24H)"
              value={searchToTime || undefined}
              onChange={(v) => setSearchToTime(v ? v.slice(0, 5) : "")}
              hasClear
            />
            <Selector
              placement="below"
              label="Decision"
              value={searchDecision}
              options={[
                { value: "", label: "All Decisions" },
                ...(Object.keys(PUNCH_DECISION_LABELS) as PunchDecision[]).map(
                  (d) => ({
                    value: d,
                    label: PUNCH_DECISION_LABELS[d],
                  })
                ),
              ]}
              onChange={(v) => setSearchDecision(v ?? "")}
            />
          </Grid>

          <Table density="compact">
            <TableHeader>
              <TableRow>
                <TableHeaderCell>Time (IST)</TableHeaderCell>
                <TableHeaderCell>Pass / Name</TableHeaderCell>
                <TableHeaderCell>Gate / Terminal</TableHeaderCell>
                <TableHeaderCell>Outcome</TableHeaderCell>
                <TableHeaderCell>Method</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {logItems.map((item) => (
                <TableRow key={item.id}>
                  <TableCell>
                    <Text type="code" size="sm">
                      {formatIstTimestamp(item.event_time)}
                    </Text>
                  </TableCell>
                  <TableCell>
                    <Text type="code" weight="bold">
                      {item.service_no_snapshot ?? item.device_pin}
                    </Text>{" "}
                    {item.full_name_snapshot ?? ""}
                  </TableCell>
                  <TableCell>
                    {humanGateLabel(item.gate_id)} · {item.device_display_name}
                  </TableCell>
                  <TableCell>
                    <Badge
                      variant={
                        item.decision.startsWith("ACCEPTED")
                          ? "green"
                          : item.decision === "DUPLICATE_IGNORED"
                            ? "yellow"
                            : "red"
                      }
                      label={
                        PUNCH_DECISION_LABELS[item.decision] ?? item.decision
                      }
                    />
                  </TableCell>
                  <TableCell>
                    <VStack gap={0.5}>
                      <Text>
                        {VERIFY_METHOD_LABELS[item.verify_method] ??
                          item.verify_method}
                      </Text>
                      {item.manual_action_by && (
                        <Badge label={item.manual_action_by} variant="yellow" />
                      )}
                    </VStack>
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </VStack>
      </Card>

      {/* Guided Manual Checkout Modal */}
      <Dialog
        isOpen={checkoutTarget !== null}
        onOpenChange={(open) => {
          if (!open) setCheckoutTarget(null);
        }}
        width={520}
        purpose="form"
        padding={0}
      >
        {checkoutTarget && (
          <Layout
            padding={4}
            header={
              <DialogHeader
                title="Guided Manual Gate Checkout"
                subtitle={`${checkoutTarget.identifier_code} — ${checkoutTarget.display_name}`}
                onOpenChange={(open) => {
                  if (!open) setCheckoutTarget(null);
                }}
              />
            }
            content={
              <LayoutContent>
                <VStack gap={3}>
                  <Selector
                    placement="below"
                    label="Exit Gate"
                    value={checkoutGate}
                    options={STATION_GATES.map((g) => ({
                      value: g,
                      label: humanGateLabel(g),
                    }))}
                    onChange={(v) => {
                      if (v) setCheckoutGate(v);
                    }}
                  />
                  <TextInput
                    label="Audit Reason (DPDP-Safe)"
                    value={checkoutReason}
                    onChange={setCheckoutReason}
                    isRequired
                  />
                </VStack>
              </LayoutContent>
            }
            footer={
              <LayoutFooter hasDivider>
                <HStack hAlign="end" gap={2} width="100%">
                  <Button
                    variant="secondary"
                    label="Cancel"
                    onClick={() => setCheckoutTarget(null)}
                  />
                  <Button
                    variant="primary"
                    label={
                      manualCheckoutRequiresTicket
                        ? "Authorize with Biometric Stamp & Checkout"
                        : "Confirm Manual Checkout"
                    }
                    onClick={() => {
                      if (manualCheckoutRequiresTicket) {
                        setPendingTicketModal(true);
                      } else {
                        void executeManualCheckout();
                      }
                    }}
                  />
                </HStack>
              </LayoutFooter>
            }
          />
        )}
      </Dialog>

      <BiometricApproverModal
        isOpen={pendingTicketModal}
        actionLabel={`Manual Checkout: ${checkoutTarget?.identifier_code ?? ""}`}
        expectedAction="PASS_APPROVAL"
        operatorRole={me.role}
        token={token}
        onConfirm={executeManualCheckout}
        onCancel={() => setPendingTicketModal(false)}
      />

      {/* Clickable KPI Box Drilldown Popup */}
      <Dialog
        isOpen={kpiPopup !== null}
        onOpenChange={(open) => {
          if (!open) setKpiPopup(null);
        }}
        width={780}
        padding={0}
      >
        {kpiPopup && (
          <Layout
            padding={4}
            header={
              <DialogHeader
                hasDivider
                title={`${kpiPopup.title} (${kpiPopup.total_count})`}
                subtitle="Live click-through breakdown with phone contact & quick inspector link"
                onOpenChange={(open) => {
                  if (!open) setKpiPopup(null);
                }}
              />
            }
            content={
              <LayoutContent>
                <VStack gap={3}>
                  <Grid columns={{ minWidth: 165, max: 4 }} gap={2} align="end">
                    <TextInput
                      label="Filter Name / Pass / Unit"
                      value={kpiSearchFilter}
                      onChange={setKpiSearchFilter}
                      placeholder="Search popup rows..."
                      hasClear
                      onEnter={() =>
                        void handleOpenKpiPopup(kpiPopup.box_key as CommandKpiBoxKey, {
                          search: kpiSearchFilter,
                          gate: kpiGateFilter,
                          residency: kpiResidencyFilter,
                        })
                      }
                    />
                    <Selector
                      placement="below"
                      label="Gate"
                      value={kpiGateFilter}
                      options={[
                        { value: "", label: "All Gates" },
                        ...STATION_GATES.map((g) => ({
                          value: g,
                          label: humanGateLabel(g),
                        })),
                      ]}
                      onChange={(v) => {
                        const nextGate = v ?? "";
                        setKpiGateFilter(nextGate);
                        void handleOpenKpiPopup(kpiPopup.box_key as CommandKpiBoxKey, {
                          search: kpiSearchFilter,
                          gate: nextGate,
                          residency: kpiResidencyFilter,
                        });
                      }}
                    />
                    <Selector
                      placement="below"
                      label="Residency"
                      value={kpiResidencyFilter}
                      options={[
                        { value: "", label: "All Residencies" },
                        ...Object.entries(RESIDENCY_LABELS).map(([k, lbl]) => ({
                          value: k,
                          label: lbl,
                        })),
                      ]}
                      onChange={(v) => {
                        const nextRes = v ?? "";
                        setKpiResidencyFilter(nextRes);
                        void handleOpenKpiPopup(kpiPopup.box_key as CommandKpiBoxKey, {
                          search: kpiSearchFilter,
                          gate: kpiGateFilter,
                          residency: nextRes,
                        });
                      }}
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<SearchIcon width={13} height={13} />}
                      label="Apply Filter"
                      isLoading={kpiLoading}
                      onClick={() =>
                        void handleOpenKpiPopup(kpiPopup.box_key as CommandKpiBoxKey, {
                          search: kpiSearchFilter,
                          gate: kpiGateFilter,
                          residency: kpiResidencyFilter,
                        })
                      }
                    />
                  </Grid>
                  {kpiLoading && <Text size="sm">Loading live details...</Text>}
                      {(kpiPopup.alerts ?? []).length > 0 && (
                        <VStack gap={1.5}>
                          {(kpiPopup.alerts ?? []).map((al) => (
                            <Card key={al.id} padding={2} variant="yellow">
                              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                                <VStack gap={0.5}>
                                  <Text weight="semibold">
                                    {al.subject_display_name} ({al.subject_code})
                                  </Text>
                                  <Text size="sm" color="secondary">
                                    {al.detail_message}
                                  </Text>
                                </VStack>
                                {canWatchdog && (
                                  <Button
                                    size="sm"
                                    variant="secondary"
                                    label="Acknowledge"
                                    onClick={() => {
                                      setKpiPopup(null);
                                      void handleAlertAction(al.id, "acknowledge");
                                    }}
                                  />
                                )}
                              </HStack>
                            </Card>
                          ))}
                        </VStack>
                      )}
                      {(kpiPopup.living_in_items ?? []).length > 0 && (
                        <Table density="compact" hasHover>
                          <TableHeader>
                            <TableRow>
                              <TableHeaderCell>Pass Code</TableHeaderCell>
                              <TableHeaderCell>Rank &amp; Name</TableHeaderCell>
                              <TableHeaderCell>Phone &amp; Unit</TableHeaderCell>
                              <TableHeaderCell>Status</TableHeaderCell>
                            </TableRow>
                          </TableHeader>
                          <TableBody>
                            {(kpiPopup.living_in_items ?? []).map((li) => (
                              <TableRow key={li.identity_id}>
                                <TableCell>
                                  <Text type="code" weight="bold">
                                    {li.display_pass_code}
                                  </Text>
                                </TableCell>
                                <TableCell>
                                  {li.rank_or_title ? `${li.rank_or_title} ` : ""}
                                  {li.full_name}
                                </TableCell>
                                <TableCell>
                                  {li.phone ?? "No phone"} · {li.unit_or_org ?? "—"}
                                </TableCell>
                                <TableCell>{li.presence_state}</TableCell>
                              </TableRow>
                            ))}
                          </TableBody>
                        </Table>
                      )}
                      <Table density="compact" hasHover>
                    <TableHeader>
                      <TableRow>
                        <TableHeaderCell>Pass / Plate</TableHeaderCell>
                        <TableHeaderCell>Name / Category</TableHeaderCell>
                        <TableHeaderCell>Unit / Residency</TableHeaderCell>
                        <TableHeaderCell>Phone Contact</TableHeaderCell>
                        <TableHeaderCell>Last Gate</TableHeaderCell>
                        <TableHeaderCell>Action</TableHeaderCell>
                      </TableRow>
                    </TableHeader>
                    <TableBody>
                      {kpiPopup.items.map((item) => (
                        <TableRow key={`${item.subject_kind}-${item.subject_id}`}>
                          <TableCell>
                            <Text type="code" weight="bold">
                              {item.identifier_code}
                            </Text>
                          </TableCell>
                          <TableCell>
                            <VStack gap={0.5}>
                              <Text weight="semibold">{item.display_name}</Text>
                              <Text size="sm" color="secondary">
                                {humanCategoryLabel(item.category_or_zone)}
                              </Text>
                            </VStack>
                          </TableCell>
                          <TableCell>
                            {item.unit_or_host ?? "—"}
                            {item.residency_type
                              ? ` · ${humanResidencyLabel(item.residency_type)}`
                              : ""}
                          </TableCell>
                          <TableCell>{item.phone ?? "—"}</TableCell>
                          <TableCell>{humanGateLabel(item.gate_id)}</TableCell>
                          <TableCell>
                            <HStack gap={1}>
                              <Button
                                size="sm"
                                variant="ghost"
                                label="Inspect"
                                onClick={() => {
                                  setKpiPopup(null);
                                  void openRowInspector(item);
                                }}
                              />
                              {canManualCheckout && (
                                <Button
                                  size="sm"
                                  variant="secondary"
                                  label="Check Out"
                                  onClick={() => {
                                    setKpiPopup(null);
                                    setCheckoutTarget(item);
                                  }}
                                />
                              )}
                            </HStack>
                          </TableCell>
                        </TableRow>
                      ))}
                    </TableBody>
                  </Table>
                </VStack>
              </LayoutContent>
            }
            footer={
              <LayoutFooter hasDivider>
                <HStack hAlign="between" vAlign="center" width="100%" wrap="wrap" gap={2}>
                  <HStack gap={1.5} wrap="wrap">
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<DownloadIcon width={13} height={13} />}
                      label="Export PDF"
                      isLoading={kpiExporting}
                      onClick={() => void handleExportKpiPopup("pdf")}
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<DownloadIcon width={13} height={13} />}
                      label="Export Excel (.xlsx)"
                      isLoading={kpiExporting}
                      onClick={() => void handleExportKpiPopup("xlsx")}
                    />
                  </HStack>
                  <Button
                    variant="secondary"
                    label="Close"
                    onClick={() => setKpiPopup(null)}
                  />
                </HStack>
              </LayoutFooter>
            }
          />
        )}
      </Dialog>

      {/* Living-In (Cpl & Below) Tracker, Manual Presence & Leave Popup */}
      <Dialog
        isOpen={livingInOpen}
        onOpenChange={(open) => {
          if (!open) {
            setLivingInOpen(false);
            setLeaveTarget(null);
          }
        }}
        width={880}
        padding={0}
      >
        <Layout
          padding={4}
          header={
            <DialogHeader
              hasDivider
              title="Living In (Cpl & Below) — Out-of-Station & Holiday Tracker"
              subtitle="Check who is currently outside, phone contacts, mark holiday/leave window, or manually check personnel IN."
              onOpenChange={(open) => {
                if (!open) {
                  setLivingInOpen(false);
                  setLeaveTarget(null);
                }
              }}
            />
          }
          content={
            <LayoutContent>
              <VStack gap={3}>
                <HStack hAlign="between" vAlign="end" wrap="wrap" gap={2}>
                  <SegmentedControl
                    label="Filter Living-In Personnel"
                    size="sm"
                    value={livingInFilter}
                    onChange={(v) => {
                      setLivingInFilter(v);
                      void loadLivingInDialog(v);
                    }}
                  >
                    <SegmentedControlItem value="OUTSIDE" label="Outside Now" />
                    <SegmentedControlItem value="INSIDE" label="Inside Station" />
                    <SegmentedControlItem value="ALL" label="All Living-In" />
                  </SegmentedControl>

                  {(me.role === "MASTER_ADMIN" ||
                    me.role === "PASS_AUTHORIZER") && (
                    <HStack gap={1.5} vAlign="end">
                      <Time24Input
                        label="Night Curfew Cutoff (24H IST)"
                        size="sm"
                        value={toIsoTimeString(livingInCutoffInput, "22:00")}
                        onChange={(v) => v && setLivingInCutoffInput(v.slice(0, 5))}
                      />
                      <Button
                        size="sm"
                        variant="secondary"
                        label="Update Cutoff"
                        isDisabled={livingInLoading}
                        onClick={() => void handleUpdateCutoff()}
                      />
                    </HStack>
                  )}
                </HStack>

                {leaveTarget && (
                  <Card padding={3} variant="blue">
                    <VStack gap={2}>
                      <Heading level={4}>
                        Mark Leave / Holiday Window — {leaveTarget.full_name} (
                        {leaveTarget.display_pass_code})
                      </Heading>
                      <Grid columns={{ minWidth: 170, max: 3 }} gap={2}>
                        <DateInput
                          label="Leave From"
                          format="system_date"
                          presentation="native"
                          value={toIsoDateString(leaveFromDate)}
                          onChange={(v) => v && setLeaveFromDate(v)}
                        />
                        <DateInput
                          label="Leave Until"
                          format="system_date"
                          presentation="native"
                          value={toIsoDateString(leaveUntilDate)}
                          onChange={(v) => v && setLeaveUntilDate(v)}
                        />
                        <TextInput
                          label="Leave / TD / Course Reason"
                          value={leaveReason}
                          onChange={setLeaveReason}
                        />
                      </Grid>
                      <HStack hAlign="end" gap={2}>
                        <Button
                          size="sm"
                          variant="ghost"
                          label="Cancel"
                          onClick={() => setLeaveTarget(null)}
                        />
                        <Button
                          size="sm"
                          variant="primary"
                          label="Save Holiday Exemption (Ignore for this time range)"
                          isDisabled={livingInLoading}
                          onClick={() => void handleSaveLivingInLeave()}
                        />
                      </HStack>
                    </VStack>
                  </Card>
                )}

                <Table density="compact" hasHover>
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Pass / Service No</TableHeaderCell>
                      <TableHeaderCell>Rank &amp; Name</TableHeaderCell>
                      <TableHeaderCell>Phone &amp; Barrack</TableHeaderCell>
                      <TableHeaderCell>Status</TableHeaderCell>
                      <TableHeaderCell>Actions</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {(livingInTracker?.items ?? []).map((item) => (
                      <TableRow key={item.identity_id}>
                        <TableCell>
                          <VStack gap={0.5}>
                            <Text type="code" weight="bold">
                              {item.display_pass_code}
                            </Text>
                            {item.service_or_emp_no && (
                              <Text size="sm" color="secondary">
                                {item.service_or_emp_no}
                              </Text>
                            )}
                          </VStack>
                        </TableCell>
                        <TableCell>
                          {item.rank_or_title ? `${item.rank_or_title} ` : ""}
                          {item.full_name}
                        </TableCell>
                        <TableCell>
                          <VStack gap={0.5}>
                            <Text weight="semibold">{item.phone ?? "No phone"}</Text>
                            <Text size="sm" color="secondary">
                              {item.quarter_or_address ?? item.unit_or_org ?? "—"}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <HStack gap={1} wrap="wrap">
                            <Badge
                              variant={
                                item.presence_state === "INSIDE" ? "green" : "yellow"
                              }
                              label={item.presence_state}
                            />
                            {item.is_on_leave_ignored && (
                              <Badge
                                variant="blue"
                                label={`Leave (Ignore for this time range) until ${item.leave_ignored_until ?? ""}`}
                              />
                            )}
                            {item.is_overdue_outside && (
                              <Badge variant="red" label="After Cutoff Alert" />
                            )}
                          </HStack>
                        </TableCell>
                        <TableCell>
                          <HStack gap={1} wrap="wrap">
                            {item.presence_state === "OUTSIDE" ? (
                              <Button
                                size="sm"
                                variant="primary"
                                label="Check In"
                                isDisabled={livingInLoading}
                                onClick={() =>
                                  void handleLivingInPresenceToggle(item, "INSIDE")
                                }
                              />
                            ) : (
                              <Button
                                size="sm"
                                variant="secondary"
                                label="Mark Out"
                                isDisabled={livingInLoading}
                                onClick={() =>
                                  void handleLivingInPresenceToggle(item, "OUTSIDE")
                                }
                              />
                            )}
                            <Button
                              size="sm"
                              variant="secondary"
                              label="Set Holiday"
                              onClick={() => setLeaveTarget(item)}
                            />
                            {item.is_on_leave_ignored && (
                              <Button
                                size="sm"
                                variant="ghost"
                                label="Clear Leave"
                                onClick={() => void handleClearLeave(item)}
                              />
                            )}
                          </HStack>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              </VStack>
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" width="100%">
                <Button
                  variant="secondary"
                  label="Close"
                  onClick={() => setLivingInOpen(false)}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>
    </VStack>
  );
}
