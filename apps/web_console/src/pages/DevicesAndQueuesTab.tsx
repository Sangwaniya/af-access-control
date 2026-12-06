import { useCallback, useEffect, useState } from "react";
import { ApiError, apiRequest, formatIstTimestamp } from "../api/client";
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

interface DevicesAndQueuesTabProps {
  me: OperatorMeResponse;
  token: string;
  onOpenWall: (gateId: string, kioskToken?: string) => void;
}

type PendingDeviceAction =
  | {
      kind: "PATCH_DEVICE";
      serial: string;
      patchBody: Record<string, unknown>;
    }
  | { kind: "RESYNC_DEVICE"; serial: string }
  | { kind: "MINT_KIOSK" };

export function DevicesAndQueuesTab({
  me,
  token,
  onOpenWall,
}: DevicesAndQueuesTabProps) {
  const [devices, setDevices] = useState<DeviceResponse[]>([]);
  const [queues, setQueues] = useState<
    Record<string, DeviceQueueStatusResponse>
  >({});
  const [editingSerial, setEditingSerial] = useState<string | null>(null);
  const [editDisplayName, setEditDisplayName] = useState("");
  const [editGateId, setEditGateId] = useState("G2_MAIN");
  const [editMode, setEditMode] =
    useState<DeviceOperationalMode>("BIDIRECTIONAL_GATE");
  const [editDockState, setEditDockState] =
    useState<DeviceDockState>("OUTDOOR_MOUNTED");
  const [editCooldown, setEditCooldown] = useState(60);
  const [editEnabled, setEditEnabled] = useState(true);

  // Scoped 55" HDMI-2 Kiosk Provisioner
  const [kioskGateId, setKioskGateId] = useState("G2_MAIN");
  const [kioskLabel, setKioskLabel] = useState("Main Gate 55-inch HDMI-2 TV");
  const [kioskTtlDays, setKioskTtlDays] = useState(30);
  const [mintedKiosk, setMintedKiosk] =
    useState<KioskDisplayTokenResponse | null>(null);

  const [pendingAction, setPendingAction] =
    useState<PendingDeviceAction | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadDevices = useCallback(async () => {
    try {
      const [devList, queueList] = await Promise.all([
        apiRequest<DeviceResponse[]>("/api/v1/devices", { token }),
        apiRequest<DeviceQueueStatusResponse[]>("/api/v1/adms/queues", {
          token,
        }),
      ]);
      setDevices(devList);
      const qMap: Record<string, DeviceQueueStatusResponse> = {};
      for (const q of queueList) {
        qMap[q.serial_number] = q;
      }
      setQueues(qMap);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError ? err.detail : "Failed to load FRT fleet"
      );
    }
  }, [token]);

  useEffect(() => {
    void loadDevices();
  }, [loadDevices]);

  function beginEdit(dev: DeviceResponse) {
    setEditingSerial(dev.serial_number);
    setEditDisplayName(dev.display_name);
    setEditGateId(dev.gate_id);
    setEditMode(dev.operational_mode);
    setEditDockState(dev.dock_state);
    setEditCooldown(dev.duplicate_cooldown_sec);
    setEditEnabled(dev.is_enabled);
  }

  async function submitDeviceUpdate(dev: DeviceResponse) {
    setErrorMsg(null);
    setStatusMsg(null);
    const patchBody: Record<string, unknown> = {
      display_name: editDisplayName.trim(),
      gate_id: editGateId,
      operational_mode: editMode,
      dock_state: editDockState,
      duplicate_cooldown_sec: Number(editCooldown),
      is_enabled: editEnabled,
    };
    const requiresBiometric =
      editMode !== dev.operational_mode || (!editEnabled && dev.is_enabled);

    if (requiresBiometric) {
      setPendingAction({
        kind: "PATCH_DEVICE",
        serial: dev.serial_number,
        patchBody,
      });
      return;
    }

    try {
      const updated = await apiRequest<DeviceResponse>(
        `/api/v1/devices/${encodeURIComponent(dev.serial_number)}`,
        { method: "PATCH", token, body: patchBody }
      );
      setStatusMsg(
        `Updated ${updated.display_name} (${updated.serial_number}) · Dock: ${updated.dock_state}`
      );
      setEditingSerial(null);
      await loadDevices();
    } catch (err) {
      setErrorMsg(err instanceof ApiError ? err.detail : "Device update failed");
    }
  }

  async function handleConfirmBiometric(
    ticket: string,
    _stamp: ApproverStampRecord | null
  ) {
    if (!pendingAction) {
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);

    if (pendingAction.kind === "PATCH_DEVICE") {
      const updated = await apiRequest<DeviceResponse>(
        `/api/v1/devices/${encodeURIComponent(pendingAction.serial)}`,
        {
          method: "PATCH",
          token,
          approverTicket: ticket,
          body: pendingAction.patchBody,
        }
      );
      setStatusMsg(
        `Mode/state updated on ${updated.display_name} (${updated.operational_mode})`
      );
      setEditingSerial(null);
    } else if (pendingAction.kind === "RESYNC_DEVICE") {
      const res = await apiRequest<DeviceResyncResponse>(
        `/api/v1/adms/devices/${encodeURIComponent(pendingAction.serial)}/resync`,
        {
          method: "POST",
          token,
          approverTicket: ticket,
        }
      );
      setStatusMsg(
        `Spare FRT Resync queued ${res.queued_commands} commands for ${res.serial_number} (${res.gate_id})`
      );
    } else if (pendingAction.kind === "MINT_KIOSK") {
      const tok = await apiRequest<KioskDisplayTokenResponse>(
        "/api/v1/auth/kiosk-display-token",
        {
          method: "POST",
          token,
          approverTicket: ticket,
          body: {
            gate_id: kioskGateId,
            ttl_days: Number(kioskTtlDays),
            workstation_label: kioskLabel.trim(),
          },
        }
      );
      setMintedKiosk(tok);
      setStatusMsg(
        `Minted gate-locked WALL_KIOSK token for ${tok.gate_id} (expires ${formatIstTimestamp(tok.expires_at)})`
      );
    }

    setPendingAction(null);
    await loadDevices();
  }

  const editingDev = devices.find((d) => d.serial_number === editingSerial);

  return (
    <div style={{ display: "flex", flexDirection: "column", gap: "1.1rem" }}>
      {statusMsg && <div className="alert-banner alert-success">{statusMsg}</div>}
      {errorMsg && <div className="alert-banner alert-error">{errorMsg}</div>}

      <div className="card">
        <div className="card-header">
          <div>
            <h2 className="card-title">
              38-FRT Fleet Registry, Gumti Docking &amp; ADMS Watermark Queues
            </h2>
            <p className="topbar-subtitle">
              Server-editable device naming, MAC-spoof protected Gumti IP hops, and Spare FRT 1-click resync
            </p>
          </div>
          <button
            type="button"
            className="btn btn-secondary btn-sm"
            onClick={() => void loadDevices()}
          >
            Refresh Fleet
          </button>
        </div>

        <div className="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Serial / MAC</th>
                <th>Display Name &amp; Gate</th>
                <th>Mode &amp; Gumti Dock</th>
                <th>ADMS Queue (P / S / A / F)</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              {devices.map((dev) => {
                const q = queues[dev.serial_number];
                return (
                  <tr key={dev.serial_number}>
                    <td>
                      <div className="mono" style={{ fontWeight: 700 }}>
                        {dev.serial_number}
                      </div>
                      <div className="mono" style={{ fontSize: "0.74rem", color: "var(--text-muted)" }}>
                        {dev.mac_address ?? "NO MAC"} · {dev.last_known_ip ?? "—"}
                      </div>
                    </td>
                    <td>
                      <div>
                        <strong>{dev.display_name}</strong>
                      </div>
                      <span className="badge badge-sky mono">{dev.gate_id}</span>
                    </td>
                    <td>
                      <div>
                        <span className="badge badge-neutral">
                          {dev.operational_mode}
                        </span>
                      </div>
                      <div style={{ marginTop: "0.25rem" }}>
                        <span
                          className={
                            dev.dock_state === "GUMTI_DOCKED_SYNC"
                              ? "badge badge-yellow"
                              : "badge badge-green"
                          }
                        >
                          {dev.dock_state}
                        </span>
                      </div>
                    </td>
                    <td className="mono">
                      {q
                        ? `${q.pending_count} / ${q.sent_inflight_count} / ${q.acked_ok_count} / ${q.failed_count}`
                        : "0 / 0 / 0 / 0"}
                    </td>
                    <td>
                      <div className="row-actions">
                        {me.role === "MASTER_ADMIN" && (
                          <button
                            type="button"
                            className="btn btn-secondary btn-sm"
                            onClick={() => beginEdit(dev)}
                          >
                            Edit
                          </button>
                        )}
                        <button
                          type="button"
                          className="btn btn-primary btn-sm"
                          onClick={() =>
                            setPendingAction({
                              kind: "RESYNC_DEVICE",
                              serial: dev.serial_number,
                            })
                          }
                        >
                          Spare Resync
                        </button>
                      </div>
                    </td>
                  </tr>
                );
              })}
            </tbody>
          </table>
        </div>

        {editingDev && (
          <div
            className="card"
            style={{ marginTop: "0.9rem", borderColor: "var(--accent-sky)" }}
          >
            <div className="card-header">
              <h4 className="card-title">
                Edit Terminal: {editingDev.serial_number}
              </h4>
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => setEditingSerial(null)}
              >
                Close
              </button>
            </div>
            <div className="form-grid">
              <div className="field-group">
                <label>Display Name (Where Placed)</label>
                <input
                  className="input"
                  value={editDisplayName}
                  onChange={(e) => setEditDisplayName(e.target.value)}
                />
              </div>
              <div className="field-group">
                <label>Assigned Gate</label>
                <select
                  className="select mono"
                  value={editGateId}
                  onChange={(e) => setEditGateId(e.target.value)}
                >
                  {STATION_GATES.map((g) => (
                    <option key={g} value={g}>
                      {g}
                    </option>
                  ))}
                </select>
              </div>
              <div className="field-group">
                <label>Operational Mode</label>
                <select
                  className="select"
                  value={editMode}
                  onChange={(e) =>
                    setEditMode(e.target.value as DeviceOperationalMode)
                  }
                >
                  <option value="BIDIRECTIONAL_GATE">BIDIRECTIONAL_GATE</option>
                  <option value="PASS_GATE_ENROLL_IN">PASS_GATE_ENROLL_IN</option>
                  <option value="ENROLLMENT_DESK">ENROLLMENT_DESK</option>
                  <option value="HANDHELD_ROAMING">HANDHELD_ROAMING</option>
                  <option value="DORMANT_STANDBY">DORMANT_STANDBY</option>
                </select>
              </div>
              <div className="field-group">
                <label>Gumti Dock State</label>
                <select
                  className="select"
                  value={editDockState}
                  onChange={(e) =>
                    setEditDockState(e.target.value as DeviceDockState)
                  }
                >
                  <option value="OUTDOOR_MOUNTED">OUTDOOR_MOUNTED</option>
                  <option value="GUMTI_DOCKED_SYNC">GUMTI_DOCKED_SYNC</option>
                  <option value="OFFLINE_ROAMING">OFFLINE_ROAMING</option>
                </select>
              </div>
              <div className="field-group">
                <label>Cooldown (sec)</label>
                <input
                  type="number"
                  className="input mono"
                  min={10}
                  max={3600}
                  value={editCooldown}
                  onChange={(e) => setEditCooldown(Number(e.target.value))}
                />
              </div>
              <div className="field-group">
                <label>Enabled</label>
                <label className="row-actions" style={{ marginTop: "0.4rem" }}>
                  <input
                    type="checkbox"
                    checked={editEnabled}
                    onChange={(e) => setEditEnabled(e.target.checked)}
                  />
                  Terminal Active
                </label>
              </div>
            </div>
            <div className="row-actions" style={{ marginTop: "0.75rem" }}>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => void submitDeviceUpdate(editingDev)}
              >
                Save Terminal Configuration
              </button>
            </div>
          </div>
        )}
      </div>

      {/* Scoped 55" HDMI-2 Smart TV Kiosk Token Issuer (MASTER_ADMIN) */}
      {me.role === "MASTER_ADMIN" && (
        <div className="card">
          <div className="card-header">
            <div>
              <h3 className="card-title">
                55&quot; HDMI-2 Smart TV Kiosk Token Provisioner (WALL_KIOSK)
              </h3>
              <p className="topbar-subtitle">
                Issues least-privilege, gate-locked read-only display tokens with zero PII/admin access
              </p>
            </div>
          </div>
          <div className="form-grid">
            <div className="field-group">
              <label htmlFor="kiosk-prov-gate">Target Gate</label>
              <select
                id="kiosk-prov-gate"
                className="select mono"
                value={kioskGateId}
                onChange={(e) => setKioskGateId(e.target.value)}
              >
                {STATION_GATES.map((g) => (
                  <option key={g} value={g}>
                    {g}
                  </option>
                ))}
              </select>
            </div>
            <div className="field-group">
              <label htmlFor="kiosk-prov-label">Workstation Label</label>
              <input
                id="kiosk-prov-label"
                className="input"
                value={kioskLabel}
                onChange={(e) => setKioskLabel(e.target.value)}
              />
            </div>
            <div className="field-group">
              <label htmlFor="kiosk-prov-ttl">TTL (Days, 1–365)</label>
              <input
                id="kiosk-prov-ttl"
                type="number"
                className="input mono"
                min={1}
                max={365}
                value={kioskTtlDays}
                onChange={(e) => setKioskTtlDays(Number(e.target.value))}
              />
            </div>
            <div style={{ display: "flex", alignItems: "flex-end" }}>
              <button
                type="button"
                className="btn btn-primary"
                onClick={() => setPendingAction({ kind: "MINT_KIOSK" })}
              >
                Mint Scoped Kiosk Display Token
              </button>
            </div>
          </div>
          {mintedKiosk && (
            <div className="alert-banner alert-info" style={{ marginTop: "0.75rem" }}>
              <div style={{ wordBreak: "break-all" }} className="mono">
                /wall/{mintedKiosk.gate_id}?kiosk_token={mintedKiosk.kiosk_token}
              </div>
              <div className="row-actions" style={{ marginTop: "0.5rem" }}>
                <button
                  type="button"
                  className="btn btn-success btn-sm"
                  onClick={() =>
                    onOpenWall(mintedKiosk.gate_id, mintedKiosk.kiosk_token)
                  }
                >
                  Open {mintedKiosk.gate_id} Kiosk Display
                </button>
              </div>
            </div>
          )}
        </div>
      )}

      <BiometricApproverModal
        isOpen={pendingAction !== null}
        actionLabel={
          pendingAction?.kind === "MINT_KIOSK"
            ? `Mint WALL_KIOSK Display Token (${kioskGateId})`
            : pendingAction?.kind === "RESYNC_DEVICE"
              ? `Full Resync Spare FRT (${pendingAction.serial})`
              : `Update Terminal Mode (${pendingAction?.serial ?? ""})`
        }
        expectedAction={
          pendingAction?.kind === "MINT_KIOSK"
            ? "POLICY_GOVERNANCE_MUTATION"
            : "DEVICE_MODE_CHANGE"
        }
        operatorRole={me.role}
        token={token}
        onConfirm={handleConfirmBiometric}
        onCancel={() => setPendingAction(null)}
      />
    </div>
  );
}
