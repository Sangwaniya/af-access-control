import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { EmptyState } from "@astryxdesign/core/EmptyState";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { NumberInput } from "@astryxdesign/core/NumberInput";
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
  buildEdgeHardwareWsUrl,
  edgeHardwareRequest,
  fetchEdgeHardwareCapabilities,
  formatIstTimestamp,
  updateBaCheckRemarks,
  type EdgeHardwareEndpoint,
} from "../api/client";
import {
  ALL_ASSIGNABLE_GATES,
  STATION_GATES,
  type AdbBreathalyzerStatusResponse,
  type BaPunchDirection,
  type BreathalyzerCheckLogItem,
  type BreathalyzerCheckResponse,
  type BreathalyzerRegisterResponse,
  type BreathalyzerResult,
  type DeviceResponse,
  type EdgeHardwareLiveEvent,
  type OperatorMeResponse,
  type RecentFrtPunchItem,
  type RecentFrtPunchesResponse,
  type VisitorPassResponse,
  type WorkstationBaConfigResponse,
} from "../api/types";
import { BaGatePunchPopupDialog } from "../components/BaGatePunchPopupDialog";
import type { InspectedEntity } from "../components/EntityInspectorDrawer";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  BreathalyzerIcon,
  RefreshIcon,
  SearchIcon,
  ShieldIcon,
} from "../components/Icons";
import { IdentityPickerField } from "../components/IdentityPickerField";
import { adbBadgeMeta, fetchInspectedEntity } from "../utils/entityLookup";
import { BA_RESULT_LABELS, humanGateLabel } from "../utils/humanLabels";

interface BaMachineTabProps {
  me: OperatorMeResponse;
  token: string;
  refreshSignal?: number;
  onInspectEntity?: (entity: InspectedEntity) => void;
}

function resultBadgeVariant(
  result: BreathalyzerResult
): "green" | "yellow" | "red" {
  if (result === "PASS_ZERO_BAC") return "green";
  if (result === "FAIL_POSITIVE_BAC") return "red";
  return "yellow";
}

function sameStringList(a: string[], b: string[]): boolean {
  return a.length === b.length && a.every((item, idx) => item === b[idx]);
}

export function BaMachineTab({
  me,
  token,
  refreshSignal = 0,
  onInspectEntity,
}: BaMachineTabProps) {
  const canRecordTests =
    me.role === "MASTER_ADMIN" ||
    me.role === "PASS_AUTHORIZER" ||
    me.role === "GATE_SENTRY";

  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [warningMsg, setWarningMsg] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);

  // Live USB ADB BA machine bridge & FRT recent punch queue
  const [edgeHw, setEdgeHw] = useState<EdgeHardwareEndpoint | null>(null);
  const [adbStatus, setAdbStatus] =
    useState<AdbBreathalyzerStatusResponse | null>(null);
  const [adbCaptureBusy, setAdbCaptureBusy] = useState(false);
  const [configuredBaGate, setConfiguredBaGate] = useState<string>("G2_MAIN");
  const [configuredPunchDir, setConfiguredPunchDir] = useState<BaPunchDirection>("IN");
  const [configuredDeviceSerials, setConfiguredDeviceSerials] = useState<string[]>([]);
  const [configuredGraceSec, setConfiguredGraceSec] = useState<number>(300);
  const [customGraceDraft, setCustomGraceDraft] = useState<number>(300);
  const [stationDevices, setStationDevices] = useState<
    Array<{ serial_number: string; display_name: string; gate_id: string }>
  >([]);
  const [savingBaGate, setSavingBaGate] = useState(false);
  const [armedLabel, setArmedLabel] = useState<string | null>(null);
  const [recentPunches, setRecentPunches] = useState<RecentFrtPunchItem[]>([]);
  const [recentHasMore, setRecentHasMore] = useState(false);
  const [recentTotalCount, setRecentTotalCount] = useState(0);
  const [fetchingMoreRecent, setFetchingMoreRecent] = useState(false);
  const [punchPopupOpen, setPunchPopupOpen] = useState(false);
  const autoPopupKeyRef = useRef<string | null>(null);
  const [activeVisitors, setActiveVisitors] = useState<VisitorPassResponse[]>([]);

  // Active BA Test form state
  const [baGateId, setBaGateId] = useState<string>("G2_MAIN");
  const [analyzerSerial, setAnalyzerSerial] = useState("BA-ALK-SULUR-01");
  const [baSubjectKind, setBaSubjectKind] = useState<"IDENTITY" | "VISITOR_PASS">(
    "IDENTITY"
  );
  const [baIdentityId, setBaIdentityId] = useState("");
  const [baVisitorPassId, setBaVisitorPassId] = useState("");
  const [baBacValue, setBaBacValue] = useState<number>(0);
  const [baNotes, setBaNotes] = useState("");
  const [submitting, setSubmitting] = useState(false);
  const [lastBaResult, setLastBaResult] =
    useState<BreathalyzerCheckResponse | null>(null);

  // Historical BA Register filters & state
  const [registerSearch, setRegisterSearch] = useState("");
  const [filterGate, setFilterGate] = useState("ALL");
  const [filterResult, setFilterResult] = useState("ALL");
  const [autoSuspendedOnly, setAutoSuspendedOnly] = useState(false);
  const [registerData, setRegisterData] =
    useState<BreathalyzerRegisterResponse | null>(null);
  const [inspectBusyId, setInspectBusyId] = useState<string | null>(null);
  const [editingRemarkId, setEditingRemarkId] = useState<string | null>(null);
  const [remarkDraft, setRemarkDraft] = useState<string>("");
  const [savingRemarkId, setSavingRemarkId] = useState<string | null>(null);
  const baFallbacksRef = useRef({
    baVisitorPassId,
    baGateId,
    configuredPunchDir,
    configuredDeviceSerials,
    configuredGraceSec,
  });
  baFallbacksRef.current = {
    baVisitorPassId,
    baGateId,
    configuredPunchDir,
    configuredDeviceSerials,
    configuredGraceSec,
  };

  async function handleSaveRemark(baCheckId: string) {
    setSavingRemarkId(baCheckId);
    setErrorMsg(null);
    try {
      const updated = await updateBaCheckRemarks(
        baCheckId,
        remarkDraft.trim() || null,
        token
      );
      setRegisterData((prev) =>
        prev
          ? {
              ...prev,
              items: prev.items.map((item) =>
                item.id === baCheckId ? { ...item, notes: updated.notes } : item
              ),
            }
          : prev
      );
      setEditingRemarkId(null);
      setStatusMsg("Breathalyzer remarks updated.");
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to update BA remarks"));
    } finally {
      setSavingRemarkId(null);
    }
  }

  const loadRegisterOnly = useCallback(async () => {
    try {
      const reg = await apiRequest<BreathalyzerRegisterResponse>(
        "/api/v1/visitors/ba-checks",
        {
          token,
          params: {
            gate_id: filterGate !== "ALL" ? filterGate : undefined,
            result: filterResult !== "ALL" ? filterResult : undefined,
            auto_suspended_only: autoSuspendedOnly ? true : undefined,
            search: registerSearch.trim() || undefined,
            limit: 120,
          },
        }
      );
      setRegisterData(reg);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load BA Machine register"));
    }
  }, [token, filterGate, filterResult, autoSuspendedOnly, registerSearch]);

  const loadAll = useCallback(async () => {
    setLoading(true);
    setErrorMsg(null);
    try {
      const fb = baFallbacksRef.current;
      const hw = await fetchEdgeHardwareCapabilities(token);
      const effectiveGate =
        hw?.capabilities.ba_gate_id ||
        hw?.capabilities.assigned_gate_id ||
        fb.baGateId;
      const effectiveDir: BaPunchDirection =
        hw?.capabilities.ba_punch_direction || fb.configuredPunchDir || "IN";
      const effectiveSerials =
        hw?.capabilities.ba_device_serials ?? fb.configuredDeviceSerials;
      const effectiveGrace =
        hw?.capabilities.ba_disconnect_grace_sec ?? fb.configuredGraceSec;
      if (effectiveGate) {
        setConfiguredBaGate(effectiveGate);
        if (
          STATION_GATES.includes(
            effectiveGate as (typeof STATION_GATES)[number]
          )
        ) {
          setBaGateId(effectiveGate);
        }
      }
      setConfiguredPunchDir(effectiveDir);
      setConfiguredDeviceSerials((prev) =>
        sameStringList(prev, effectiveSerials) ? prev : effectiveSerials
      );
      setConfiguredGraceSec(effectiveGrace);
      setCustomGraceDraft(effectiveGrace);

      const serialsCsv =
        effectiveSerials.length > 0 ? effectiveSerials.join(",") : undefined;
      const [reg, punchesResp, visitors, coreDevs, edgeDevs] = await Promise.all([
        apiRequest<BreathalyzerRegisterResponse>("/api/v1/visitors/ba-checks", {
          token,
          params: {
            gate_id: filterGate !== "ALL" ? filterGate : undefined,
            result: filterResult !== "ALL" ? filterResult : undefined,
            auto_suspended_only: autoSuspendedOnly ? true : undefined,
            search: registerSearch.trim() || undefined,
            limit: 120,
          },
        }),
        hw
          ? edgeHardwareRequest<RecentFrtPunchesResponse>(
              hw.baseUrl,
              "/api/v1/edge/hardware/ba/recent-punches",
              {
                token,
                params: {
                  gate_id: effectiveGate,
                  limit: 10,
                  offset: 0,
                  entry_only: effectiveDir === "IN",
                  punch_direction: effectiveDir,
                  device_serials: serialsCsv,
                },
              }
            ).catch(() => ({
              items: [],
              server_time_utc: "",
              has_more: false,
              total_count: 0,
            }))
          : apiRequest<RecentFrtPunchesResponse>(
              "/api/v1/edge-sync/recent-punches",
              {
                token,
                params: {
                  gate_id: effectiveGate,
                  limit: 10,
                  offset: 0,
                  entry_only: effectiveDir === "IN",
                  punch_direction: effectiveDir,
                  device_serials: serialsCsv,
                },
              }
            ).catch(() => ({
              items: [],
              server_time_utc: "",
              has_more: false,
              total_count: 0,
            })),
        apiRequest<VisitorPassResponse[]>("/api/v1/visitors/passes", {
          token,
          params: { limit: 100 },
        }).catch(() => []),
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }).catch(() => []),
        hw
          ? edgeHardwareRequest<
              Array<{ serial_number: string; display_name: string; gate_id: string }>
            >(hw.baseUrl, "/api/v1/edge/hardware/ba/devices", { token }).catch(
              () => []
            )
          : Promise.resolve([]),
      ]);
      const devMap = new Map<
        string,
        { serial_number: string; display_name: string; gate_id: string }
      >();
      for (const d of [
        ...(Array.isArray(coreDevs) ? coreDevs : []),
        ...(Array.isArray(edgeDevs) ? edgeDevs : []),
      ]) {
        if (d?.serial_number && !devMap.has(d.serial_number)) {
          devMap.set(d.serial_number, {
            serial_number: d.serial_number,
            display_name: d.display_name || d.serial_number,
            gate_id: d.gate_id || "G2_MAIN",
          });
        }
      }
      setStationDevices(Array.from(devMap.values()));
      setRegisterData(reg);
      setEdgeHw(hw);
      const loadedItems = punchesResp.items ?? [];
      setRecentPunches(loadedItems);
      setRecentHasMore(Boolean(punchesResp.has_more));
      setRecentTotalCount(punchesResp.total_count ?? loadedItems.length);
      const activeVp = visitors.filter(
        (v) =>
          v.status === "CHECKED_IN_ACTIVE" || v.status === "OVERSTAY_ALERT"
      );
      setActiveVisitors(activeVp);
      if (activeVp.length > 0 && !baFallbacksRef.current.baVisitorPassId) {
        setBaVisitorPassId(activeVp[0]!.id);
      }

      if (hw?.capabilities.adb_ba_enabled) {
        void edgeHardwareRequest<WorkstationBaConfigResponse>(
          hw.baseUrl,
          "/api/v1/edge/hardware/ba/config",
          { token }
        )
          .then((cfg) => {
            if (cfg?.ba_gate_id) {
              setConfiguredBaGate(cfg.ba_gate_id);
              if (
                STATION_GATES.includes(
                  cfg.ba_gate_id as (typeof STATION_GATES)[number]
                )
              ) {
                setBaGateId(cfg.ba_gate_id);
              }
            }
            if (cfg?.punch_direction) {
              setConfiguredPunchDir(cfg.punch_direction);
            }
            if (cfg?.device_serials) {
              const nextSerials = cfg.device_serials;
              setConfiguredDeviceSerials((prev) =>
                sameStringList(prev, nextSerials) ? prev : nextSerials
              );
            }
            if (typeof cfg?.disconnect_grace_sec === "number") {
              setConfiguredGraceSec(cfg.disconnect_grace_sec);
              setCustomGraceDraft(cfg.disconnect_grace_sec);
            }
            if (cfg?.armed_active && cfg.armed_employee_name) {
              setArmedLabel(
                cfg.armed_pass_code
                  ? `${cfg.armed_employee_name} (${cfg.armed_pass_code})`
                  : cfg.armed_employee_name
              );
            } else if (cfg) {
              setArmedLabel(null);
            }
          })
          .catch(() => {
            // Optional config endpoint in mock test harnesses
          });
        try {
          const baStatus =
            await edgeHardwareRequest<AdbBreathalyzerStatusResponse>(
              hw.baseUrl,
              "/api/v1/edge/hardware/ba/status",
              { token }
            );
          setAdbStatus(baStatus);
          if (baStatus.state === "CONNECTED_READY") {
            const devKey = baStatus.device_serial ?? "USB";
            if (
              hw.capabilities.ba_first_time_setup_required === true &&
              autoPopupKeyRef.current !== devKey
            ) {
              autoPopupKeyRef.current = devKey;
              setPunchPopupOpen(true);
            }
          } else {
            autoPopupKeyRef.current = null;
          }
        } catch {
          setAdbStatus({
            enabled: true,
            state: hw.capabilities.adb_ba_status,
            device_serial: hw.capabilities.adb_device_serial,
            device_model: hw.capabilities.adb_device_model,
            battery_level: null,
            usb_powered: null,
            ac_powered: null,
            clock_offset_sec: null,
            last_reading_at: null,
            detail: "Workstation USB bridge active",
          });
          if (hw.capabilities.adb_ba_status === "CONNECTED_READY") {
            const devKey = hw.capabilities.adb_device_serial ?? "USB";
            if (
              hw.capabilities.ba_first_time_setup_required === true &&
              autoPopupKeyRef.current !== devKey
            ) {
              autoPopupKeyRef.current = devKey;
              setPunchPopupOpen(true);
            }
          }
        }
      } else {
        setAdbStatus(null);
        autoPopupKeyRef.current = null;
      }
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to refresh BA machine workspace"));
    } finally {
      setLoading(false);
    }
  }, [token, filterGate, filterResult, autoSuspendedOnly, registerSearch]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshSignal]);

  // Live hardware events pushed from workstation ADB bridge WebSocket
  useEffect(() => {
    if (!edgeHw || typeof WebSocket === "undefined") {
      return;
    }
    let ws: WebSocket | null = null;
    try {
      ws = new WebSocket(buildEdgeHardwareWsUrl(edgeHw.baseUrl, token));
      ws.onmessage = (msgEvent) => {
        try {
          const parsedEvt = JSON.parse(
            String(msgEvent.data)
          ) as EdgeHardwareLiveEvent;
          if (parsedEvt.event_kind === "ADB_BA_STATUS_CHANGED") {
            if (parsedEvt.adb_ba_status) {
              setAdbStatus(parsedEvt.adb_ba_status);
              if (parsedEvt.adb_ba_status.state === "CONNECTED_READY") {
                const devKey = parsedEvt.adb_ba_status.device_serial ?? "USB";
                if (
                  parsedEvt.ba_first_time_setup_required === true &&
                  autoPopupKeyRef.current !== devKey
                ) {
                  autoPopupKeyRef.current = devKey;
                  setPunchPopupOpen(true);
                }
              } else {
                autoPopupKeyRef.current = null;
              }
            }
            if (parsedEvt.ba_gate_id) {
              setConfiguredBaGate(parsedEvt.ba_gate_id);
              if (
                STATION_GATES.includes(
                  parsedEvt.ba_gate_id as (typeof STATION_GATES)[number]
                )
              ) {
                setBaGateId(parsedEvt.ba_gate_id);
              }
            }
            if (parsedEvt.ba_punch_direction) {
              setConfiguredPunchDir(parsedEvt.ba_punch_direction);
            }
            if (parsedEvt.ba_device_serials) {
              setConfiguredDeviceSerials(parsedEvt.ba_device_serials);
            }
            if (typeof parsedEvt.ba_disconnect_grace_sec === "number") {
              setConfiguredGraceSec(parsedEvt.ba_disconnect_grace_sec);
              setCustomGraceDraft(parsedEvt.ba_disconnect_grace_sec);
            }
            if (parsedEvt.ba_armed_active === true && parsedEvt.ba_armed_name) {
              setArmedLabel(
                parsedEvt.ba_armed_pass_code
                  ? `${parsedEvt.ba_armed_name} (${parsedEvt.ba_armed_pass_code})`
                  : parsedEvt.ba_armed_name
              );
            } else if (parsedEvt.ba_armed_active === false) {
              setArmedLabel(null);
              setBaIdentityId("");
              setBaVisitorPassId("");
            }
          } else if (
            parsedEvt.event_kind === "ADB_BA_CHECK_CAPTURED" &&
            parsedEvt.ba_check_result
          ) {
            setLastBaResult(parsedEvt.ba_check_result);
            setArmedLabel(null);
            setBaIdentityId("");
            setBaVisitorPassId("");
            setBaNotes("");
            if (parsedEvt.ba_event_note) {
              setStatusMsg(parsedEvt.ba_event_note);
            }
            void loadRegisterOnly();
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
  }, [edgeHw, token, loadRegisterOnly]);

  async function handleProbeUsbBridge() {
    if (!edgeHw?.capabilities.adb_ba_enabled) return;
    setErrorMsg(null);
    try {
      const nextStatus =
        await edgeHardwareRequest<AdbBreathalyzerStatusResponse>(
          edgeHw.baseUrl,
          "/api/v1/edge/hardware/ba/status",
          { token }
        );
      setAdbStatus(nextStatus);
      setStatusMsg(
        `USB BA bridge Telemetry updated: ${adbBadgeMeta(nextStatus.state, nextStatus.device_serial).label}`
      );
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, "Unable to probe local USB ADB Breathalyzer")
      );
    }
  }

  async function reloadRecentForGate(
    targetGate: string,
    targetDir: BaPunchDirection = configuredPunchDir,
    targetSerials: string[] = configuredDeviceSerials
  ) {
    try {
      const serialsCsv =
        targetSerials.length > 0 ? targetSerials.join(",") : undefined;
      const resp = edgeHw
        ? await edgeHardwareRequest<RecentFrtPunchesResponse>(
            edgeHw.baseUrl,
            "/api/v1/edge/hardware/ba/recent-punches",
            {
              token,
              params: {
                gate_id: targetGate,
                limit: 10,
                offset: 0,
                entry_only: targetDir === "IN",
                punch_direction: targetDir,
                device_serials: serialsCsv,
                refresh: true,
              },
            }
          )
        : await apiRequest<RecentFrtPunchesResponse>(
            "/api/v1/edge-sync/recent-punches",
            {
              token,
              params: {
                gate_id: targetGate,
                limit: 10,
                offset: 0,
                entry_only: targetDir === "IN",
                punch_direction: targetDir,
                device_serials: serialsCsv,
              },
            }
          );
      const nextItems = resp.items ?? [];
      setRecentPunches(nextItems);
      setRecentHasMore(Boolean(resp.has_more));
      setRecentTotalCount(resp.total_count ?? nextItems.length);
    } catch {
      // Keep current list on transient error
    }
  }

  async function updateWorkstationBaSettings(patch: {
    gate_id?: string;
    punch_direction?: BaPunchDirection;
    device_serials?: string[];
    disconnect_grace_sec?: number;
  }) {
    const nextGate = (patch.gate_id ?? configuredBaGate).trim().toUpperCase();
    const nextDir = patch.punch_direction ?? configuredPunchDir;
    const nextSerials = patch.device_serials ?? configuredDeviceSerials;
    const nextGrace = Math.max(
      0,
      Math.min(3600, Math.round(patch.disconnect_grace_sec ?? configuredGraceSec))
    );
    if (!nextGate) return;

    setConfiguredBaGate(nextGate);
    setConfiguredPunchDir(nextDir);
    setConfiguredDeviceSerials(nextSerials);
    setConfiguredGraceSec(nextGrace);
    setCustomGraceDraft(nextGrace);
    if (STATION_GATES.includes(nextGate as (typeof STATION_GATES)[number])) {
      setBaGateId(nextGate);
    }
    setErrorMsg(null);
    setStatusMsg(null);
    if (!edgeHw) {
      await reloadRecentForGate(nextGate, nextDir, nextSerials);
      return;
    }
    setSavingBaGate(true);
    try {
      const cfg = await edgeHardwareRequest<WorkstationBaConfigResponse>(
        edgeHw.baseUrl,
        "/api/v1/edge/hardware/ba/config",
        {
          method: "PUT",
          token,
          body: {
            gate_id: nextGate,
            punch_direction: nextDir,
            device_serials: nextSerials,
            disconnect_grace_sec: nextGrace,
            acknowledge_device: true,
          },
        }
      );
      const effectiveGate = cfg.ba_gate_id || nextGate;
      const effectiveDir = cfg.punch_direction || nextDir;
      const effectiveSerials = cfg.device_serials ?? nextSerials;
      const effectiveGrace = cfg.disconnect_grace_sec ?? nextGrace;
      setConfiguredBaGate(effectiveGate);
      setConfiguredPunchDir(effectiveDir);
      setConfiguredDeviceSerials(effectiveSerials);
      setConfiguredGraceSec(effectiveGrace);
      setCustomGraceDraft(effectiveGrace);
      if (STATION_GATES.includes(effectiveGate as (typeof STATION_GATES)[number])) {
        setBaGateId(effectiveGate);
      }
      await reloadRecentForGate(effectiveGate, effectiveDir, effectiveSerials);
      setStatusMsg(
        `BA Test Settings synced (${humanGateLabel(effectiveGate)} · ${effectiveDir} · Hold ${effectiveGrace === 0 ? "Until Manual Hide" : `${effectiveGrace}s`}).`
      );
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, "Failed to update BA test settings on workstation")
      );
    } finally {
      setSavingBaGate(false);
    }
  }

  function toggleBaDeviceSerial(serialNumber: string) {
    const exists = configuredDeviceSerials.includes(serialNumber);
    const nextSerials = exists
      ? configuredDeviceSerials.filter((s) => s !== serialNumber)
      : [...configuredDeviceSerials, serialNumber];
    void updateWorkstationBaSettings({ device_serials: nextSerials });
  }

  async function handleClearArmed() {
    setArmedLabel(null);
    setBaIdentityId("");
    setBaVisitorPassId("");
    if (edgeHw?.capabilities.adb_ba_enabled) {
      try {
        await edgeHardwareRequest(
          edgeHw.baseUrl,
          "/api/v1/edge/hardware/ba/clear-armed",
          { method: "POST", token }
        );
        setStatusMsg(
          "Armed subject cleared — select a user before taking next test."
        );
      } catch {
        // Non-fatal
      }
    }
  }

  async function handleFetchMoreRecent() {
    const activeGate =
      configuredBaGate ||
      edgeHw?.capabilities.ba_gate_id ||
      edgeHw?.capabilities.assigned_gate_id ||
      baGateId ||
      "G2_MAIN";
    setFetchingMoreRecent(true);
    setErrorMsg(null);
    try {
      const serialsCsv =
        configuredDeviceSerials.length > 0
          ? configuredDeviceSerials.join(",")
          : undefined;
      const resp = edgeHw
        ? await edgeHardwareRequest<RecentFrtPunchesResponse>(
            edgeHw.baseUrl,
            "/api/v1/edge/hardware/ba/recent-punches",
            {
              token,
              params: {
                gate_id: activeGate,
                limit: 10,
                offset: recentPunches.length,
                entry_only: configuredPunchDir === "IN",
                punch_direction: configuredPunchDir,
                device_serials: serialsCsv,
              },
            }
          )
        : await apiRequest<RecentFrtPunchesResponse>(
            "/api/v1/edge-sync/recent-punches",
            {
              token,
              params: {
                gate_id: activeGate,
                limit: 10,
                offset: recentPunches.length,
                entry_only: configuredPunchDir === "IN",
                punch_direction: configuredPunchDir,
                device_serials: serialsCsv,
              },
            }
          );
      const nextItems = resp.items ?? [];
      setRecentPunches((prev) => {
        const seen = new Set(prev.map((x) => x.identity_id || x.tx_id));
        const merged = [...prev];
        for (const item of nextItems) {
          const k = item.identity_id || item.tx_id;
          if (!seen.has(k)) {
            seen.add(k);
            merged.push(item);
          }
        }
        return merged;
      });
      setRecentHasMore(Boolean(resp.has_more));
      if (typeof resp.total_count === "number") {
        setRecentTotalCount(resp.total_count);
      }
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to fetch more gate punches"));
    } finally {
      setFetchingMoreRecent(false);
    }
  }

  async function handleSelectPunchAndArm(punch: RecentFrtPunchItem) {
    if (!punch.identity_id) {
      setErrorMsg("Selected FRT scan does not map to a pass holder record.");
      return;
    }
    setErrorMsg(null);
    setWarningMsg(null);
    setBaSubjectKind("IDENTITY");
    setBaIdentityId(punch.identity_id);
    if (STATION_GATES.includes(punch.gate_id as (typeof STATION_GATES)[number])) {
      setBaGateId(punch.gate_id);
    }

    const displayName = punch.rank_or_title
      ? `${punch.rank_or_title} ${punch.full_name}`
      : punch.full_name;

    if (edgeHw?.capabilities.adb_ba_enabled) {
      try {
        const armResp = await edgeHardwareRequest<{ speech_text: string }>(
          edgeHw.baseUrl,
          "/api/v1/edge/hardware/ba/arm",
          {
            method: "POST",
            token,
            body: {
              identity_id: punch.identity_id,
              employee_id: punch.employee_id,
              employee_name: displayName,
              gate_id: punch.gate_id,
            },
          }
        );
        setArmedLabel(`${displayName} (${punch.display_pass_code})`);
        setStatusMsg(armResp.speech_text);
        return;
      } catch {
        // Fallback to local selection without aborting
      }
    }
    setArmedLabel(`${displayName} (${punch.display_pass_code})`);
    setStatusMsg(
      `Selected FRT scan ${displayName} (${punch.display_pass_code}) for BA test.`
    );
  }

  async function handleCaptureAdbBa() {
    if (!edgeHw?.capabilities.adb_ba_enabled) return;
    setErrorMsg(null);
    setWarningMsg(null);
    setStatusMsg(null);
    if (baSubjectKind === "IDENTITY" && !baIdentityId.trim()) {
      setErrorMsg(
        "Select a Subject Pass Holder before fetching live ADB Breathalyzer measurement."
      );
      return;
    }
    if (baSubjectKind === "VISITOR_PASS" && !baVisitorPassId.trim()) {
      setErrorMsg(
        "Select an Active Visitor Pass before fetching live ADB Breathalyzer measurement."
      );
      return;
    }

    setAdbCaptureBusy(true);
    try {
      const res = await edgeHardwareRequest<BreathalyzerCheckResponse>(
        edgeHw.baseUrl,
        "/api/v1/edge/hardware/ba/capture-and-submit",
        {
          method: "POST",
          token,
          body: {
            gate_id: baGateId,
            subject_identity_id:
              baSubjectKind === "IDENTITY" ? baIdentityId.trim() : null,
            subject_visitor_pass_id:
              baSubjectKind === "VISITOR_PASS" ? baVisitorPassId.trim() : null,
            analyzer_serial_no: analyzerSerial.trim() || null,
            notes: baNotes.trim() || null,
          },
        }
      );
      setBaBacValue(res.bac_mg_per_100ml);
      setLastBaResult(res);
      setArmedLabel(null);
      setBaIdentityId("");
      setBaVisitorPassId("");
      setBaNotes("");
      if (res.auto_suspended_access) {
        setWarningMsg(
          `USB ADB BA Check ${BA_RESULT_LABELS[res.result]} (${res.bac_mg_per_100ml} mg/100mL): Access auto-SUSPENDED and pushed to gates! Selection auto-cleared.`
        );
      } else {
        setStatusMsg(
          `USB ADB BA Check cleared at ${humanGateLabel(res.gate_id)}: ${res.bac_mg_per_100ml} mg/100mL PASS. Selection auto-cleared.`
        );
      }
      await loadRegisterOnly();
    } catch (err) {
      setErrorMsg(
        formatOperatorError(err, "Failed to capture reading from USB ADB BA machine")
      );
    } finally {
      setAdbCaptureBusy(false);
    }
  }

  async function handleSubmitManualBa(result: BreathalyzerResult) {
    setErrorMsg(null);
    setWarningMsg(null);
    setStatusMsg(null);
    if (baSubjectKind === "IDENTITY" && !baIdentityId.trim()) {
      setErrorMsg("Select a Station Pass Holder before logging a BA check.");
      return;
    }
    if (baSubjectKind === "VISITOR_PASS" && !baVisitorPassId.trim()) {
      setErrorMsg("Select an Active Visitor Pass before logging a BA check.");
      return;
    }

    const bacVal =
      result === "PASS_ZERO_BAC" ? 0 : baBacValue > 0 ? baBacValue : 0.05;

    setSubmitting(true);
    try {
      const res = await apiRequest<BreathalyzerCheckResponse>(
        "/api/v1/visitors/ba-checks",
        {
          method: "POST",
          token,
          body: {
            gate_id: baGateId,
            analyzer_serial_no: analyzerSerial.trim() || "BA-ALK-SULUR-01",
            subject_identity_id:
              baSubjectKind === "IDENTITY" ? baIdentityId.trim() : null,
            subject_visitor_pass_id:
              baSubjectKind === "VISITOR_PASS" ? baVisitorPassId.trim() : null,
            bac_mg_per_100ml: bacVal,
            result,
            notes: baNotes.trim() || null,
          },
        }
      );
      setLastBaResult(res);
      setBaBacValue(res.bac_mg_per_100ml);
      setArmedLabel(null);
      setBaIdentityId("");
      setBaVisitorPassId("");
      if (res.auto_suspended_access) {
        setWarningMsg(
          `BA Check ${BA_RESULT_LABELS[res.result]} (${res.bac_mg_per_100ml} mg/100mL): Subject auto-SUSPENDED and gate access revoked. Selection auto-cleared.`
        );
      } else {
        setStatusMsg(
          `BA Check cleared at ${humanGateLabel(res.gate_id)}: 0.00 mg/100mL PASS. Selection auto-cleared.`
        );
      }
      setBaNotes("");
      await loadRegisterOnly();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to record Breathalyzer check"));
    } finally {
      setSubmitting(false);
    }
  }

  async function handleInspectRowSubject(row: BreathalyzerCheckLogItem) {
    if (!onInspectEntity) return;
    const targetId =
      row.subject_kind === "IDENTITY"
        ? row.subject_identity_id
        : row.subject_visitor_pass_id;
    if (!targetId) return;
    setInspectBusyId(row.id);
    try {
      const inspected = await fetchInspectedEntity(
        token,
        row.subject_kind,
        targetId
      );
      onInspectEntity(inspected);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to inspect BA subject record"));
    } finally {
      setInspectBusyId(null);
    }
  }

  const passRate = useMemo(() => {
    if (!registerData || registerData.total_count === 0) return "100%";
    return `${Math.round((registerData.pass_count / registerData.total_count) * 100)}%`;
  }, [registerData]);

  const bridgeBadge = edgeHw?.capabilities.adb_ba_enabled
    ? adbBadgeMeta(
        adbStatus?.state ?? edgeHw.capabilities.adb_ba_status,
        adbStatus?.device_serial ?? edgeHw.capabilities.adb_device_serial
      )
    : { label: "Server Direct Mode (No Local USB BA Bridge)", variant: "neutral" as const };

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>
            BA Machine Control &amp; Register
          </Heading>
          <Text type="supporting" color="secondary">
            Live SC806 / ABA-2380A USB ADB breathalyzer bridge, FRT subject arming, 0.00 mg zero-tolerance logging &amp; station-wide BA register
          </Text>
        </VStack>
        <HStack gap={2} wrap="wrap" vAlign="center">
          <Badge variant={bridgeBadge.variant} label={bridgeBadge.label} />
          {edgeHw?.capabilities.adb_ba_enabled && (
            <Button
              size="sm"
              variant="secondary"
              label="Probe USB BA"
              onClick={() => void handleProbeUsbBridge()}
            />
          )}
          <Button
            size="sm"
            variant="primary"
            label="Recent Gate Users Pop-up (10+)"
            onClick={() => setPunchPopupOpen(true)}
          />
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label="Refresh All"
            isLoading={loading}
            onClick={() => void loadAll()}
          />
        </HStack>
      </HStack>
      </div>

      <FeedbackBanner
        errorMsg={errorMsg}
        warningMsg={warningMsg}
        statusMsg={statusMsg}
        onDismissError={() => setErrorMsg(null)}
        onDismissWarning={() => setWarningMsg(null)}
        onDismissStatus={() => setStatusMsg(null)}
      />

      {/* KPI Command Strip */}
      <Grid columns={{ minWidth: 210, max: 4 }} gap={3}>
        <Card padding={3}>
          <VStack gap={0.5}>
            <Text type="supporting" color="secondary">
              Total BA Tests (Filtered)
            </Text>
            <Heading level={3}>{registerData?.total_count ?? 0}</Heading>
            <Text type="supporting" color="secondary">
              {registerData?.known_analyzer_serials.length ?? 0} alcometer unit(s)
            </Text>
          </VStack>
        </Card>
        <Card padding={3} variant="muted">
          <VStack gap={0.5}>
            <Text type="supporting" color="secondary">
              0.00 mg Cleared (PASS)
            </Text>
            <Heading level={3}>{registerData?.pass_count ?? 0}</Heading>
            <Badge variant="green" label={`Clearance Rate ${passRate}`} />
          </VStack>
        </Card>
        <Card padding={3} variant="muted">
          <VStack gap={0.5}>
            <Text type="supporting" color="secondary">
              Positive BAC / Refused
            </Text>
            <Heading level={3}>
              {(registerData?.fail_positive_count ?? 0) +
                (registerData?.refused_count ?? 0)}
            </Heading>
            <Text type="supporting" color="secondary">
              {registerData?.fail_positive_count ?? 0} positive ·{" "}
              {registerData?.refused_count ?? 0} refused
            </Text>
          </VStack>
        </Card>
        <Card padding={3} variant="muted">
          <VStack gap={0.5}>
            <Text type="supporting" color="secondary">
              Auto-Suspended / Peak BAC
            </Text>
            <Heading level={3}>{registerData?.auto_suspended_count ?? 0}</Heading>
            <Badge
              variant={
                (registerData?.highest_bac_observed ?? 0) > 0 ? "red" : "green"
              }
              label={`Peak ${(registerData?.highest_bac_observed ?? 0).toFixed(2)} mg/100mL`}
            />
          </VStack>
        </Card>
      </Grid>

      {!canRecordTests && (
        <Banner
          status="info"
          collapsible={false}
          title="Read-Only Command Audit View"
          description="Only Gate Sentries, Pass Authorizers, and Master Admins can capture live BA readings or log manual breathalyzer outcomes."
        />
      )}

      {/* Testing Workstation + Gate Summary */}
      <Grid columns={{ minWidth: 380, max: 2 }} gap={4}>
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <HStack gap={2} vAlign="center">
                <BreathalyzerIcon width={18} height={18} />
                <Heading level={3}>Live BA Machine Console</Heading>
              </HStack>
              {armedLabel && (
                <HStack gap={1.5} vAlign="center">
                  <Badge variant="blue" label={`Armed: ${armedLabel}`} />
                  <Button
                    size="sm"
                    variant="ghost"
                    label="Clear"
                    onClick={() => void handleClearArmed()}
                  />
                </HStack>
              )}
            </HStack>

            <Card padding={3} variant="blue">
              <VStack gap={3}>
                <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                  <VStack gap={0.5}>
                    <Text weight="semibold">
                      BA Test Sync &amp; Disconnect Hold Settings
                    </Text>
                    <Text type="supporting" color="secondary">
                      {edgeHw?.capabilities.adb_ba_enabled
                        ? adbStatus?.device_model
                          ? `${adbStatus.device_model} (${adbStatus.device_serial ?? "USB"})${adbStatus?.battery_level !== null && adbStatus?.battery_level !== undefined ? ` · Battery ${adbStatus.battery_level}%` : ""}`
                          : "Workstation USB ADB Bridge Ready"
                        : "Server Direct Mode"}
                    </Text>
                  </VStack>
                  {canRecordTests && edgeHw?.capabilities.adb_ba_enabled && (
                    <Button
                      variant="primary"
                      label="Fetch Live BA Reading via USB (ADB)"
                      isLoading={adbCaptureBusy}
                      isDisabled={adbCaptureBusy}
                      onClick={() => void handleCaptureAdbBa()}
                    />
                  )}
                </HStack>

                {canRecordTests && (
                  <VStack gap={2}>
                    <Grid columns={{ minWidth: 220, max: 2 }} gap={2}>
                      <Selector
                        placement="below"
                        label="Configured Gate for BA"
                        value={configuredBaGate}
                        isDisabled={savingBaGate}
                        onChange={(v) => {
                          if (!v) return;
                          const nextGate = v.trim().toUpperCase();
                          const nextValidSerials =
                            nextGate === "ALL"
                              ? configuredDeviceSerials
                              : configuredDeviceSerials.filter((sn) =>
                                  stationDevices.some(
                                    (d) =>
                                      d.serial_number === sn &&
                                      d.gate_id === nextGate
                                  )
                                );
                          void updateWorkstationBaSettings({
                            gate_id: nextGate,
                            device_serials: nextValidSerials,
                          });
                        }}
                        options={[
                          { label: "All Station Gates", value: "ALL" },
                          ...ALL_ASSIGNABLE_GATES.map((g) => ({
                            label: humanGateLabel(g),
                            value: g,
                          })),
                        ]}
                      />

                      <SegmentedControl
                        label="FRT Punch Filter"
                        value={configuredPunchDir}
                        onChange={(v) => {
                          void updateWorkstationBaSettings({
                            punch_direction: v as BaPunchDirection,
                          });
                        }}
                      >
                        <SegmentedControlItem value="IN" label="Punch In" />
                        <SegmentedControlItem value="OUT" label="Punch Out" />
                        <SegmentedControlItem value="BOTH" label="Both" />
                      </SegmentedControl>
                    </Grid>

                    <VStack gap={1}>
                      <Text type="supporting" weight="semibold">
                        Specific FRT Devices (Optional Filter Along With Gate)
                      </Text>
                      <HStack gap={1.5} wrap="wrap">
                        <Button
                          size="sm"
                          variant={
                            configuredDeviceSerials.length === 0
                              ? "primary"
                              : "secondary"
                          }
                          isDisabled={savingBaGate}
                          label="All Devices at Gate"
                          onClick={() =>
                            void updateWorkstationBaSettings({
                              device_serials: [],
                            })
                          }
                        />
                        {stationDevices
                          .filter(
                            (d) =>
                              configuredBaGate === "ALL" ||
                              d.gate_id === configuredBaGate
                          )
                          .map((dev) => {
                            const selected = configuredDeviceSerials.includes(
                              dev.serial_number
                            );
                            return (
                              <Button
                                key={dev.serial_number}
                                size="sm"
                                variant={selected ? "primary" : "secondary"}
                                isDisabled={savingBaGate}
                                label={`${dev.display_name} (${dev.serial_number})`}
                                onClick={() =>
                                  toggleBaDeviceSerial(dev.serial_number)
                                }
                              />
                            );
                          })}
                      </HStack>
                    </VStack>

                    <VStack gap={1}>
                      <Text type="supporting" weight="semibold">
                        SC806 Disconnect Pop-up Hold (keeps overlay &amp; armed name if USB is loose)
                      </Text>
                      <HStack gap={1.5} wrap="wrap" vAlign="end">
                        {[
                          { label: "300s Default", val: 300 },
                          { label: "120s", val: 120 },
                          { label: "60s", val: 60 },
                          { label: "30s", val: 30 },
                          { label: "15s", val: 15 },
                          { label: "Until Manually Removed", val: 0 },
                        ].map((preset) => (
                          <Button
                            key={preset.val}
                            size="sm"
                            variant={
                              configuredGraceSec === preset.val
                                ? "primary"
                                : "secondary"
                            }
                            isDisabled={savingBaGate}
                            label={preset.label}
                            onClick={() =>
                              void updateWorkstationBaSettings({
                                disconnect_grace_sec: preset.val,
                              })
                            }
                          />
                        ))}
                        <NumberInput
                          label="Custom (sec, 0=Manual)"
                          value={customGraceDraft}
                          onChange={setCustomGraceDraft}
                          min={0}
                          max={3600}
                          step={5}
                          isDisabled={savingBaGate}
                        />
                        <Button
                          size="sm"
                          variant="secondary"
                          isDisabled={savingBaGate}
                          label="Apply"
                          onClick={() =>
                            void updateWorkstationBaSettings({
                              disconnect_grace_sec: customGraceDraft,
                            })
                          }
                        />
                      </HStack>
                    </VStack>
                  </VStack>
                )}
              </VStack>
            </Card>

            <Card padding={3} variant="muted">
              <VStack gap={2}>
                <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                  <Text weight="semibold">
                    Recent Users ({humanGateLabel(configuredBaGate || edgeHw?.capabilities.ba_gate_id || edgeHw?.capabilities.assigned_gate_id || baGateId)} · {configuredPunchDir === "BOTH" ? "In & Out" : configuredPunchDir === "OUT" ? "Punch Out" : "Punch In"}) — Showing {recentPunches.length}{recentTotalCount > recentPunches.length ? ` of ${recentTotalCount}` : ""}
                  </Text>
                  <HStack gap={1.5} wrap="wrap">
                    <Button
                      size="sm"
                      variant="secondary"
                      label="Open Pop-up"
                      onClick={() => setPunchPopupOpen(true)}
                    />
                    {recentHasMore && (
                      <Button
                        size="sm"
                        variant="secondary"
                        label="Fetch More (+10)"
                        isLoading={fetchingMoreRecent}
                        isDisabled={fetchingMoreRecent}
                        onClick={() => void handleFetchMoreRecent()}
                      />
                    )}
                    <Button
                      size="sm"
                      variant="ghost"
                      label="Reload Queue"
                      onClick={() => void loadAll()}
                    />
                  </HStack>
                </HStack>
                {recentPunches.length === 0 ? (
                  <Text type="supporting" color="secondary">
                    No matching FRT punches queued for{" "}
                    {humanGateLabel(configuredBaGate || edgeHw?.capabilities.ba_gate_id || edgeHw?.capabilities.assigned_gate_id || baGateId)}. Adjust gate/device/direction above or scan at the FRT terminal.
                  </Text>
                ) : (
                  <HStack gap={1.5} wrap="wrap">
                    {recentPunches.map((punch) => {
                      const isSel =
                        baSubjectKind === "IDENTITY" &&
                        baIdentityId === punch.identity_id;
                      const label = punch.rank_or_title
                        ? `${punch.rank_or_title} ${punch.full_name}`
                        : punch.full_name;
                      const dirTag =
                        punch.decision === "ACCEPTED_OUT" ||
                        (punch.decision === "DUPLICATE_IGNORED" &&
                          punch.resulting_presence === "OUTSIDE")
                          ? "OUT"
                          : "IN";
                      return (
                        <Button
                          key={punch.tx_id}
                          size="sm"
                          variant={isSel ? "primary" : "secondary"}
                          label={`${label} [${dirTag}] (${punch.display_pass_code} · ${punch.device_display_name})`}
                          onClick={() => void handleSelectPunchAndArm(punch)}
                        />
                      );
                    })}
                  </HStack>
                )}
              </VStack>
            </Card>

            <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
              <Selector
                placement="below"
                label="Gate Location"
                value={baGateId}
                onChange={setBaGateId}
                options={STATION_GATES.map((g) => ({
                  label: humanGateLabel(g),
                  value: g,
                }))}
              />
              <TextInput
                label="Alcometer Serial No"
                value={analyzerSerial}
                onChange={setAnalyzerSerial}
                placeholder="BA-ALK-SULUR-01"
              />
            </Grid>

            {(registerData?.known_analyzer_serials.length ?? 0) > 0 && (
              <HStack gap={1.5} wrap="wrap" vAlign="center">
                <Text type="supporting" color="secondary">
                  Known Analyzers:
                </Text>
                {registerData!.known_analyzer_serials.map((sn) => (
                  <Button
                    key={sn}
                    size="sm"
                    variant={analyzerSerial === sn ? "primary" : "ghost"}
                    label={sn}
                    onClick={() => setAnalyzerSerial(sn)}
                  />
                ))}
              </HStack>
            )}

            <SegmentedControl
              label="BA Subject Category"
              value={baSubjectKind}
              onChange={(v) =>
                setBaSubjectKind(v as "IDENTITY" | "VISITOR_PASS")
              }
            >
              <SegmentedControlItem
                value="IDENTITY"
                label="Station Pass Holder"
              />
              <SegmentedControlItem
                value="VISITOR_PASS"
                label="Active Visitor Pass"
              />
            </SegmentedControl>

            {baSubjectKind === "IDENTITY" ? (
              <IdentityPickerField
                label="Subject Pass Holder"
                value={baIdentityId}
                onChange={setBaIdentityId}
                token={token}
                searchFirstMode
                isRequired
              />
            ) : (
              <Selector
                placement="below"
                label="Active Visitor Pass"
                value={baVisitorPassId}
                onChange={setBaVisitorPassId}
                options={
                  activeVisitors.length > 0
                    ? activeVisitors.map((vp) => ({
                        label: `${vp.pass_number} · ${vp.visitor_full_name}`,
                        value: vp.id,
                      }))
                    : [{ label: "No active visitor passes", value: "" }]
                }
              />
            )}

            <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
              <NumberInput
                label="Measured BAC (mg / 100 mL)"
                value={baBacValue}
                onChange={setBaBacValue}
                min={0}
                max={500}
                step={0.01}
                isDisabled={!canRecordTests}
              />
              <TextInput
                label="Sentry Duty Remarks"
                value={baNotes}
                onChange={setBaNotes}
                isOptional
                isDisabled={!canRecordTests}
                placeholder="Shift / lane / breathalyzer strip note"
              />
            </Grid>

            {canRecordTests && (
              <HStack gap={2} wrap="wrap">
                <Button
                  variant="primary"
                  label="Log 0.00 PASS (Clear)"
                  isLoading={submitting}
                  isDisabled={submitting}
                  onClick={() => void handleSubmitManualBa("PASS_ZERO_BAC")}
                />
                <Button
                  variant="destructive"
                  label="Log POSITIVE FAIL (Auto-Suspend)"
                  isLoading={submitting}
                  isDisabled={submitting}
                  onClick={() => void handleSubmitManualBa("FAIL_POSITIVE_BAC")}
                />
                <Button
                  variant="secondary"
                  label="Log TEST REFUSED (Auto-Suspend)"
                  isLoading={submitting}
                  isDisabled={submitting}
                  onClick={() => void handleSubmitManualBa("REFUSED_TEST")}
                />
              </HStack>
            )}

            {lastBaResult && (
              <Card padding={3} variant="muted">
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center">
                    <Text weight="semibold">Most Recent Recorded Reading</Text>
                    <Badge
                      variant={resultBadgeVariant(lastBaResult.result)}
                      label={BA_RESULT_LABELS[lastBaResult.result]}
                    />
                  </HStack>
                  <MetadataList columns={2}>
                    <MetadataListItem label="BAC Reading">
                      {lastBaResult.bac_mg_per_100ml.toFixed(2)} mg/100mL
                    </MetadataListItem>
                    <MetadataListItem label="Auto-Suspended">
                      {lastBaResult.auto_suspended_access ? "YES — LOCKED" : "NO"}
                    </MetadataListItem>
                    <MetadataListItem label="Alcometer / Gate">
                      {lastBaResult.analyzer_serial_no} ·{" "}
                      {humanGateLabel(lastBaResult.gate_id)}
                    </MetadataListItem>
                    <MetadataListItem label="Recorded At (IST)">
                      {formatIstTimestamp(lastBaResult.checked_at)}
                    </MetadataListItem>
                  </MetadataList>
                </VStack>
              </Card>
            )}
          </VStack>
        </Card>

        {/* Right column: Gate-by-Gate Breakdown & Station Enforcement SOP */}
        <VStack gap={4}>
          <Card padding={4}>
            <VStack gap={3}>
              <HStack gap={2} vAlign="center">
                <ShieldIcon width={18} height={18} />
                <Heading level={3}>Gate-Wise Breathalyzer Telemetry</Heading>
              </HStack>
              <Table
                hasHover
                density="compact"
                emptyState={
                  <EmptyState
                    isCompact
                    title="No BA Checks Recorded Yet"
                    description="Per-gate totals appear as soon as sentries log tests."
                  />
                }
              >
                <TableHeader>
                  <TableRow>
                    <TableHeaderCell>Gate</TableHeaderCell>
                    <TableHeaderCell>Total</TableHeaderCell>
                    <TableHeaderCell>0.00 PASS</TableHeaderCell>
                    <TableHeaderCell>Positive BAC</TableHeaderCell>
                    <TableHeaderCell>Refused</TableHeaderCell>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {(registerData?.by_gate ?? []).map((g) => (
                    <TableRow key={g.gate_id}>
                      <TableCell>
                        <Text weight="semibold">
                          {humanGateLabel(g.gate_id)}
                        </Text>
                      </TableCell>
                      <TableCell>
                        <Text type="code" hasTabularNumbers>
                          {g.total_checks}
                        </Text>
                      </TableCell>
                      <TableCell>
                        <Badge variant="green" label={String(g.pass_count)} />
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={g.fail_positive_count > 0 ? "red" : "neutral"}
                          label={String(g.fail_positive_count)}
                        />
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={g.refused_count > 0 ? "yellow" : "neutral"}
                          label={String(g.refused_count)}
                        />
                      </TableCell>
                    </TableRow>
                  ))}
                </TableBody>
              </Table>
            </VStack>
          </Card>

          <Card padding={4} variant="muted">
            <VStack gap={2}>
              <Heading level={3}>
                Air Force Station Sulur Zero-Tolerance BA Protocol
              </Heading>
              <MetadataList columns={1}>
                <MetadataListItem label="Permitted BAC Limit">
                  Strictly 0.00 mg/100mL for entry / driving inside station
                  perimeter
                </MetadataListItem>
                <MetadataListItem label="Automatic Access Suspension">
                  Any BAC &gt; 0.00 or Test Refusal immediately suspends pass
                  holder access, cascades suspension to owned vehicles, reclaims
                  visitor RFID badges, and queues ADMS terminal delete sync
                </MetadataListItem>
                <MetadataListItem label="USB Hardware Integration">
                  SC806 Android bridge pushes live blow readings directly over
                  adb-reverse into Core Server with forensic audit sealing
                </MetadataListItem>
              </MetadataList>
            </VStack>
          </Card>
        </VStack>
      </Grid>

      {/* Complete Searchable Breathalyzer Register */}
      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <VStack gap={0.5}>
              <Heading level={3}>
                Station Breathalyzer Register ({registerData?.total_count ?? 0})
              </Heading>
              <Text type="supporting" color="secondary">
                Click any subject to open their full pass/visitor profile, vehicle cascade, and reinstatement controls
              </Text>
            </VStack>
            <Button
              size="sm"
              variant="secondary"
              label="Clear Register Filters"
              onClick={() => {
                setRegisterSearch("");
                setFilterGate("ALL");
                setFilterResult("ALL");
                setAutoSuspendedOnly(false);
              }}
            />
          </HStack>

          <Grid columns={{ minWidth: 200, max: 4 }} gap={2}>
            <TextInput
              label="Filter BA Register"
              value={registerSearch}
              onChange={setRegisterSearch}
              startIcon={<SearchIcon width={14} height={14} />}
              placeholder="Name, Pass Code, Analyzer Serial, Sentry..."
            />
            <Selector
              placement="below"
              label="Gate Filter"
              value={filterGate}
              onChange={setFilterGate}
              options={[
                { label: "All Station Gates", value: "ALL" },
                ...STATION_GATES.map((g) => ({
                  label: humanGateLabel(g),
                  value: g,
                })),
              ]}
            />
            <Selector
              placement="below"
              label="Outcome Filter"
              value={filterResult}
              onChange={setFilterResult}
              options={[
                { label: "All Outcomes", value: "ALL" },
                { label: "0.00 PASS (Cleared)", value: "PASS_ZERO_BAC" },
                { label: "POSITIVE FAIL (BAC > 0)", value: "FAIL_POSITIVE_BAC" },
                { label: "TEST REFUSED", value: "REFUSED_TEST" },
              ]}
            />
            <VStack gap={1} vAlign="end">
              <Switch
                label="Auto-Suspended Cases Only"
                value={autoSuspendedOnly}
                onChange={setAutoSuspendedOnly}
              />
            </VStack>
          </Grid>

          <Table
            hasHover
            density="compact"
            emptyState={
              <EmptyState
                isCompact
                title="No Matching Breathalyzer Records"
                description="No breathalyzer tests match the selected filters."
              />
            }
          >
            <TableHeader>
              <TableRow>
                <TableHeaderCell>Tested At (IST)</TableHeaderCell>
                <TableHeaderCell>Subject</TableHeaderCell>
                <TableHeaderCell>Gate &amp; Analyzer</TableHeaderCell>
                <TableHeaderCell>BAC (mg/100mL)</TableHeaderCell>
                <TableHeaderCell>Outcome</TableHeaderCell>
                <TableHeaderCell>Access Effect</TableHeaderCell>
                <TableHeaderCell>Conducted By</TableHeaderCell>
                <TableHeaderCell>Remarks</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(registerData?.items ?? []).map((row) => (
                <TableRow key={row.id}>
                  <TableCell>
                    <Text type="code" size="sm">
                      {formatIstTimestamp(row.checked_at)}
                    </Text>
                  </TableCell>
                  <TableCell>
                    <VStack gap={0.5}>
                      <Button
                        size="sm"
                        variant="ghost"
                        isLoading={inspectBusyId === row.id}
                        label={`${row.subject_rank_or_title ? `${row.subject_rank_or_title} ` : ""}${row.subject_name} (${row.subject_code})`}
                        onClick={() => void handleInspectRowSubject(row)}
                      />
                      <Text type="supporting" color="secondary">
                        {row.subject_kind === "IDENTITY"
                          ? "Pass Holder"
                          : "Visitor Pass"}{" "}
                        · {row.subject_category_or_zone}
                      </Text>
                    </VStack>
                  </TableCell>
                  <TableCell>
                    <VStack gap={0.5}>
                      <Text weight="semibold">
                        {humanGateLabel(row.gate_id)}
                      </Text>
                      <Text type="code" size="sm" color="secondary">
                        {row.analyzer_serial_no}
                      </Text>
                    </VStack>
                  </TableCell>
                  <TableCell>
                    <Badge
                      variant={row.bac_mg_per_100ml > 0 ? "red" : "green"}
                      label={row.bac_mg_per_100ml.toFixed(2)}
                    />
                  </TableCell>
                  <TableCell>
                    <Badge
                      variant={resultBadgeVariant(row.result)}
                      label={BA_RESULT_LABELS[row.result]}
                    />
                  </TableCell>
                  <TableCell>
                    {row.auto_suspended_access ? (
                      <Badge
                        variant="red"
                        label={`SUSPENDED (${row.subject_current_status ?? "REVOKED"})`}
                      />
                    ) : (
                      <Badge variant="neutral" label="No Lockout" />
                    )}
                  </TableCell>
                  <TableCell>
                    <Text type="code" size="sm">
                      {row.conducted_by_service_no}
                    </Text>
                  </TableCell>
                  <TableCell>
                    {editingRemarkId === row.id ? (
                      <HStack gap={1} vAlign="center" wrap="nowrap">
                        <TextInput
                          label="Edit BA remark"
                          isLabelHidden
                          size="sm"
                          value={remarkDraft}
                          onChange={setRemarkDraft}
                          placeholder="Add post-test remark..."
                          hasAutoFocus
                          width={180}
                          onEnter={() => void handleSaveRemark(row.id)}
                          onKeyDown={(e) => {
                            if (e.key === "Escape") setEditingRemarkId(null);
                          }}
                        />
                        <Button
                          size="sm"
                          variant="primary"
                          label="Save"
                          isLoading={savingRemarkId === row.id}
                          onClick={() => void handleSaveRemark(row.id)}
                        />
                        <Button
                          size="sm"
                          variant="ghost"
                          label="Cancel"
                          onClick={() => setEditingRemarkId(null)}
                        />
                      </HStack>
                    ) : (
                      <HStack gap={1} vAlign="center" wrap="wrap">
                        <Text type="supporting" color="secondary">
                          {row.notes ?? "—"}
                        </Text>
                        {canRecordTests && (
                          <Button
                            size="sm"
                            variant="ghost"
                            label={row.notes ? "Edit" : "Add Remark"}
                            onClick={() => {
                              setEditingRemarkId(row.id);
                              setRemarkDraft(row.notes ?? "");
                            }}
                          />
                        )}
                      </HStack>
                    )}
                  </TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </VStack>
      </Card>

      <BaGatePunchPopupDialog
        isOpen={punchPopupOpen}
        onOpenChange={setPunchPopupOpen}
        token={token}
        edgeHw={edgeHw}
        adbStatus={adbStatus}
        assignedGateId={
          configuredBaGate ||
          edgeHw?.capabilities.ba_gate_id ||
          edgeHw?.capabilities.assigned_gate_id ||
          baGateId
        }
        punchDirection={configuredPunchDir}
        deviceSerials={configuredDeviceSerials}
        disconnectGraceSec={configuredGraceSec}
        stationDevices={stationDevices}
        workstationCode={edgeHw?.capabilities.workstation_code}
        canRecordTests={canRecordTests}
        onGateConfigured={(nextGate) => {
          setConfiguredBaGate(nextGate);
          if (
            STATION_GATES.includes(nextGate as (typeof STATION_GATES)[number])
          ) {
            setBaGateId(nextGate);
          }
          void reloadRecentForGate(nextGate);
        }}
        onSettingsConfigured={(cfg) => {
          if (cfg.ba_gate_id) {
            setConfiguredBaGate(cfg.ba_gate_id);
            if (
              STATION_GATES.includes(
                cfg.ba_gate_id as (typeof STATION_GATES)[number]
              )
            ) {
              setBaGateId(cfg.ba_gate_id);
            }
          }
          if (cfg.punch_direction) {
            setConfiguredPunchDir(cfg.punch_direction);
          }
          if (cfg.device_serials) {
            setConfiguredDeviceSerials(cfg.device_serials);
          }
          if (typeof cfg.disconnect_grace_sec === "number") {
            setConfiguredGraceSec(cfg.disconnect_grace_sec);
            setCustomGraceDraft(cfg.disconnect_grace_sec);
          }
          void reloadRecentForGate(
            cfg.ba_gate_id || configuredBaGate,
            cfg.punch_direction || configuredPunchDir,
            cfg.device_serials ?? configuredDeviceSerials
          );
        }}
        onArmedSubject={(punch, speechText) => {
          const displayName = punch.rank_or_title
            ? `${punch.rank_or_title} ${punch.full_name}`
            : punch.full_name;
          if (punch.identity_id) {
            setBaSubjectKind("IDENTITY");
            setBaIdentityId(punch.identity_id);
          }
          if (
            STATION_GATES.includes(
              punch.gate_id as (typeof STATION_GATES)[number]
            )
          ) {
            setBaGateId(punch.gate_id);
          }
          setArmedLabel(`${displayName} (${punch.display_pass_code})`);
          setStatusMsg(speechText);
        }}
        onClearedArmed={() => {
          setArmedLabel(null);
          setBaIdentityId("");
          setBaVisitorPassId("");
        }}
        onCapturedReading={(res) => {
          setLastBaResult(res);
          setArmedLabel(null);
          setBaIdentityId("");
          setBaVisitorPassId("");
          setBaNotes("");
          void loadRegisterOnly();
        }}
      />
    </VStack>
  );
}
