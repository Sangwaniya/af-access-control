import { useCallback, useEffect, useMemo, useState } from "react";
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
import { apiRequest, apiRequestText, formatIstTimestamp } from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type BreathalyzerCheckLogItem,
  type BreathalyzerRegisterResponse,
  type CommandLogSearchItem,
  type DailyInOutReportResponse,
  type EnteredNotExitedItem,
  type IdentityDetailResponse,
  type LivePresenceSummaryResponse,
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
  BA_RESULT_LABELS,
  humanCategoryLabel,
  humanGateLabel,
  PUNCH_DECISION_LABELS,
  toIsoDateString,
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
  const [gateRosterFilter, setGateRosterFilter] = useState<string>("");
  const [zoneRosterFilter, setZoneRosterFilter] = useState<string>("");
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
  const [recentBaChecks, setRecentBaChecks] = useState<BreathalyzerCheckLogItem[]>(
    []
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
    searchGate,
    searchName,
    searchUnit,
    token,
  ]);

  useEffect(() => {
    void loadCommandData();
  }, [loadCommandData, refreshSignal]);

  const loadRecentBaChecks = useCallback(async () => {
    try {
      const baReg = await apiRequest<BreathalyzerRegisterResponse>(
        "/api/v1/visitors/ba-checks",
        {
          token,
          params: { limit: 10 },
        }
      );
      setRecentBaChecks(baReg.items ?? []);
    } catch {
      // Non-fatal if Core BA register temporarily unreachable
    }
  }, [token]);

  useEffect(() => {
    void loadRecentBaChecks();
  }, [loadRecentBaChecks, refreshSignal]);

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
  }, [gateRosterFilter, insideFilter, insideRows, zoneRosterFilter]);

  const categoryBreakdown = useMemo(() => {
    if (!summary) return [];
    const entries = Object.entries(summary.by_category_inside).filter(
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
            <Button
              size="sm"
              variant="secondary"
              icon={<DownloadIcon width={14} height={14} />}
              label="Download Evacuation Roll CSV"
              onClick={() => void handleDownloadEvacuationCsv()}
            />
          )}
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
            <Grid columns={{ minWidth: 210 }} gap={3}>
              <Card padding={3} variant="muted">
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

              <Card padding={3} variant="muted">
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

              <Card padding={3} variant="muted">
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
                  <Text type="supporting" color="secondary">
                    {summary.critical_watchdog_alerts} Critical Overstays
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

      {/* Recent Breathalyzer (BA) Test Logs */}
      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <VStack gap={0.5}>
              <Heading level={3}>
                Recent Breathalyzer (BA) Tests ({recentBaChecks.length})
              </Heading>
              <Text type="supporting" color="secondary">
                Live SC806 Active &amp; Passive breathalyzer captures with armed subject Name and Pass ID
              </Text>
            </VStack>
            <HStack gap={2} wrap="wrap">
              <Button
                size="sm"
                variant="secondary"
                label="Refresh BA Logs"
                onClick={() => void loadRecentBaChecks()}
              />
              {onNavigateTab && (
                <Button
                  size="sm"
                  variant="primary"
                  label="Open BA Machine Tab"
                  onClick={() => onNavigateTab("ba_machine")}
                />
              )}
            </HStack>
          </HStack>

          <Table density="compact" hasHover>
            <TableHeader>
              <TableRow>
                <TableHeaderCell>Subject Name &amp; ID</TableHeaderCell>
                <TableHeaderCell>Gate</TableHeaderCell>
                <TableHeaderCell>Analyzer / Mode</TableHeaderCell>
                <TableHeaderCell>BAC (mg/100mL)</TableHeaderCell>
                <TableHeaderCell>Result</TableHeaderCell>
                <TableHeaderCell>Checked At (IST)</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {recentBaChecks.length === 0 ? (
                <TableRow>
                  <TableCell>
                    <Text color="secondary">
                      No recent breathalyzer tests recorded yet.
                    </Text>
                  </TableCell>
                  <TableCell />
                  <TableCell />
                  <TableCell />
                  <TableCell />
                  <TableCell />
                </TableRow>
              ) : (
                recentBaChecks.slice(0, 10).map((chk) => {
                  const fullLabel = chk.subject_rank_or_title
                    ? `${chk.subject_rank_or_title} ${chk.subject_name}`.trim()
                    : chk.subject_name;
                  const resultVariant: "green" | "yellow" | "red" =
                    chk.result === "PASS_ZERO_BAC"
                      ? "green"
                      : chk.result === "FAIL_POSITIVE_BAC"
                        ? "red"
                        : "yellow";
                  return (
                    <TableRow key={chk.id}>
                      <TableCell>
                        <VStack gap={0.5}>
                          <Text weight="semibold">{fullLabel}</Text>
                          <HStack gap={1} vAlign="center">
                            <Badge variant="neutral" label={chk.subject_code} />
                            <Text type="supporting" color="secondary">
                              {chk.subject_category_or_zone}
                            </Text>
                          </HStack>
                        </VStack>
                      </TableCell>
                      <TableCell>
                        <Badge variant="info" label={humanGateLabel(chk.gate_id)} />
                      </TableCell>
                      <TableCell>
                        <VStack gap={0.5}>
                          <Text size="sm">{chk.analyzer_serial_no}</Text>
                          {chk.notes && (
                            <Text type="supporting" color="secondary">
                              {chk.notes}
                            </Text>
                          )}
                        </VStack>
                      </TableCell>
                      <TableCell>
                        <Text weight="semibold">
                          {chk.bac_mg_per_100ml.toFixed(2)}
                        </Text>
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={resultVariant}
                          label={BA_RESULT_LABELS[chk.result] ?? chk.result}
                        />
                      </TableCell>
                      <TableCell>
                        <Text size="sm">{formatIstTimestamp(chk.checked_at)}</Text>
                      </TableCell>
                    </TableRow>
                  );
                })
              )}
            </TableBody>
          </Table>
        </VStack>
      </Card>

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
                    {dailyReport.unit_breakdown.map((u) => (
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
                    {VERIFY_METHOD_LABELS[item.verify_method] ??
                      item.verify_method}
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
    </VStack>
  );
}
