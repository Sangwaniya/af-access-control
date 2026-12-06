import { useCallback, useEffect, useMemo, useState } from "react";
import { ApiError, apiRequest } from "../api/client";
import type {
  ApproverStampRecord,
  ApproverTicketResponse,
  DeskLatestApproverTicketResponse,
  DeviceResponse,
  SystemRole,
  VerificationMethod,
} from "../api/types";

interface BiometricApproverModalProps {
  isOpen: boolean;
  actionLabel: string;
  expectedAction?: string;
  operatorRole?: SystemRole;
  token?: string | null;
  onConfirm: (
    ticket: string,
    stamp: ApproverStampRecord | null
  ) => Promise<void> | void;
  onCancel: () => void;
}

const DEFAULT_DESK_SERIAL = "ESSL-SULUR-001";

export function BiometricApproverModal({
  isOpen,
  actionLabel,
  expectedAction = "PASS_APPROVAL",
  operatorRole,
  token,
  onConfirm,
  onCancel,
}: BiometricApproverModalProps) {
  const [desks, setDesks] = useState<DeviceResponse[]>([]);
  const [selectedSerial, setSelectedSerial] = useState<string>(DEFAULT_DESK_SERIAL);
  const [detectedTicket, setDetectedTicket] = useState<string>("");
  const [detectedStamp, setDetectedStamp] = useState<ApproverStampRecord | null>(
    null
  );
  const [countdownSec, setCountdownSec] = useState<number>(0);
  const [verifyMethod, setVerifyMethod] = useState<VerificationMethod>("FACE");
  const [manualTicket, setManualTicket] = useState<string>("");
  const [pollingStatus, setPollingStatus] = useState<string>(
    "Waiting for live Face/Fingerprint scan at Pass Gate FRT..."
  );
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const canMintDirect =
    operatorRole === "MASTER_ADMIN" || operatorRole === "PASS_AUTHORIZER";
  const canPollDesk =
    operatorRole === undefined ||
    operatorRole === "MASTER_ADMIN" ||
    operatorRole === "PASS_AUTHORIZER" ||
    operatorRole === "DATA_FEEDER";

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    setDetectedTicket("");
    setDetectedStamp(null);
    setCountdownSec(0);
    setManualTicket("");
    setErrorMsg(null);
    setPollingStatus("Waiting for live Face/Fingerprint scan at Pass Gate FRT...");

    let cancelled = false;
    void (async () => {
      try {
        const devices = await apiRequest<DeviceResponse[]>("/api/v1/devices", {
          token,
        });
        if (cancelled) {
          return;
        }
        const approverDesks = devices.filter(
          (d) =>
            d.is_enabled &&
            (d.operational_mode === "PASS_GATE_ENROLL_IN" ||
              d.operational_mode === "ENROLLMENT_DESK")
        );
        setDesks(approverDesks);
        if (approverDesks.length > 0 && approverDesks[0]) {
          setSelectedSerial(approverDesks[0].serial_number);
        }
      } catch {
        // Fallback silently to DEFAULT_DESK_SERIAL when device listing is unavailable
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [isOpen, token]);

  const pollDeskTicket = useCallback(async () => {
    if (!isOpen || !selectedSerial || !canPollDesk) {
      return;
    }
    try {
      const resp = await apiRequest<DeskLatestApproverTicketResponse>(
        `/api/v1/adms/desks/${encodeURIComponent(selectedSerial)}/latest-approver-ticket`,
        { token }
      );
      if (resp.available && resp.ticket && resp.approver_stamp) {
        setDetectedTicket(resp.ticket);
        setDetectedStamp(resp.approver_stamp);
        setCountdownSec(resp.expires_in_sec);
        setPollingStatus("Live biometric Approver Stamp captured");
      }
    } catch (err) {
      if (err instanceof ApiError && err.status !== 404) {
        setPollingStatus(`Desk poll notice: ${err.detail}`);
      }
    }
  }, [canPollDesk, isOpen, selectedSerial, token]);

  useEffect(() => {
    if (!isOpen || !canPollDesk) {
      return;
    }
    void pollDeskTicket();
    const timer = window.setInterval(() => {
      void pollDeskTicket();
    }, 1500);
    return () => {
      window.clearInterval(timer);
    };
  }, [canPollDesk, isOpen, pollDeskTicket]);

  useEffect(() => {
    if (!isOpen || countdownSec <= 0) {
      return;
    }
    const tick = window.setInterval(() => {
      setCountdownSec((prev) => (prev > 0 ? prev - 1 : 0));
    }, 1000);
    return () => {
      window.clearInterval(tick);
    };
  }, [countdownSec, isOpen]);

  const activeTicket = useMemo(() => {
    if (manualTicket.trim()) {
      return manualTicket.trim();
    }
    return detectedTicket;
  }, [detectedTicket, manualTicket]);

  async function handleMintDirect() {
    setErrorMsg(null);
    setSubmitting(true);
    try {
      const resp = await apiRequest<ApproverTicketResponse>(
        "/api/v1/auth/approver-tickets",
        {
          method: "POST",
          token,
          body: {
            device_serial: selectedSerial,
            verify_method: verifyMethod,
            action: expectedAction,
          },
        }
      );
      setDetectedTicket(resp.ticket);
      setDetectedStamp(resp.approver_stamp);
      setCountdownSec(resp.ttl_sec);
      setPollingStatus("Live biometric Approver Ticket minted");
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError
          ? err.detail
          : "Failed to mint biometric approver ticket"
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSubmit() {
    if (!activeTicket) {
      setErrorMsg("Scan a live Face/Fingerprint at the desk FRT or enter a valid ticket.");
      return;
    }
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onConfirm(activeTicket, detectedStamp);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError
          ? err.detail
          : err instanceof Error
            ? err.message
            : "Privileged action failed"
      );
    } finally {
      setSubmitting(false);
    }
  }

  if (!isOpen) {
    return null;
  }

  return (
    <div
      className="modal-backdrop"
      role="dialog"
      aria-modal="true"
      aria-labelledby="bio-approver-modal-title"
    >
      <div className="modal-panel">
        <div className="card-header" style={{ marginBottom: 0 }}>
          <div>
            <h3 id="bio-approver-modal-title" className="card-title">
              Maker-Checker Biometric Approver Lock
            </h3>
            <p className="topbar-subtitle">
              Action: <strong>{actionLabel}</strong> ({expectedAction})
            </p>
          </div>
          <span className="badge badge-sky">60s Single-Use Stamp</span>
        </div>

        <div className="form-grid">
          <div className="field-group">
            <label htmlFor="approver-desk-select">Pass Gate / Enrollment Desk FRT</label>
            <select
              id="approver-desk-select"
              className="select"
              value={selectedSerial}
              onChange={(e) => setSelectedSerial(e.target.value)}
            >
              {desks.length > 0 ? (
                desks.map((desk) => (
                  <option key={desk.serial_number} value={desk.serial_number}>
                    {desk.display_name} ({desk.serial_number})
                  </option>
                ))
              ) : (
                <option value={DEFAULT_DESK_SERIAL}>
                  Pass Gate Counter 1 ({DEFAULT_DESK_SERIAL})
                </option>
              )}
            </select>
          </div>

          <div className="field-group">
            <label htmlFor="approver-method-select">Biometric Modality</label>
            <select
              id="approver-method-select"
              className="select"
              value={verifyMethod}
              onChange={(e) =>
                setVerifyMethod(e.target.value as VerificationMethod)
              }
            >
              <option value="FACE">FACE (Visible Light)</option>
              <option value="FINGERPRINT">FINGERPRINT</option>
            </select>
          </div>
        </div>

        {detectedStamp ? (
          <div className="alert-banner alert-success">
            <div>
              Approved by:{" "}
              <strong>
                {detectedStamp.approver_rank} {detectedStamp.approver_full_name}
              </strong>{" "}
              <span className="mono">({detectedStamp.approver_service_no})</span>
            </div>
            <div className="row-actions" style={{ marginTop: "0.4rem" }}>
              <span className="badge badge-green">{detectedStamp.verify_method}</span>
              <span className="badge badge-neutral">
                {detectedStamp.device_display_name}
              </span>
              <span className="badge badge-yellow mono">
                Expires in {countdownSec}s
              </span>
            </div>
          </div>
        ) : (
          <div className="alert-banner alert-info">{pollingStatus}</div>
        )}

        <div className="field-group">
          <label htmlFor="manual-approver-ticket-input">
            Approver Ticket Override (Optional / Air-Gapped Entry)
          </label>
          <input
            id="manual-approver-ticket-input"
            className="input mono"
            type="text"
            value={manualTicket}
            onChange={(e) => setManualTicket(e.target.value)}
            placeholder="apv1..."
          />
        </div>

        {errorMsg && <div className="alert-banner alert-error">{errorMsg}</div>}

        <div className="row-actions" style={{ justifyContent: "space-between" }}>
          <div className="row-actions">
            {canPollDesk && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => void pollDeskTicket()}
                disabled={submitting}
              >
                Poll Desk FRT
              </button>
            )}
            {canMintDirect && (
              <button
                type="button"
                className="btn btn-secondary btn-sm"
                onClick={() => void handleMintDirect()}
                disabled={submitting}
              >
                Mint Live Approver Stamp
              </button>
            )}
          </div>

          <div className="row-actions">
            <button
              type="button"
              className="btn btn-secondary"
              onClick={onCancel}
              disabled={submitting}
            >
              Cancel
            </button>
            <button
              type="button"
              className="btn btn-primary"
              onClick={() => void handleSubmit()}
              disabled={submitting || !activeTicket}
            >
              {submitting ? "Executing..." : "Confirm & Execute"}
            </button>
          </div>
        </div>
      </div>
    </div>
  );
}
