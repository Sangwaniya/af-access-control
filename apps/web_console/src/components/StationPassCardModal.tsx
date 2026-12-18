import { useEffect, useRef, useState } from "react";
import QRCode from "qrcode";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { SegmentedControl, SegmentedControlItem } from "@astryxdesign/core/SegmentedControl";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  fetchAuthorizedImageDataUrl,
  listPassCardTemplates,
} from "../api/client";
import type {
  IdentityDetailResponse,
  PassCardTemplateResponse,
  QrStickySlipResponse,
} from "../api/types";
import {
  humanCategoryLabel,
  humanGateLabel,
  humanResidencyLabel,
} from "../utils/humanLabels";
import {
  combineDataUrlsToA4PngBase64,
  identityToPassRenderData,
  renderPassCardCanvas,
  renderStationSlipToPngBase64,
} from "../utils/passCardRenderer";
import { DirectPrintActions } from "./DirectPrintActions";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { QrCodeIcon } from "./Icons";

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
  const [photoDataUrl, setPhotoDataUrl] = useState<string | null>(null);
  const [viewMode, setViewMode] = useState<"STANDARD" | "STUDIO">("STANDARD");
  const [templates, setTemplates] = useState<PassCardTemplateResponse[]>([]);
  const [selectedTplKey, setSelectedTplKey] = useState<string>("");
  const frontCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const backCanvasRef = useRef<HTMLCanvasElement | null>(null);
  const [loadingSlip, setLoadingSlip] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  useEffect(() => {
    setQrSlip(initialQrSlip);
    setPhotoDataUrl(null);
    setErrorMsg(null);
  }, [initialQrSlip, identity?.id, isOpen]);

  useEffect(() => {
    if (!isOpen || !identity) return;
    let active = true;
    void fetchAuthorizedImageDataUrl(
      `/api/v1/biometrics/identities/${identity.id}/photo`,
      token
    ).then((url) => {
      if (active && url) setPhotoDataUrl(url);
    });
    void listPassCardTemplates(false, token)
      .then((rows) => {
        if (!active || !Array.isArray(rows)) return;
        setTemplates(rows);
        const match =
          rows.find((t) => t.target_category === identity.category) ??
          rows.find((t) => t.template_key === "STATION_PERSONNEL_DEFAULT") ??
          rows[0];
        if (match) setSelectedTplKey(match.template_key);
      })
      .catch(() => {
        // Ignore if templates endpoint not mounted
      });
    return () => {
      active = false;
    };
  }, [isOpen, identity, token]);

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
  const activeTemplate =
    templates.find((t) => t.template_key === selectedTplKey) ?? templates[0] ?? null;

  useEffect(() => {
    if (!isOpen || !identity || viewMode !== "STUDIO" || !activeTemplate) return;
    const renderData = identityToPassRenderData(identity);
    if (frontCanvasRef.current) {
      void renderPassCardCanvas(frontCanvasRef.current, {
        layout: activeTemplate.layout_config,
        side: "FRONT",
        data: renderData,
        photoDataUrl,
        qrDataUrl,
      });
    }
    if (backCanvasRef.current) {
      void renderPassCardCanvas(backCanvasRef.current, {
        layout: activeTemplate.layout_config,
        side: "BACK",
        data: renderData,
        photoDataUrl,
        qrDataUrl,
      });
    }
  }, [isOpen, identity, viewMode, activeTemplate, photoDataUrl, qrDataUrl]);

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) onClose();
      }}
      aria-label="Station Access Pass Template & QR Sticker"
      width={720}
    >
      <Layout
        header={
          <DialogHeader
            hasDivider
            title={`Station Access Pass · ${identity.display_pass_code}`}
            subtitle="Printable Station Pass (Front/Back Studio Templates & Offline QR Sticky-Slip)."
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

            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <SegmentedControl
                label="Pass Card Layout View"
                size="sm"
                value={viewMode}
                onChange={(v) => setViewMode(v as "STANDARD" | "STUDIO")}
              >
                <SegmentedControlItem
                  value="STANDARD"
                  label="Station Standard Slip"
                />
                <SegmentedControlItem
                  value="STUDIO"
                  label="Front/Back Studio Card"
                />
              </SegmentedControl>
              {viewMode === "STUDIO" && templates.length > 0 && (
                <Selector
                  label="Pass Card Template"
                  size="sm"
                  value={selectedTplKey || undefined}
                  onChange={(v) => v && setSelectedTplKey(v)}
                  options={templates.map((t) => ({
                    value: t.template_key,
                    label: t.title,
                  }))}
                />
              )}
            </HStack>

            {identity.device_pin === null && (
              <Banner
                status="info"
                collapsible={false}
                title="Administrative / Anchor ID Summary QR"
                description="This record has no hardware FRT gate PIN (Org Anchor or Dormant Student), so the QR encodes read-only registry identification."
              />
            )}

            {viewMode === "STUDIO" && activeTemplate ? (
              <div className="afs-printable-pass-root">
                <Grid columns={{ minWidth: 280, max: 2 }} gap={3}>
                  <Card padding={2}>
                    <VStack gap={1.5}>
                      <Text size="sm" weight="semibold">
                        Front Card ({activeTemplate.layout_config.card_width_mm} ×{" "}
                        {activeTemplate.layout_config.card_height_mm} mm)
                      </Text>
                      <canvas
                        ref={frontCanvasRef}
                        style={{ width: "100%", height: "auto", borderRadius: 6 }}
                      />
                    </VStack>
                  </Card>
                  <Card padding={2}>
                    <VStack gap={1.5}>
                      <Text size="sm" weight="semibold">
                        Back Card (Gates, Terms &amp; QR)
                      </Text>
                      <canvas
                        ref={backCanvasRef}
                        style={{ width: "100%", height: "auto", borderRadius: 6 }}
                      />
                    </VStack>
                  </Card>
                </Grid>
              </div>
            ) : (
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
                      {photoDataUrl && (
                        <img
                          src={photoDataUrl}
                          alt={`Pass Holder Photo for ${identity.display_pass_code}`}
                          style={{
                            width: 96,
                            height: 112,
                            objectFit: "cover",
                            borderRadius: 6,
                            marginBottom: 8,
                            border: "1px solid var(--color-border-subtle)",
                          }}
                        />
                      )}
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
                        <MetadataListItem label="Pass Number">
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
                          {humanResidencyLabel(identity.residency_type)}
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
                          <MetadataListItem
                            label={
                              identity.category === "DOMESTIC_SERVANT"
                                ? "Employed By"
                                : "Sponsor / Firm Link"
                            }
                          >
                            {sponsorText}
                          </MetadataListItem>
                        )}
                        {identity.work_type && (
                          <MetadataListItem label="Occupation / Trade">
                            {identity.work_type}
                            {identity.work_place ? ` · ${identity.work_place}` : ""}
                          </MetadataListItem>
                        )}
                        {identity.date_of_birth && (
                          <MetadataListItem label="Date of Birth">
                            {identity.date_of_birth}
                          </MetadataListItem>
                        )}
                        {(identity.height_cm || identity.eye_color || identity.hair_color) && (
                          <MetadataListItem label="Physical Profile">
                            {[
                              identity.height_cm ? `${identity.height_cm} cm` : null,
                              identity.eye_color ? `Eyes: ${identity.eye_color}` : null,
                              identity.hair_color ? `Hair: ${identity.hair_color}` : null,
                            ]
                              .filter(Boolean)
                              .join(" · ")}
                          </MetadataListItem>
                        )}
                        {identity.visible_identification_mark && (
                          <MetadataListItem label="Identification Mark">
                            {identity.visible_identification_mark}
                          </MetadataListItem>
                        )}
                        {identity.pv_reference_no && (
                          <MetadataListItem label="PV Reference">
                            {identity.pv_reference_no}
                            {identity.pv_reference_date
                              ? ` (${identity.pv_reference_date})`
                              : ""}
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
            )}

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
            <HStack hAlign="between" width="100%" vAlign="center" wrap="wrap" gap={2}>
              <Button variant="ghost" label="Close" onClick={onClose} />
              <DirectPrintActions
                token={token}
                jobTitle={`Pass-${identity.display_pass_code}`}
                browserPrintLabel="Print Pass / QR Sticker"
                renderPngBase64={async () => {
                  if (viewMode === "STUDIO" && frontCanvasRef.current && backCanvasRef.current) {
                    return await combineDataUrlsToA4PngBase64([
                      frontCanvasRef.current.toDataURL("image/png"),
                      backCanvasRef.current.toDataURL("image/png"),
                    ]);
                  }
                  return await renderStationSlipToPngBase64({
                    identity,
                    qrSlip,
                    photoDataUrl,
                    qrDataUrl,
                  });
                }}
              />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}
