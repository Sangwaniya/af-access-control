import { useCallback, useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { Switch } from "@astryxdesign/core/Switch";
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
  fetchEdgeHardwareCapabilities,
  fetchEdgeSystemLogs,
  fetchSystemLogs,
  formatIstTimestamp,
  triggerJsonDownload,
} from "../api/client";
import {
  ALL_ASSIGNABLE_GATES,
  type GateTransactionResponse,
  type OperatorMeResponse,
  type PunchDecision,
  type SystemLogEntryItem,
} from "../api/types";
import type { ColorMode } from "../components/ConsoleProviders";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  DownloadIcon,
  LogOutIcon,
  MoonIcon,
  RefreshIcon,
  SearchIcon,
  ShieldIcon,
  SunIcon,
} from "../components/Icons";
import { IafFooter } from "../components/iaf/IafFooter";
import {
  humanGateLabel,
  PUNCH_DECISION_LABELS,
  VERIFY_METHOD_LABELS,
} from "../utils/humanLabels";
import { AuditLogsTab } from "./AuditLogsTab";

interface StationLogsPageProps {
  me: OperatorMeResponse;
  token: string;
  onNavigatePath: (path: string) => void;
  onLogout: () => void;
  colorMode: ColorMode;
  onToggleColorMode: () => void;
}

type LogsTabSection = "SYSTEM" | "TRANSACTIONS" | "AUDIT";
type SystemSourceFilter = "COMBINED" | "CORE" | "EDGE";

const LOG_LEVEL_OPTIONS = [
  { value: "ALL", label: "All Levels" },
  { value: "INFO", label: "Info" },
  { value: "WARNING", label: "Warnings" },
  { value: "ERROR", label: "Errors" },
];

const DECISION_OPTIONS = [
  { value: "ALL", label: "All Gate Decisions" },
  { value: "ACCEPTED_IN", label: "Accepted IN" },
  { value: "ACCEPTED_OUT", label: "Accepted OUT" },
  { value: "DENIED_GATE_UNAUTHORIZED", label: "Denied — Gate / Sync Hold" },
  { value: "DENIED_TIME_WINDOW", label: "Denied — Outside Shift Window" },
  { value: "DENIED_EXPIRED", label: "Denied — Pass Expired" },
  { value: "DENIED_SUSPENDED", label: "Denied — Suspended" },
  { value: "DUPLICATE_IGNORED", label: "Ignored — Cooldown Window" },
];

function levelBadgeVariant(
  level: string
): "green" | "yellow" | "red" | "blue" | "neutral" {
  const upper = level.toUpperCase();
  if (upper === "ERROR" || upper === "CRITICAL") return "red";
  if (upper === "WARNING" || upper === "WARN") return "yellow";
  if (upper === "INFO") return "blue";
  return "neutral";
}

function txDecisionVariant(
  decision: PunchDecision
): "green" | "yellow" | "red" | "neutral" {
  if (decision === "ACCEPTED_IN" || decision === "ACCEPTED_OUT") return "green";
  if (decision === "DUPLICATE_IGNORED") return "yellow";
  return "red";
}

export function StationLogsPage({
  me,
  token,
  onNavigatePath,
  onLogout,
  colorMode,
  onToggleColorMode,
}: StationLogsPageProps) {
  const [section, setSection] = useState<LogsTabSection>("SYSTEM");
  const [sourceFilter, setSourceFilter] = useState<SystemSourceFilter>("COMBINED");
  const [levelFilter, setLevelFilter] = useState<string>("ALL");
  const [searchText, setSearchText] = useState<string>("");
  const [includeJournal, setIncludeJournal] = useState<boolean>(false);
  const [autoRefresh, setAutoRefresh] = useState<boolean>(false);

  const [entries, setEntries] = useState<SystemLogEntryItem[]>([]);
  const [edgeAvailable, setEdgeAvailable] = useState<boolean>(false);
  const [loadingSystem, setLoadingSystem] = useState<boolean>(false);

  const [txGateFilter, setTxGateFilter] = useState<string>("ALL");
  const [txDecisionFilter, setTxDecisionFilter] = useState<string>("ALL");
  const [transactions, setTransactions] = useState<GateTransactionResponse[]>([]);
  const [loadingTx, setLoadingTx] = useState<boolean>(false);

  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const isMasterAdmin = me.role === "MASTER_ADMIN";
  const canViewLogs =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY" ||
    me.role === "COMMAND_VIEWER";
  const canQueryJournal =
    me.role === "MASTER_ADMIN" || me.role === "COMMAND_VIEWER";

  const loadSystemLogs = useCallback(async () => {
    if (!canViewLogs) return;
    setLoadingSystem(true);
    setErrorMsg(null);
    try {
      const hw = await fetchEdgeHardwareCapabilities(token).catch(() => null);
      setEdgeAvailable(Boolean(hw));

      const wantsCore = sourceFilter === "COMBINED" || sourceFilter === "CORE";
      const wantsEdge =
        Boolean(hw) && (sourceFilter === "COMBINED" || sourceFilter === "EDGE");

      const [coreRes, edgeRes] = await Promise.all([
        wantsCore
          ? fetchSystemLogs(
              {
                level: levelFilter !== "ALL" ? levelFilter : undefined,
                search: searchText.trim() || undefined,
                limit: 150,
                include_journal: canQueryJournal && includeJournal,
              },
              token
            )
          : Promise.resolve(null),
        wantsEdge && hw
          ? fetchEdgeSystemLogs(
              hw.baseUrl,
              {
                level: levelFilter !== "ALL" ? levelFilter : undefined,
                search: searchText.trim() || undefined,
                limit: 150,
              },
              token
            ).catch(() => null)
          : Promise.resolve(null),
      ]);

      const merged = [
        ...(coreRes?.entries ?? []),
        ...(edgeRes?.entries ?? []),
      ].sort((a, b) => b.timestamp.localeCompare(a.timestamp));
      setEntries(merged);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load station system logs"));
    } finally {
      setLoadingSystem(false);
    }
  }, [canQueryJournal, canViewLogs, includeJournal, levelFilter, searchText, sourceFilter, token]);

  const loadTransactions = useCallback(async () => {
    if (!canViewLogs) return;
    setLoadingTx(true);
    setErrorMsg(null);
    try {
      const rows = await apiRequest<GateTransactionResponse[]>(
        "/api/v1/audit/transactions",
        {
          token,
          params: {
            limit: 100,
            gate_id: txGateFilter !== "ALL" ? txGateFilter : undefined,
            decision: txDecisionFilter !== "ALL" ? txDecisionFilter : undefined,
          },
        }
      );
      setTransactions(rows);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load gate access transactions"));
    } finally {
      setLoadingTx(false);
    }
  }, [canViewLogs, token, txDecisionFilter, txGateFilter]);

  useEffect(() => {
    if (section === "SYSTEM") {
      void loadSystemLogs();
    } else if (section === "TRANSACTIONS") {
      void loadTransactions();
    }
  }, [loadSystemLogs, loadTransactions, section]);

  useEffect(() => {
    if (!autoRefresh || section !== "SYSTEM") return;
    const timer = window.setInterval(() => {
      void loadSystemLogs();
    }, 5000);
    return () => window.clearInterval(timer);
  }, [autoRefresh, loadSystemLogs, section]);

  return (
    <VStack gap={4} padding={4} maxWidth={1280} style={{ marginInline: "auto" }}>
      <Card padding={4}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
          <HStack gap={3} vAlign="center">
            <ShieldIcon width={24} height={24} />
            <VStack gap={0.5}>
              <HStack gap={2} vAlign="center" wrap="wrap">
                <Heading level={2}>
                  Authenticated Station Logs Console (/logs)
                </Heading>
                <Badge variant="green" label="DPDP-23 SCRUBBED" />
                <Badge variant="cyan" label={`${me.service_no} · ${me.role}`} />
              </HStack>
              <Text type="supporting" color="secondary">
                Combined live Core Server / Workstation Edge logs, Gate Transactions, and Forensic Audit Ledger.
              </Text>
            </VStack>
          </HStack>
          <HStack gap={2} wrap="wrap">
            <Button
              size="sm"
              variant="secondary"
              icon={colorMode === "dark" ? <SunIcon width={14} height={14} /> : <MoonIcon width={14} height={14} />}
              label={colorMode === "dark" ? "Lite Mode" : "Dark Mode"}
              onClick={onToggleColorMode}
            />
            <Button
              size="sm"
              variant="secondary"
              label="Workstation Home (/home)"
              onClick={() => onNavigatePath("/home")}
            />
            <Button
              size="sm"
              variant="secondary"
              label="Docs (/docs)"
              onClick={() => onNavigatePath("/docs")}
            />
            <Button
              size="sm"
              variant="primary"
              label="Open Console"
              onClick={() => onNavigatePath("/app/command")}
            />
            <Button
              size="sm"
              variant="secondary"
              icon={<LogOutIcon width={14} height={14} />}
              label="Sign Out"
              onClick={onLogout}
            />
          </HStack>
        </HStack>
      </Card>

      <FeedbackBanner
        statusMsg={null}
        errorMsg={errorMsg}
        onDismissError={() => setErrorMsg(null)}
      />

      {!canViewLogs ? (
        <Banner
          status="warning"
          title="Insufficient Clearance for Station Logs"
          description={`Signed in as ${me.role}. Viewing operational or audit logs requires GATE_SENTRY, PASS_AUTHORIZER, COMMAND_VIEWER, or MASTER_ADMIN clearance.`}
          collapsible={false}
        />
      ) : (
        <>
          <SegmentedControl
            label="Logs Console View"
            value={section}
            onChange={(val) => setSection(val as LogsTabSection)}
          >
            <SegmentedControlItem value="SYSTEM" label="Live Core & Edge Logs" />
            <SegmentedControlItem value="TRANSACTIONS" label="Gate Access Transactions" />
            {isMasterAdmin && (
              <SegmentedControlItem value="AUDIT" label="Forensic Audit Ledger" />
            )}
          </SegmentedControl>

          {section === "SYSTEM" && (
            <VStack gap={3}>
              <Card padding={4}>
                <VStack gap={3}>
                  <Grid columns={{ minWidth: 200, max: 3 }} gap={2}>
                    <Selector
                      placement="below"
                      label="Log Source"
                      value={sourceFilter}
                      options={[
                        { value: "COMBINED", label: "Combined (Core + Edge)" },
                        { value: "CORE", label: "Core Server Only" },
                        ...(edgeAvailable
                          ? [{ value: "EDGE", label: "Workstation Edge Only" }]
                          : []),
                      ]}
                      onChange={(val) => {
                        if (val) setSourceFilter(val as SystemSourceFilter);
                      }}
                    />
                    <Selector
                      placement="below"
                      label="Severity Level"
                      value={levelFilter}
                      options={LOG_LEVEL_OPTIONS}
                      onChange={(val) => {
                        if (val) setLevelFilter(val);
                      }}
                    />
                    <TextInput
                      label="Filter Event / Logger / Fields"
                      value={searchText}
                      onChange={setSearchText}
                      onEnter={() => void loadSystemLogs()}
                      placeholder="e.g. adms, discovery, edge_sync, error..."
                      hasClear
                    />
                  </Grid>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <HStack gap={3} wrap="wrap">
                      <Switch
                        label="Auto-Refresh (5s)"
                        value={autoRefresh}
                        onChange={setAutoRefresh}
                      />
                      {canQueryJournal && (
                        <Switch
                          label="Include Linux systemd journal"
                          value={includeJournal}
                          onChange={setIncludeJournal}
                        />
                      )}
                    </HStack>
                    <HStack gap={2}>
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={<DownloadIcon width={14} height={14} />}
                        label="Export JSON"
                        isDisabled={entries.length === 0}
                        onClick={() =>
                          triggerJsonDownload("afs-sulur-system-logs.json", entries)
                        }
                      />
                      <Button
                        size="sm"
                        variant="primary"
                        icon={<RefreshIcon width={14} height={14} />}
                        label="Refresh Logs"
                        isLoading={loadingSystem}
                        onClick={() => void loadSystemLogs()}
                      />
                    </HStack>
                  </HStack>
                </VStack>
              </Card>

              <Card padding={4}>
                <Table hasHover density="compact">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Time (IST)</TableHeaderCell>
                      <TableHeaderCell>Source</TableHeaderCell>
                      <TableHeaderCell>Level</TableHeaderCell>
                      <TableHeaderCell>Event &amp; Logger</TableHeaderCell>
                      <TableHeaderCell>Sanitized Details</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {entries.map((entry, idx) => (
                      <TableRow key={`${entry.source}-${entry.seq}-${idx}`}>
                        <TableCell>
                          <Text type="code" size="sm">
                            {entry.timestamp}
                          </Text>
                        </TableCell>
                        <TableCell>
                          <Badge variant="neutral" label={entry.source} />
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={levelBadgeVariant(entry.level)}
                            label={entry.level}
                          />
                        </TableCell>
                        <TableCell>
                          <VStack gap={0}>
                            <Text weight="semibold">{entry.event}</Text>
                            <Text type="supporting" color="secondary">
                              {entry.logger}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <Text type="code" size="sm">
                            {Object.keys(entry.fields).length > 0
                              ? JSON.stringify(entry.fields)
                              : "—"}
                          </Text>
                        </TableCell>
                      </TableRow>
                    ))}
                    {entries.length === 0 && (
                      <TableRow>
                        <TableCell colSpan={5}>
                          <Text color="secondary">
                            No runtime log entries matched the selected filters.
                          </Text>
                        </TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                </Table>
              </Card>
            </VStack>
          )}

          {section === "TRANSACTIONS" && (
            <VStack gap={3}>
              <Card padding={4}>
                <HStack hAlign="between" vAlign="end" wrap="wrap" gap={2}>
                  <Selector
                    placement="below"
                    label="Gate"
                    value={txGateFilter}
                    options={[
                      { value: "ALL", label: "All Station Gates" },
                      ...ALL_ASSIGNABLE_GATES.map((g) => ({
                        value: g,
                        label: humanGateLabel(g),
                      })),
                    ]}
                    onChange={(v) => {
                      if (v) setTxGateFilter(v);
                    }}
                  />
                  <Selector
                    placement="below"
                    label="Decision"
                    value={txDecisionFilter}
                    options={DECISION_OPTIONS}
                    onChange={(v) => {
                      if (v) setTxDecisionFilter(v);
                    }}
                  />
                  <Button
                    size="sm"
                    variant="primary"
                    icon={<SearchIcon width={14} height={14} />}
                    label="Query Gate Logs"
                    isLoading={loadingTx}
                    onClick={() => void loadTransactions()}
                  />
                </HStack>
              </Card>

              <Card padding={4}>
                <Table hasHover density="compact">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Time (IST)</TableHeaderCell>
                      <TableHeaderCell>Gate &amp; FRT</TableHeaderCell>
                      <TableHeaderCell>Person &amp; PIN</TableHeaderCell>
                      <TableHeaderCell>Method</TableHeaderCell>
                      <TableHeaderCell>Decision</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {transactions.map((tx) => (
                      <TableRow key={tx.id}>
                        <TableCell>{formatIstTimestamp(tx.event_time)}</TableCell>
                        <TableCell>
                          {humanGateLabel(tx.gate_id)} · {tx.device_display_name}
                        </TableCell>
                        <TableCell>
                          {tx.full_name_snapshot ?? `PIN ${tx.device_pin}`} (
                          {tx.service_no_snapshot ?? "UNREGISTERED"})
                        </TableCell>
                        <TableCell>
                          {VERIFY_METHOD_LABELS[tx.verify_method] ?? tx.verify_method}
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={txDecisionVariant(tx.decision)}
                            label={PUNCH_DECISION_LABELS[tx.decision] ?? tx.decision}
                          />
                        </TableCell>
                      </TableRow>
                    ))}
                    {transactions.length === 0 && (
                      <TableRow>
                        <TableCell colSpan={5}>
                          <Text color="secondary">
                            No gate access transactions found.
                          </Text>
                        </TableCell>
                      </TableRow>
                    )}
                  </TableBody>
                </Table>
              </Card>
            </VStack>
          )}

          {section === "AUDIT" && isMasterAdmin && (
            <AuditLogsTab me={me} token={token} />
          )}
        </>
      )}

      <IafFooter />
    </VStack>
  );
}
