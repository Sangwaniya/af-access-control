import { useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { HStack } from "@astryxdesign/core/HStack";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { ApiError, apiRequest } from "../api/client";
import type { AuditChainVerifyResponse } from "../api/types";
import { ShieldIcon } from "./Icons";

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
      <Badge
        variant="neutral"
        label="SHA-256 Ledger: Restricted"
        icon={<ShieldIcon width={14} height={14} />}
      />
    );
  }

  let buttonLabel = "Verify SHA-256 Audit Chain";
  if (loading) {
    buttonLabel = "Verifying SHA-256...";
  } else if (status) {
    buttonLabel = status.valid
      ? `Chain Valid (${status.checked_count} entries)`
      : `Chain Broken at Seq #${status.corrupted_seq_no ?? "?"}`;
  }

  return (
    <HStack gap={2} vAlign="center" wrap="wrap">
      <Button
        size="sm"
        variant="secondary"
        isLoading={loading}
        isDisabled={loading}
        label={buttonLabel}
        icon={<ShieldIcon width={14} height={14} />}
        onClick={() => void handleVerify()}
      />
      {status && (
        <HStack gap={1} vAlign="center">
          <StatusDot
            variant={status.valid ? "success" : "error"}
            label={status.valid ? "Audit chain intact" : "Tamper alert"}
          />
          <Badge
            variant={status.valid ? "green" : "red"}
            label={status.valid ? "SHA-256 INTACT" : "TAMPER ALERT"}
          />
        </HStack>
      )}
      {errorMsg && <Badge variant="red" label={errorMsg} />}
    </HStack>
  );
}
