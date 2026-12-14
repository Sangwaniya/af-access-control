import { useCallback, useEffect, useRef, useState } from "react";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { CameraIcon } from "./Icons";

interface WebcamPhotoCaptureDialogProps {
  isOpen: boolean;
  onClose: () => void;
  onCapturePhoto: (photoB64: string) => void;
  title?: string;
}

export function WebcamPhotoCaptureDialog({
  isOpen,
  onClose,
  onCapturePhoto,
  title = "Capture Visitor Photo (Webcam)",
}: WebcamPhotoCaptureDialogProps) {
  const [cameraActive, setCameraActive] = useState(false);
  const [cameraError, setCameraError] = useState<string | null>(null);
  const videoRef = useRef<HTMLVideoElement | null>(null);
  const streamRef = useRef<MediaStream | null>(null);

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
      return;
    }
    void startCamera();
    return () => {
      stopCamera();
    };
  }, [isOpen, startCamera, stopCamera]);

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
              <Button
                variant="primary"
                icon={<CameraIcon width={14} height={14} />}
                label="Capture Photo"
                isDisabled={!cameraActive}
                onClick={handleSnap}
              />
            </HStack>
          </LayoutFooter>
        }
      />
    </Dialog>
  );
}
