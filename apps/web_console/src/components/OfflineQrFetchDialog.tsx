import { useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import {
  apiRequest,
  edgeHardwareRequest,
  fetchEdgeHardwareCapabilities,
} from "../api/client";
import type {
  LocalQrDecodeResponse,
  ParsedOfflineVisitorDemographics,
} from "../api/types";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { QrCodeIcon } from "./Icons";

export interface FetchedCardOrQrDetails {
  fullName: string;
  permanentAddress: string | null;
  yearOfBirth: number | null;
  gender: string | null;
  redactionMarker: string;
}

interface OfflineQrFetchDialogProps {
  isOpen: boolean;
  onClose: () => void;
  token: string;
  onApplyDetails: (details: FetchedCardOrQrDetails) => void;
}

export function OfflineQrFetchDialog({
  isOpen,
  onClose,
  token,
  onApplyDetails,
}: OfflineQrFetchDialogProps) {
  const [rawPayload, setRawPayload] = useState("");
  const [busy, setBusy] = useState(false);
  const [parsed, setParsed] = useState<ParsedOfflineVisitorDemographics | null>(
    null
  );
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  async function handleDecodeQr() {
    const clean = rawPayload.trim();
    if (!clean) {
      setErrorMsg("Scan or paste the Card / Offline QR payload first.");
      return;
    }
    setBusy(true);
    setErrorMsg(null);
    try {
      const edgeHw = await fetchEdgeHardwareCapabilities(token);
      if (edgeHw?.capabilities.qr_reader_enabled) {
        const localResp = await edgeHardwareRequest<LocalQrDecodeResponse>(
          edgeHw.baseUrl,
          "/api/v1/edge/hardware/qr/decode",
          {
            method: "POST",
            token,
            body: { raw_qr_payload: clean, strict_mode: false },
          }
        );
        if (localResp.demographics) {
          setParsed(localResp.demographics);
          return;
        }
      }
      const resp = await apiRequest<ParsedOfflineVisitorDemographics>(
        "/api/v1/visitors/parse-offline-qr",
        {
          method: "POST",
          token,
          body: { raw_qr_payload: clean },
        }
      );
      setParsed(resp);
    } catch (err) {
      setParsed(null);
      setErrorMsg(
        formatOperatorError(
          err,
          "Could not decode Card/QR payload. Supported formats: Aadhaar Secure QR, UIDAI XML/JSON QR."
        )
      );
    } finally {
      setBusy(false);
    }
  }

  function handleApplyAndClose() {
    if (!parsed) return;
    onApplyDetails({
      fullName: parsed.full_name,
      permanentAddress: parsed.locality_city_state,
      yearOfBirth: parsed.year_of_birth,
      gender: parsed.gender,
      redactionMarker: parsed.id_redaction_marker,
    });
    setRawPayload("");
    setParsed(null);
    setErrorMsg(null);
    onClose();
  }

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) {
          setErrorMsg(null);
          onClose();
        }
      }}
      aria-label="Fetch Details from Card or QR"
      width={560}
    >
      <Layout>
        <DialogHeader
          hasDivider
          title="Fetch Details from Card / QR"
          subtitle="RAM-only offline QR parser (DPDP-23: national ID digits stripped automatically)"
          onOpenChange={(open) => {
            if (!open) onClose();
          }}
        />
        <LayoutContent>
          <VStack gap={3}>
            <Banner
              status="info"
              collapsible={false}
              title="Air-Gapped Card / QR Reader Ready"
              description="Focus the input below and scan with USB QR/Smartcard reader (or paste XML/JSON/Secure QR data) to auto-fill Full Legal Name and Permanent Address."
            />

            <FeedbackBanner
              errorMsg={errorMsg}
              onDismissError={() => setErrorMsg(null)}
            />

            <TextInput
              label="Card / Offline QR Payload"
              isRequired
              value={rawPayload}
              onChange={setRawPayload}
              onEnter={() => void handleDecodeQr()}
              placeholder="Scan Aadhaar Secure QR / UIDAI XML / JSON payload here..."
              hasClear
            />

            <HStack hAlign="end">
              <Button
                variant="secondary"
                icon={<QrCodeIcon width={14} height={14} />}
                label={busy ? "Reading QR..." : "Read Card / Decode QR"}
                isLoading={busy}
                isDisabled={busy || !rawPayload.trim()}
                onClick={() => void handleDecodeQr()}
              />
            </HStack>

            {parsed && (
              <Card padding={3} variant="blue">
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <Text weight="semibold">Extracted Offline Demographics</Text>
                    <Badge variant="green" label={parsed.id_redaction_marker} />
                  </HStack>
                  <MetadataList columns={2}>
                    <MetadataListItem label="Full Legal Name">
                      {parsed.full_name}
                    </MetadataListItem>
                    <MetadataListItem label="Permanent Address / Locality">
                      {parsed.locality_city_state ?? "Not present in QR"}
                    </MetadataListItem>
                    {parsed.year_of_birth && (
                      <MetadataListItem label="Year of Birth">
                        {String(parsed.year_of_birth)}
                      </MetadataListItem>
                    )}
                    {parsed.gender && (
                      <MetadataListItem label="Gender">
                        {parsed.gender}
                      </MetadataListItem>
                    )}
                  </MetadataList>
                </VStack>
              </Card>
            )}
          </VStack>
        </LayoutContent>
        <LayoutFooter hasDivider>
          <HStack hAlign="between">
            <Button variant="ghost" label="Cancel" onClick={onClose} />
            <Button
              variant="primary"
              label="Apply to Pass Form"
              isDisabled={!parsed}
              onClick={handleApplyAndClose}
            />
          </HStack>
        </LayoutFooter>
      </Layout>
    </Dialog>
  );
}
