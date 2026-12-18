import { useCallback, useEffect, useRef, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { getStoredOperatorToken } from "../api/client";
import {
  base64ToDataUrl,
  useEdgeScannerPrinter,
} from "../hooks/useEdgeScannerPrinter";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { CameraIcon } from "./Icons";
import { type CaptureSourceMode, ScanSourceSelector } from "./ScanSourceSelector";

interface WebcamPhotoCaptureDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onCapturePhoto: (photoB64: string) => void;
  title?: string;
  token?: string | null;
}

export function WebcamPhotoCaptureDialog({
  isOpen,
  onClose,
  onCapturePhoto,
  title = "Capture Visitor Photo (Camera / USB Scanner)",
  token = null,
}: WebcamPhotoCaptureDialogProps) {
  const [cameraActive, setCameraActive] = useState(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const [scanError, setScanError] = useState<string | null>(null);
  const [sourceMode, setSourceMode] = useState<CaptureSourceMode>("CAMERA");
  const [selectedScannerId, setSelectedScannerId] = useState("");
  const [scannedPhotoB64, setScannedPhotoB64] = useState<string | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);
  const resolvedToken = token ?? getStoredOperatorToken();
  const {
    edgeConnected,
    scanners,
    hasReadyScanner,
    checkingHardware,
    scanningFromPrinter,
    refreshHardware,
    scanFromPrinter,
  } = useEdgeScannerPrinter(resolvedToken, isOpen);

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

  const startCamera = useCallback(async () => {
    if (
      typeof navigator === "undefined" ||
      !navigator.mediaDevices ||
      typeof navigator.mediaDevices.getUserMedia !== "function"
    ) {
      setCameraActive(false);
      setCameraError(
        "Webcam API unavailable in this browser context. Use HTTPS or choose a local photo file instead."
      );
      return;
    }
    setCameraError(null);
    try {
      stopCamera();
      const stream = await navigator.mediaDevices.getUserMedia({
        video: { facingMode: "user", width: { ideal: 640 }, height: { ideal: 480 } },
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
      setCameraError("Camera permission denied or no webcam detected on this desk.");
    }
  }, [stopCamera]);

  useEffect(() => {
    if (!isOpen) {
      stopCamera();
      setScannedPhotoB64(null);
      setScanError(null);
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

  async function handleScanPhotoFromPrinter() {
    setScanError(null);
    try {
      const scan = await scanFromPrinter({
        device_id: selectedScannerId || null,
        dpi: 200,
        color_mode: "COLOR",
        output_format: "JPEG",
      });
      setScannedPhotoB64(scan.content_b64);
    } catch (err) {
      setScanError(formatOperatorError(err, "Unable to scan photo from USB printer"));
    }
  }

  function handleSnap() {
    const video = videoRef.current;
    if (!video || video.readyState < 2) {
      setCameraError("Camera stream is not ready yet.");
      return;
    }
    const width = video.videoWidth || 640;
    const height = video.videoHeight || 480;
    const canvas = document.createElement("canvas");
    canvas.width = width;
    canvas.height = height;
    const ctx = canvas.getContext("2d");
    if (!ctx) return;
    ctx.drawImage(video, 0, 0, width, height);
    const dataUrl = canvas.toDataURL("image/jpeg", 0.88);
    const base64 = dataUrl.includes(",") ? (dataUrl.split(",")[1] ?? "") : dataUrl;
    stopCamera();
    if (base64) {
      onCapturePhoto(base64);
    }
    onClose();
  }

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) {
          stopCamera();
          onClose();
        }
      }}
      width={560}
      padding={0}
    >
      <Layout
        padding={4}
        header={
          <DialogHeader
            hasDivider
            title={title}
            subtitle="Captured strictly locally in browser memory and attached to the pass"
            onOpenChange={(open) => {
              if (!open) {
                stopCamera();
                onClose();
              }
            }}
          />
        }
        content={
          <LayoutContent>
            <VStack gap={3}>
              <ScanSourceSelector
                sourceMode={sourceMode}
                onChangeSourceMode={(mode) => {
                  setSourceMode(mode);
                  setScanError(null);
                }}
                scanners={scanners}
                hasReadyScanner={hasReadyScanner}
                edgeConnected={edgeConnected}
                selectedScannerId={selectedScannerId}
                onChangeScannerId={setSelectedScannerId}
                checkingHardware={checkingHardware}
                onRefreshHardware={() => void refreshHardware(true)}
                scanningFromPrinter={scanningFromPrinter}
                onTriggerPrinterScan={() => void handleScanPhotoFromPrinter()}
                printerActionLabel="Scan Photo from USB Printer"
              />
              <FeedbackBanner errorMsg={scanError} onDismissError={() => setScanError(null)} />
              {sourceMode === "CAMERA" ? (
                <>
                  {cameraError ? (
                    <Banner
                      status="warning"
                      collapsible={false}
                      title="Webcam Unavailable"
                      description={cameraError}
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
                  <Text size="sm" color="secondary">
                    Ask the visitor to look directly into the webcam lens and click Capture Photo.
                  </Text>
                </>
              ) : (
                <>
                  {scannedPhotoB64 ? (
                    <Card padding={2} variant="muted">
                      <VStack gap={1.5}>
                        <Text size="sm" weight="semibold">
                          Scanned Visitor Photo Preview
                        </Text>
                        <img
                          src={base64ToDataUrl(scannedPhotoB64, "image/jpeg")}
                          alt="Scanned visitor photo"
                          style={{
                            width: "100%",
                            maxHeight: 240,
                            objectFit: "contain",
                            borderRadius: 6,
                          }}
                        />
                      </VStack>
                    </Card>
                  ) : (
                    <Text size="sm" color="secondary">
                      Place the printed photo or ID card on the HP USB scanner flatbed and click Scan Photo from USB Printer.
                    </Text>
                  )}
                </>
              )}
            </VStack>
          </LayoutContent>
        }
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
              {sourceMode === "CAMERA" ? (
                <Button
                  variant="primary"
                  icon={<CameraIcon width={14} height={14} />}
                  label="Capture Photo"
                  isDisabled={!cameraActive}
                  onClick={handleSnap}
                />
              ) : (
                <Button
                  variant="primary"
                  label="Use Scanned Photo"
                  isDisabled={!scannedPhotoB64}
                  onClick={() => {
                    if (scannedPhotoB64) {
                      onCapturePhoto(scannedPhotoB64);
                    }
                    onClose();
                  }}
                />
              )}
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}
