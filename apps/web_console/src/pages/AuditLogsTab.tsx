import { useCallback, useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { DateInput } from "@astryxdesign/core/DateInput";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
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
import { apiRequest, formatIstTimestamp } from "../api/client";
import {
  ALL_ASSIGNABLE_GATES,
  type AuditLedgerEntryResponse,
  type AuditLedgerPageResponse,
  type GateTransactionResponse,
  type OperatorMeResponse,
  type PunchDecision,
} from "../api/types";
import { AuditIntegrityBadge } from "../components/AuditIntegrityBadge";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import { RefreshIcon, SearchIcon } from "../components/Icons";
import {
  humanGateLabel,
  PUNCH_DECISION_LABELS,
  VERIFY_METHOD_LABELS,
} from "../utils/humanLabels";

interface AuditLogsTabProps {
  me: OperatorMeResponse;
  token: string;
  refreshSignal?: number;
}

type AuditViewMode = "LEDGER" | "TRANSACTIONS";
type SystemDateValue = `${number}${number}${number}${number}-${number}${number}-${number}${number}`;

function toSystemDateOrUndefined(value: string): SystemDateValue | undefined {
  return /^\d{4}-\d{2}-\d{2}$/.test(value) ? (value as SystemDateValue) : undefined;
}

const AUDIT_CATEGORIES: Array<{ value: string; label: string }> = [
  { value: "ALL", label: "All Audit Events" },
  { value: "AUTH", label: "Operator Logins & Auth" },
  { value: "DEVICES", label: "FRT Terminals & Workstations" },
  { value: "SECURITY_POLICY", label: "Security Alerts, Policy & Releases" },
  { value: "IDENTITIES", label: "Passes, Vehicles, Visitors & BA" },
];

const DECISION_OPTIONS: Array<{ value: string; label: string }> = [
  { value: "ALL", label: "All Gate Decisions" },
  { value: "ACCEPTED_IN", label: "Accepted IN" },
  { value: "ACCEPTED_OUT", label: "Accepted OUT" },
  { value: "DENIED_GATE_UNAUTHORIZED", label: "Denied — Gate / Sync Hold" },
  { value: "DENIED_TIME_WINDOW", label: "Denied — Outside Shift Window" },
  { value: "DENIED_EXPIRED", label: "Denied — Pass Expired" },
  { value: "DENIED_SUSPENDED", label: "Denied — Suspended" },
  { value: "DUPLICATE_IGNORED", label: "Ignored — Cooldown Window" },
];

const LEDGER_PAGE_SIZE = 25;

function actionBadgeVariant(
  actionType: string
): "green" | "yellow" | "red" | "blue" | "neutral" {
  if (
    actionType.includes("FAILED") ||
    actionType.includes("SPOOF") ||
    actionType.includes("REMOVED")
  ) {
    return "red";
  }
  if (actionType.includes("PENDING") || actionType.includes("MODE")) {
    return "yellow";
  }
  if (
    actionType.includes("APPROVED") ||
    actionType === "OPERATOR_LOGIN" ||
    actionType.includes("REGISTERED")
  ) {
    return "green";
  }
  if (actionType.includes("UPDATED") || actionType.includes("RESYNC")) {
    return "blue";
  }
  return "neutral";
}

function decisionBadgeVariant(
  decision: PunchDecision
): "green" | "yellow" | "red" | "neutral" {
  if (decision === "ACCEPTED_IN" || decision === "ACCEPTED_OUT") return "green";
  if (decision === "DUPLICATE_IGNORED") return "yellow";
  return "red";
}

function toIstStartIso(dateStr: string): string | undefined {
  return dateStr ? `${dateStr}T00:00:00+05:30` : undefined;
}

function toIstEndIso(dateStr: string): string | undefined {
  return dateStr ? `${dateStr}T23:59:59+05:30` : undefined;
}

export function AuditLogsTab({
  me,
  token,
  refreshSignal = 0,
}: AuditLogsTabProps) {
  const [viewMode, setViewMode] = useState<AuditViewMode>("LEDGER");
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  // Admin & Security Ledger filters
  const [categoryFilter, setCategoryFilter] = useState<string>("ALL");
  const [actorFilter, setActorFilter] = useState<string>("");
  const [actionFilter, setActionFilter] = useState<string>("");
  const [ledgerSearch, setLedgerSearch] = useState<string>("");
  const [ledgerFromDate, setLedgerFromDate] = useState<string>("");
  const [ledgerToDate, setLedgerToDate] = useState<string>("");
  const [ledgerOffset, setLedgerOffset] = useState<number>(0);
  const [ledgerPage, setLedgerPage] = useState<AuditLedgerPageResponse | null>(null);
  const [selectedEntry, setSelectedEntry] = useState<AuditLedgerEntryResponse | null>(
    null
  );

  // Gate Access Transactions filters
  const [txGateFilter, setTxGateFilter] = useState<string>("ALL");
  const [txDecisionFilter, setTxDecisionFilter] = useState<string>("ALL");
  const [txSerialFilter, setTxSerialFilter] = useState<string>("");
  const [txFromDate, setTxFromDate] = useState<string>("");
  const [txToDate, setTxToDate] = useState<string>("");
  const [transactions, setTransactions] = useState<GateTransactionResponse[]>([]);

  const loadLedger = useCallback(
    async (nextOffset: number) => {
      setLoading(true);
      setErrorMsg(null);
      try {
        const params = new URLSearchParams();
        params.set("limit", String(LEDGER_PAGE_SIZE));
        params.set("offset", String(nextOffset));
        if (categoryFilter && categoryFilter !== "ALL") {
          params.set("category", categoryFilter);
        }
        if (actorFilter.trim()) {
          params.set("actor_service_no", actorFilter.trim());
        }
        if (actionFilter.trim()) {
          params.set("action_type", actionFilter.trim().toUpperCase());
        }
        if (ledgerSearch.trim()) {
          params.set("search", ledgerSearch.trim());
        }
        const startIso = toIstStartIso(ledgerFromDate);
        const endIso = toIstEndIso(ledgerToDate);
        if (startIso) params.set("start_time", startIso);
        if (endIso) params.set("end_time", endIso);

        const data = await apiRequest<AuditLedgerPageResponse>(
          `/api/v1/audit/ledger?${params.toString()}`,
          { token }
        );
        setLedgerPage(data);
        setLedgerOffset(nextOffset);
      } catch (err) {
        setErrorMsg(formatOperatorError(err, "Failed to load audit ledger"));
      } finally {
        setLoading(false);
      }
    },
    [
      actionFilter,
      actorFilter,
      categoryFilter,
      ledgerFromDate,
      ledgerSearch,
      ledgerToDate,
      token,
    ]
  );

  const loadTransactions = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const params = new URLSearchParams();
      params.set("limit", "100");
      if (txGateFilter !== "ALL") params.set("gate_id", txGateFilter);
      if (txDecisionFilter !== "ALL") params.set("decision", txDecisionFilter);
      if (txSerialFilter.trim()) {
        params.set("device_serial", txSerialFilter.trim().toUpperCase());
      }
      const startIso = toIstStartIso(txFromDate);
      const endIso = toIstEndIso(txToDate);
      if (startIso) params.set("start_time", startIso);
      if (endIso) params.set("end_time", endIso);

      const data = await apiRequest<GateTransactionResponse[]>(
        `/api/v1/audit/transactions?${params.toString()}`,
        { token }
      );
      setTransactions(data);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load gate transactions"));
    } finally {
      setLoading(false);
    }
  }, [token, txDecisionFilter, txFromDate, txGateFilter, txSerialFilter, txToDate]);

  useEffect(() => {
    if (viewMode === "LEDGER") {
      void loadLedger(0);
    } else {
      void loadTransactions();
    }
  }, [viewMode, refreshSignal, loadLedger, loadTransactions]);

  if (me.role !== "MASTER_ADMIN") {
    return (
      <FeedbackBanner
        statusMsg={null}
        errorMsg="Audit Logs & Forensic Security Ledger is restricted to MASTER_ADMIN."
        onDismissError={() => {}}
      />
    );
  }

  const totalCount = ledgerPage?.total_count ?? 0;
  const shownStart = totalCount === 0 ? 0 : ledgerOffset + 1;
  const shownEnd = Math.min(ledgerOffset + (ledgerPage?.items.length ?? 0), totalCount);

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>Audit Logs &amp; Security Ledger</Heading>
          <Text type="supporting" color="secondary">
            Admin-only tamper-evident audit trail of logins, device onboarding, policy mutations &amp; gate transactions (noisy GET polling excluded)
          </Text>
        </VStack>
        <HStack gap={2} wrap="wrap" vAlign="center">
          <AuditIntegrityBadge token={token} canVerify />
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label="Refresh"
            isLoading={loading}
            onClick={() =>
              viewMode === "LEDGER"
                ? void loadLedger(ledgerOffset)
                : void loadTransactions()
            }
          />
        </HStack>
      </HStack>
      </div>

      <FeedbackBanner
        statusMsg={null}
        errorMsg={errorMsg}
        onDismissError={() => setErrorMsg(null)}
      />

      <SegmentedControl
        label="Audit Log View"
        value={viewMode}
        onChange={(v) => setViewMode(v as AuditViewMode)}
      >
        <SegmentedControlItem value="LEDGER" label="Security, Logins & Admin Events" />
        <SegmentedControlItem value="TRANSACTIONS" label="Gate Access Transactions" />
      </SegmentedControl>

      {viewMode === "LEDGER" ? (
        <VStack gap={3}>
          <Card padding={4}>
            <VStack gap={3}>
              <Grid columns={{ minWidth: 200, max: 3 }} gap={2}>
                <Selector
                  placement="below"
                  label="Category"
                  value={categoryFilter}
                  options={AUDIT_CATEGORIES}
                  onChange={(v) => {
                    if (v) setCategoryFilter(v);
                  }}
                />
                <TextInput
                  label="Actor Service No"
                  value={actorFilter}
                  onChange={setActorFilter}
                  placeholder="e.g. ADMIN-01"
                  hasClear
                />
                <TextInput
                  label="Action Type"
                  value={actionFilter}
                  onChange={setActionFilter}
                  placeholder="e.g. OPERATOR_LOGIN_FAILED"
                  hasClear
                />
                <TextInput
                  label="Search Target / SN / Code"
                  value={ledgerSearch}
                  onChange={setLedgerSearch}
                  onEnter={() => void loadLedger(0)}
                  placeholder="Serial, Workstation Code, ID..."
                  hasClear
                />
                <DateInput
                  label="From Date (IST)"
                  format="system_date"
                  presentation="native"
                  value={toSystemDateOrUndefined(ledgerFromDate)}
                  onChange={(v) => setLedgerFromDate(v ?? "")}
                />
                <DateInput
                  label="To Date (IST)"
                  format="system_date"
                  presentation="native"
                  value={toSystemDateOrUndefined(ledgerToDate)}
                  onChange={(v) => setLedgerToDate(v ?? "")}
                />
              </Grid>
              <HStack hAlign="end" gap={2}>
                <Button
                  size="sm"
                  variant="secondary"
                  label="Reset Filters"
                  onClick={() => {
                    setCategoryFilter("ALL");
                    setActorFilter("");
                    setActionFilter("");
                    setLedgerSearch("");
                    setLedgerFromDate("");
                    setLedgerToDate("");
                  }}
                />
                <Button
                  size="sm"
                  variant="primary"
                  icon={<SearchIcon width={14} height={14} />}
                  label="Apply Audit Filters"
                  isLoading={loading}
                  onClick={() => void loadLedger(0)}
                />
              </HStack>
            </VStack>
          </Card>

          <Card padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <Text type="supporting" color="secondary">
                  Showing {shownStart}–{shownEnd} of {totalCount} meaningful events
                </Text>
                <HStack gap={1.5}>
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Previous"
                    isDisabled={loading || ledgerOffset === 0}
                    onClick={() =>
                      void loadLedger(Math.max(0, ledgerOffset - LEDGER_PAGE_SIZE))
                    }
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Next"
                    isDisabled={
                      loading || ledgerOffset + LEDGER_PAGE_SIZE >= totalCount
                    }
                    onClick={() => void loadLedger(ledgerOffset + LEDGER_PAGE_SIZE)}
                  />
                </HStack>
              </HStack>

              <Table hasHover density="compact">
                <TableHeader>
                  <TableRow>
                    <TableHeaderCell>Seq &amp; Time (IST)</TableHeaderCell>
                    <TableHeaderCell>Actor &amp; Role</TableHeaderCell>
                    <TableHeaderCell>Action</TableHeaderCell>
                    <TableHeaderCell>Target</TableHeaderCell>
                    <TableHeaderCell>Summary</TableHeaderCell>
                    <TableHeaderCell>Inspect</TableHeaderCell>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(ledgerPage?.items ?? []).map((entry) => {
                    const summaryIp =
                      typeof entry.after_state?.client_ip === "string"
                        ? entry.after_state.client_ip
                        : null;
                    const summaryReason =
                      typeof entry.after_state?.reason === "string"
                        ? entry.after_state.reason
                        : null;
                    return (
                      <TableRow key={entry.id}>
                        <TableCell>
                          <VStack gap={0}>
                            <Text type="code" weight="semibold">
                              #{entry.seq_no}
                            </Text>
                            <Text type="supporting" color="secondary">
                              {formatIstTimestamp(entry.created_at)}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={0.5}>
                            <Text weight="semibold">
                              {entry.actor_id ?? "SYSTEM"}
                            </Text>
                            <Badge variant="neutral" label={entry.actor_type} />
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={actionBadgeVariant(entry.action_type)}
                            label={entry.action_type}
                          />
                        </TableCell>
                        <TableCell>
                          <VStack gap={0}>
                            <Text type="supporting" color="secondary">
                              {entry.target_type}
                            </Text>
                            <Text type="code">{entry.target_id}</Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <Text type="supporting" color="secondary">
                            {summaryReason
                              ? `${summaryReason}${summaryIp ? ` · IP ${summaryIp}` : ""}`
                              : summaryIp
                              ? `IP ${summaryIp}`
                              : entry.approver_stamp
                              ? "Biometric Sealed"
                              : "Recorded"}
                          </Text>
                        </TableCell>
                        <TableCell>
                          <Button
                            size="sm"
                            variant="secondary"
                            label="Details"
                            onClick={() => setSelectedEntry(entry)}
                          />
                        </TableCell>
                      </TableRow>
                    );
                  })}
                  {(ledgerPage?.items.length ?? 0) === 0 && (
                    <TableRow>
                      <TableCell colSpan={6}>
                        <Text color="secondary">
                          No audit ledger entries matched these filters.
                        </Text>
                      </TableCell>
                    </TableRow>
                  )}
                </TableBody>
              </Table>
            </VStack>
          </Card>
        </VStack>
      ) : (
        <VStack gap={3}>
          <Card padding={4}>
            <VStack gap={3}>
              <Grid columns={{ minWidth: 190, max: 3 }} gap={2}>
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
                <TextInput
                  label="Device Serial"
                  value={txSerialFilter}
                  onChange={setTxSerialFilter}
                  placeholder="e.g. HHB5262900024"
                  hasClear
                />
                <DateInput
                  label="From Date (IST)"
                  format="system_date"
                  presentation="native"
                  value={toSystemDateOrUndefined(txFromDate)}
                  onChange={(v) => setTxFromDate(v ?? "")}
                />
                <DateInput
                  label="To Date (IST)"
                  format="system_date"
                  presentation="native"
                  value={toSystemDateOrUndefined(txToDate)}
                  onChange={(v) => setTxToDate(v ?? "")}
                />
              </Grid>
              <HStack hAlign="end" gap={2}>
                <Button
                  size="sm"
                  variant="secondary"
                  label="Reset"
                  onClick={() => {
                    setTxGateFilter("ALL");
                    setTxDecisionFilter("ALL");
                    setTxSerialFilter("");
                    setTxFromDate("");
                    setTxToDate("");
                  }}
                />
                <Button
                  size="sm"
                  variant="primary"
                  icon={<SearchIcon width={14} height={14} />}
                  label="Query Transactions"
                  isLoading={loading}
                  onClick={() => void loadTransactions()}
                />
              </HStack>
            </VStack>
          </Card>

          <Card padding={4}>
            <Table hasHover density="compact">
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Time (IST)</TableHeaderCell>
                  <TableHeaderCell>Gate &amp; Terminal</TableHeaderCell>
                  <TableHeaderCell>Person &amp; PIN</TableHeaderCell>
                  <TableHeaderCell>Method</TableHeaderCell>
                  <TableHeaderCell>Decision</TableHeaderCell>
                  <TableHeaderCell>Resulting State</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {transactions.map((tx) => (
                  <TableRow key={tx.id}>
                    <TableCell>
                      <Text type="supporting">
                        {formatIstTimestamp(tx.event_time)}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <VStack gap={0}>
                        <Text weight="semibold">{humanGateLabel(tx.gate_id)}</Text>
                        <Text type="code" color="secondary">
                          {tx.device_display_name} ({tx.device_serial})
                        </Text>
                      </VStack>
                    </TableCell>
                    <TableCell>
                      <VStack gap={0}>
                        <Text weight="semibold">
                          {tx.full_name_snapshot ?? `PIN ${tx.device_pin}`}
                        </Text>
                        <Text type="code" color="secondary">
                          {tx.service_no_snapshot ?? "UNREGISTERED"} · PIN{" "}
                          {tx.device_pin}
                        </Text>
                      </VStack>
                    </TableCell>
                    <TableCell>
                      <Text type="supporting">
                        {VERIFY_METHOD_LABELS[tx.verify_method] ?? tx.verify_method}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={decisionBadgeVariant(tx.decision)}
                        label={PUNCH_DECISION_LABELS[tx.decision] ?? tx.decision}
                      />
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={
                          tx.resulting_presence === "INSIDE" ? "green" : "neutral"
                        }
                        label={tx.resulting_presence ?? "—"}
                      />
                    </TableCell>
                  </TableRow>
                ))}
                {transactions.length === 0 && (
                  <TableRow>
                    <TableCell colSpan={6}>
                      <Text color="secondary">
                        No gate transactions recorded for these filters.
                      </Text>
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </Card>
        </VStack>
      )}

      <Dialog
        isOpen={selectedEntry !== null}
        onOpenChange={(open) => {
          if (!open) setSelectedEntry(null);
        }}
        aria-label="Inspect Audit Entry"
        width={640}
      >
        <Layout
          header={
            <DialogHeader
              hasDivider
              title={
                selectedEntry
                  ? `Audit Entry #${selectedEntry.seq_no}: ${selectedEntry.action_type}`
                  : "Audit Entry"
              }
              subtitle={
                selectedEntry
                  ? `${formatIstTimestamp(selectedEntry.created_at)} · ${selectedEntry.actor_id ?? "SYSTEM"} (${selectedEntry.actor_type})`
                  : undefined
              }
              onOpenChange={(open) => {
                if (!open) setSelectedEntry(null);
              }}
            />
          }
          content={<LayoutContent>
            {selectedEntry && (
              <VStack gap={3}>
                <MetadataList columns="multi">
                  <MetadataListItem label="Target Table">
                    {selectedEntry.target_type}
                  </MetadataListItem>
                  <MetadataListItem label="Target Identifier">
                    {selectedEntry.target_id}
                  </MetadataListItem>
                  <MetadataListItem label="SHA-256 Chain Hash">
                    {selectedEntry.entry_hash.slice(0, 24)}...
                  </MetadataListItem>
                </MetadataList>

                {selectedEntry.before_state && (
                  <Card padding={3} variant="muted">
                    <VStack gap={1}>
                      <Text weight="semibold">Before State</Text>
                      <Text type="code" size="sm">
                        {JSON.stringify(selectedEntry.before_state, null, 2)}
                      </Text>
                    </VStack>
                  </Card>
                )}

                {selectedEntry.after_state && (
                  <Card padding={3} variant="muted">
                    <VStack gap={1}>
                      <Text weight="semibold">After State</Text>
                      <Text type="code" size="sm">
                        {JSON.stringify(selectedEntry.after_state, null, 2)}
                      </Text>
                    </VStack>
                  </Card>
                )}

                {selectedEntry.approver_stamp && (
                  <Card padding={3} variant="muted">
                    <VStack gap={1}>
                      <Text weight="semibold">Biometric Approver Stamp</Text>
                      <Text type="code" size="sm">
                        {JSON.stringify(selectedEntry.approver_stamp, null, 2)}
                      </Text>
                    </VStack>
                  </Card>
                )}
              </VStack>
            )}
          </LayoutContent>}
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" width="100%">
                <Button
                  variant="primary"
                  label="Close"
                  onClick={() => setSelectedEntry(null)}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>
    </VStack>
  );
}
