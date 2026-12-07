import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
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
import { apiRequest, formatIstTimestamp, setStoredKioskToken } from "../api/client";
import {
  STATION_GATES,
  type ApproverStampRecord,
  type DeviceDockState,
  type DeviceOperationalMode,
  type DeviceQueueStatusResponse,
  type DeviceResponse,
  type DeviceResyncResponse,
  type KioskDisplayTokenResponse,
  type OperatorMeResponse,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import { RefreshIcon, TvIcon } from "../components/Icons";
import {
  DOCK_STATE_LABELS,
  humanGateDescription,
  humanGateLabel,
  OPERATIONAL_MODE_META,
} from "../utils/humanLabels";

interface DevicesAndQueuesTabProps {
  me: OperatorMeResponse;
  token: string;
  refreshSignal?: number;
  onOpenWall: (gateId: string) => void;
}

type PendingDeviceBioAction =
  | { kind: "UPDATE_DEVICE"; serial: string; payload: Record<string, unknown> }
  | { kind: "RESYNC_SPARE"; serial: string }
  | { kind: "MINT_KIOSK_TOKEN" };

export function DevicesAndQueuesTab({
  me,
  token,
  refreshSignal = 0,
  onOpenWall,
}: DevicesAndQueuesTabProps) {
  const [devices, setDevices] = useState<DeviceResponse[]>([]);
  const [queues, setQueues] = useState<DeviceQueueStatusResponse[]>([]);
  const [gateFilter, setGateFilter] = useState<string>("ALL");
  const [loading, setLoading] = useState(false);

  const [editingDevice, setEditingDevice] = useState<DeviceResponse | null>(null);
  const [editDisplayName, setEditDisplayName] = useState("");
  const [editMode, setEditMode] =
    useState<DeviceOperationalMode>("BIDIRECTIONAL_GATE");
  const [editDockState, setEditDockState] =
    useState<DeviceDockState>("OUTDOOR_MOUNTED");
  const [editCooldownSec, setEditCooldownSec] = useState<number>(60);
  const [editEnabled, setEditEnabled] = useState(true);

  const [kioskGate, setKioskGate] = useState("G2_MAIN");
  const [kioskLabel, setKioskLabel] = useState("Main Gate 55-inch Smart TV");
  const [kioskTtlDays, setKioskTtlDays] = useState<number>(365);
  const [mintedKiosk, setMintedKiosk] =
    useState<KioskDisplayTokenResponse | null>(null);

  const [bioAction, setBioAction] = useState<PendingDeviceBioAction | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadFleet = useCallback(async () => {
    setLoading(true);
    try {
      const [devs, qs] = await Promise.all([
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }),
        apiRequest<DeviceQueueStatusResponse[]>("/api/v1/adms/queues", {
          token,
        }).catch(() => []),
      ]);
      setDevices(devs);
      setQueues(qs);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to load 38-FRT fleet state"));
    } finally {
      setLoading(false);
    }
  }, [token]);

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
    const pending = queues.reduce((acc, q) => acc + q.pending_count, 0);
    const failed = queues.reduce((acc, q) => acc + q.failed_count, 0);
    return { total: devices.length, enabled, pending, failed };
  }, [devices, queues]);

  const gateGroups = useMemo(() => {
    const orderedGates =
      gateFilter === "ALL" ? [...STATION_GATES] : [gateFilter];
    return orderedGates
      .map((gateId) => ({
        gateId,
        items: devices.filter((d) => d.gate_id === gateId),
      }))
      .filter((g) => g.items.length > 0);
  }, [devices, gateFilter]);

  function openDeviceEditor(dev: DeviceResponse) {
    setEditingDevice(dev);
    setEditDisplayName(dev.display_name);
    setEditMode(dev.operational_mode);
    setEditDockState(dev.dock_state);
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
        `Updated terminal ${updated.serial_number} (${OPERATIONAL_MODE_META[updated.operational_mode].label}).`
      );
      setEditingDevice(null);
      setBioAction(null);
      void loadFleet();
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Failed to update terminal config"));
    }
  }

  function handleSaveDeviceConfig() {
    if (!editingDevice) return;
    const payload = {
      display_name: editDisplayName.trim() || editingDevice.display_name,
      operational_mode: editMode,
      dock_state: editDockState,
      duplicate_cooldown_sec: editCooldownSec,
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
      if (bioAction.kind === "RESYNC_SPARE") {
        const res = await apiRequest<DeviceResyncResponse>(
          `/api/v1/adms/devices/${encodeURIComponent(bioAction.serial)}/resync`,
          {
            method: "POST",
            token,
            approverTicket: ticket,
          }
        );
        setStatusMsg(
          `Hot-Swap Spare Resync Queued on ${res.serial_number}: ${res.queued_commands} ADMS command(s) pushed.`
        );
        setBioAction(null);
        void loadFleet();
        return;
      }
      if (bioAction.kind === "MINT_KIOSK_TOKEN") {
        const resp = await apiRequest<KioskDisplayTokenResponse>(
          "/api/v1/auth/kiosk-display-token",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              gate_id: kioskGate,
              ttl_days: kioskTtlDays,
              workstation_label: kioskLabel.trim() || `${kioskGate} Smart TV`,
            },
          }
        );
        setMintedKiosk(resp);
        setStatusMsg(
          `Minted scoped WALL_KIOSK token for ${humanGateLabel(resp.gate_id)}.`
        );
        setBioAction(null);
      }
    } catch (err) {
      setBioAction(null);
      setErrorMsg(formatOperatorError(err, "Biometric device operation failed"));
    }
  }

  const kioskUrl = mintedKiosk
    ? `${window.location.origin}/wall/${mintedKiosk.gate_id}?kiosk_token=${encodeURIComponent(
        mintedKiosk.kiosk_token
      )}`
    : null;

  return (
    <VStack gap={4}>
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={3}>
        <VStack gap={0.5}>
          <Heading level={2}>
            38-FRT Biometric Terminals &amp; ADMS Queues
          </Heading>
          <Text type="supporting" color="secondary">
            Station eSSL ZAM70 fleet health, Gumti dock sync, hot-swap resync &amp; 55" HDMI-2 TV kiosk provisioning
          </Text>
        </VStack>

        <HStack gap={2} wrap="wrap">
          <Badge label={`${fleetSummary.enabled}/${fleetSummary.total} Active`} variant="green" />
          <Badge
            label={`Queued: ${fleetSummary.pending}`}
            variant={fleetSummary.pending > 0 ? "yellow" : "neutral"}
          />
          {fleetSummary.failed > 0 && (
            <Badge label={`Failed: ${fleetSummary.failed}`} variant="red" />
          )}
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label="Refresh Fleet"
            isLoading={loading}
            onClick={() => void loadFleet()}
          />
        </HStack>
      </HStack>

      <FeedbackBanner
        statusMsg={statusMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      <HStack gap={1.5} wrap="wrap">
        <ToggleButton
          label={`All Gates (${devices.length})`}
          isPressed={gateFilter === "ALL"}
          size="sm"
          onPressedChange={() => setGateFilter("ALL")}
        />
        {STATION_GATES.map((g) => {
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
      </HStack>

      <VStack gap={3}>
        {gateGroups.map(({ gateId, items }) => (
          <Card key={gateId} padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <VStack gap={0}>
                  <Heading level={3}>{humanGateLabel(gateId)}</Heading>
                  <Text type="supporting" color="secondary">
                    {humanGateDescription(gateId)}
                  </Text>
                </VStack>
                <Button
                  size="sm"
                  variant="ghost"
                  icon={<TvIcon width={14} height={14} />}
                  label={`Open ${gateId} Wall`}
                  onClick={() => onOpenWall(gateId)}
                />
              </HStack>

              <Table hasHover density="compact">
                <TableHeader>
                  <TableRow>
                    <TableHeaderCell>Terminal &amp; Serial</TableHeaderCell>
                    <TableHeaderCell>Operational Mode</TableHeaderCell>
                    <TableHeaderCell>Dock &amp; Cooldown</TableHeaderCell>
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
                                {dev.serial_number} · {dev.last_known_ip ?? "Offline / Dock"}
                              </Text>
                            </VStack>
                          </HStack>
                        </TableCell>
                        <TableCell>
                          <Badge
                            label={OPERATIONAL_MODE_META[dev.operational_mode].label}
                            variant={
                              dev.operational_mode === "DORMANT_STANDBY"
                                ? "neutral"
                                : "info"
                            }
                          />
                        </TableCell>
                        <TableCell>
                          <Text type="supporting">
                            {DOCK_STATE_LABELS[dev.dock_state]} ·{" "}
                            {dev.duplicate_cooldown_sec}s
                          </Text>
                        </TableCell>
                        <TableCell>
                          {dev.last_seen_at
                            ? formatIstTimestamp(dev.last_seen_at)
                            : "No sync yet"}
                        </TableCell>
                        <TableCell>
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
                        </TableCell>
                        <TableCell>
                          <HStack gap={1}>
                            <Button
                              size="sm"
                              variant="secondary"
                              label="Configure"
                              onClick={() => openDeviceEditor(dev)}
                            />
                            <Button
                              size="sm"
                              variant="ghost"
                              label="Resync Spare"
                              onClick={() =>
                                setBioAction({
                                  kind: "RESYNC_SPARE",
                                  serial: dev.serial_number,
                                })
                              }
                            />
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
      </VStack>

      {(me.role === "MASTER_ADMIN" || me.role === "PASS_AUTHORIZER") && (
        <Card padding={4}>
          <VStack gap={3}>
            <Heading level={3}>
              55" HDMI-2 Gate Smart TV Kiosk Provisioning
            </Heading>
            <Text type="supporting" color="secondary">
              Mint a dedicated read-only WALL_KIOSK display URL for Ubuntu/Mint Firefox fullscreen kiosks at G2 Main or G5 Technical gates.
            </Text>

            <Grid columns={{ minWidth: 240, max: 3 }} gap={2}>
              <Selector
                label="Target Display Gate"
                value={kioskGate}
                onChange={setKioskGate}
                options={STATION_GATES.map((g) => ({
                  label: humanGateLabel(g),
                  value: g,
                }))}
              />
              <TextInput
                label="Workstation / TV Label"
                value={kioskLabel}
                onChange={setKioskLabel}
              />
              <NumberInput
                label="Token Validity (Days)"
                value={kioskTtlDays}
                onChange={setKioskTtlDays}
                min={1}
                max={365}
                isIntegerOnly
              />
            </Grid>

            <HStack hAlign="end">
              <Button
                variant="primary"
                icon={<TvIcon width={14} height={14} />}
                label="Mint WALL_KIOSK Token (Biometric Seal)"
                onClick={() => setBioAction({ kind: "MINT_KIOSK_TOKEN" })}
              />
            </HStack>

            {mintedKiosk && kioskUrl && (
              <Banner
                status="success"
                title={`Kiosk URL Ready for ${humanGateLabel(mintedKiosk.gate_id)}`}
                description={kioskUrl}
                collapsible={false}
                endContent={
                  <HStack gap={1.5}>
                    <Button
                      size="sm"
                      variant="secondary"
                      label="Copy URL"
                      onClick={() => {
                        void navigator.clipboard?.writeText(kioskUrl);
                        setStatusMsg("Copied WALL_KIOSK URL to clipboard.");
                      }}
                    />
                    <Button
                      size="sm"
                      variant="primary"
                      label="Launch Wall Now"
                      onClick={() => {
                        setStoredKioskToken(
                          mintedKiosk.gate_id,
                          mintedKiosk.kiosk_token
                        );
                        onOpenWall(mintedKiosk.gate_id);
                      }}
                    />
                  </HStack>
                }
              />
            )}
          </VStack>
        </Card>
      )}

      <Dialog
        isOpen={editingDevice !== null}
        onOpenChange={(open) => {
          if (!open) setEditingDevice(null);
        }}
        aria-label="Configure Terminal"
        width={520}
      >
        <Layout>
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
          <LayoutContent>
            <VStack gap={3}>
              <TextInput
                label="Display Name"
                value={editDisplayName}
                onChange={setEditDisplayName}
              />
              <Selector
                label="Operational Mode"
                value={editMode}
                onChange={(v) => setEditMode(v as DeviceOperationalMode)}
                options={(
                  Object.keys(OPERATIONAL_MODE_META) as DeviceOperationalMode[]
                ).map((m) => ({
                  label: OPERATIONAL_MODE_META[m].label,
                  value: m,
                }))}
              />
              <Selector
                label="Mounting / Dock State"
                value={editDockState}
                onChange={(v) => setEditDockState(v as DeviceDockState)}
                options={(Object.keys(DOCK_STATE_LABELS) as DeviceDockState[]).map(
                  (d) => ({
                    label: DOCK_STATE_LABELS[d],
                    value: d,
                  })
                )}
              />
              <NumberInput
                label="Duplicate Scan Cooldown (seconds)"
                value={editCooldownSec}
                onChange={setEditCooldownSec}
                min={10}
                max={3600}
                isIntegerOnly
              />
              <Switch
                label="Terminal Enabled in Active Polling"
                value={editEnabled}
                onChange={setEditEnabled}
              />
            </VStack>
          </LayoutContent>
          <LayoutFooter>
            <HStack hAlign="end" gap={2}>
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
        </Layout>
      </Dialog>

      <BiometricApproverModal
        isOpen={bioAction !== null}
        actionLabel={
          bioAction?.kind === "RESYNC_SPARE"
            ? `Resync Spare Terminal ${bioAction.serial}`
            : bioAction?.kind === "MINT_KIOSK_TOKEN"
            ? `Mint Scoped WALL_KIOSK Token (${humanGateLabel(kioskGate)})`
            : `Modify Terminal Mode (${bioAction?.serial ?? ""})`
        }
        expectedAction={
          bioAction?.kind === "MINT_KIOSK_TOKEN"
            ? "POLICY_GOVERNANCE_MUTATION"
            : "DEVICE_MODE_CHANGE"
        }
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setBioAction(null)}
      />
    </VStack>
  );
}
