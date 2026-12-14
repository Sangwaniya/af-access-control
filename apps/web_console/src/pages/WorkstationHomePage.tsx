import { useCallback, useEffect, useMemo, useState, type FormEvent } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { CheckboxList, CheckboxListItem } from "@astryxdesign/core/CheckboxList";
import { Divider } from "@astryxdesign/core/Divider";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { NumberInput } from "@astryxdesign/core/NumberInput";
import { SelectableCard } from "@astryxdesign/core/SelectableCard";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Step, Stepper } from "@astryxdesign/core/Stepper";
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
  buildLocalOriginUrl,
  deleteNavigationShortcut,
  fetchDiscoveryInfo,
  fetchEdgeHardwareCapabilities,
  fetchEdgeSetupProfile,
  listNavigationShortcuts,
  setStoredOperatorToken,
  updateEdgeSetupProfile,
  upsertNavigationShortcut,
  type EdgeHardwareEndpoint,
} from "../api/client";
import {
  ALL_ASSIGNABLE_GATES,
  type DeviceOperationalMode,
  type DeviceResponse,
  type EdgeWorkstationSetupProfileResponse,
  type LaneType,
  type NavigationShortcutResponse,
  type OperatorLoginResponse,
  type OperatorMeResponse,
  type PendingAdmsDeviceResponse,
  type ServerDiscoveryInfoResponse,
  type WorkstationNodeResponse,
  type WorkstationNodeTokenResponse,
  type WorkstationRole,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import type { ColorMode } from "../components/ConsoleProviders";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  CpuTerminalIcon,
  DownloadIcon,
  LogOutIcon,
  MoonIcon,
  PlusIcon,
  RefreshIcon,
  ServerStackIcon,
  ShieldIcon,
  SunIcon,
  TrashIcon,
} from "../components/Icons";
import { IafFooter } from "../components/iaf/IafFooter";
import {
  humanGateDescription,
  humanGateLabel,
  OPERATIONAL_MODE_META,
  WORKSTATION_ROLE_META,
} from "../utils/humanLabels";

interface BeforeInstallPromptEvent extends Event {
  prompt: () => Promise<void>;
  userChoice: Promise<{ outcome: "accepted" | "dismissed"; platform: string }>;
}

interface WorkstationHomePageProps {
  me: OperatorMeResponse | null;
  token: string | null;
  onLoginSuccess: (loginData: OperatorLoginResponse) => void;
  onLogout: () => void;
  onNavigatePath: (path: string) => void;
  colorMode: ColorMode;
  onToggleColorMode: () => void;
}

const DEFAULT_GATE_WORKSTATION_ROLE: Record<string, WorkstationRole> = {
  PASS_SECTION: "PASS_SECTION_WORKSTATION",
  G2_MAIN: "MAIN_GATE_WORKSTATION",
  G5_TECH: "TECH_GATE_WORKSTATION",
};

const WORKSTATION_ROLE_OPTIONS: Array<{ value: WorkstationRole; label: string }> = [
  { value: "MAIN_GATE_WORKSTATION", label: "Main Gate Workstation (G2)" },
  { value: "TECH_GATE_WORKSTATION", label: "Technical Gate Workstation (G5)" },
  { value: "PASS_SECTION_WORKSTATION", label: "Pass Section Enrollment Workstation" },
  { value: "DATA_FEEDING_WORKSTATION", label: "Data Feeding Workstation" },
];

const LANE_TYPE_OPTIONS: Array<{ value: LaneType; label: string }> = [
  { value: "PEDESTRIAN", label: "Pedestrian Turnstile / Door" },
  { value: "TWO_WHEELER", label: "Two-Wheeler Lane" },
  { value: "FOUR_WHEELER", label: "Four-Wheeler Car Lane" },
  { value: "HEAVY_VEHICLE", label: "Heavy / Supply Lane" },
  { value: "PASS_COUNTER", label: "Indoor Pass Counter" },
  { value: "QRT_MOBILE", label: "QRT Roaming Handheld" },
];

const MODE_OPTIONS: Array<{ value: DeviceOperationalMode; label: string }> = [
  { value: "BIDIRECTIONAL_GATE", label: "Bi-Directional Gate (In/Out)" },
  { value: "PASS_GATE_ENROLL_IN", label: "Pass Gate (Enroll + Auto-In)" },
  { value: "ENROLLMENT_DESK", label: "Enrollment & Biometric Desk" },
  { value: "HANDHELD_ROAMING", label: "Roaming QRT Patrol" },
  { value: "DORMANT_STANDBY", label: "Dormant Standby" },
];

const WIZARD_STEPS = [
  { label: "Gate & Workstation", description: "Choose gate & PC identity" },
  { label: "Select FRTs", description: "Bind gate terminals" },
  { label: "Review & Apply", description: "Save & sync workstation" },
];

export function WorkstationHomePage({
  me,
  token,
  onLoginSuccess,
  onLogout,
  onNavigatePath,
  colorMode,
  onToggleColorMode,
}: WorkstationHomePageProps) {
  const [discovery, setDiscovery] = useState<ServerDiscoveryInfoResponse | null>(null);
  const [installPrompt, setInstallPrompt] = useState<BeforeInstallPromptEvent | null>(null);
  const [isStandalonePwa, setIsStandalonePwa] = useState(false);
  const [pwaNotice, setPwaNotice] = useState<string | null>(null);

  // Inline Sign-In inside /home for unauthenticated technicians
  const [loginServiceNo, setLoginServiceNo] = useState("");
  const [loginPassword, setLoginPassword] = useState("");
  const [loginBusy, setLoginBusy] = useState(false);

  // Guided Setup Wizard state
  const [step, setStep] = useState(0);
  const [selectedGate, setSelectedGate] = useState<string>("G2_MAIN");
  const [wksCode, setWksCode] = useState<string>("WKS-G2-MAIN");
  const [wksName, setWksName] = useState<string>("Main Gate Workstation");
  const [wksRole, setWksRole] = useState<WorkstationRole>("MAIN_GATE_WORKSTATION");
  const [wksHotStandby, setWksHotStandby] = useState<boolean>(false);
  const [coreServerUrlDraft, setCoreServerUrlDraft] = useState<string>("");

  const [edgeHw, setEdgeHw] = useState<EdgeHardwareEndpoint | null>(null);
  const [edgeProfile, setEdgeProfile] =
    useState<EdgeWorkstationSetupProfileResponse | null>(null);
  const [registeredDevices, setRegisteredDevices] = useState<DeviceResponse[]>([]);
  const [pendingDevices, setPendingDevices] = useState<PendingAdmsDeviceResponse[]>([]);
  const [workstations, setWorkstations] = useState<WorkstationNodeResponse[]>([]);

  const [selectedFrtSerials, setSelectedFrtSerials] = useState<string[]>([]);
  const [frtLaneType, setFrtLaneType] = useState<LaneType>("PEDESTRIAN");
  const [frtMode, setFrtMode] = useState<DeviceOperationalMode>("BIDIRECTIONAL_GATE");
  const [frtCooldownSec, setFrtCooldownSec] = useState<number>(60);
  const [syncLocalBaFilter, setSyncLocalBaFilter] = useState<boolean>(true);

  // Quick add/probe FRT inline inside Step 2
  const [showAddFrtBox, setShowAddFrtBox] = useState(false);
  const [newFrtSerial, setNewFrtSerial] = useState("");
  const [newFrtName, setNewFrtName] = useState("");
  const [newFrtIp, setNewFrtIp] = useState("");
  const [newFrtMac, setNewFrtMac] = useState("");
  const [addingFrt, setAddingFrt] = useState(false);

  // Shortcuts CRUD state
  const [shortcuts, setShortcuts] = useState<NavigationShortcutResponse[]>([]);
  const [shortcutSlug, setShortcutSlug] = useState("biometric");
  const [shortcutLabel, setShortcutLabel] = useState("Biometric Command Dashboard");
  const [shortcutDesc, setShortcutDesc] = useState(
    "Primary Trident access control & live gate command console"
  );
  const [shortcutTarget, setShortcutTarget] = useState("/app/command");
  const [shortcutActive, setShortcutActive] = useState(true);
  const [savingShortcut, setSavingShortcut] = useState(false);

  const [applyingWizard, setApplyingWizard] = useState(false);
  const [mintedTokenInfo, setMintedTokenInfo] =
    useState<WorkstationNodeTokenResponse | null>(null);
  const [bioModalOpen, setBioModalOpen] = useState(false);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const isMasterAdmin = me?.role === "MASTER_ADMIN";
  const canConfigureWorkstation =
    me?.role === "MASTER_ADMIN" ||
    me?.role === "PASS_AUTHORIZER" ||
    me?.role === "GATE_SENTRY";

  useEffect(() => {
    if (typeof window !== "undefined" && typeof window.matchMedia === "function") {
      setIsStandalonePwa(window.matchMedia("(display-mode: standalone)").matches);
    }
    const onBeforeInstall = (evt: Event) => {
      evt.preventDefault();
      setInstallPrompt(evt as BeforeInstallPromptEvent);
    };
    window.addEventListener("beforeinstallprompt", onBeforeInstall);
    return () => {
      window.removeEventListener("beforeinstallprompt", onBeforeInstall);
    };
  }, []);

  const loadDiscovery = useCallback(async () => {
    try {
      const info = await fetchDiscoveryInfo();
      setDiscovery(info);
    } catch {
      // Offline standalone fallback
    }
  }, []);

  const loadAuthenticatedWorkspace = useCallback(async () => {
    if (!token || !me) return;
    try {
      const [devs, pending, nodes, scList, hw] = await Promise.all([
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }).catch(() => []),
        me.role === "MASTER_ADMIN"
          ? apiRequest<PendingAdmsDeviceResponse[]>("/api/v1/devices/pending", {
              token,
            }).catch(() => [])
          : Promise.resolve([]),
        apiRequest<WorkstationNodeResponse[]>("/api/v1/edge-sync/nodes", {
          token,
        }).catch(() => []),
        listNavigationShortcuts(token).catch(() => []),
        fetchEdgeHardwareCapabilities(token).catch(() => null),
      ]);
      const safeDevs = Array.isArray(devs) ? devs : [];
      const safePending = Array.isArray(pending) ? pending : [];
      const safeNodes = Array.isArray(nodes) ? nodes : [];
      const safeShortcuts = Array.isArray(scList) ? scList : [];
      setRegisteredDevices(safeDevs);
      setPendingDevices(safePending);
      setWorkstations(safeNodes);
      setShortcuts(safeShortcuts);
      setEdgeHw(hw);

      if (hw) {
        const profile = await fetchEdgeSetupProfile(hw.baseUrl, token).catch(() => null);
        if (profile) {
          setEdgeProfile(profile);
          setSelectedGate(profile.assigned_gate_id);
          setWksCode(profile.workstation_code);
          setCoreServerUrlDraft(profile.core_server_url);
          const matchedNode = safeNodes.find(
            (n) => n.workstation_code === profile.workstation_code
          );
          if (matchedNode) {
            setWksName(matchedNode.display_name);
            setWksRole(
              matchedNode.workstation_role ??
                DEFAULT_GATE_WORKSTATION_ROLE[profile.assigned_gate_id] ??
                "MAIN_GATE_WORKSTATION"
            );
            setWksHotStandby(matchedNode.is_hot_standby);
          }
          if (profile.ba_device_serials.length > 0) {
            setSelectedFrtSerials(profile.ba_device_serials);
          } else {
            const gateDevs = safeDevs
              .filter((d) => d.gate_id === profile.assigned_gate_id)
              .map((d) => d.serial_number);
            if (gateDevs.length > 0) {
              setSelectedFrtSerials((prev) => (prev.length === 0 ? gateDevs : prev));
            }
          }
        }
      }
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load workstation setup metadata"));
    }
  }, [me, token]);

  useEffect(() => {
    void loadDiscovery();
  }, [loadDiscovery]);

  useEffect(() => {
    void loadAuthenticatedWorkspace();
  }, [loadAuthenticatedWorkspace]);

  const primaryMdnsHost = discovery?.mdns_hostnames[0] ?? "trident.local";
  const currentHostLabel =
    typeof window !== "undefined" && window.location.host
      ? window.location.host
      : primaryMdnsHost;
  const zeroIpBaseUrl = buildLocalOriginUrl(primaryMdnsHost, "");

  async function handleInstallPwaClick() {
    if (isStandalonePwa) {
      setPwaNotice("Trident Access is already running as an installed standalone PWA.");
      return;
    }
    if (installPrompt) {
      await installPrompt.prompt();
      const choice = await installPrompt.userChoice;
      if (choice.outcome === "accepted") {
        setPwaNotice("Trident Access PWA installed! Launch it directly from your Desktop or App Menu.");
      } else {
        setPwaNotice("PWA installation dismissed — you can retry anytime from /home.");
      }
      setInstallPrompt(null);
      return;
    }
    setPwaNotice(
      "To enable native PWA install on LAN: download and trust the Station Root CA certificate below, open this page over HTTPS on Chrome or Edge, and click the Install icon in the address bar."
    );
  }

  async function handleInlineSignIn(e: FormEvent) {
    e.preventDefault();
    setErrorMsg(null);
    setLoginBusy(true);
    try {
      const data = await apiRequest<OperatorLoginResponse>("/api/v1/auth/login", {
        method: "POST",
        token: null,
        body: {
          service_no: loginServiceNo.trim(),
          password: loginPassword,
        },
      });
      setStoredOperatorToken(data.access_token);
      setLoginPassword("");
      onLoginSuccess(data);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Sign in failed — verify Service Number & Password"));
    } finally {
      setLoginBusy(false);
    }
  }

  function handleSelectGate(gateId: string) {
    setSelectedGate(gateId);
    const defaultRole =
      DEFAULT_GATE_WORKSTATION_ROLE[gateId] ?? "MAIN_GATE_WORKSTATION";
    setWksRole(defaultRole);
    if (!edgeProfile) {
      setWksCode(`WKS-${gateId.replace(/[^A-Z0-9]+/g, "-")}`);
      setWksName(`${humanGateLabel(gateId)} Workstation`);
    }
    if (gateId === "PASS_SECTION") {
      setFrtLaneType("PASS_COUNTER");
      setFrtMode("PASS_GATE_ENROLL_IN");
    } else {
      setFrtLaneType("PEDESTRIAN");
      setFrtMode("BIDIRECTIONAL_GATE");
    }
    const existingAtGate = registeredDevices
      .filter((d) => d.gate_id === gateId)
      .map((d) => d.serial_number);
    setSelectedFrtSerials(existingAtGate);
  }

  async function handleProbeAndRegisterNewFrt() {
    setErrorMsg(null);
    setStatusMsg(null);
    setAddingFrt(true);
    try {
      let resolvedMac = newFrtMac.trim();
      let resolvedSerial = newFrtSerial.trim().toUpperCase();
      if (!resolvedMac && newFrtIp.trim()) {
        const probe = await apiRequest<{
          mac_address: string | null;
          serial_number?: string | null;
        }>("/api/v1/devices/probe-mac", {
          method: "POST",
          token,
          body: { ip_address: newFrtIp.trim() },
        });
        if (probe.mac_address) {
          resolvedMac = probe.mac_address;
          setNewFrtMac(probe.mac_address);
        }
        if (probe.serial_number && !resolvedSerial) {
          resolvedSerial = probe.serial_number;
          setNewFrtSerial(probe.serial_number);
        }
      }
      const created = await apiRequest<DeviceResponse>("/api/v1/devices", {
        method: "POST",
        token,
        body: {
          serial_number: resolvedSerial || null,
          display_name:
            newFrtName.trim() ||
            `${humanGateLabel(selectedGate)} FRT ${resolvedSerial.slice(-4) || "1"}`,
          gate_id: selectedGate,
          lane_type: frtLaneType,
          operational_mode: frtMode,
          dock_state: "OUTDOOR_MOUNTED",
          duplicate_cooldown_sec: frtCooldownSec,
          last_known_ip: newFrtIp.trim() || null,
          mac_address: resolvedMac || null,
        },
      });
      setRegisteredDevices((prev) => [...prev, created]);
      setSelectedFrtSerials((prev) =>
        prev.includes(created.serial_number) ? prev : [...prev, created.serial_number]
      );
      setNewFrtSerial("");
      setNewFrtName("");
      setNewFrtIp("");
      setNewFrtMac("");
      setShowAddFrtBox(false);
      setStatusMsg(
        `Registered FRT ${created.serial_number} (${created.display_name}) at ${humanGateLabel(selectedGate)}.`
      );
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Could not register FRT terminal"));
    } finally {
      setAddingFrt(false);
    }
  }

  const allFrtOptions = useMemo(() => {
    const list: Array<{
      serial: string;
      title: string;
      subtitle: string;
      statusLabel: string;
      isPending: boolean;
      currentGate: string | null;
      currentMode: DeviceOperationalMode | null;
    }> = [];
    for (const p of pendingDevices) {
      list.push({
        serial: p.serial_number,
        title: `${p.serial_number} (New LAN Discovery)`,
        subtitle: `Quarantined · IP ${p.last_known_ip ?? "—"} · MAC ${p.mac_address ?? "—"}`,
        statusLabel: "PENDING APPROVAL",
        isPending: true,
        currentGate: null,
        currentMode: null,
      });
    }
    for (const d of registeredDevices) {
      list.push({
        serial: d.serial_number,
        title: `${d.display_name} (${d.serial_number})`,
        subtitle: `${humanGateLabel(d.gate_id)} · ${OPERATIONAL_MODE_META[d.operational_mode]?.label ?? d.operational_mode} · IP ${d.last_known_ip ?? "—"}`,
        statusLabel: d.gate_id === selectedGate ? "ON THIS GATE" : humanGateLabel(d.gate_id),
        isPending: false,
        currentGate: d.gate_id,
        currentMode: d.operational_mode,
      });
    }
    return list;
  }, [pendingDevices, registeredDevices, selectedGate]);

  function needsApproverTicketForWizard(): boolean {
    if (!isMasterAdmin) return false;
    const cleanCode = wksCode.trim().toUpperCase();
    const existingNode = workstations.find((w) => w.workstation_code === cleanCode);
    if (!existingNode) {
      return true;
    }
    if (
      existingNode.workstation_role !== wksRole ||
      existingNode.is_hot_standby !== wksHotStandby
    ) {
      return true;
    }
    for (const serial of selectedFrtSerials) {
      const reg = registeredDevices.find((d) => d.serial_number === serial);
      if (reg && reg.operational_mode !== frtMode) {
        return true;
      }
    }
    return false;
  }

  async function executeWizardApply(approverTicket?: string) {
    if (!token) return;
    setApplyingWizard(true);
    setErrorMsg(null);
    setStatusMsg(null);
    const cleanCode = wksCode.trim().toUpperCase();
    const appliedNotes: string[] = [];

    try {
      if (isMasterAdmin) {
        // 1. Approve pending FRTs or reassign existing FRTs to selectedGate
        for (const serial of selectedFrtSerials) {
          const pend = pendingDevices.find((p) => p.serial_number === serial);
          if (pend) {
            await apiRequest<DeviceResponse>(
              `/api/v1/devices/pending/${encodeURIComponent(serial)}/approve`,
              {
                method: "POST",
                token,
                body: {
                  display_name: `FRT ${serial.slice(-4)} (${selectedGate})`,
                  gate_id: selectedGate,
                  lane_type: frtLaneType,
                  operational_mode: frtMode,
                  dock_state: "OUTDOOR_MOUNTED",
                  duplicate_cooldown_sec: frtCooldownSec,
                  last_known_ip: pend.last_known_ip,
                  mac_address: pend.mac_address,
                },
              }
            );
            appliedNotes.push(`Approved & bound ${serial}`);
            continue;
          }

          const existingDev = registeredDevices.find((d) => d.serial_number === serial);
          if (
            existingDev &&
            (existingDev.gate_id !== selectedGate ||
              existingDev.operational_mode !== frtMode ||
              existingDev.lane_type !== frtLaneType ||
              existingDev.duplicate_cooldown_sec !== frtCooldownSec)
          ) {
            await apiRequest<DeviceResponse>(
              `/api/v1/devices/${encodeURIComponent(serial)}`,
              {
                method: "PATCH",
                token,
                approverTicket:
                  existingDev.operational_mode !== frtMode ? approverTicket : undefined,
                body: {
                  gate_id: selectedGate,
                  lane_type: frtLaneType,
                  operational_mode: frtMode,
                  duplicate_cooldown_sec: frtCooldownSec,
                },
              }
            );
            appliedNotes.push(`Assigned ${serial} -> ${humanGateLabel(selectedGate)}`);
          }
        }

        // 2. Register or update Workstation Node on Core Server
        const existingNode = workstations.find((w) => w.workstation_code === cleanCode);
        if (!existingNode) {
          const minted = await apiRequest<WorkstationNodeTokenResponse>(
            "/api/v1/edge-sync/nodes/register",
            {
              method: "POST",
              token,
              approverTicket,
              body: {
                workstation_code: cleanCode,
                display_name: wksName.trim() || cleanCode,
                assigned_gate_id: selectedGate,
                workstation_role: wksRole,
                is_hot_standby: wksHotStandby,
              },
            }
          );
          setMintedTokenInfo(minted);
          appliedNotes.push(`Registered workstation ${minted.workstation_code}`);
        } else {
          const needsRoleBio =
            existingNode.workstation_role !== wksRole ||
            existingNode.is_hot_standby !== wksHotStandby;
          await apiRequest<WorkstationNodeResponse>(
            `/api/v1/edge-sync/nodes/${encodeURIComponent(cleanCode)}`,
            {
              method: "PATCH",
              token,
              approverTicket: needsRoleBio ? approverTicket : undefined,
              body: {
                display_name: wksName.trim() || existingNode.display_name,
                assigned_gate_id: selectedGate,
                workstation_role: wksRole,
                is_hot_standby: wksHotStandby,
              },
            }
          );
          appliedNotes.push(`Updated workstation ${cleanCode}`);
        }
      }

      // 3. Persist local Edge Agent profile + BA gate/FRT filter if local edge bridge is present
      if (edgeHw) {
        const updatedEdge = await updateEdgeSetupProfile(
          edgeHw.baseUrl,
          {
            workstation_code: cleanCode,
            assigned_gate_id: selectedGate,
            ba_gate_id: syncLocalBaFilter ? selectedGate : edgeProfile?.ba_gate_id ?? selectedGate,
            ba_device_serials: syncLocalBaFilter ? selectedFrtSerials : [],
            core_server_url: coreServerUrlDraft.trim() || null,
          },
          token
        );
        setEdgeProfile(updatedEdge);
        appliedNotes.push(`Synced local edge agent (${updatedEdge.assigned_gate_id})`);
      }

      setStatusMsg(
        appliedNotes.length > 0
          ? `Workstation setup complete: ${appliedNotes.join(" · ")}.`
          : `Workstation verified for ${humanGateLabel(selectedGate)}.`
      );
      await loadAuthenticatedWorkspace();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to apply workstation setup"));
    } finally {
      setApplyingWizard(false);
    }
  }

  function handleApplyWizardClick() {
    if (!wksCode.trim()) {
      setErrorMsg("Enter a Workstation Code before applying setup.");
      return;
    }
    if (needsApproverTicketForWizard()) {
      setBioModalOpen(true);
      return;
    }
    void executeWizardApply();
  }

  function loadShortcutIntoEditor(item: NavigationShortcutResponse) {
    setShortcutSlug(item.slug);
    setShortcutLabel(item.label);
    setShortcutDesc(item.description ?? "");
    setShortcutTarget(item.target_url);
    setShortcutActive(item.is_active);
  }

  async function handleSaveShortcut(e: FormEvent) {
    e.preventDefault();
    if (!token) return;
    setSavingShortcut(true);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const saved = await upsertNavigationShortcut(
        {
          slug: shortcutSlug,
          label: shortcutLabel,
          description: shortcutDesc.trim() || null,
          target_url: shortcutTarget,
          is_active: shortcutActive,
        },
        token
      );
      setStatusMsg(`Saved local shortcut /${saved.slug} -> ${saved.target_url}`);
      await Promise.all([loadAuthenticatedWorkspace(), loadDiscovery()]);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Could not save local shortcut"));
    } finally {
      setSavingShortcut(false);
    }
  }

  async function handleDeleteShortcut(slug: string) {
    if (!token) return;
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      await deleteNavigationShortcut(slug, token);
      setStatusMsg(`Removed custom shortcut /${slug}.`);
      await Promise.all([loadAuthenticatedWorkspace(), loadDiscovery()]);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Could not delete shortcut"));
    }
  }

  return (
    <VStack gap={4} padding={4} maxWidth={1280} style={{ marginInline: "auto" }}>
      {/* Top Station Home Banner */}
      <Card padding={4}>
        <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
          <HStack gap={3} vAlign="center">
            <img
              src="/images/iaf/iaf-crest.svg"
              alt="Official Indian Air Force Crest"
              style={{ width: 38, height: 38, objectFit: "contain" }}
            />
            <VStack gap={0.5}>
              <HStack gap={2} vAlign="center" wrap="wrap">
                <Heading level={2}>
                  Trident Workstation Home &amp; Zero-IP Hub (/home)
                </Heading>
                <Badge variant="green" label="0.0.0.0 MULTI-LAN READY" />
                {edgeHw && (
                  <Badge
                    variant="blue"
                    label={`Edge Linked: ${edgeHw.capabilities.workstation_code}`}
                  />
                )}
              </HStack>
              <Text type="supporting" color="secondary">
                Guided gate &amp; FRT workstation setup, offline PWA install, CA trust, and editable local shortcuts.
              </Text>
            </VStack>
          </HStack>

          <HStack gap={2} wrap="wrap" vAlign="center">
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
              label="Docs & Help (/docs)"
              onClick={() => onNavigatePath("/docs")}
            />
            <Button
              size="sm"
              variant="secondary"
              label="Logs (/logs)"
              onClick={() => onNavigatePath("/logs")}
            />
            <Button
              size="sm"
              variant="primary"
              label={me ? "Open Dashboard (/biometric)" : "Operator Sign In"}
              onClick={() => onNavigatePath(me ? "/app/command" : "/login")}
            />
            {me && (
              <Button
                size="sm"
                variant="secondary"
                icon={<LogOutIcon width={14} height={14} />}
                label="Sign Out"
                onClick={onLogout}
              />
            )}
          </HStack>
        </HStack>
      </Card>

      <FeedbackBanner
        statusMsg={statusMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      {/* Section 1: Public Zero-IP Access & PWA Download */}
      <Grid columns={{ minWidth: 320, max: 2 }} gap={4}>
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <HStack gap={2} vAlign="center">
                <DownloadIcon width={18} height={18} />
                <Heading level={3}>Download PWA App &amp; Local Trust</Heading>
              </HStack>
              <Badge
                variant={isStandalonePwa ? "green" : "blue"}
                label={isStandalonePwa ? "PWA ACTIVE" : "OFFLINE PWA"}
              />
            </HStack>
            <Text type="supporting" color="secondary">
              Install Trident Access as a standalone desktop or tablet app without internet access, and trust the local LAN HTTPS Root CA so camera &amp; PWA features activate cleanly.
            </Text>
            <HStack gap={2} wrap="wrap">
              <Button
                variant="primary"
                icon={<DownloadIcon width={14} height={14} />}
                label={
                  isStandalonePwa
                    ? "PWA Installed"
                    : installPrompt
                      ? "Install Trident PWA App"
                      : "How to Install PWA App"
                }
                onClick={() => void handleInstallPwaClick()}
              />
              {discovery?.ca_cert_available && (
                <Button
                  variant="secondary"
                  icon={<ShieldIcon width={14} height={14} />}
                  label="Download Local Root CA (.crt)"
                  onClick={() => {
                    window.location.href = "/api/v1/system/ca-cert";
                  }}
                />
              )}
              {discovery?.breathcapsule_apk_available && (
                <Button
                  variant="secondary"
                  icon={<DownloadIcon width={14} height={14} />}
                  label="Download BA Companion APK"
                  onClick={() => {
                    window.location.href = "/api/v1/system/downloads/breathcapsule.apk";
                  }}
                />
              )}
            </HStack>
            <Divider />
            <HStack gap={2} wrap="wrap">
              <Button
                size="sm"
                variant="secondary"
                label="Download Windows Shortcut Script (.ps1)"
                onClick={() => {
                  window.location.href = `/api/v1/system/shortcut-installer?platform=windows&base_url=${encodeURIComponent(
                    buildLocalOriginUrl(currentHostLabel, "")
                  )}`;
                }}
              />
              <Button
                size="sm"
                variant="secondary"
                label="Download Linux Shortcut Script (.sh)"
                onClick={() => {
                  window.location.href = `/api/v1/system/shortcut-installer?platform=linux&base_url=${encodeURIComponent(
                    buildLocalOriginUrl(currentHostLabel, "")
                  )}`;
                }}
              />
            </HStack>
            {pwaNotice && (
              <Banner
                status="info"
                title="PWA Installation Guidance"
                description={pwaNotice}
                collapsible={false}
              />
            )}
          </VStack>
        </Card>

        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <HStack gap={2} vAlign="center">
                <ServerStackIcon width={18} height={18} />
                <Heading level={3}>Zero-IP LAN Discovery &amp; Shortcuts</Heading>
              </HStack>
              <StatusDot variant="success" label="mDNS + UDP Beacon Online" />
            </HStack>
            <MetadataList columns="multi">
              <MetadataListItem label="Station Code">
                {discovery?.station_code ?? "AFS-SULUR-43WG"}
              </MetadataListItem>
              <MetadataListItem label="Zero-IP Address (mDNS)">
                {zeroIpBaseUrl}
              </MetadataListItem>
              <MetadataListItem label="mDNS Host Aliases">
                {(discovery?.mdns_hostnames ?? ["trident.local", "biometric.local"]).join(", ")}
              </MetadataListItem>
              <MetadataListItem label="Active LAN IPv4s (0.0.0.0)">
                {discovery?.lan_ipv4_addresses?.length
                  ? discovery.lan_ipv4_addresses.join(", ")
                  : currentHostLabel}
              </MetadataListItem>
            </MetadataList>
            <Divider />
            <Text weight="semibold">Quick Local Shortcuts</Text>
            <HStack gap={2} wrap="wrap">
              {(discovery?.shortcuts ?? [
                {
                  slug: "biometric",
                  label: "Biometric Command Dashboard",
                  description: null,
                  target_url: "/app/command",
                  is_system_default: true,
                },
              ]).map((sc) => (
                <Button
                  key={sc.slug}
                  size="sm"
                  variant="secondary"
                  label={`/${sc.slug} -> ${sc.target_url}`}
                  onClick={() => {
                    window.location.assign(`/${sc.slug}`);
                  }}
                />
              ))}
              <Button
                size="sm"
                variant="secondary"
                label="/docs (Manual)"
                onClick={() => onNavigatePath("/docs")}
              />
              <Button
                size="sm"
                variant="secondary"
                label="/logs (Authenticated)"
                onClick={() => onNavigatePath("/logs")}
              />
            </HStack>
          </VStack>
        </Card>
      </Grid>

      {/* Section 2: Guided Gate + FRT Workstation Setup Wizard */}
      <Card padding={4}>
        <VStack gap={4}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <HStack gap={2} vAlign="center">
              <CpuTerminalIcon width={18} height={18} />
              <Heading level={3}>Guided Gate &amp; FRT Workstation Setup</Heading>
            </HStack>
            <HStack gap={2}>
              {me && (
                <Badge
                  variant="cyan"
                  label={`${me.rank} ${me.full_name} (${me.role})`}
                />
              )}
              <Button
                size="sm"
                variant="secondary"
                icon={<RefreshIcon width={14} height={14} />}
                label="Refresh Devices"
                onClick={() => {
                  void loadDiscovery();
                  void loadAuthenticatedWorkspace();
                }}
              />
            </HStack>
          </HStack>

          {!token || !me ? (
            <Card padding={4} variant="blue">
              <Grid columns={{ minWidth: 280, max: 2 }} gap={4}>
                <VStack gap={2}>
                  <Heading level={4}>Sign In to Configure Gate &amp; FRTs</Heading>
                  <Text type="supporting" color="secondary">
                    Anyone on the station LAN can install the PWA and Root CA above. Sign in with an authorized operator account to select which Gate and FRT terminals this workstation serves.
                  </Text>
                </VStack>
                <form onSubmit={(e) => void handleInlineSignIn(e)}>
                  <VStack gap={3}>
                    <TextInput
                      label="Operator Service Number"
                      value={loginServiceNo}
                      onChange={setLoginServiceNo}
                      placeholder="e.g. ADMIN-01"
                      isRequired
                    />
                    <TextInput
                      label="Password"
                      type="password"
                      value={loginPassword}
                      onChange={setLoginPassword}
                      placeholder="Enter operator password"
                      isRequired
                    />
                    <Button
                      type="submit"
                      variant="primary"
                      isLoading={loginBusy}
                      isDisabled={loginBusy}
                      label={loginBusy ? "Signing In..." : "Sign In & Start Setup"}
                    />
                  </VStack>
                </form>
              </Grid>
            </Card>
          ) : !canConfigureWorkstation ? (
            <Banner
              status="warning"
              title="Read-Only Operator Role"
              description={`Signed in as ${me.role}. Gate & FRT workstation binding requires MASTER_ADMIN, PASS_AUTHORIZER, or GATE_SENTRY clearance.`}
              collapsible={false}
            />
          ) : (
            <VStack gap={4}>
              <Stepper
                activeStep={step}
                onStepClick={(next) => setStep(next)}
                label="Workstation Gate and FRT Setup Wizard"
              >
                {WIZARD_STEPS.map((s, idx) => (
                  <Step
                    key={s.label}
                    step={idx}
                    label={s.label}
                    description={s.description}
                  />
                ))}
              </Stepper>

              {step === 0 && (
                <VStack gap={3}>
                  <Heading level={4}>
                    1. Which Gate &amp; Workstation are you setting up?
                  </Heading>
                  <Grid columns={{ minWidth: 210, max: 4 }} gap={2}>
                    {ALL_ASSIGNABLE_GATES.map((gateId) => (
                      <SelectableCard
                        key={gateId}
                        label={humanGateLabel(gateId)}
                        isSelected={selectedGate === gateId}
                        variant={selectedGate === gateId ? "blue" : "default"}
                        padding={3}
                        onChange={(checked) => {
                          if (checked) handleSelectGate(gateId);
                        }}
                      >
                        <VStack gap={1}>
                          <Text weight="semibold">{humanGateLabel(gateId)}</Text>
                          <Text type="supporting" color="secondary">
                            {humanGateDescription(gateId)}
                          </Text>
                        </VStack>
                      </SelectableCard>
                    ))}
                  </Grid>

                  <Grid columns={{ minWidth: 220, max: 3 }} gap={3}>
                    <TextInput
                      label="Workstation Code"
                      value={wksCode}
                      onChange={setWksCode}
                      placeholder="e.g. WKS-G2-MAIN"
                      isRequired
                    />
                    <TextInput
                      label="Workstation Display Name"
                      value={wksName}
                      onChange={setWksName}
                      placeholder="e.g. Main Gate Workstation"
                    />
                    <Selector
                      placement="below"
                      label="Workstation Role"
                      value={wksRole}
                      options={WORKSTATION_ROLE_OPTIONS}
                      onChange={(val) => {
                        if (val) setWksRole(val as WorkstationRole);
                      }}
                    />
                  </Grid>

                  <HStack gap={4} wrap="wrap" vAlign="center">
                    <Switch
                      label="Hot-Standby PostgreSQL Replica Node"
                      value={wksHotStandby}
                      onChange={setWksHotStandby}
                    />
                    {edgeHw && (
                      <TextInput
                        label="Discovered / Upstream Core Server URL"
                        value={coreServerUrlDraft}
                        onChange={setCoreServerUrlDraft}
                        placeholder="Auto-discovered via LAN beacon"
                      />
                    )}
                  </HStack>

                  <HStack hAlign="end">
                    <Button
                      variant="primary"
                      label="Next: Select FRT Terminals"
                      onClick={() => setStep(1)}
                    />
                  </HStack>
                </VStack>
              )}

              {step === 1 && (
                <VStack gap={3}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <VStack gap={0}>
                      <Heading level={4}>
                        2. Which FRT terminal(s) belong to {humanGateLabel(selectedGate)}?
                      </Heading>
                      <Text type="supporting" color="secondary">
                        Select discovered or registered FRT terminals to assign to this gate and link with this workstation.
                      </Text>
                    </VStack>
                    {isMasterAdmin && (
                      <Button
                        size="sm"
                        variant="secondary"
                        icon={<PlusIcon width={14} height={14} />}
                        label={showAddFrtBox ? "Hide New FRT Form" : "Probe / Add FRT by IP"}
                        onClick={() => setShowAddFrtBox((prev) => !prev)}
                      />
                    )}
                  </HStack>

                  {showAddFrtBox && isMasterAdmin && (
                    <Card padding={3} variant="blue">
                      <VStack gap={2}>
                        <Text weight="semibold">
                          Register or Auto-Probe LAN FRT Terminal
                        </Text>
                        <Grid columns={{ minWidth: 180, max: 4 }} gap={2}>
                          <TextInput
                            label="FRT LAN IP (Optional auto-MAC probe)"
                            value={newFrtIp}
                            onChange={setNewFrtIp}
                            placeholder="e.g. 192.168.137.201"
                          />
                          <TextInput
                            label="Hardware Serial Number"
                            value={newFrtSerial}
                            onChange={setNewFrtSerial}
                            placeholder="e.g. HHB5262900075"
                          />
                          <TextInput
                            label="Display Name"
                            value={newFrtName}
                            onChange={setNewFrtName}
                            placeholder="e.g. Main Gate Entry 1"
                          />
                          <TextInput
                            label="MAC Address (Optional)"
                            value={newFrtMac}
                            onChange={setNewFrtMac}
                            placeholder="AA:BB:CC:DD:EE:FF"
                          />
                        </Grid>
                        <HStack hAlign="end">
                          <Button
                            size="sm"
                            variant="primary"
                            isLoading={addingFrt}
                            isDisabled={addingFrt}
                            label="Probe MAC & Add FRT"
                            onClick={() => void handleProbeAndRegisterNewFrt()}
                          />
                        </HStack>
                      </VStack>
                    </Card>
                  )}

                  {allFrtOptions.length > 0 ? (
                    <CheckboxList
                      label="Available FRT Terminals"
                      value={selectedFrtSerials}
                      onChange={setSelectedFrtSerials}
                      hasDividers
                    >
                      {allFrtOptions.map((opt) => (
                        <CheckboxListItem
                          key={opt.serial}
                          value={opt.serial}
                          label={opt.title}
                          description={opt.subtitle}
                          endContent={
                            <Badge
                              variant={
                                opt.isPending
                                  ? "yellow"
                                  : opt.currentGate === selectedGate
                                    ? "green"
                                    : "neutral"
                              }
                              label={opt.statusLabel}
                            />
                          }
                        />
                      ))}
                    </CheckboxList>
                  ) : (
                    <Banner
                      status="info"
                      title="No FRT Terminals Discovered Yet"
                      description="Connect an eSSL Earth Face Pro terminal to the station switch (ADMS port 80/88) or click 'Probe / Add FRT by IP' above."
                      collapsible={false}
                    />
                  )}

                  <Grid columns={{ minWidth: 190, max: 3 }} gap={3}>
                    <Selector
                      placement="below"
                      label="Target Lane Type"
                      value={frtLaneType}
                      options={LANE_TYPE_OPTIONS}
                      onChange={(val) => {
                        if (val) setFrtLaneType(val as LaneType);
                      }}
                    />
                    <Selector
                      placement="below"
                      label="Target Operational Mode"
                      value={frtMode}
                      options={MODE_OPTIONS}
                      onChange={(val) => {
                        if (val) setFrtMode(val as DeviceOperationalMode);
                      }}
                    />
                    <NumberInput
                      label="Duplicate Cooldown (Seconds)"
                      value={frtCooldownSec}
                      onChange={(v) => setFrtCooldownSec(typeof v === "number" ? v : 60)}
                      min={10}
                      max={3600}
                    />
                  </Grid>

                  {edgeHw?.capabilities.adb_ba_enabled && (
                    <Switch
                      label="Also sync local USB Breathalyzer roster filter to this Gate & FRTs"
                      value={syncLocalBaFilter}
                      onChange={setSyncLocalBaFilter}
                    />
                  )}

                  <HStack hAlign="between">
                    <Button
                      variant="secondary"
                      label="Back"
                      onClick={() => setStep(0)}
                    />
                    <Button
                      variant="primary"
                      label="Next: Review & Apply"
                      onClick={() => setStep(2)}
                    />
                  </HStack>
                </VStack>
              )}

              {step === 2 && (
                <VStack gap={3}>
                  <Heading level={4}>3. Review &amp; Apply Workstation Profile</Heading>
                  <MetadataList columns="multi">
                    <MetadataListItem label="Assigned Gate">
                      {humanGateLabel(selectedGate)}
                    </MetadataListItem>
                    <MetadataListItem label="Workstation Code">
                      {wksCode.trim().toUpperCase()}
                    </MetadataListItem>
                    <MetadataListItem label="Workstation Role">
                      {WORKSTATION_ROLE_META[wksRole]?.label ?? wksRole}
                    </MetadataListItem>
                    <MetadataListItem label="Selected FRTs">
                      {selectedFrtSerials.length > 0
                        ? selectedFrtSerials.join(", ")
                        : "None selected (Gate workstation binding only)"}
                    </MetadataListItem>
                    <MetadataListItem label="Local Edge Bridge">
                      {edgeHw
                        ? `Connected (${edgeHw.capabilities.workstation_code})`
                        : "Remote Browser Mode"}
                    </MetadataListItem>
                  </MetadataList>

                  {mintedTokenInfo && (
                    <Banner
                      status="info"
                      title={`New Edge Node Token Minted for ${mintedTokenInfo.workstation_code}`}
                      description={`Copy into /etc/afs-sulur/edge.env if pairing a fresh workstation: ${mintedTokenInfo.edge_node_token}`}
                      collapsible={false}
                    />
                  )}

                  <HStack hAlign="between">
                    <Button
                      variant="secondary"
                      label="Back"
                      onClick={() => setStep(1)}
                    />
                    <Button
                      variant="primary"
                      isLoading={applyingWizard}
                      isDisabled={applyingWizard}
                      label={
                        applyingWizard
                          ? "Applying Setup..."
                          : "Apply Workstation & FRT Setup"
                      }
                      onClick={handleApplyWizardClick}
                    />
                  </HStack>
                </VStack>
              )}
            </VStack>
          )}
        </VStack>
      </Card>

      {/* Section 3: Editable Local-Only Shortcuts Studio */}
      {token && me && (
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <VStack gap={0}>
                <Heading level={3}>Editable Local-Only Shortcuts</Heading>
                <Text type="supporting" color="secondary">
                  Configure /biometric and custom /shortcut redirects. Targets remain strictly local-only (relative paths or private LAN IPs / .local mDNS).
                </Text>
              </VStack>
              <Badge variant="green" label="LOCAL-ONLY GUARDED" />
            </HStack>

            <Table hasHover density="compact">
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Shortcut</TableHeaderCell>
                  <TableHeaderCell>Label</TableHeaderCell>
                  <TableHeaderCell>Redirects To</TableHeaderCell>
                  <TableHeaderCell>Status</TableHeaderCell>
                  <TableHeaderCell>Actions</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {shortcuts.map((sc) => (
                  <TableRow key={sc.id}>
                    <TableCell>
                      <Text type="code" weight="semibold">
                        /{sc.slug}
                      </Text>
                    </TableCell>
                    <TableCell>
                      <VStack gap={0}>
                        <Text weight="semibold">{sc.label}</Text>
                        {sc.description && (
                          <Text type="supporting" color="secondary">
                            {sc.description}
                          </Text>
                        )}
                      </VStack>
                    </TableCell>
                    <TableCell>
                      <Text type="code">{sc.target_url}</Text>
                    </TableCell>
                    <TableCell>
                      <Badge
                        variant={sc.is_active ? "green" : "neutral"}
                        label={sc.is_active ? "ACTIVE" : "DISABLED"}
                      />
                    </TableCell>
                    <TableCell>
                      <HStack gap={1.5}>
                        <Button
                          size="sm"
                          variant="secondary"
                          label="Open"
                          onClick={() => {
                            window.location.assign(`/${sc.slug}`);
                          }}
                        />
                        {isMasterAdmin && (
                          <Button
                            size="sm"
                            variant="secondary"
                            label="Edit"
                            onClick={() => loadShortcutIntoEditor(sc)}
                          />
                        )}
                        {isMasterAdmin && !sc.is_system_default && (
                          <Button
                            size="sm"
                            variant="secondary"
                            icon={<TrashIcon width={14} height={14} />}
                            label="Delete"
                            onClick={() => void handleDeleteShortcut(sc.slug)}
                          />
                        )}
                      </HStack>
                    </TableCell>
                  </TableRow>
                ))}
              </TableBody>
            </Table>

            {isMasterAdmin && (
              <form onSubmit={(e) => void handleSaveShortcut(e)}>
                <Card padding={3} variant="muted">
                  <VStack gap={3}>
                    <Heading level={4}>Create or Edit Shortcut</Heading>
                    <Grid columns={{ minWidth: 200, max: 4 }} gap={2}>
                      <TextInput
                        label="Shortcut Path (e.g. biometric)"
                        value={shortcutSlug}
                        onChange={setShortcutSlug}
                        placeholder="biometric"
                        isRequired
                      />
                      <TextInput
                        label="Display Label"
                        value={shortcutLabel}
                        onChange={setShortcutLabel}
                        placeholder="Biometric Command Dashboard"
                        isRequired
                      />
                      <TextInput
                        label="Local Redirect Target (/path or LAN IP/mDNS URL)"
                        value={shortcutTarget}
                        onChange={setShortcutTarget}
                        placeholder="/app/command"
                        isRequired
                      />
                      <TextInput
                        label="Description (Optional)"
                        value={shortcutDesc}
                        onChange={setShortcutDesc}
                        placeholder="Redirects to active dashboard"
                      />
                    </Grid>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <Switch
                        label="Shortcut Active"
                        value={shortcutActive}
                        onChange={setShortcutActive}
                      />
                      <Button
                        type="submit"
                        variant="primary"
                        isLoading={savingShortcut}
                        isDisabled={savingShortcut}
                        label={savingShortcut ? "Saving..." : "Save Shortcut"}
                      />
                    </HStack>
                  </VStack>
                </Card>
              </form>
            )}
          </VStack>
        </Card>
      )}

      {token && me && (
        <BiometricApproverModal
          isOpen={bioModalOpen}
          actionLabel={`Apply Workstation & FRT Setup (${wksCode.trim().toUpperCase()})`}
          expectedAction="DEVICE_MODE_CHANGE"
          operatorRole={me.role}
          token={token}
          onConfirm={(ticket) => {
            setBioModalOpen(false);
            void executeWizardApply(ticket);
          }}
          onCancel={() => setBioModalOpen(false)}
        />
      )}

      <IafFooter />
    </VStack>
  );
}
