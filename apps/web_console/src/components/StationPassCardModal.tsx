import { useEffect, useState } from "react";
import QRCode from "qrcode";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import type { IdentityDetailResponse, QrStickySlipResponse } from "../api/types";
import {
  humanCategoryLabel,
  humanGateLabel,
  RESIDENCY_LABELS,
} from "../utils/humanLabels";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { PrinterIcon, QrCodeIcon } from "./Icons";

interface StationPassCardModalProps {
  isOpen: boolean;
  onClose: () => void;
  token: string;
  identity: IdentityDetailResponse | null;
  initialQrSlip?: QrStickySlipResponse | null;
}

export function StationPassCardModal({
  isOpen,
  onClose,
  token,
  identity,
  initialQrSlip = null,
}: StationPassCardModalProps) {
  const [qrSlip, setQrSlip] = useState<QrStickySlipResponse | null>(
    initialQrSlip
  );
  const [qrDataUrl, setQrDataUrl] = useState<string | null>(null);
  const [loadingSlip, setLoadingSlip] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    setQrSlip(initialQrSlip);
    setErrorMsg(null);
  }, [initialQrSlip, identity?.id, isOpen]);

  useEffect(() => {
    if (!isOpen || !identity) {
      return;
    }
    if (initialQrSlip || identity.device_pin === null) {
      return;
    }
    let cancelled = false;
    setLoadingSlip(true);
    setErrorMsg(null);
    void (async () => {
      try {
        const slip = await apiRequest<QrStickySlipResponse>(
          `/api/v1/lifecycle/identities/${identity.id}/qr-slip`,
          { token }
        );
        if (!cancelled) {
          setQrSlip(slip);
        }
      } catch (err) {
        if (!cancelled) {
          setErrorMsg(
            formatOperatorError(err, "Unable to issue QR sticky-slip token")
          );
        }
      } finally {
        if (!cancelled) {
          setLoadingSlip(false);
        }
      }
    })();
    return () => {
      cancelled = true;
    };
  }, [isOpen, identity, initialQrSlip, token]);

  useEffect(() => {
    if (!isOpen || !identity) {
      setQrDataUrl(null);
      return;
    }
    const payloadString =
      qrSlip?.qr_token ??
      JSON.stringify({
        station: "AFS-SULUR-43WG",
        pass_code: identity.display_pass_code,
        name: identity.full_name,
        valid_until: identity.valid_until,
      });

    let cancelled = false;
    void QRCode.toString(payloadString, {
      type: "svg",
      width: 176,
      margin: 1,
      errorCorrectionLevel: "M",
    })
      .then((svgMarkup: string) => {
        if (!cancelled) {
          setQrDataUrl(
            `data:image/svg+xml;charset=utf-8,${encodeURIComponent(svgMarkup)}`
          );
        }
      })
      .catch((err: unknown) => {
        if (!cancelled) {
          setErrorMsg(
            err instanceof Error
              ? err.message
              : "Could not render offline QR image"
          );
        }
      });
    return () => {
      cancelled = true;
    };
  }, [isOpen, identity, qrSlip]);

  if (!identity) {
    return null;
  }

  const permittedGateList = identity.gate_permissions
    .filter((item) => item.is_allowed)
    .map(
      (item) =>
        `${humanGateLabel(item.gate_id)}${item.window_code ? ` (${item.window_code})` : ""}`
    );

  const approverLabel = `${identity.approval_lineage.created_approval.approver_rank} ${identity.approval_lineage.created_approval.approver_full_name}`;
  const sponsorText = identity.approval_lineage.sponsor_full_name
    ? `${identity.approval_lineage.sponsor_full_name} (${identity.approval_lineage.sponsor_service_no ?? "Linked"})`
    : null;

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      aria-label="Station Access Pass Template & QR Sticker"
      width={680}
    >
      <Layout
        header={
          <DialogHeader
            hasDivider
            title={`Station Access Pass · ${identity.display_pass_code}`}
            subtitle="Printable temporary Station Pass template with offline-scannable QR Sticky-Slip (customizable per HQ template later)."
            onOpenChange={(open) => {
              if (!open) onClose();
            }}
          />
        }
        content={<LayoutContent>
          <VStack gap={3}>
            <FeedbackBanner
              errorMsg={errorMsg}
              onDismissError={() => setErrorMsg(null)}
            />

            {identity.device_pin === null && (
              <Banner
                status="info"
                collapsible={false}
                title="Administrative / Anchor ID Summary QR"
                description="This record has no hardware FRT gate PIN (Org Anchor or Dormant Student), so the QR encodes read-only registry identification."
              />
            )}

            <div className="afs-printable-pass-root">
              <div
                className="afs-printable-pass-card"
                data-testid="station-pass-card-preview"
              >
                <div className="afs-printable-pass-header">
                  <div>
                    <div className="afs-printable-pass-title">
                      AIR FORCE STATION SULUR (43 WING)
                    </div>
                    <div className="afs-printable-pass-subtitle">
                      STATION SECURITY ACCESS PASS &amp; QR STICKY-SLIP
                    </div>
                  </div>
                  <Badge
                    variant={identity.status === "ACTIVE" ? "green" : "yellow"}
                    label={`${identity.status} · ${identity.display_pass_code}`}
                  />
                </div>

                <div className="afs-printable-pass-body">
                  <div className="afs-printable-qr-box">
                    {qrDataUrl ? (
                      <img
                        src={qrDataUrl}
                        alt={`QR Sticker for ${identity.display_pass_code}`}
                        className="afs-printable-qr-img"
                      />
                    ) : (
                      <div className="afs-printable-qr-placeholder">
                        <QrCodeIcon width={48} height={48} />
                        <Text size="sm">
                          {loadingSlip ? "Generating QR..." : "Preparing QR..."}
                        </Text>
                      </div>
                    )}
                    <div className="afs-printable-pin-caption">
                      {identity.device_pin !== null
                        ? `FRT PIN: ${identity.device_pin} · Slip v${qrSlip?.qr_slip_version ?? 1}`
                        : "NO GATE PIN"}
                    </div>
                  </div>

                  <div className="afs-printable-fields">
                    <div className="afs-printable-holder-name">
                      {identity.rank_or_title ? `${identity.rank_or_title} ` : ""}
                      {identity.full_name}
                    </div>
                    <MetadataList columns={2}>
                      <MetadataListItem label="Category">
                        {humanCategoryLabel(identity.category)}
                      </MetadataListItem>
                      <MetadataListItem label="Pass Code">
                        {identity.display_pass_code}
                      </MetadataListItem>
                      {identity.unit_or_org && (
                        <MetadataListItem label="Unit / Firm">
                          {identity.unit_or_org}
                        </MetadataListItem>
                      )}
                      {identity.service_or_emp_no && (
                        <MetadataListItem label="Service / Ref No">
                          {identity.service_or_emp_no}
                        </MetadataListItem>
                      )}
                      <MetadataListItem label="Residency">
                        {RESIDENCY_LABELS[identity.residency_type]}
                        {identity.quarter_or_address
                          ? ` · ${identity.quarter_or_address}`
                          : ""}
                      </MetadataListItem>
                      <MetadataListItem label="Validity Window (24H)">
                        {identity.valid_from}{" "}
                        {(identity.valid_from_time ?? "00:00").slice(0, 5)} →{" "}
                        {identity.valid_until}{" "}
                        {(identity.valid_until_time ?? "23:59").slice(0, 5)} IST
                      </MetadataListItem>
                      {sponsorText && (
                        <MetadataListItem label="Sponsor / Firm Link">
                          {sponsorText}
                        </MetadataListItem>
                      )}
                      <MetadataListItem label="Permitted Gates">
                        {permittedGateList.length > 0
                          ? permittedGateList.join(", ")
                          : "No physical gate access"}
                      </MetadataListItem>
                    </MetadataList>
                  </div>
                </div>

                <div className="afs-printable-pass-footer">
                  <span>
                    Authorized By: {approverLabel} (
                    {identity.approval_lineage.created_approval.approved_at.slice(
                      0,
                      10
                    )}
                    )
                  </span>
                  <span>DPDP-23 Compliant · Surrender at Pass Section on Expiry</span>
                </div>
              </div>
            </div>

            {qrSlip && (
              <Card padding={2} variant="gray">
                <VStack gap={1}>
                  <Text size="sm" weight="semibold">
                    Signed Offline Sticky-Slip Token (v{qrSlip.qr_slip_version})
                  </Text>
                  <Text size="sm" color="secondary">
                    {qrSlip.qr_token}
                  </Text>
                </VStack>
              </Card>
            )}
          </VStack>
        </LayoutContent>}
        footer={
          <LayoutFooter hasDivider>
            <HStack hAlign="between" width="100%">
              <Button variant="ghost" label="Close" onClick={onClose} />
              <Button
                variant="primary"
                icon={<PrinterIcon width={14} height={14} />}
                label="Print Pass / QR Sticker"
                onClick={() => window.print()}
              />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}
