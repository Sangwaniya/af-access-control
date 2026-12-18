import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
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
import {
  apiRequest,
  buildEdgeHardwareWsUrl,
  edgeHardwareRequest,
  formatIstTimestamp,
  type EdgeHardwareEndpoint,
} from "../api/client";
import {
  ALL_ASSIGNABLE_GATES,
  type AdbBreathalyzerStatusResponse,
  type BaPunchDirection,
  type BreathalyzerCheckResponse,
  type EdgeHardwareLiveEvent,
  type RecentFrtPunchesResponse,
  type RecentFrtPunchItem,
  type WorkstationBaConfigResponse,
} from "../api/types";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { adbBadgeMeta } from "../utils/entityLookup";
import { BA_RESULT_LABELS, humanGateLabel } from "../utils/humanLabels";

const PAGE_SIZE = 10;

export interface BaGatePunchPopupDialogProps {
  isOpen: boolean;
  onOpenChange: (open: boolean) => void;
  token: string;
  edgeHw: EdgeHardwareEndpoint | null;
  adbStatus: AdbBreathalyzerStatusResponse | null;
  assignedGateId: string;
  punchDirection?: BaPunchDirection;
  deviceSerials?: string[];
  disconnectGraceSec?: number;
  stationDevices?: Array<{
    serial_number: string;
    display_name: string;
    gate_id: string;
  }>;
  workstationCode?: string | null;
  canRecordTests: boolean;
  onGateConfigured?: (gateId: string) => void;
  onSettingsConfigured?: (cfg: Partial<WorkstationBaConfigResponse>) => void;
  onArmedSubject?: (punch: RecentFrtPunchItem, speechText: string) => void;
  onClearedArmed?: () => void;
  onCapturedReading?: (res: BreathalyzerCheckResponse) => void;
  onOpenBaMachineTab?: () => void;
}

function formatPunchLabel(punch: RecentFrtPunchItem): string {
  return punch.rank_or_title
    ? `${punch.rank_or_title} ${punch.full_name}`
    : punch.full_name;
}

function mergeDeduplicatedPunches(
  existing: RecentFrtPunchItem[],
  incoming: RecentFrtPunchItem[]
): RecentFrtPunchItem[] {
  const map = new Map<string, RecentFrtPunchItem>();
  for (const item of existing) {
    const key = item.identity_id || `${item.device_pin}:${item.display_pass_code}`;
    map.set(key, item);
  }
  for (const item of incoming) {
    const key = item.identity_id || `${item.device_pin}:${item.display_pass_code}`;
    if (!map.has(key)) {
      map.set(key, item);
    }
  }
  return Array.from(map.values());
}

export function BaGatePunchPopupDialog({
  isOpen,
  onOpenChange,
  token,
  edgeHw,
  adbStatus,
  assignedGateId,
  punchDirection = "IN",
  deviceSerials = [],
  disconnectGraceSec = 300,
  stationDevices = [],
  workstationCode,
  canRecordTests,
  onGateConfigured,
  onSettingsConfigured,
  onArmedSubject,
  onClearedArmed,
  onCapturedReading,
  onOpenBaMachineTab,
}: BaGatePunchPopupDialogProps) {
  const [configuredGate, setConfiguredGate] = useState<string>(
    (assignedGateId || "G2_MAIN").trim().toUpperCase()
  );
  const [punchDir, setPunchDir] = useState<BaPunchDirection>(punchDirection);
  const [selectedSerials, setSelectedSerials] = useState<string[]>(deviceSerials);
  const [graceSec, setGraceSec] = useState<number>(disconnectGraceSec);
  const [savingGate, setSavingGate] = useState(false);
  const [items, setItems] = useState<RecentFrtPunchItem[]>([]);
  const [totalCount, setTotalCount] = useState(0);
  const [hasMore, setHasMore] = useState(false);
  const [loading, setLoading] = useState(false);
  const [fetchingMore, setFetchingMore] = useState(false);
  const [pushingToDevice, setPushingToDevice] = useState(false);
  const [armingTxId, setArmingTxId] = useState<string | null>(null);
  const [capturing, setCapturing] = useState(false);
  const [filterText, setFilterText] = useState("");
  const [armedPunch, setArmedPunch] = useState<RecentFrtPunchItem | null>(null);
  const [armedSpeech, setArmedSpeech] = useState<string | null>(null);
  const [captureResult, setCaptureResult] =
    useState<BreathalyzerCheckResponse | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  useEffect(() => {
    const next = (assignedGateId || "G2_MAIN").trim().toUpperCase();
    if (next) {
      setConfiguredGate(next);
    }
  }, [assignedGateId]);

  useEffect(() => {
    setPunchDir(punchDirection);
  }, [punchDirection]);

  useEffect(() => {
    setSelectedSerials((prev) =>
      prev.length === deviceSerials.length &&
      prev.every((item, idx) => item === deviceSerials[idx])
        ? prev
        : deviceSerials
    );
  }, [deviceSerials]);

  useEffect(() => {
    setGraceSec(disconnectGraceSec);
  }, [disconnectGraceSec]);

  const normalizedGate = (configuredGate || assignedGateId || "G2_MAIN")
    .trim()
    .toUpperCase();
  const isBaConnected = adbStatus?.state === "CONNECTED_READY";
  const adbMeta = adbStatus
    ? adbBadgeMeta(adbStatus.state, adbStatus.device_serial)
    : null;

  const loadPage = useCallback(
    async (
      offset: number,
      append: boolean,
      gateOverride?: string,
      dirOverride?: BaPunchDirection,
      serialsOverride?: string[]
    ) => {
      const targetGate = (gateOverride || normalizedGate).trim().toUpperCase();
      const targetDir = dirOverride || punchDir;
      const targetSerials = serialsOverride ?? selectedSerials;
      const serialsCsv =
        targetSerials.length > 0 ? targetSerials.join(",") : undefined;
      if (append) {
        setFetchingMore(true);
      } else {
        setLoading(true);
      }
      setErrorMsg(null);
      try {
        const resp = edgeHw
          ? await edgeHardwareRequest<RecentFrtPunchesResponse>(
              edgeHw.baseUrl,
              "/api/v1/edge/hardware/ba/recent-punches",
              {
                token,
                params: {
                  gate_id: targetGate,
                  limit: PAGE_SIZE,
                  offset,
                  entry_only: targetDir === "IN",
                  punch_direction: targetDir,
                  device_serials: serialsCsv,
                  refresh: offset === 0,
                },
              }
            )
          : await apiRequest<RecentFrtPunchesResponse>(
              "/api/v1/edge-sync/recent-punches",
              {
                token,
                params: {
                  gate_id: targetGate,
                  limit: PAGE_SIZE,
                  offset,
                  entry_only: targetDir === "IN",
                  punch_direction: targetDir,
                  device_serials: serialsCsv,
                },
              }
            );
        const pageItems = resp.items ?? [];
        setItems((prev) =>
          append ? mergeDeduplicatedPunches(prev, pageItems) : pageItems
        );
        setTotalCount((prev) =>
          Math.max(
            resp.total_count ?? pageItems.length,
            append ? prev : pageItems.length
          )
        );
        setHasMore(Boolean(resp.has_more));
      } catch (err) {
        setErrorMsg(
          formatOperatorError(
            err,
            `Failed to load recent users for ${targetGate}`
          )
        );
      } finally {
        setLoading(false);
        setFetchingMore(false);
      }
    },
    [edgeHw, normalizedGate, punchDir, selectedSerials, token]
  );

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    void loadPage(0, false);
    if (edgeHw?.capabilities.adb_ba_enabled) {
      void edgeHardwareRequest<WorkstationBaConfigResponse>(
        edgeHw.baseUrl,
        "/api/v1/edge/hardware/ba/config",
        { token }
      )
        .then((cfg) => {
          if (cfg?.ba_gate_id) {
            setConfiguredGate(cfg.ba_gate_id.toUpperCase());
          }
          if (cfg?.punch_direction) {
            setPunchDir(cfg.punch_direction);
          }
          if (cfg?.device_serials) {
            setSelectedSerials(cfg.device_serials);
          }
          if (typeof cfg?.disconnect_grace_sec === "number") {
            setGraceSec(cfg.disconnect_grace_sec);
          }
          if (cfg && !cfg.armed_active) {
            setArmedPunch(null);
            setArmedSpeech(null);
          }
        })
        .catch(() => {
          // Optional config endpoint in mock test harnesses
        });
    }
  }, [isOpen, loadPage, edgeHw, token]);

  useEffect(() => {
    if (!isOpen || !edgeHw || typeof WebSocket === "undefined") {
      return;
    }
    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(buildEdgeHardwareWsUrl(edgeHw.baseUrl, token));
      ws.onmessage = (evt) => {
        try {
          const parsed = JSON.parse(String(evt.data)) as EdgeHardwareLiveEvent;
          if (
            parsed.event_kind === "ADB_BA_CHECK_CAPTURED" &&
            parsed.ba_check_result
          ) {
            setCaptureResult(parsed.ba_check_result);
            setArmedPunch(null);
            setArmedSpeech(null);
            setStatusMsg(
              parsed.ba_event_note ??
                `BA test recorded (${parsed.ba_check_result.bac_mg_per_100ml} mg/100mL). Selection auto-cleared — select next user.`
            );
            onCapturedReading?.(parsed.ba_check_result);
          } else if (parsed.event_kind === "ADB_BA_STATUS_CHANGED") {
            if (parsed.ba_gate_id) {
              setConfiguredGate(parsed.ba_gate_id.toUpperCase());
            }
            if (parsed.ba_armed_active === false) {
              setArmedPunch(null);
              setArmedSpeech(null);
            }
          }
        } catch {
          // Ignore malformed WS payloads
        }
      };
    } catch {
      return;
    }
    return () => {
      ws?.close();
    };
  }, [isOpen, edgeHw, token, onCapturedReading]);

  const filteredItems = useMemo(() => {
    const q = filterText.trim().toLowerCase();
    if (!q) {
      return items;
    }
    return items.filter((item) => {
      const hay = [
        item.full_name,
        item.rank_or_title ?? "",
        item.display_pass_code,
        item.employee_id,
        item.gate_id,
      ]
        .join(" ")
        .toLowerCase();
      return hay.includes(q);
    });
  }, [items, filterText]);

  async function handleUpdateSettings(patch: {
    gate_id?: string;
    punch_direction?: BaPunchDirection;
    device_serials?: string[];
  }) {
    const cleanGate = (patch.gate_id ?? normalizedGate).trim().toUpperCase();
    const nextDir = patch.punch_direction ?? punchDir;
    const nextSerials = patch.device_serials ?? selectedSerials;
    if (!cleanGate) return;
    setConfiguredGate(cleanGate);
    setPunchDir(nextDir);
    setSelectedSerials(nextSerials);
    setErrorMsg(null);
    setStatusMsg(null);
    if (!edgeHw || !canRecordTests) {
      onGateConfigured?.(cleanGate);
      onSettingsConfigured?.({
        ba_gate_id: cleanGate,
        punch_direction: nextDir,
        device_serials: nextSerials,
      });
      await loadPage(0, false, cleanGate, nextDir, nextSerials);
      return;
    }
    setSavingGate(true);
    try {
      const res = await edgeHardwareRequest<WorkstationBaConfigResponse>(
        edgeHw.baseUrl,
        "/api/v1/edge/hardware/ba/config",
        {
          method: "PUT",
          token,
          body: {
            gate_id: cleanGate,
            punch_direction: nextDir,
            device_serials: nextSerials,
            disconnect_grace_sec: graceSec,
          },
        }
      );
      const activeGate = res.ba_gate_id || cleanGate;
      const activeDir = res.punch_direction || nextDir;
      const activeSerials = res.device_serials ?? nextSerials;
      setConfiguredGate(activeGate);
      setPunchDir(activeDir);
      setSelectedSerials(activeSerials);
      onGateConfigured?.(activeGate);
      onSettingsConfigured?.(res);
      await loadPage(0, false, activeGate, activeDir, activeSerials);
      setStatusMsg(
        `Configured BA workstation (${humanGateLabel(activeGate)} · ${activeDir}) and synced SC806.`
      );
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, "Failed to update workstation BA settings")
      );
    } finally {
      setSavingGate(false);
    }
  }

  async function handlePushRosterToDevice() {
    if (!edgeHw?.capabilities.adb_ba_enabled) return;
    setPushingToDevice(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const resp = await edgeHardwareRequest<{
        pushed: boolean;
        pushed_count: number;
        device_serial: string | null;
        gate_id: string;
      }>(edgeHw.baseUrl, "/api/v1/edge/hardware/ba/push-roster", {
        method: "POST",
        token,
        body: {
          gate_id: normalizedGate,
          limit: Math.max(PAGE_SIZE, items.length),
          offset: 0,
          entry_only: punchDir === "IN",
          punch_direction: punchDir,
          device_serials: selectedSerials,
          open_popup: true,
        },
      });
      if (resp.pushed) {
        setStatusMsg(
          `Pushed ${resp.pushed_count} ${humanGateLabel(resp.gate_id)} punch-in users to SC806 (${resp.device_serial ?? "USB"}) and opened floating BR pop-up.`
        );
      } else {
        setStatusMsg(
          "SC806 is not in CONNECTED_READY ADB state yet; reconnect USB debugging to push directly to handheld."
        );
      }
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to push gate roster to SC806"));
    } finally {
      setPushingToDevice(false);
    }
  }

  async function handleSelectAndArm(punch: RecentFrtPunchItem) {
    setArmingTxId(punch.tx_id);
    setErrorMsg(null);
    setStatusMsg(null);
    setCaptureResult(null);
    const label = formatPunchLabel(punch);
    let speechText = `Selected ${label} (${punch.display_pass_code}) at ${humanGateLabel(normalizedGate)}.`;

    try {
      if (edgeHw?.capabilities.adb_ba_enabled && isBaConnected) {
        const res = await edgeHardwareRequest<{
          armed: boolean;
          speech_text?: string;
        }>(edgeHw.baseUrl, "/api/v1/edge/hardware/ba/arm", {
          method: "POST",
          token,
          body: {
            identity_id: punch.identity_id,
            employee_id: punch.employee_id,
            display_pass_code: punch.display_pass_code,
            employee_name: label,
            gate_id: normalizedGate,
          },
        });
        speechText =
          res.speech_text ?? `SC806 armed for ${label}. Ready for BA check.`;
      }
      setArmedPunch(punch);
      setArmedSpeech(speechText);
      setStatusMsg(speechText);
      onArmedSubject?.(punch, speechText);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to arm subject on BA device"));
    } finally {
      setArmingTxId(null);
    }
  }

  async function handleClearArmed() {
    setArmedPunch(null);
    setArmedSpeech(null);
    setCaptureResult(null);
    if (edgeHw?.capabilities.adb_ba_enabled) {
      try {
        await edgeHardwareRequest(
          edgeHw.baseUrl,
          "/api/v1/edge/hardware/ba/clear-armed",
          { method: "POST", token }
        );
      } catch {
        // Non-fatal
      }
    }
    onClearedArmed?.();
  }

  async function handleCaptureArmedCheck(refused: boolean) {
    if (!armedPunch || !armedPunch.identity_id || !edgeHw?.capabilities.adb_ba_enabled) {
      return;
    }
    setCapturing(true);
    setErrorMsg(null);
    const testedLabel = formatPunchLabel(armedPunch);
    try {
      const res = await edgeHardwareRequest<BreathalyzerCheckResponse>(
        edgeHw.baseUrl,
        "/api/v1/edge/hardware/ba/capture-and-submit",
        {
          method: "POST",
          token,
          body: {
            gate_id: normalizedGate,
            subject_identity_id: armedPunch.identity_id,
            analyzer_serial_no: adbStatus?.device_serial || "BA-SC806-USB",
            notes: refused
              ? "Subject refused blow test in gate BA popup"
              : "Captured via gate BA popup",
            refused_test: refused,
          },
        }
      );
      setCaptureResult(res);
      setArmedPunch(null);
      setArmedSpeech(null);
      setStatusMsg(
        `BA Check recorded: ${BA_RESULT_LABELS[res.result]} (${res.bac_mg_per_100ml} mg/100mL) for ${testedLabel}. Selection auto-cleared — select next user for another test.`
      );
      onCapturedReading?.(res);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to capture reading from SC806"));
    } finally {
      setCapturing(false);
    }
  }

  function handleDialogOpenChange(nextOpen: boolean) {
    if (!nextOpen && edgeHw?.capabilities.adb_ba_enabled && isBaConnected) {
      void edgeHardwareRequest<WorkstationBaConfigResponse>(
        edgeHw.baseUrl,
        "/api/v1/edge/hardware/ba/config",
        {
          method: "PUT",
          token,
          body: { gate_id: normalizedGate, acknowledge_device: true },
        }
      ).catch(() => {
        // Non-fatal device acknowledgement on close
      });
    }
    onOpenChange(nextOpen);
  }

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={handleDialogOpenChange}
      width={780}
      aria-label={`Recent Punch-In Users for BA Check at ${humanGateLabel(normalizedGate)}`}
    >
      <Layout
        header={
          <DialogHeader
            hasDivider
            title={`BA Machine Gate Queue · ${humanGateLabel(normalizedGate)}`}
            subtitle={`Workstation ${workstationCode ?? edgeHw?.capabilities.workstation_code ?? "Core"} · Push recent 10 punch-in users to BA & select to proceed`}
            onOpenChange={handleDialogOpenChange}
          />
        }
        content={
          <LayoutContent>
            <VStack gap={3}>
              <Card padding={3} variant="muted">
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <HStack gap={2} vAlign="center" wrap="wrap">
                      <Badge variant="info" label={`Gate: ${normalizedGate}`} />
                      {adbMeta ? (
                        <Badge
                          variant={adbMeta.variant}
                          label={`${adbStatus?.device_model ?? "SC806"}: ${adbMeta.label}`}
                        />
                      ) : (
                        <Badge variant="neutral" label="Workstation USB Probe Idle" />
                      )}
                      {adbStatus?.device_serial && (
                        <Badge
                          variant="neutral"
                          label={`Serial ${adbStatus.device_serial}`}
                        />
                      )}
                      <Badge
                        variant="neutral"
                        label={`Showing ${items.length}${totalCount > items.length ? ` of ${totalCount}` : ""}`}
                      />
                    </HStack>

                    <HStack gap={2} vAlign="center" wrap="wrap">
                      {edgeHw?.capabilities.adb_ba_enabled && (
                        <Button
                          size="sm"
                          variant="secondary"
                          label="Push & Open on SC806"
                          isLoading={pushingToDevice}
                          isDisabled={!isBaConnected || pushingToDevice}
                          onClick={() => void handlePushRosterToDevice()}
                        />
                      )}
                      <Button
                        size="sm"
                        variant="ghost"
                        label="Refresh"
                        isLoading={loading}
                        onClick={() => void loadPage(0, false)}
                      />
                    </HStack>
                  </HStack>

                  {canRecordTests && (
                    <VStack gap={2}>
                      <HStack gap={2} vAlign="end" wrap="wrap">
                        <Selector
                          placement="below"
                          label="Configured Gate (Workstation BA)"
                          value={normalizedGate}
                          isDisabled={savingGate}
                          onChange={(v) => {
                            if (v) void handleUpdateSettings({ gate_id: v });
                          }}
                          options={[
                            { label: "All Station Gates", value: "ALL" },
                            ...ALL_ASSIGNABLE_GATES.map((g) => ({
                              label: humanGateLabel(g),
                              value: g,
                            })),
                          ]}
                        />
                        {stationDevices.length > 0 && (
                          <Selector
                            placement="below"
                            label="Specific FRT Device"
                            value={selectedSerials[0] ?? "ALL"}
                            isDisabled={savingGate}
                            onChange={(v) => {
                              const nextSerials =
                                !v || v === "ALL" ? [] : [v];
                              void handleUpdateSettings({
                                device_serials: nextSerials,
                              });
                            }}
                            options={[
                              { label: "All Devices at Gate", value: "ALL" },
                              ...stationDevices
                                .filter(
                                  (d) =>
                                    normalizedGate === "ALL" ||
                                    d.gate_id === normalizedGate
                                )
                                .map((d) => ({
                                  label: `${d.display_name} (${d.serial_number})`,
                                  value: d.serial_number,
                                })),
                            ]}
                          />
                        )}
                      </HStack>
                    </VStack>
                  )}
                </VStack>
              </Card>

              <FeedbackBanner
                errorMsg={errorMsg}
                statusMsg={statusMsg}
                onDismissError={() => setErrorMsg(null)}
                onDismissStatus={() => setStatusMsg(null)}
              />

              {captureResult && (
                <Banner
                  status={
                    captureResult.result === "PASS_ZERO_BAC" ? "success" : "error"
                  }
                  title={`Recorded: ${BA_RESULT_LABELS[captureResult.result]} (${captureResult.bac_mg_per_100ml.toFixed(2)} mg/100mL)`}
                  description={`Checked at ${formatIstTimestamp(captureResult.checked_at)}${captureResult.auto_suspended_access ? " · Subject auto-suspended!" : ""} · Selection auto-cleared. Select next person for another test.`}
                />
              )}

              {armedPunch && (
                <Card padding={3} variant="default">
                  <VStack gap={2}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <VStack gap={0.5}>
                        <Text weight="semibold">
                          Step 2 · Proceed to BA Check: {formatPunchLabel(armedPunch)} ({armedPunch.display_pass_code})
                        </Text>
                        <Text type="supporting" color="secondary">
                          {armedSpeech ??
                            "User selected and armed on breathalyzer. Capture reading once blow completes (auto-clears after test)."}
                        </Text>
                      </VStack>
                      <Button
                        size="sm"
                        variant="ghost"
                        label="Back to User List"
                        onClick={() => void handleClearArmed()}
                      />
                    </HStack>

                    <HStack gap={2} wrap="wrap">
                      {canRecordTests && edgeHw?.capabilities.adb_ba_enabled && (
                        <>
                          <Button
                            variant="primary"
                            label="Capture Blow Reading from SC806"
                            isLoading={capturing}
                            isDisabled={!isBaConnected || capturing}
                            onClick={() => void handleCaptureArmedCheck(false)}
                          />
                          <Button
                            variant="destructive"
                            label="Mark Refused Test"
                            isDisabled={capturing}
                            onClick={() => void handleCaptureArmedCheck(true)}
                          />
                        </>
                      )}
                      {onOpenBaMachineTab && (
                        <Button
                          variant="secondary"
                          label="Open Full BA Machine Form"
                          onClick={() => {
                            onOpenBaMachineTab();
                            onOpenChange(false);
                          }}
                        />
                      )}
                    </HStack>
                  </VStack>
                </Card>
              )}

              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <TextInput
                  label="Filter Loaded Gate Users"
                  isLabelHidden
                  placeholder="Filter by name, rank, or pass code..."
                  value={filterText}
                  onChange={setFilterText}
                  hasClear
                  width={260}
                />
                <SegmentedControl
                  label="Punch Filter"
                  value={punchDir}
                  onChange={(val) => {
                    void handleUpdateSettings({
                      punch_direction: val as BaPunchDirection,
                    });
                  }}
                >
                  <SegmentedControlItem value="IN" label="Punch In" />
                  <SegmentedControlItem value="OUT" label="Punch Out" />
                  <SegmentedControlItem value="BOTH" label="Both" />
                </SegmentedControl>
              </HStack>

              {filteredItems.length === 0 && !loading ? (
                <EmptyState
                  isCompact
                  title={`No recent punch-in users at ${humanGateLabel(normalizedGate)}`}
                  description="Ask the entrant to punch at this gate's FRT terminal, or click Refresh."
                />
              ) : (
                <Table density="compact">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Person</TableHeaderCell>
                      <TableHeaderCell>Pass Code</TableHeaderCell>
                      <TableHeaderCell>Decision</TableHeaderCell>
                      <TableHeaderCell>Punch Time (24H IST)</TableHeaderCell>
                      <TableHeaderCell>Action</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {filteredItems.map((punch) => {
                      const label = formatPunchLabel(punch);
                      const isArmed = armedPunch?.tx_id === punch.tx_id;
                      return (
                        <TableRow key={punch.tx_id}>
                          <TableCell>
                            <VStack gap={0.5}>
                              <Text weight="semibold">{label}</Text>
                              <Text type="supporting" color="secondary">
                                {punch.device_display_name} (
                                {humanGateLabel(punch.gate_id)})
                              </Text>
                            </VStack>
                          </TableCell>
                          <TableCell>
                            <Badge variant="neutral" label={punch.display_pass_code} />
                          </TableCell>
                          <TableCell>
                            <Badge
                              variant={
                                punch.decision === "ACCEPTED_IN" ? "success" : "info"
                              }
                              label={punch.decision}
                            />
                          </TableCell>
                          <TableCell>
                            <Text size="sm">{formatIstTimestamp(punch.event_time)}</Text>
                          </TableCell>
                          <TableCell>
                            <Button
                              size="sm"
                              variant={isArmed ? "primary" : "secondary"}
                              label={isArmed ? "Armed · Selected" : "Select & Proceed to BA"}
                              isLoading={armingTxId === punch.tx_id}
                              isDisabled={armingTxId === punch.tx_id}
                              onClick={() => void handleSelectAndArm(punch)}
                            />
                          </TableCell>
                        </TableRow>
                      );
                    })}
                  </TableBody>
                </Table>
              )}

              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <Text type="supporting" color="secondary">
                  Showing {filteredItems.length} loaded recent punch-in users at{" "}
                  {humanGateLabel(normalizedGate)}
                  {totalCount > items.length ? ` (${totalCount} total available)` : ""}
                </Text>
                <HStack gap={2}>
                  {hasMore && (
                    <Button
                      variant="secondary"
                      label="Fetch More (+10)"
                      isLoading={fetchingMore}
                      isDisabled={fetchingMore || loading}
                      onClick={() => void loadPage(items.length, true)}
                    />
                  )}
                </HStack>
              </HStack>
            </VStack>
          </LayoutContent>
        }
        footer={
          <LayoutFooter hasDivider>
            <HStack hAlign="end" gap={2}>
              <Button
                variant="ghost"
                label="Close"
                onClick={() => handleDialogOpenChange(false)}
              />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}
