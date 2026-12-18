import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import {
  Layout,
  LayoutContent,
  LayoutFooter,
  LayoutHeader,
} from "@astryxdesign/core/Layout";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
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
import { ToggleButton } from "@astryxdesign/core/ToggleButton";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest, bulkSyncDeviceCooldown, formatIstTimestamp } from "../api/client";
import {
  ALL_ASSIGNABLE_GATES,
  type ApproverStampRecord,
  type DeviceDeleteResponse,
  type DeviceIpProbeResponse,
  type DeviceOperationalMode,
  type DeviceQueueClearResponse,
  type DeviceQueueLogEntryResponse,
  type DeviceQueueStatusResponse,
  type DeviceResponse,
  type DeviceResyncResponse,
  type EdgeHardwareDeviceState,
  type LaneType,
  type OperatorMeResponse,
  type PendingAdmsDeviceResponse,
  type WorkstationNodeDeleteResponse,
  type WorkstationNodeResponse,
  type WorkstationNodeTokenResponse,
  type WorkstationRole,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  PlusIcon,
  RefreshIcon,
  ServerStackIcon,
  TrashIcon,
} from "../components/Icons";
import {
  humanGateDescription,
  humanGateLabel,
  LANE_TYPE_LABELS,
  OPERATIONAL_MODE_META,
  WORKSTATION_ROLE_META,
} from "../utils/humanLabels";

interface DevicesAndQueuesTabProps {
  me: OperatorMeResponse;
  token: string;
  refreshSignal?: number;
  onDevicesChanged?: () => Promise<void> | void;
}

type PendingDeviceBioAction =
  | { kind: "UPDATE_DEVICE"; serial: string; payload: Record<string, unknown> }
  | { kind: "REGISTER_WORKSTATION"; payload: Record<string, unknown> }
  | {
      kind: "UPDATE_WORKSTATION";
      workstationCode: string;
      payload: Record<string, unknown>;
    };

function isTerminalOnline(lastSeenAt: string | null | undefined): boolean {
  if (!lastSeenAt) return false;
  const ms = Date.parse(lastSeenAt);
  if (Number.isNaN(ms)) return false;
  return Date.now() - ms <= 3 * 60_000;
}

function formatBaPeripheralBadge(
  state: EdgeHardwareDeviceState | null | undefined,
  serial: string | null | undefined,
  model: string | null | undefined,
  batteryLevel: number | null | undefined
): {
  label: string;
  variant: "green" | "yellow" | "red" | "neutral";
} {
  const nameTag = [model, serial].filter(Boolean).join(" · ") || "USB BA";
  const batTag =
    batteryLevel !== null && batteryLevel !== undefined
      ? ` (${batteryLevel}%)`
      : "";
  switch (state) {
    case "CONNECTED_READY":
      return { label: `BA Ready: ${nameTag}${batTag}`, variant: "green" };
    case "DEVICE_UNAUTHORIZED":
      return { label: `BA Unauthorized: ${nameTag}`, variant: "yellow" };
    case "DISCONNECTED":
      if (serial) {
        return { label: `BA Needs USB/ADB Mode: ${nameTag}`, variant: "yellow" };
      }
      return { label: "BA Unplugged", variant: "neutral" };
    default:
      return { label: "BA Off", variant: "neutral" };
  }
}

export function DevicesAndQueuesTab({
  me,
  token,
  refreshSignal = 0,
  onDevicesChanged,
}: DevicesAndQueuesTabProps) {
  const isMasterAdmin = me.role === "MASTER_ADMIN";

  const [devices, setDevices] = useState<DeviceResponse[]>([]);
  const [pendingDevices, setPendingDevices] = useState<PendingAdmsDeviceResponse[]>(
    []
  );
  const [queues, setQueues] = useState<DeviceQueueStatusResponse[]>([]);
  const [workstations, setWorkstations] = useState<WorkstationNodeResponse[]>([]);
  const [gateFilter, setGateFilter] = useState<string>("ALL");
  const [onlineFilter, setOnlineFilter] = useState<"ALL" | "ONLINE" | "OFFLINE">("ALL");
  const [bulkCooldownSec, setBulkCooldownSec] = useState<number>(60);
  const [bulkSyncingCooldown, setBulkSyncingCooldown] = useState(false);
  const [loading, setLoading] = useState(false);

  // FRT Edit Dialog state
  const [editingDevice, setEditingDevice] = useState<DeviceResponse | null>(null);
  const [editDisplayName, setEditDisplayName] = useState("");
  const [editGateId, setEditGateId] = useState<string>("G2_MAIN");
  const [editLaneType, setEditLaneType] = useState<LaneType>("PEDESTRIAN");
  const [editMode, setEditMode] =
    useState<DeviceOperationalMode>("BIDIRECTIONAL_GATE");
  const [editIp, setEditIp] = useState("");
  const [editMac, setEditMac] = useState("");
  const [editCooldownSec, setEditCooldownSec] = useState<number>(60);
  const [editEnabled, setEditEnabled] = useState(true);

  // Add / Approve FRT Dialog state
  const [addFrtOpen, setAddFrtOpen] = useState(false);
  const [approvingPending, setApprovingPending] =
    useState<PendingAdmsDeviceResponse | null>(null);
  const [newFrtSerial, setNewFrtSerial] = useState("");
  const [newFrtName, setNewFrtName] = useState("");
  const [newFrtGateId, setNewFrtGateId] = useState<string>("G2_MAIN");
  const [newFrtLaneType, setNewFrtLaneType] = useState<LaneType>("PEDESTRIAN");
  const [newFrtMode, setNewFrtMode] =
    useState<DeviceOperationalMode>("BIDIRECTIONAL_GATE");
  const [newFrtIp, setNewFrtIp] = useState("");
  const [newFrtMac, setNewFrtMac] = useState("");
  const [newFrtCooldownSec, setNewFrtCooldownSec] = useState<number>(60);
  const [probingMac, setProbingMac] = useState(false);

  // Remove FRT confirmation state
  const [removingDevice, setRemovingDevice] = useState<DeviceResponse | null>(null);

  // ADMS Queue Log Inspector state
  const [inspectQueueSerial, setInspectQueueSerial] = useState<string | null>(null);
  const [queueLogs, setQueueLogs] = useState<DeviceQueueLogEntryResponse[]>([]);
  const [loadingQueueLogs, setLoadingQueueLogs] = useState(false);

  // Add Workstation Dialog state
  const [addWksOpen, setAddWksOpen] = useState(false);
  const [newWksCode, setNewWksCode] = useState("");
  const [newWksName, setNewWksName] = useState("");
  const [newWksRole, setNewWksRole] =
    useState<WorkstationRole>("MAIN_GATE_WORKSTATION");
  const [newWksGateId, setNewWksGateId] = useState<string>("G2_MAIN");
  const [newWksIp, setNewWksIp] = useState("");
  const [newWksMac, setNewWksMac] = useState("");
  const [newWksHotStandby, setNewWksHotStandby] = useState(false);
  const [mintedWksToken, setMintedWksToken] =
    useState<WorkstationNodeTokenResponse | null>(null);

  // Edit / Remove Workstation Dialog state
  const [editingWks, setEditingWks] = useState<WorkstationNodeResponse | null>(
    null
  );
  const [editWksName, setEditWksName] = useState("");
  const [editWksRole, setEditWksRole] =
    useState<WorkstationRole>("MAIN_GATE_WORKSTATION");
  const [editWksGateId, setEditWksGateId] = useState<string>("G2_MAIN");
  const [editWksIp, setEditWksIp] = useState("");
  const [editWksMac, setEditWksMac] = useState("");
  const [editWksHotStandby, setEditWksHotStandby] = useState(false);
  const [editWksEnabled, setEditWksEnabled] = useState(true);
  const [removingWks, setRemovingWks] = useState<WorkstationNodeResponse | null>(
    null
  );

  const [bioAction, setBioAction] = useState<PendingDeviceBioAction | null>(null);
  const [resyncingSerial, setResyncingSerial] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadFleet = useCallback(async () => {
    setLoading(true);
    try {
      const [devs, qs, wks, pending] = await Promise.all([
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }),
        apiRequest<DeviceQueueStatusResponse[]>("/api/v1/adms/queues", {
          token,
        }).catch(() => []),
        apiRequest<WorkstationNodeResponse[]>("/api/v1/edge-sync/nodes", {
          token,
        }).catch(() => []),
        isMasterAdmin
          ? apiRequest<PendingAdmsDeviceResponse[]>("/api/v1/devices/pending", {
              token,
            }).catch(() => [])
          : Promise.resolve([]),
      ]);
      setDevices(devs);
      setQueues(qs);
      setWorkstations(wks);
      setPendingDevices(pending);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load devices & workstations"));
    } finally {
      setLoading(false);
    }
  }, [isMasterAdmin, token]);

  useEffect(() => {
    void loadFleet();
  }, [loadFleet, refreshSignal]);

  const queueBySerial = useMemo(() => {
    const map = new Map<string, DeviceQueueStatusResponse>();
    for (const q of queues) {
      map.set(q.serial_number, q);
    }
    return map;
  }, [queues]);

  const fleetSummary = useMemo(() => {
    const enabled = devices.filter((d) => d.is_enabled).length;
    const online = devices.filter((d) => isTerminalOnline(d.last_seen_at)).length;
    const syncHeld = devices.filter((d) => d.sync_pending_gate_purge).length;
    const pending = queues.reduce((acc, q) => acc + q.pending_count, 0);
    const failed = queues.reduce((acc, q) => acc + q.failed_count, 0);
    return { total: devices.length, enabled, online, syncHeld, pending, failed };
  }, [devices, queues]);

  const availableGateIds = useMemo(() => {
    const known = new Set<string>(ALL_ASSIGNABLE_GATES);
    for (const d of devices) {
      known.add(d.gate_id);
    }
    return Array.from(known);
  }, [devices]);

  const gateGroups = useMemo(() => {
    const orderedGates =
      gateFilter === "ALL" ? availableGateIds : [gateFilter];
    return orderedGates
      .map((gateId) => ({
        gateId,
        items: devices.filter((d) => {
          if (d.gate_id !== gateId) return false;
          if (onlineFilter === "ONLINE") return isTerminalOnline(d.last_seen_at);
          if (onlineFilter === "OFFLINE") return !isTerminalOnline(d.last_seen_at);
          return true;
        }),
      }))
      .filter((g) => g.items.length > 0);
  }, [availableGateIds, devices, gateFilter, onlineFilter]);

  async function probeMacFromIp(
    endpoint: "/api/v1/devices/probe-mac" | "/api/v1/edge-sync/nodes/probe-mac",
    ip: string,
    onMacResolved: (mac: string) => void,
    onFrtProbeResult?: (res: DeviceIpProbeResponse) => void
  ) {
    const cleanIp = ip.trim();
    if (!cleanIp) {
      setErrorMsg("Enter a LAN IP address first to fetch hardware MAC.");
      return;
    }
    setProbingMac(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await apiRequest<DeviceIpProbeResponse>(endpoint, {
        method: "POST",
        token,
        body: { ip_address: cleanIp },
      });
      if (res.mac_address) {
        onMacResolved(res.mac_address);
      }
      onFrtProbeResult?.(res);
      setStatusMsg(res.detail);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "IP-to-MAC probe failed"));
    } finally {
      setProbingMac(false);
    }
  }

  function openAddFrtDialog() {
    setApprovingPending(null);
    setNewFrtSerial("");
    setNewFrtName("");
    setNewFrtGateId("G2_MAIN");
    setNewFrtLaneType("PEDESTRIAN");
    setNewFrtMode("BIDIRECTIONAL_GATE");
    setNewFrtIp("");
    setNewFrtMac("");
    setNewFrtCooldownSec(60);
    setAddFrtOpen(true);
  }

  function openApprovePendingDialog(pending: PendingAdmsDeviceResponse) {
    setApprovingPending(pending);
    setNewFrtSerial(pending.serial_number);
    setNewFrtName(`Terminal ${pending.serial_number.slice(-4)}`);
    setNewFrtGateId("G2_MAIN");
    setNewFrtLaneType("PEDESTRIAN");
    setNewFrtMode("BIDIRECTIONAL_GATE");
    setNewFrtIp(pending.last_known_ip ?? "");
    setNewFrtMac(pending.mac_address ?? "");
    setNewFrtCooldownSec(60);
    setAddFrtOpen(true);
  }

  async function handleSubmitAddOrApproveFrt() {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      if (approvingPending) {
        const created = await apiRequest<DeviceResponse>(
          `/api/v1/devices/pending/${encodeURIComponent(
            approvingPending.serial_number
          )}/approve`,
          {
            method: "POST",
            token,
            body: {
              display_name: newFrtName.trim() || approvingPending.serial_number,
              gate_id: newFrtGateId,
              lane_type: newFrtLaneType,
              operational_mode: newFrtMode,
              dock_state: "OUTDOOR_MOUNTED",
              duplicate_cooldown_sec: newFrtCooldownSec,
              last_known_ip: newFrtIp.trim() || null,
              mac_address: newFrtMac.trim() || null,
            },
          }
        );
        setStatusMsg(
          `Approved & bound ${created.serial_number} at ${humanGateLabel(
            created.gate_id
          )}${created.sync_pending_gate_purge ? " — initial gate user sync queued." : "."}`
        );
      } else {
        const cleanSerial = newFrtSerial.trim().toUpperCase();
        const fallbackSuffix =
          cleanSerial.slice(-4) ||
          newFrtMac.trim().replace(/[^A-Fa-f0-9]/g, "").slice(-4) ||
          newFrtIp.trim().split(".").pop() ||
          "FRT";
        const created = await apiRequest<DeviceResponse>("/api/v1/devices", {
          method: "POST",
          token,
          body: {
            serial_number: cleanSerial || null,
            display_name: newFrtName.trim() || `Terminal ${fallbackSuffix}`,
            gate_id: newFrtGateId,
            lane_type: newFrtLaneType,
            operational_mode: newFrtMode,
            dock_state: "OUTDOOR_MOUNTED",
            duplicate_cooldown_sec: newFrtCooldownSec,
            last_known_ip: newFrtIp.trim() || null,
            mac_address: newFrtMac.trim() || null,
          },
        });
        const serialHint = created.serial_number.startsWith("AUTO-MAC-")
          ? `Bound by MAC (${created.mac_address}) — Hardware Serial will auto-bind on first ADMS poll`
          : `Registered terminal ${created.serial_number} (${created.mac_address ?? "MAC auto-bind on first punch"})`;
        setStatusMsg(
          `${serialHint}${created.sync_pending_gate_purge ? " — initial gate user sync queued." : "."}`
        );
      }
      setAddFrtOpen(false);
      setApprovingPending(null);
      void loadFleet();
      void onDevicesChanged?.();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to save terminal"));
    }
  }

  function openDeviceEditor(dev: DeviceResponse) {
    setEditingDevice(dev);
    setEditDisplayName(dev.display_name);
    setEditGateId(dev.gate_id);
    setEditLaneType(dev.lane_type);
    setEditMode(dev.operational_mode);
    setEditIp(dev.last_known_ip ?? "");
    setEditMac(dev.mac_address ?? "");
    setEditCooldownSec(dev.duplicate_cooldown_sec);
    setEditEnabled(dev.is_enabled);
  }

  async function applyDevicePatch(
    serial: string,
    payload: Record<string, unknown>,
    ticket?: string
  ) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const updated = await apiRequest<DeviceResponse>(
        `/api/v1/devices/${encodeURIComponent(serial)}`,
        {
          method: "PATCH",
          token,
          approverTicket: ticket,
          body: payload,
        }
      );
      setStatusMsg(
        `Updated terminal ${updated.serial_number} at ${humanGateLabel(
          updated.gate_id
        )} (${OPERATIONAL_MODE_META[updated.operational_mode].label})${
          updated.sync_pending_gate_purge
            ? " — gate purge & authorized-user resync queued (punches held until terminal ACKs)."
            : "."
        }`
      );
      setEditingDevice(null);
      setBioAction(null);
      void loadFleet();
      void onDevicesChanged?.();
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Failed to update terminal config"));
    }
  }

  function handleSaveDeviceConfig() {
    if (!editingDevice) return;
    const payload: Record<string, unknown> = {
      display_name: editDisplayName.trim() || editingDevice.display_name,
      gate_id: editGateId,
      lane_type: editLaneType,
      operational_mode: editMode,
      duplicate_cooldown_sec: editCooldownSec,
      last_known_ip: editIp.trim() || null,
      mac_address: editMac.trim() || null,
      is_enabled: editEnabled,
    };
    const needsBio =
      editMode !== editingDevice.operational_mode ||
      (!editEnabled && editingDevice.is_enabled);

    if (needsBio) {
      setBioAction({
        kind: "UPDATE_DEVICE",
        serial: editingDevice.serial_number,
        payload,
      });
    } else {
      void applyDevicePatch(editingDevice.serial_number, payload);
    }
  }

  async function handleConfirmRemoveDevice(serial: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await apiRequest<DeviceDeleteResponse>(
        `/api/v1/devices/${encodeURIComponent(serial)}`,
        {
          method: "DELETE",
          token,
        }
      );
      setStatusMsg(res.detail);
      setRemovingDevice(null);
      void loadFleet();
      void onDevicesChanged?.();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to remove terminal"));
    }
  }

  async function openQueueLogsDialog(serial: string) {
    setInspectQueueSerial(serial);
    setLoadingQueueLogs(true);
    try {
      const rows = await apiRequest<DeviceQueueLogEntryResponse[]>(
        `/api/v1/adms/devices/${encodeURIComponent(serial)}/queue-logs`,
        { token }
      );
      setQueueLogs(rows);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to load ADMS queue logs"));
      setQueueLogs([]);
    } finally {
      setLoadingQueueLogs(false);
    }
  }

  async function handleClearFailedQueue(serial: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await apiRequest<DeviceQueueClearResponse>(
        `/api/v1/adms/devices/${encodeURIComponent(serial)}/clear-failed-queue`,
        { method: "POST", token }
      );
      setStatusMsg(
        `Cleared ${res.cleared_failed_commands} failed queue command(s) on ${res.serial_number}.`
      );
      void loadFleet();
      if (inspectQueueSerial === serial) {
        void openQueueLogsDialog(serial);
      }
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to clear terminal queue errors"));
    }
  }

  function openAddWorkstationDialog() {
    setNewWksCode("");
    setNewWksName("");
    setNewWksRole("MAIN_GATE_WORKSTATION");
    setNewWksGateId("G2_MAIN");
    setNewWksIp("");
    setNewWksMac("");
    setNewWksHotStandby(false);
    setAddWksOpen(true);
  }

  function handleSubmitAddWorkstation() {
    const code = newWksCode.trim().toUpperCase();
    if (!code) {
      setErrorMsg("Enter a Workstation Code (e.g. WKS-PASS-01).");
      return;
    }
    setBioAction({
      kind: "REGISTER_WORKSTATION",
      payload: {
        workstation_code: code,
        display_name: newWksName.trim() || code,
        assigned_gate_id: newWksGateId,
        workstation_role: newWksRole,
        lan_ip_address: newWksIp.trim() || null,
        mac_address: newWksMac.trim() || null,
        is_hot_standby: newWksHotStandby,
      },
    });
  }

  function openWorkstationEditor(wks: WorkstationNodeResponse) {
    setEditingWks(wks);
    setEditWksName(wks.display_name);
    setEditWksRole(wks.workstation_role ?? "MAIN_GATE_WORKSTATION");
    setEditWksGateId(wks.assigned_gate_id);
    setEditWksIp(wks.lan_ip_address ?? "");
    setEditWksMac(wks.mac_address ?? "");
    setEditWksHotStandby(wks.is_hot_standby);
    setEditWksEnabled(wks.is_enabled);
  }

  async function applyWorkstationPatch(
    workstationCode: string,
    payload: Record<string, unknown>,
    ticket?: string
  ) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const updated = await apiRequest<WorkstationNodeResponse>(
        `/api/v1/edge-sync/nodes/${encodeURIComponent(workstationCode)}`,
        {
          method: "PATCH",
          token,
          approverTicket: ticket,
          body: payload,
        }
      );
      setStatusMsg(
        `Updated workstation ${updated.workstation_code} (${
          updated.workstation_role
            ? WORKSTATION_ROLE_META[updated.workstation_role]?.label
            : humanGateLabel(updated.assigned_gate_id)
        }).`
      );
      setEditingWks(null);
      setBioAction(null);
      void loadFleet();
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Failed to update workstation"));
    }
  }

  function handleSaveWorkstationConfig() {
    if (!editingWks) return;
    const payload: Record<string, unknown> = {
      display_name: editWksName.trim() || editingWks.display_name,
      assigned_gate_id: editWksGateId,
      workstation_role: editWksRole,
      lan_ip_address: editWksIp.trim() || null,
      mac_address: editWksMac.trim() || null,
      is_hot_standby: editWksHotStandby,
      is_enabled: editWksEnabled,
    };
    const needsBio =
      editWksRole !== (editingWks.workstation_role ?? null) ||
      editWksHotStandby !== editingWks.is_hot_standby ||
      (!editWksEnabled && editingWks.is_enabled);

    if (needsBio) {
      setBioAction({
        kind: "UPDATE_WORKSTATION",
        workstationCode: editingWks.workstation_code,
        payload,
      });
    } else {
      void applyWorkstationPatch(editingWks.workstation_code, payload);
    }
  }

  async function handleConfirmRemoveWorkstation(workstationCode: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await apiRequest<WorkstationNodeDeleteResponse>(
        `/api/v1/edge-sync/nodes/${encodeURIComponent(workstationCode)}`,
        {
          method: "DELETE",
          token,
        }
      );
      setStatusMsg(res.detail);
      setRemovingWks(null);
      void loadFleet();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to remove workstation"));
    }
  }

  async function handleDirectResync(serial: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    setResyncingSerial(serial);
    try {
      const res = await apiRequest<DeviceResyncResponse>(
        `/api/v1/adms/devices/${encodeURIComponent(serial)}/resync`,
        {
          method: "POST",
          token,
        }
      );
      setStatusMsg(
        `Resync queued on ${res.serial_number}: ${res.queued_commands} ADMS command(s) pushed.`
      );
      void loadFleet();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, `Failed to resync terminal ${serial}`));
    } finally {
      setResyncingSerial((prev) => (prev === serial ? null : prev));
    }
  }

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!bioAction) return;
    setErrorMsg(null);
    setStatusMsg(null);

    try {
      if (bioAction.kind === "UPDATE_DEVICE") {
        await applyDevicePatch(bioAction.serial, bioAction.payload, ticket);
        return;
      }
      if (bioAction.kind === "REGISTER_WORKSTATION") {
        const res = await apiRequest<WorkstationNodeTokenResponse>(
          "/api/v1/edge-sync/nodes/register",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: bioAction.payload,
          }
        );
        setMintedWksToken(res);
        setStatusMsg(
          `Registered workstation ${res.workstation_code} (${
            WORKSTATION_ROLE_META[res.workstation_role]?.label ?? res.workstation_role
          }). Copy the EDGE_NODE token below for edge.env.`
        );
        setAddWksOpen(false);
        setBioAction(null);
        void loadFleet();
        return;
      }
      if (bioAction.kind === "UPDATE_WORKSTATION") {
        await applyWorkstationPatch(
          bioAction.workstationCode,
          bioAction.payload,
          ticket
        );
        return;
      }
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Biometric operation failed"));
    }
  }

  async function handleBulkCooldownSync(seconds = bulkCooldownSec) {
    setBulkSyncingCooldown(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const res = await bulkSyncDeviceCooldown(seconds, true, token);
      setBulkCooldownSec(res.duplicate_cooldown_sec);
      setStatusMsg(
        `Updated duplicate scan cooldown to ${res.duplicate_cooldown_sec}s on ${res.updated_device_count} active gate FRT(s) (${res.queued_commands_count} ADMS sync command(s) queued).`
      );
      void loadFleet();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to sync fleet cooldown"));
    } finally {
      setBulkSyncingCooldown(false);
    }
  }

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>
            Hardware Terminals (FRTs) &amp; Station Workstations
          </Heading>
          <Text type="supporting" color="secondary">
            Approve LAN-discovered terminals, bind IP/MAC hardware identity, assign gates &amp; roles, and manage station workstations
          </Text>
        </VStack>

        <HStack gap={2} wrap="wrap">
          <Badge label={`${fleetSummary.enabled}/${fleetSummary.total} FRTs Active`} variant="green" />
          <Badge
            label={`${fleetSummary.online}/${fleetSummary.total} Online`}
            variant={fleetSummary.online > 0 ? "green" : "neutral"}
          />
          <Badge label={`${workstations.length} Workstations`} variant="info" />
          <Badge
            label={`${workstations.filter((w) => w.adb_ba_state === "CONNECTED_READY").length} USB BA Online`}
            variant={
              workstations.some((w) => w.adb_ba_state === "CONNECTED_READY")
                ? "green"
                : "neutral"
            }
          />
          {fleetSummary.syncHeld > 0 && (
            <Badge
              label={`Gate Swap Sync Held: ${fleetSummary.syncHeld}`}
              variant="yellow"
            />
          )}
          <Badge
            label={`Queued: ${fleetSummary.pending}`}
            variant={fleetSummary.pending > 0 ? "yellow" : "neutral"}
          />
          {fleetSummary.pending > 0 && (
            <Text size="sm" color="secondary">
              (Pending ADMS cmds across active/offline terminals)
            </Text>
          )}
          {fleetSummary.failed > 0 && (
            <Badge label={`Failed: ${fleetSummary.failed}`} variant="red" />
          )}
          {isMasterAdmin && (
            <Button
              size="sm"
              variant="primary"
              icon={<PlusIcon width={14} height={14} />}
              label="Add FRT Terminal"
              onClick={openAddFrtDialog}
            />
          )}
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label="Refresh"
            isLoading={loading}
            onClick={() => void loadFleet()}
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

      {/* Quarantined Auto-Discovered FRTs awaiting ADMIN approval */}
      {isMasterAdmin && pendingDevices.length > 0 && (
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0}>
                <Heading level={3}>
                  Pending Hardware Approvals ({pendingDevices.length})
                </Heading>
                <Text type="supporting" color="secondary">
                  Unregistered eSSL terminals detected on LAN — quarantined (HTTP 403) until you approve and bind their gate &amp; role.
                </Text>
              </VStack>
              <Badge label="QUARANTINED" variant="yellow" />
            </HStack>

            <Table hasHover density="compact">
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Serial Number</TableHeaderCell>
                  <TableHeaderCell>Detected IP &amp; MAC</TableHeaderCell>
                  <TableHeaderCell>ADMS Polls</TableHeaderCell>
                  <TableHeaderCell>Last Seen</TableHeaderCell>
                  <TableHeaderCell>Actions</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {pendingDevices.map((p) => (
                  <TableRow key={p.id}>
                    <TableCell>
                      <Text type="code" weight="semibold">
                        {p.serial_number}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Text type="code" color="secondary">
                        {p.last_known_ip ?? "Unknown IP"} · MAC:{" "}
                        {p.mac_address ?? "Probe on Approve"}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <Badge label={`${p.seen_count} polls`} variant="yellow" />
                    </TableCell>
                    <TableCell>
                      {formatIstTimestamp(p.last_seen_at)}
                    </TableCell>
                    <TableCell>
                      <HStack gap={1}>
                        <Button
                          size="sm"
                          variant="primary"
                          label="Approve & Bind"
                          onClick={() => openApprovePendingDialog(p)}
                        />
                        <Button
                          size="sm"
                          variant="ghost"
                          label="Dismiss"
                          onClick={() =>
                            void handleConfirmRemoveDevice(p.serial_number)
                          }
                        />
                      </HStack>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>
          </VStack>
        </Card>
      )}

      {/* Gate & Online status filters + Bulk Cooldown Push */}
      <HStack hAlign="between" vAlign="end" wrap="wrap" gap={2}>
        <HStack gap={1.5} wrap="wrap" vAlign="center">
          <ToggleButton
            label={`All Gates (${devices.length})`}
            isPressed={gateFilter === "ALL"}
            size="sm"
            onPressedChange={() => setGateFilter("ALL")}
          />
          {availableGateIds.map((g) => {
            const count = devices.filter((d) => d.gate_id === g).length;
            return (
              <ToggleButton
                key={g}
                label={`${humanGateLabel(g)} (${count})`}
                isPressed={gateFilter === g}
                size="sm"
                onPressedChange={() => setGateFilter(g)}
              />
            );
          })}
          <ToggleButton
            label={`Online (${fleetSummary.online})`}
            isPressed={onlineFilter === "ONLINE"}
            size="sm"
            onPressedChange={() =>
              setOnlineFilter((prev) => (prev === "ONLINE" ? "ALL" : "ONLINE"))
            }
          />
          <ToggleButton
            label={`Offline (${fleetSummary.total - fleetSummary.online})`}
            isPressed={onlineFilter === "OFFLINE"}
            size="sm"
            onPressedChange={() =>
              setOnlineFilter((prev) => (prev === "OFFLINE" ? "ALL" : "OFFLINE"))
            }
          />
        </HStack>

        {isMasterAdmin && (
          <HStack gap={1.5} vAlign="end" wrap="wrap">
            <NumberInput
              label="Fleet Scan Cooldown (s)"
              value={bulkCooldownSec}
              onChange={setBulkCooldownSec}
              min={10}
              max={3600}
              isIntegerOnly
              width={150}
            />
            <Button
              size="sm"
              variant="secondary"
              label="60s"
              isLoading={bulkSyncingCooldown}
              onClick={() => void handleBulkCooldownSync(60)}
            />
            <Button
              size="sm"
              variant="secondary"
              label="120s"
              isLoading={bulkSyncingCooldown}
              onClick={() => void handleBulkCooldownSync(120)}
            />
            <Button
              size="sm"
              variant="primary"
              label="Apply Cooldown to All Gates"
              isLoading={bulkSyncingCooldown}
              onClick={() => void handleBulkCooldownSync(bulkCooldownSec)}
            />
          </HStack>
        )}
      </HStack>

      {/* FRTs grouped by Gate */}
      <VStack gap={3}>
        {gateGroups.map(({ gateId, items }) => (
          <Card key={gateId} padding={4}>
            <VStack gap={3}>
              <VStack gap={0}>
                <Heading level={3}>{humanGateLabel(gateId)}</Heading>
                <Text type="supporting" color="secondary">
                  {humanGateDescription(gateId)}
                </Text>
              </VStack>

              <Table hasHover density="compact">
                <TableHeader>
                  <TableRow>
                    <TableHeaderCell>Terminal, IP &amp; MAC</TableHeaderCell>
                    <TableHeaderCell>Operational Mode &amp; Sync</TableHeaderCell>
                    <TableHeaderCell>Scan Cooldown</TableHeaderCell>
                    <TableHeaderCell>Last Heartbeat</TableHeaderCell>
                    <TableHeaderCell>ADMS Queue</TableHeaderCell>
                    <TableHeaderCell>Actions</TableHeaderCell>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {items.map((dev) => {
                    const q = queueBySerial.get(dev.serial_number);
                    return (
                      <TableRow key={dev.id}>
                        <TableCell>
                          <HStack gap={1.5} vAlign="center">
                            <StatusDot
                              variant={dev.is_enabled ? "success" : "warning"}
                              label={dev.is_enabled ? "Enabled" : "Disabled"}
                            />
                            <VStack gap={0}>
                              <Text weight="semibold">{dev.display_name}</Text>
                              <Text type="code" color="secondary">
                                {dev.serial_number} ·{" "}
                                {dev.last_known_ip ?? "Offline / Dock"}
                              </Text>
                              <Text type="code" color="secondary">
                                MAC: {dev.mac_address ?? "Unbound"}
                              </Text>
                            </VStack>
                          </HStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={1}>
                            <Badge
                              label={
                                OPERATIONAL_MODE_META[dev.operational_mode].label
                              }
                              variant={
                                dev.operational_mode === "DORMANT_STANDBY"
                                  ? "neutral"
                                  : "info"
                              }
                            />
                            {dev.sync_pending_gate_purge && (
                              <Badge
                                label="SYNC PENDING — PUNCHES HELD"
                                variant="yellow"
                              />
                            )}
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <Text type="supporting">
                            {dev.duplicate_cooldown_sec}s
                          </Text>
                        </TableCell>
                        <TableCell>
                          <VStack gap={0.5}>
                            <Badge
                              label={
                                isTerminalOnline(dev.last_seen_at)
                                  ? "Online"
                                  : "Offline"
                              }
                              variant={
                                isTerminalOnline(dev.last_seen_at)
                                  ? "green"
                                  : "neutral"
                              }
                            />
                            <Text type="supporting" color="secondary">
                              {dev.last_seen_at
                                ? formatIstTimestamp(dev.last_seen_at)
                                : "No sync yet"}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <VStack gap={1}>
                            <HStack gap={1} wrap="wrap">
                              <Badge
                                label={`Q:${q?.pending_count ?? 0}`}
                                variant={
                                  (q?.pending_count ?? 0) > 0 ? "yellow" : "neutral"
                                }
                              />
                              <Badge
                                label={`ACK:${q?.acked_ok_count ?? 0}`}
                                variant="green"
                              />
                              {(q?.failed_count ?? 0) > 0 && (
                                <Badge
                                  label={`ERR:${q?.failed_count ?? 0}`}
                                  variant="red"
                                />
                              )}
                            </HStack>
                            {(q?.failed_count ?? 0) > 0 && q?.last_error_detail && (
                              <Text type="supporting" color="primary">
                                {q.last_error_verb ? `${q.last_error_verb}: ` : ""}
                                {q.last_error_detail}
                              </Text>
                            )}
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <HStack gap={1} wrap="wrap">
                            <Button
                              size="sm"
                              variant="secondary"
                              label="Configure"
                              onClick={() => openDeviceEditor(dev)}
                            />
                            <Button
                              size="sm"
                              variant="ghost"
                              label={
                                resyncingSerial === dev.serial_number
                                  ? "Syncing..."
                                  : "Resync"
                              }
                              isDisabled={resyncingSerial === dev.serial_number}
                              onClick={() => void handleDirectResync(dev.serial_number)}
                            />
                            {(isMasterAdmin || (q?.failed_count ?? 0) > 0) && (
                              <Button
                                size="sm"
                                variant={(q?.failed_count ?? 0) > 0 ? "secondary" : "ghost"}
                                label="Queue Logs"
                                onClick={() =>
                                  void openQueueLogsDialog(dev.serial_number)
                                }
                              />
                            )}
                            {isMasterAdmin && (
                              <Button
                                size="sm"
                                variant="ghost"
                                icon={<TrashIcon width={14} height={14} />}
                                label="Remove"
                                onClick={() => setRemovingDevice(dev)}
                              />
                            )}
                          </HStack>
                        </TableCell>
                      </TableRow>
                    );
                  })}
                </TableBody>
              </Table>
            </VStack>
          </Card>
        ))}
        {gateGroups.length === 0 && (
          <Card padding={4}>
            <Text color="secondary">
              No registered FRT terminals matched this gate filter.
            </Text>
          </Card>
        )}
      </VStack>

      {/* Station Workstations & Edge Nodes */}
      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <HStack gap={2} vAlign="center">
              <ServerStackIcon width={18} height={18} />
              <VStack gap={0}>
                <Heading level={3}>
                  Station Workstations ({workstations.length})
                </Heading>
                <Text type="supporting" color="secondary">
                  Assign workstation roles (Pass Section, Main Gate, Tech Gate, Data Feeding), bind IP/MAC hardware identity, and add or remove nodes.
                </Text>
              </VStack>
            </HStack>
            {isMasterAdmin && (
              <Button
                size="sm"
                variant="primary"
                icon={<PlusIcon width={14} height={14} />}
                label="Add Workstation"
                onClick={openAddWorkstationDialog}
              />
            )}
          </HStack>

          {mintedWksToken && (
            <Banner
              status="success"
              title={`Workstation ${mintedWksToken.workstation_code} Registered`}
              description={`AFS_EDGE_EDGE_NODE_TOKEN=${mintedWksToken.edge_node_token}`}
              collapsible={false}
              endContent={
                <Button
                  size="sm"
                  variant="secondary"
                  label="Copy Token"
                  onClick={() => {
                    void navigator.clipboard?.writeText(
                      mintedWksToken.edge_node_token
                    );
                    setStatusMsg("Copied EDGE_NODE token to clipboard.");
                  }}
                />
              }
            />
          )}

          <Table hasHover density="compact">
            <TableHeader>
              <TableRow>
                <TableHeaderCell>Workstation &amp; Code</TableHeaderCell>
                <TableHeaderCell>Assigned Role</TableHeaderCell>
                <TableHeaderCell>Gate, IP &amp; MAC</TableHeaderCell>
                <TableHeaderCell>Connected USB Peripherals</TableHeaderCell>
                <TableHeaderCell>Sync State</TableHeaderCell>
                <TableHeaderCell>Last Heartbeat</TableHeaderCell>
                <TableHeaderCell>Actions</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {workstations.map((wks) => {
                const baMeta = wks.adb_ba_enabled
                  ? formatBaPeripheralBadge(
                      wks.adb_ba_state,
                      wks.adb_ba_serial,
                      wks.adb_ba_model,
                      wks.adb_ba_battery_level
                    )
                  : null;
                return (
                <TableRow key={wks.id}>
                  <TableCell>
                    <HStack gap={1.5} vAlign="center">
                      <StatusDot
                        variant={wks.is_enabled ? "success" : "warning"}
                        label={wks.is_enabled ? "Enabled" : "Disabled"}
                      />
                      <VStack gap={0}>
                        <Text weight="semibold">{wks.display_name}</Text>
                        <Text type="code" color="secondary">
                          {wks.workstation_code} · v{wks.software_version}
                        </Text>
                      </VStack>
                    </HStack>
                  </TableCell>
                  <TableCell>
                    <HStack gap={1} wrap="wrap">
                      <Badge
                        variant="info"
                        label={
                          wks.workstation_role
                            ? WORKSTATION_ROLE_META[wks.workstation_role]
                                ?.label ?? wks.workstation_role
                            : "Unassigned Role"
                        }
                      />
                      {wks.is_hot_standby && (
                        <Badge variant="green" label="Hot Standby HA" />
                      )}
                    </HStack>
                  </TableCell>
                  <TableCell>
                    <VStack gap={0}>
                      <Text type="supporting">
                        {humanGateLabel(wks.assigned_gate_id)}
                      </Text>
                      <Text type="code" color="secondary">
                        {wks.lan_ip_address ?? "Dynamic IP"} · MAC:{" "}
                        {wks.mac_address ?? "Auto-Bind"}
                      </Text>
                    </VStack>
                  </TableCell>
                  <TableCell>
                    <VStack gap={0.5}>
                      <HStack gap={1} wrap="wrap">
                        {baMeta ? (
                          <Badge label={baMeta.label} variant={baMeta.variant} />
                        ) : (
                          <Badge label="No USB BA Bridge" variant="neutral" />
                        )}
                        {wks.qr_reader_enabled && (
                          <Badge label="QR Ready" variant="info" />
                        )}
                        {wks.anpr_enabled && (
                          <Badge label="ANPR" variant="info" />
                        )}
                      </HStack>
                      {wks.adb_ba_detail && (
                        <Text size="sm" color="secondary">
                          {wks.adb_ba_detail}
                        </Text>
                      )}
                    </VStack>
                  </TableCell>
                  <TableCell>
                    <HStack gap={1} wrap="wrap">
                      <Badge
                        variant={
                          wks.operating_mode === "ONLINE_SYNCED"
                            ? "green"
                            : wks.operating_mode === "ISLAND_AUTONOMOUS"
                            ? "yellow"
                            : "neutral"
                        }
                        label={wks.operating_mode}
                      />
                      {wks.outbox_pending_count > 0 && (
                        <Badge
                          variant="yellow"
                          label={`Outbox:${wks.outbox_pending_count}`}
                        />
                      )}
                    </HStack>
                  </TableCell>
                  <TableCell>
                    {wks.last_heartbeat_at
                      ? formatIstTimestamp(wks.last_heartbeat_at)
                      : "No heartbeat"}
                  </TableCell>
                  <TableCell>
                    {isMasterAdmin && (
                      <HStack gap={1}>
                        <Button
                          size="sm"
                          variant="secondary"
                          label="Configure"
                          onClick={() => openWorkstationEditor(wks)}
                        />
                        <Button
                          size="sm"
                          variant="ghost"
                          icon={<TrashIcon width={14} height={14} />}
                          label="Remove"
                          onClick={() => setRemovingWks(wks)}
                        />
                      </HStack>
                    )}
                  </TableCell>
                </TableRow>
                );
              })}
              {workstations.length === 0 && (
                <TableRow>
                  <TableCell colSpan={7}>
                    <Text color="secondary">
                      No workstations registered yet.
                    </Text>
                  </TableCell>
                </TableRow>
              )}
            </TableBody>
          </Table>
        </VStack>
      </Card>

      {/* Add / Approve FRT Dialog */}
      <Dialog
        isOpen={addFrtOpen}
        onOpenChange={(open) => {
          if (!open) {
            setAddFrtOpen(false);
            setApprovingPending(null);
          }
        }}
        aria-label={
          approvingPending ? "Approve Pending FRT" : "Add FRT Terminal"
        }
        width={560}
      >
        <Layout
          header={
            <LayoutHeader hasDivider>
              <DialogHeader
                title={
                  approvingPending
                    ? `Approve & Bind ${approvingPending.serial_number}`
                    : "Register New FRT Terminal"
                }
                subtitle={
                  approvingPending
                    ? `Detected at ${approvingPending.last_known_ip ?? "LAN"} · Assign gate, role, and MAC binding`
                    : "Assign static IP, fetch ARP MAC, and bind operational gate/role"
                }
                onOpenChange={(open) => {
                  if (!open) {
                    setAddFrtOpen(false);
                    setApprovingPending(null);
                  }
                }}
              />
            </LayoutHeader>
          }
          content={<LayoutContent>
            <VStack gap={3}>
              {!approvingPending && (
                <VStack gap={2}>
                  <HStack gap={2} vAlign="end">
                    <TextInput
                      label="Terminal LAN IP"
                      value={newFrtIp}
                      onChange={setNewFrtIp}
                      placeholder="e.g. 192.168.137.202"
                    />
                    <Button
                      size="sm"
                      variant="secondary"
                      label="Fetch Serial & MAC"
                      isLoading={probingMac}
                      onClick={() =>
                        void probeMacFromIp(
                          "/api/v1/devices/probe-mac",
                          newFrtIp,
                          setNewFrtMac,
                          (res) => {
                            if (res.serial_number) {
                              setNewFrtSerial(res.serial_number);
                              if (!newFrtName.trim()) {
                                setNewFrtName(`Terminal ${res.serial_number.slice(-4)}`);
                              }
                            }
                          }
                        )
                      }
                    />
                  </HStack>
                  <TextInput
                    label="Hardware Serial Number"
                    value={newFrtSerial}
                    onChange={setNewFrtSerial}
                    placeholder="Auto-filled from IP/ADMS (or leave blank to bind by MAC)"
                    isOptional
                  />
                </VStack>
              )}
              <TextInput
                label="Display Name"
                value={newFrtName}
                onChange={setNewFrtName}
                placeholder="e.g. Main Gate Lane 1"
                isRequired
              />
              <Grid columns={{ minWidth: 220, max: 2 }} gap={2}>
                <Selector
                  placement="below"
                  label="Assigned Gate / Location"
                  value={newFrtGateId}
                  onChange={(v) => {
                    if (v) setNewFrtGateId(v);
                  }}
                  options={ALL_ASSIGNABLE_GATES.map((g) => ({
                    label: humanGateLabel(g),
                    value: g,
                  }))}
                />
                <Selector
                  placement="below"
                  label="Lane Type"
                  value={newFrtLaneType}
                  onChange={(v) => {
                    if (v) setNewFrtLaneType(v as LaneType);
                  }}
                  options={(Object.keys(LANE_TYPE_LABELS) as LaneType[]).map(
                    (l) => ({
                      label: LANE_TYPE_LABELS[l],
                      value: l,
                    })
                  )}
                />
              </Grid>
              <Selector
                placement="below"
                label="Operational Mode (Role)"
                value={newFrtMode}
                onChange={(v) => {
                  if (v) setNewFrtMode(v as DeviceOperationalMode);
                }}
                options={(
                  Object.keys(OPERATIONAL_MODE_META) as DeviceOperationalMode[]
                ).map((m) => ({
                  label: OPERATIONAL_MODE_META[m].label,
                  value: m,
                }))}
              />
              {approvingPending && (
                <HStack gap={2} vAlign="end">
                  <TextInput
                    label="Terminal LAN IP"
                    value={newFrtIp}
                    onChange={setNewFrtIp}
                    placeholder="e.g. 192.168.137.202"
                  />
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Fetch Serial & MAC"
                    isLoading={probingMac}
                    onClick={() =>
                      void probeMacFromIp(
                        "/api/v1/devices/probe-mac",
                        newFrtIp,
                        setNewFrtMac
                      )
                    }
                  />
                </HStack>
              )}
              <Grid columns={{ minWidth: 220, max: 2 }} gap={2}>
                <TextInput
                  label="Hardware MAC Address"
                  value={newFrtMac}
                  onChange={setNewFrtMac}
                  placeholder="AA:BB:CC:DD:EE:FF"
                />
                <NumberInput
                  label="Duplicate Scan Cooldown (seconds)"
                  value={newFrtCooldownSec}
                  onChange={setNewFrtCooldownSec}
                  min={10}
                  max={3600}
                  isIntegerOnly
                />
              </Grid>
            </VStack>
          </LayoutContent>}
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" gap={2} width="100%">
                <Button
                  variant="secondary"
                  label="Cancel"
                  onClick={() => {
                    setAddFrtOpen(false);
                    setApprovingPending(null);
                  }}
                />
                <Button
                  variant="primary"
                  label={
                    approvingPending
                      ? "Approve, Bind & Sync Users"
                      : "Register Terminal"
                  }
                  onClick={() => void handleSubmitAddOrApproveFrt()}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* Configure Existing FRT Dialog */}
      <Dialog
        isOpen={editingDevice !== null}
        onOpenChange={(open) => {
          if (!open) setEditingDevice(null);
        }}
        aria-label="Configure Terminal"
        width={560}
      >
        <Layout
          header={
            <LayoutHeader hasDivider>
              <DialogHeader
                title={
                  editingDevice
                    ? `Configure ${editingDevice.serial_number}`
                    : "Configure Terminal"
                }
                subtitle={editingDevice ? humanGateLabel(editingDevice.gate_id) : undefined}
                onOpenChange={(open) => {
                  if (!open) setEditingDevice(null);
                }}
              />
            </LayoutHeader>
          }
          content={<LayoutContent>
            <VStack gap={3}>
              <TextInput
                label="Display Name"
                value={editDisplayName}
                onChange={setEditDisplayName}
              />
              <Grid columns={{ minWidth: 220, max: 2 }} gap={2}>
                <Selector
                  placement="below"
                  label="Assigned Gate / Location"
                  value={editGateId}
                  onChange={(v) => {
                    if (v) setEditGateId(v);
                  }}
                  options={availableGateIds.map((g) => ({
                    label: humanGateLabel(g),
                    value: g,
                  }))}
                />
                <Selector
                  placement="below"
                  label="Lane Type"
                  value={editLaneType}
                  onChange={(v) => {
                    if (v) setEditLaneType(v as LaneType);
                  }}
                  options={(Object.keys(LANE_TYPE_LABELS) as LaneType[]).map(
                    (l) => ({
                      label: LANE_TYPE_LABELS[l],
                      value: l,
                    })
                  )}
                />
              </Grid>
              <Selector
                placement="below"
                label="Operational Mode (Biometric Lock on Change)"
                value={editMode}
                onChange={(v) => setEditMode(v as DeviceOperationalMode)}
                options={(
                  Object.keys(OPERATIONAL_MODE_META) as DeviceOperationalMode[]
                ).map((m) => ({
                  label: OPERATIONAL_MODE_META[m].label,
                  value: m,
                }))}
              />
              <HStack gap={2} vAlign="end">
                <TextInput
                  label="Terminal LAN IP"
                  value={editIp}
                  onChange={setEditIp}
                  placeholder="e.g. 192.168.137.201"
                />
                <Button
                  size="sm"
                  variant="secondary"
                  label="Fetch MAC from IP"
                  isLoading={probingMac}
                  onClick={() =>
                    void probeMacFromIp(
                      "/api/v1/devices/probe-mac",
                      editIp,
                      setEditMac
                    )
                  }
                />
              </HStack>
              <Grid columns={{ minWidth: 220, max: 2 }} gap={2}>
                <TextInput
                  label="Hardware MAC Address"
                  value={editMac}
                  onChange={setEditMac}
                  placeholder="AA:BB:CC:DD:EE:FF"
                />
                <NumberInput
                  label="Duplicate Scan Cooldown (seconds)"
                  value={editCooldownSec}
                  onChange={setEditCooldownSec}
                  min={10}
                  max={3600}
                  isIntegerOnly
                />
              </Grid>
              {editingDevice &&
                (editGateId !== editingDevice.gate_id ||
                  editMode !== editingDevice.operational_mode) && (
                  <Banner
                    status="warning"
                    collapsible={false}
                    title="Gate / Role Change Safety Barrier"
                    description="Changing gate location or operational mode will purge prior unauthorized users and queue authorized users for the new gate. Punches on this FRT are held until the terminal finishes syncing."
                  />
                )}
              <Switch
                label="Terminal Enabled in Active Polling"
                value={editEnabled}
                onChange={setEditEnabled}
              />
            </VStack>
          </LayoutContent>}
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" gap={2} width="100%">
                <Button
                  variant="secondary"
                  label="Cancel"
                  onClick={() => setEditingDevice(null)}
                />
                <Button
                  variant="primary"
                  label="Save Terminal Configuration"
                  onClick={handleSaveDeviceConfig}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* Confirm Remove FRT Dialog */}
      <Dialog
        isOpen={removingDevice !== null}
        onOpenChange={(open) => {
          if (!open) setRemovingDevice(null);
        }}
        aria-label="Remove Terminal"
        width={440}
      >
        <Layout
          header={
            <LayoutHeader hasDivider>
              <DialogHeader
                title={`Remove Terminal ${removingDevice?.serial_number ?? ""}?`}
                subtitle={removingDevice?.display_name}
                onOpenChange={(open) => {
                  if (!open) setRemovingDevice(null);
                }}
              />
            </LayoutHeader>
          }
          content={
            <LayoutContent>
              <Text color="secondary">
                This removes the terminal from the registry, supersedes any pending ADMS commands, and blocks further connections until re-approved.
              </Text>
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" gap={2} width="100%">
                <Button
                  variant="secondary"
                  label="Cancel"
                  onClick={() => setRemovingDevice(null)}
                />
                <Button
                  variant="primary"
                  label="Confirm Remove"
                  onClick={() =>
                    removingDevice &&
                    void handleConfirmRemoveDevice(removingDevice.serial_number)
                  }
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* ADMS Queue Logs Inspector Dialog */}
      <Dialog
        isOpen={inspectQueueSerial !== null}
        onOpenChange={(open) => {
          if (!open) setInspectQueueSerial(null);
        }}
        aria-label="ADMS Queue Logs"
        width={720}
        maxHeight="85dvh"
      >
        <Layout
          header={
            <LayoutHeader hasDivider>
              <DialogHeader
                title={`ADMS Queue Logs · ${inspectQueueSerial ?? ""}`}
                subtitle="Recent terminal synchronization commands and return codes"
                onOpenChange={(open) => {
                  if (!open) setInspectQueueSerial(null);
                }}
              />
            </LayoutHeader>
          }
          content={
            <LayoutContent>
              {loadingQueueLogs ? (
                <Text color="secondary">Loading command logs...</Text>
              ) : queueLogs.length === 0 ? (
                <Text color="secondary">
                  No ADMS queue commands recorded for this terminal yet.
                </Text>
              ) : (
                <Table density="compact" hasHover>
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Cmd ID</TableHeaderCell>
                      <TableHeaderCell>Command</TableHeaderCell>
                      <TableHeaderCell>Status</TableHeaderCell>
                      <TableHeaderCell>Return / Error</TableHeaderCell>
                      <TableHeaderCell>Queued At</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {queueLogs.map((row) => (
                      <TableRow key={row.cmd_id}>
                        <TableCell>
                          <Text type="code">{row.cmd_id}</Text>
                        </TableCell>
                        <TableCell>
                          <Text type="code">{row.command_verb}</Text>
                        </TableCell>
                        <TableCell>
                          <Badge
                            label={row.status}
                            variant={
                              row.status === "ACKED_OK"
                                ? "green"
                                : row.status === "FAILED_TERMINAL"
                                ? "red"
                                : row.status === "PENDING" || row.status === "SENT"
                                ? "yellow"
                                : "neutral"
                            }
                          />
                        </TableCell>
                        <TableCell>
                          <Text
                            type="supporting"
                            color={
                              row.status === "FAILED_TERMINAL"
                                ? "primary"
                                : "secondary"
                            }
                          >
                            {row.error_detail ??
                              (row.last_return_code !== null &&
                              row.last_return_code !== undefined
                                ? `Return=${row.last_return_code}`
                                : "Pending ACK")}
                          </Text>
                        </TableCell>
                        <TableCell>
                          <Text type="supporting">
                            {formatIstTimestamp(row.queued_at)}
                          </Text>
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>
              )}
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack
                hAlign={isMasterAdmin ? "between" : "end"}
                gap={2}
                width="100%"
              >
                {isMasterAdmin && (
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Clear Failed Rows"
                    onClick={() =>
                      inspectQueueSerial &&
                      void handleClearFailedQueue(inspectQueueSerial)
                    }
                  />
                )}
                <Button
                  size="sm"
                  variant="primary"
                  label="Close"
                  onClick={() => setInspectQueueSerial(null)}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* Add Workstation Dialog */}
      <Dialog
        isOpen={addWksOpen}
        onOpenChange={(open) => {
          if (!open) setAddWksOpen(false);
        }}
        aria-label="Add Workstation"
        width={540}
      >
        <Layout
          header={
            <LayoutHeader hasDivider>
              <DialogHeader
                title="Register Station Workstation"
                subtitle="Bind workstation IP/MAC, assign operational role & mint EDGE_NODE credential"
                onOpenChange={(open) => {
                  if (!open) setAddWksOpen(false);
                }}
              />
            </LayoutHeader>
          }
          content={<LayoutContent>
            <VStack gap={3}>
              <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
                <TextInput
                  label="Workstation Code"
                  value={newWksCode}
                  onChange={setNewWksCode}
                  placeholder="e.g. WKS-PASS-01"
                  isRequired
                />
                <TextInput
                  label="Display Name"
                  value={newWksName}
                  onChange={setNewWksName}
                  placeholder="e.g. Pass Section Counter PC"
                  isRequired
                />
              </Grid>
              <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
                <Selector
                  placement="below"
                  label="Workstation Role"
                  value={newWksRole}
                  onChange={(v) => {
                    if (v) setNewWksRole(v as WorkstationRole);
                  }}
                  options={(
                    Object.keys(WORKSTATION_ROLE_META) as WorkstationRole[]
                  ).map((r) => ({
                    label: WORKSTATION_ROLE_META[r].label,
                    value: r,
                  }))}
                />
                <Selector
                  placement="below"
                  label="Assigned Gate / Counter"
                  value={newWksGateId}
                  onChange={(v) => {
                    if (v) setNewWksGateId(v);
                  }}
                  options={ALL_ASSIGNABLE_GATES.map((g) => ({
                    label: humanGateLabel(g),
                    value: g,
                  }))}
                />
              </Grid>
              <HStack gap={2} vAlign="end">
                <TextInput
                  label="Workstation LAN IP"
                  value={newWksIp}
                  onChange={setNewWksIp}
                  placeholder="e.g. 192.168.137.20"
                />
                <Button
                  size="sm"
                  variant="secondary"
                  label="Fetch MAC from IP"
                  isLoading={probingMac}
                  onClick={() =>
                    void probeMacFromIp(
                      "/api/v1/edge-sync/nodes/probe-mac",
                      newWksIp,
                      setNewWksMac
                    )
                  }
                />
              </HStack>
              <TextInput
                label="Hardware MAC Address"
                value={newWksMac}
                onChange={setNewWksMac}
                placeholder="AA:BB:CC:DD:EE:FF"
              />
              <Switch
                label="Hot Standby Failover Mirror Node"
                value={newWksHotStandby}
                onChange={setNewWksHotStandby}
              />
            </VStack>
          </LayoutContent>}
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" gap={2} width="100%">
                <Button
                  variant="secondary"
                  label="Cancel"
                  onClick={() => setAddWksOpen(false)}
                />
                <Button
                  variant="primary"
                  label="Register & Mint Token"
                  onClick={handleSubmitAddWorkstation}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* Configure Workstation Dialog */}
      <Dialog
        isOpen={editingWks !== null}
        onOpenChange={(open) => {
          if (!open) setEditingWks(null);
        }}
        aria-label="Configure Workstation"
        width={540}
      >
        <Layout
          header={
            <LayoutHeader hasDivider>
              <DialogHeader
                title={
                  editingWks
                    ? `Configure ${editingWks.workstation_code}`
                    : "Configure Workstation"
                }
                subtitle={
                  editingWks ? humanGateLabel(editingWks.assigned_gate_id) : undefined
                }
                onOpenChange={(open) => {
                  if (!open) setEditingWks(null);
                }}
              />
            </LayoutHeader>
          }
          content={<LayoutContent>
            <VStack gap={3}>
              <TextInput
                label="Display Name"
                value={editWksName}
                onChange={setEditWksName}
              />
              <Grid columns={{ minWidth: 210, max: 2 }} gap={2}>
                <Selector
                  placement="below"
                  label="Workstation Role (Biometric Lock on Change)"
                  value={editWksRole}
                  onChange={(v) => {
                    if (v) setEditWksRole(v as WorkstationRole);
                  }}
                  options={(
                    Object.keys(WORKSTATION_ROLE_META) as WorkstationRole[]
                  ).map((r) => ({
                    label: WORKSTATION_ROLE_META[r].label,
                    value: r,
                  }))}
                />
                <Selector
                  placement="below"
                  label="Assigned Gate / Location"
                  value={editWksGateId}
                  onChange={(v) => {
                    if (v) setEditWksGateId(v);
                  }}
                  options={ALL_ASSIGNABLE_GATES.map((g) => ({
                    label: humanGateLabel(g),
                    value: g,
                  }))}
                />
              </Grid>
              <HStack gap={2} vAlign="end">
                <TextInput
                  label="Workstation LAN IP"
                  value={editWksIp}
                  onChange={setEditWksIp}
                  placeholder="e.g. 192.168.137.20"
                />
                <Button
                  size="sm"
                  variant="secondary"
                  label="Fetch MAC from IP"
                  isLoading={probingMac}
                  onClick={() =>
                    void probeMacFromIp(
                      "/api/v1/edge-sync/nodes/probe-mac",
                      editWksIp,
                      setEditWksMac
                    )
                  }
                />
              </HStack>
              <TextInput
                label="Hardware MAC Address"
                value={editWksMac}
                onChange={setEditWksMac}
                placeholder="AA:BB:CC:DD:EE:FF"
              />
              <Switch
                label="Hot Standby Failover Mirror Node"
                value={editWksHotStandby}
                onChange={setEditWksHotStandby}
              />
              <Switch
                label="Workstation Enabled"
                value={editWksEnabled}
                onChange={setEditWksEnabled}
              />
            </VStack>
          </LayoutContent>}
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" gap={2} width="100%">
                <Button
                  variant="secondary"
                  label="Cancel"
                  onClick={() => setEditingWks(null)}
                />
                <Button
                  variant="primary"
                  label="Save Workstation Configuration"
                  onClick={handleSaveWorkstationConfig}
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      {/* Confirm Remove Workstation Dialog */}
      <Dialog
        isOpen={removingWks !== null}
        onOpenChange={(open) => {
          if (!open) setRemovingWks(null);
        }}
        aria-label="Remove Workstation"
        width={440}
      >
        <Layout
          header={
            <LayoutHeader hasDivider>
              <DialogHeader
                title={`Remove Workstation ${removingWks?.workstation_code ?? ""}?`}
                subtitle={removingWks?.display_name}
                onOpenChange={(open) => {
                  if (!open) setRemovingWks(null);
                }}
              />
            </LayoutHeader>
          }
          content={
            <LayoutContent>
              <Text color="secondary">
                This revokes edge sync access for the workstation. If historical outbox events exist, the workstation record is archived safely while releasing its MAC binding.
              </Text>
            </LayoutContent>
          }
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" gap={2} width="100%">
                <Button
                  variant="secondary"
                  label="Cancel"
                  onClick={() => setRemovingWks(null)}
                />
                <Button
                  variant="primary"
                  label="Confirm Remove"
                  onClick={() =>
                    removingWks &&
                    void handleConfirmRemoveWorkstation(removingWks.workstation_code)
                  }
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      <BiometricApproverModal
        isOpen={bioAction !== null}
        actionLabel={
          bioAction?.kind === "REGISTER_WORKSTATION"
            ? "Register Station Workstation"
            : bioAction?.kind === "UPDATE_WORKSTATION"
            ? `Modify Workstation Role (${bioAction.workstationCode})`
            : `Modify Terminal Mode (${bioAction?.serial ?? ""})`
        }
        expectedAction="DEVICE_MODE_CHANGE"
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setBioAction(null)}
      />
    </VStack>
  );
}
