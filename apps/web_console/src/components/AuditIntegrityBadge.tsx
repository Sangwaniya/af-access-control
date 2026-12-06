import { useState } from "react";
import { ApiError, apiRequest } from "../api/client";
import type { AuditChainVerifyResponse } from "../api/types";

interface AuditIntegrityBadgeProps {
  token?: string | null;
  canVerify?: boolean;
}

export function AuditIntegrityBadge({
  token,
  canVerify = true,
}: AuditIntegrityBadgeProps) {
  const [status, setStatus] = useState<AuditChainVerifyResponse | null>(null);
  const [loading, setLoading] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  async function handleVerify() {
    if (!canVerify || loading) {
      return;
    }
    setLoading(true);
    setErrorMsg(null);
    try {
      const result = await apiRequest<AuditChainVerifyResponse>(
        "/api/v1/audit/verify-chain",
        { token }
      );
      setStatus(result);
    } catch (err) {
      if (err instanceof ApiError) {
        setErrorMsg(err.detail);
      } else {
        setErrorMsg("Unable to verify audit ledger");
      }
    } finally {
      setLoading(false);
    }
  }

  if (!canVerify) {
    return (
      <span className="badge badge-neutral" title="Restricted to Command/Authorizer/Admin">
        SHA-256 Ledger: Restricted
      </span>
    );
  }

  let badgeClass = "badge badge-sky";
  let label = "Verify SHA-256 Audit Chain";
  if (status) {
    if (status.valid) {
      badgeClass = "badge badge-green";
      label = `Chain Valid (${status.checked_count} entries)`;
    } else {
      badgeClass = "badge badge-red";
      label = `Chain Broken at Seq #${status.corrupted_seq_no ?? "?"}`;
    }
  }

  return (
    <div className="row-actions">
      <button
        type="button"
        className="btn btn-secondary btn-sm"
        onClick={() => void handleVerify()}
        disabled={loading}
      >
        {loading ? "Verifying SHA-256..." : label}
      </button>
      {status && (
        <span className={badgeClass}>
          {status.valid ? "SHA-256 INTACT" : "TAMPER ALERT"}
        </span>
      )}
      {errorMsg && <span className="badge badge-red">{errorMsg}</span>}
    </div>
  );
}
