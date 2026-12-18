import { useCallback, useEffect, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { FileInput } from "@astryxdesign/core/FileInput";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import {
  SegmentedControl,
  SegmentedControlItem,
} from "@astryxdesign/core/SegmentedControl";
import { Switch } from "@astryxdesign/core/Switch";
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
import {
  base64ToDataUrl,
  useEdgeScannerPrinter,
} from "../hooks/useEdgeScannerPrinter";
import {
  decodeQrFromCanvas,
  extractDemographicsFromOcrText,
  renderDataUrlToCanvas,
  renderFileToCanvas,
  runOfflineOcrOnCanvas,
} from "../utils/offlineCardScanner";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { CameraIcon, QrCodeIcon } from "./Icons";
import { type CaptureSourceMode, ScanSourceSelector } from "./ScanSourceSelector";

export type CardScanMode = "QR" | "OCR" | "BOTH";

export interface FetchedCardOrQrDetails {
  fullName: string;
  permanentAddress: string | null;
  yearOfBirth: number | null;
  gender: string | null;
  redactionMarker: string;
  rawQrPayload?: string | null;
  photoB64?: string | null;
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
  const [scanMode, setScanMode] = useState<CardScanMode>("BOTH");
  const [manualOpen, setManualOpen] = useState(false);
  const [rawPayload, setRawPayload] = useState("");
  const [uploadedFile, setUploadedFile] = useState<File | null>(null);
  const [busy, setBusy] = useState(false);
  const [cameraActive, setCameraActive] = useState(false);
  const [cameraNotice, setCameraNotice] = useState<string | null>(null);
  const [statusNote, setStatusNote] = useState<string | null>(null);
  const [lastRawQrPayload, setLastRawQrPayload] = useState<string | null>(null);
  const [parsed, setParsed] = useState<ParsedOfflineVisitorDemographics | null>(
    null
  );
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [sourceMode, setSourceMode] = useState<CaptureSourceMode>("CAMERA");
  const [selectedScannerId, setSelectedScannerId] = useState("");
  const [scanDpi, setScanDpi] = useState<150 | 200 | 300>(200);
  const [scannedPreviewUrl, setScannedPreviewUrl] = useState<string | null>(null);
  const userPickedSourceRef = useRef(false);

  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const {
    edgeConnected,
    scanners,
    hasReadyScanner,
    checkingHardware,
    scanningFromPrinter,
    refreshHardware,
    scanFromPrinter,
  } = useEdgeScannerPrinter(token, isOpen);

  useEffect(() => {
    if (scanners.length > 0 && !selectedScannerId) {
      setSelectedScannerId(scanners[0]?.device_id ?? "");
    }
  }, [scanners, selectedScannerId]);

  const stopCamera = useCallback(() => {
    if (streamRef.current) {
      streamRef.current.getTracks().forEach((track) => track.stop());
      streamRef.current = null;
    }
    if (videoRef.current) {
      videoRef.current.srcObject = null;
    }
    setCameraActive(false);
  }, []);

  const decodeQrPayloadText = useCallback(
    async (rawQrText: string) => {
      const clean = rawQrText.trim();
      if (!clean) {
        setErrorMsg("No QR payload text detected.");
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
            setLastRawQrPayload(clean);
            stopCamera();
            setStatusNote("QR decoded on workstation RAM. Review details and confirm.");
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
        setLastRawQrPayload(clean);
        stopCamera();
        setStatusNote("QR decoded in RAM (DPDP-23 redacted). Review details and confirm.");
      } catch (err) {
        setParsed(null);
        setLastRawQrPayload(null);
        setErrorMsg(
          formatOperatorError(
            err,
            "Could not decode QR payload. Supported formats: Aadhaar Secure QR, UIDAI XML/JSON."
          )
        );
      } finally {
        setBusy(false);
      }
    },
    [stopCamera, token]
  );

  const startCamera = useCallback(async () => {
    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices ||
      typeof navigator.mediaDevices.getUserMedia !== "function"
    ) {
      setCameraActive(false);
      setCameraNotice(
        "Live webcam requires HTTPS (or 127.0.0.1 workstation gateway). Upload a card photo or enable Manual USB Scanner below."
      );
      return;
    }
    setCameraNotice(null);
    setErrorMsg(null);
    try {
      stopCamera();
      const stream = await navigator.mediaDevices.getUserMedia({
        video: {
          facingMode: "environment",
          width: { ideal: 1280 },
          height: { ideal: 720 },
        },
        audio: false,
      });
      streamRef.current = stream;
      if (videoRef.current) {
        videoRef.current.srcObject = stream;
        await videoRef.current.play().catch(() => {});
      }
      setCameraActive(true);
    } catch {
      setCameraActive(false);
      setCameraNotice(
        "Camera permission unavailable or no camera attached. Upload a card photo or switch on USB Scanner input."
      );
    }
  }, [stopCamera]);

  useEffect(() => {
    if (!isOpen) {
      stopCamera();
      setScannedPreviewUrl(null);
      userPickedSourceRef.current = false;
      return;
    }
    if (sourceMode === "CAMERA") {
      void startCamera();
    } else {
      stopCamera();
    }
    return () => {
      stopCamera();
    };
  }, [isOpen, sourceMode, startCamera, stopCamera]);

  useEffect(() => {
    if (
      isOpen &&
      hasReadyScanner &&
      !userPickedSourceRef.current &&
      Boolean(cameraNotice)
    ) {
      setSourceMode("PRINTER");
      setCameraNotice(null);
    }
  }, [isOpen, hasReadyScanner, cameraNotice]);

  const scanCanvasByMode = useCallback(
    async (canvas: HTMLCanvasElement, allowNoHitError: boolean) => {
      if (scanMode === "QR" || scanMode === "BOTH") {
        const qrText = decodeQrFromCanvas(canvas);
        if (qrText) {
          await decodeQrPayloadText(qrText);
          return true;
        }
        if (scanMode === "QR") {
          if (allowNoHitError) {
            setErrorMsg(
              "No readable QR code found in this frame. Move the card QR closer or try OCR / Both."
            );
          }
          return false;
        }
      }

      if (scanMode === "OCR" || scanMode === "BOTH") {
        setBusy(true);
        setErrorMsg(null);
        try {
          setStatusNote("Running offline Tesseract OCR (air-gapped)...");
          const ocrText = await runOfflineOcrOnCanvas(canvas);
          const extracted = extractDemographicsFromOcrText(ocrText);
          setParsed(extracted);
          setLastRawQrPayload(null);
          stopCamera();
          setStatusNote(
            "OCR extracted & Aadhaar redacted in browser RAM. Review details and confirm."
          );
          return true;
        } catch (err) {
          if (allowNoHitError) {
            setErrorMsg(
              formatOperatorError(
                err,
                "OCR could not read text cleanly from that frame."
              )
            );
          }
          return false;
        } finally {
          setBusy(false);
        }
      }
      return false;
    },
    [decodeQrPayloadText, scanMode, stopCamera]
  );

  // Auto-scan webcam for QR when QR or BOTH mode is active and nothing is parsed yet
  useEffect(() => {
    if (!isOpen || !cameraActive || parsed || scanMode === "OCR") {
      return;
    }
    const timer = window.setInterval(() => {
      const video = videoRef.current;
      if (!video || video.readyState < 2 || busy) {
        return;
      }
      const w = video.videoWidth || 640;
      const h = video.videoHeight || 480;
      const canvas = document.createElement("canvas");
      canvas.width = w;
      canvas.height = h;
      const ctx = canvas.getContext("2d");
      if (!ctx) return;
      ctx.drawImage(video, 0, 0, w, h);
      const qrText = decodeQrFromCanvas(canvas);
      if (qrText) {
        void decodeQrPayloadText(qrText);
      }
    }, 450);
    return () => window.clearInterval(timer);
  }, [isOpen, cameraActive, parsed, scanMode, busy, decodeQrPayloadText]);

  async function handleCaptureWebcamFrame() {
    const video = videoRef.current;
    if (!video || video.readyState < 2) {
      setErrorMsg("Camera stream is not ready yet.");
      return;
    }
    const canvas = document.createElement("canvas");
    canvas.width = video.videoWidth || 1280;
    canvas.height = video.videoHeight || 720;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
    await scanCanvasByMode(canvas, true);
  }

  async function handleImageFileSelected(file: File | File[] | null) {
    const picked = Array.isArray(file) ? file[0] ?? null : file;
    setUploadedFile(picked);
    if (!picked) return;
    setBusy(true);
    setErrorMsg(null);
    setStatusNote(null);
    try {
      const canvas = await renderFileToCanvas(picked);
      await scanCanvasByMode(canvas, true);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Could not process uploaded card image."));
    } finally {
      setBusy(false);
    }
  }

  async function handlePrinterCardScan() {
    setBusy(true);
    setErrorMsg(null);
    setStatusNote("Scanning card on USB printer flatbed...");
    try {
      const scan = await scanFromPrinter({
        device_id: selectedScannerId || null,
        dpi: scanDpi,
        color_mode: "COLOR",
        output_format: "JPEG",
      });
      const dataUrl = base64ToDataUrl(scan.content_b64, scan.mime_type);
      setScannedPreviewUrl(dataUrl);
      const canvas = await renderDataUrlToCanvas(dataUrl);
      await scanCanvasByMode(canvas, true);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to scan card from USB printer."));
      setStatusNote(null);
    } finally {
      setBusy(false);
    }
  }

  function handleConfirmAndPaste() {
    if (!parsed) return;
    onApplyDetails({
      fullName: parsed.full_name,
      permanentAddress: parsed.locality_city_state,
      yearOfBirth: parsed.year_of_birth,
      gender: parsed.gender,
      redactionMarker: parsed.id_redaction_marker,
      rawQrPayload: lastRawQrPayload,
      photoB64: parsed.embedded_photo_b64 ?? null,
    });
    setRawPayload("");
    setUploadedFile(null);
    setLastRawQrPayload(null);
    setParsed(null);
    setStatusNote(null);
    setErrorMsg(null);
    stopCamera();
    onClose();
  }

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) {
          stopCamera();
          setErrorMsg(null);
          onClose();
        }
      }}
      aria-label="Scan Govt ID Card or QR with Camera or USB Scanner"
      width={660}
    >
      <Layout
        header={
          <DialogHeader
            hasDivider
            title="Scan ID Card / QR (Camera or USB Printer)"
            subtitle="Offline webcam or USB scanner QR + Tesseract OCR (DPDP-23: national ID digits redacted in browser RAM)"
            onOpenChange={(open) => {
              if (!open) {
                stopCamera();
                onClose();
              }
            }}
          />
        }
        content={<LayoutContent>
          <VStack gap={3}>
            <VStack gap={1}>
              <Text size="sm" weight="semibold">
                Scan Method
              </Text>
              <SegmentedControl
                label="Scan Mode"
                value={scanMode}
                onChange={(value) => {
                  setScanMode(value as CardScanMode);
                  setErrorMsg(null);
                }}
                layout="fill"
                size="sm"
              >
                <SegmentedControlItem value="QR" label="QR Only" />
                <SegmentedControlItem value="OCR" label="OCR Text" />
                <SegmentedControlItem value="BOTH" label="Both (QR + OCR)" />
              </SegmentedControl>
            </VStack>

            <FeedbackBanner
              errorMsg={errorMsg}
              onDismissError={() => setErrorMsg(null)}
            />

            {statusNote && (
              <Banner
                status="info"
                collapsible={false}
                title="Scan Preview Ready"
                description={statusNote}
              />
            )}

            {parsed ? (
              <Card padding={3} variant="blue">
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <Text weight="semibold">Extracted Offline Demographics</Text>
                    <HStack gap={1}>
                      <Badge
                        variant={parsed.verified_offline_qr ? "green" : "blue"}
                        label={parsed.verified_offline_qr ? "QR Verified" : "OCR Read"}
                      />
                      <Badge variant="green" label={parsed.id_redaction_marker} />
                    </HStack>
                  </HStack>
                  <MetadataList columns={2}>
                    <MetadataListItem label="Full Legal Name">
                      {parsed.full_name}
                    </MetadataListItem>
                    <MetadataListItem label="Permanent Address / Locality">
                      {parsed.locality_city_state ?? "Not present on card"}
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
                  <HStack hAlign="end" gap={1.5} wrap="wrap">
                    <Button
                      variant="ghost"
                      size="sm"
                      label="Reset"
                      onClick={() => {
                        setParsed(null);
                        setLastRawQrPayload(null);
                        setRawPayload("");
                        setUploadedFile(null);
                        setStatusNote(null);
                        setErrorMsg(null);
                      }}
                    />
                    <Button
                      variant="secondary"
                      size="sm"
                      label="Rescan"
                      onClick={() => {
                        setParsed(null);
                        setLastRawQrPayload(null);
                        setRawPayload("");
                        setStatusNote(null);
                        setErrorMsg(null);
                        void startCamera();
                      }}
                    />
                    <Button
                      variant="primary"
                      size="sm"
                      label="Use Details / Insert"
                      onClick={handleConfirmAndPaste}
                    />
                  </HStack>
                </VStack>
              </Card>
            ) : (
              <>
                <ScanSourceSelector
                  sourceMode={sourceMode}
                  onChangeSourceMode={(mode) => {
                    userPickedSourceRef.current = true;
                    setSourceMode(mode);
                    setErrorMsg(null);
                    setCameraNotice(null);
                  }}
                  scanners={scanners}
                  hasReadyScanner={hasReadyScanner}
                  edgeConnected={edgeConnected}
                  selectedScannerId={selectedScannerId}
                  onChangeScannerId={setSelectedScannerId}
                  checkingHardware={checkingHardware}
                  onRefreshHardware={() => void refreshHardware(true)}
                  scanningFromPrinter={scanningFromPrinter}
                  onTriggerPrinterScan={() => void handlePrinterCardScan()}
                  printerActionLabel={
                    scanMode === "QR"
                      ? "Scan Card QR on Printer"
                      : scanMode === "OCR"
                        ? "Scan Card OCR on Printer"
                        : "Scan Card & Extract Details"
                  }
                  dpi={scanDpi}
                  onChangeDpi={setScanDpi}
                />

                {sourceMode === "CAMERA" ? (
                  <>
                    {cameraNotice ? (
                      <Banner
                        status="warning"
                        collapsible={false}
                        title="Live Webcam Standby"
                        description={cameraNotice}
                      />
                    ) : (
                      <div className="afs-camera-frame">
                        <video
                          ref={videoRef}
                          autoPlay
                          playsInline
                          muted
                          className="afs-camera-video"
                        />
                      </div>
                    )}
                  </>
                ) : (
                  scannedPreviewUrl && (
                    <Card padding={2} variant="muted">
                      <VStack gap={1.5}>
                        <Text size="sm" weight="semibold">
                          Scanned Card Image Preview
                        </Text>
                        <img
                          src={scannedPreviewUrl}
                          alt="Scanned ID card preview"
                          style={{
                            width: "100%",
                            maxHeight: 220,
                            objectFit: "contain",
                            borderRadius: 6,
                          }}
                        />
                      </VStack>
                    </Card>
                  )
                )}

                <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                  <HStack gap={2} wrap="wrap">
                    {sourceMode === "CAMERA" && (
                      <>
                        <Button
                          variant="primary"
                          size="sm"
                          icon={<CameraIcon width={14} height={14} />}
                          label={
                            busy
                              ? "Reading Frame..."
                              : scanMode === "QR"
                                ? "Scan QR Frame"
                                : scanMode === "OCR"
                                  ? "Capture & Read OCR"
                                  : "Capture & Scan (QR / OCR)"
                          }
                          isLoading={busy}
                          isDisabled={!cameraActive || busy}
                          onClick={() => void handleCaptureWebcamFrame()}
                        />
                        {!cameraActive && (
                          <Button
                            variant="secondary"
                            size="sm"
                            label="Retry Webcam"
                            onClick={() => void startCamera()}
                          />
                        )}
                      </>
                    )}
                  </HStack>

                  <Switch
                    label="USB / Manual Payload"
                    value={manualOpen}
                    onChange={setManualOpen}
                  />
                </HStack>

                <FileInput
                  label="Or Upload Card Image (QR / OCR)"
                  accept="image/*"
                  value={uploadedFile}
                  onChange={(files) => void handleImageFileSelected(files)}
                  description="Processes locally in RAM (PNG/JPG) — no image leaves the station LAN."
                />

                {manualOpen && (
                  <Card padding={2} variant="gray">
                    <VStack gap={2}>
                      <TextInput
                        label="Manual QR / Scanner Payload"
                        value={rawPayload}
                        onChange={setRawPayload}
                        onEnter={() => void decodeQrPayloadText(rawPayload)}
                        placeholder="Focus here for wired USB QR scanner..."
                        hasClear
                      />
                      <HStack hAlign="end">
                        <Button
                          variant="secondary"
                          size="sm"
                          icon={<QrCodeIcon width={14} height={14} />}
                          label={busy ? "Decoding..." : "Decode Manual QR"}
                          isDisabled={busy || !rawPayload.trim()}
                          onClick={() => void decodeQrPayloadText(rawPayload)}
                        />
                      </HStack>
                    </VStack>
                  </Card>
                )}
              </>
            )}
          </VStack>
        </LayoutContent>}
        footer={
          <LayoutFooter hasDivider>
            <HStack hAlign="between" width="100%">
              <Button
                variant="ghost"
                label="Cancel"
                onClick={() => {
                  stopCamera();
                  onClose();
                }}
              />
              <Button
                variant="primary"
                label="Confirm & Paste Details"
                isDisabled={!parsed}
                onClick={handleConfirmAndPaste}
              />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}
