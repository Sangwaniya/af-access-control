import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { ProgressBar } from "@astryxdesign/core/ProgressBar";
import { Selector } from "@astryxdesign/core/Selector";
import { Text } from "@astryxdesign/core/Text";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest, formatIstTimestamp } from "../api/client";
import type {
  BiometricClearResponse,
  BiometricCredentialSummary,
  CancelRemoteEnrollResponse,
  DeviceResponse,
  RemoteEnrollStatusResponse,
  TriggerRemoteEnrollResponse,
} from "../api/types";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";

export const FRT_CAPTURE_COUNTDOWN_SECONDS = 60;

interface TimedFrtCaptureDialogProps {
  isOpen: boolean;
  token: string;
  subjectKind: "IDENTITY" | "OPERATOR";
  subjectId: string;
  subjectLabel: string;
  subjectPin?: number | null;
  devices: DeviceResponse[];
  initialFactor?: "FACE" | "FINGERPRINT" | null;
  onClose: () => void;
  onCredentialsChanged?: () => void | Promise<void>;
}

export function TimedFrtCaptureDialog({
  isOpen,
  token,
  subjectKind,
  subjectId,
  subjectLabel,
  subjectPin = null,
  devices,
  initialFactor = null,
  onClose,
  onCredentialsChanged,
}: TimedFrtCaptureDialogProps) {
  const deskDevices = useMemo(() => {
    const filtered = devices.filter(
      (d) =>
        d.is_enabled &&
        (d.operational_mode === "PASS_GATE_ENROLL_IN" ||
          d.operational_mode === "ENROLLMENT_DESK")
    );
    return filtered.length > 0 ? filtered : [];
  }, [devices]);

  const [selectedSerial, setSelectedSerial] = useState<string>("ESSL-SULUR-001");
  const [statusData, setStatusData] = useState<RemoteEnrollStatusResponse | null>(null);
  const [activeFactor, setActiveFactor] = useState<"FACE" | "FINGERPRINT" | null>(null);
  const [secondsLeft, setSecondsLeft] = useState<number>(FRT_CAPTURE_COUNTDOWN_SECONDS);
  const [scanSinceIso, setScanSinceIso] = useState<string | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const closingCancelRef = useRef(false);
  const autoTriggeredRef = useRef(false);

  useEffect(() => {
    const firstDesk = deskDevices[0];
    if (firstDesk && !deskDevices.some((d) => d.serial_number === selectedSerial)) {
      setSelectedSerial(firstDesk.serial_number);
    }
  }, [deskDevices, selectedSerial]);

  const loadEnrollStatus = useCallback(
    async (sinceOverride?: string | null): Promise<RemoteEnrollStatusResponse | null> => {
      if (!isOpen || !subjectId) return null;
      try {
        const params: Record<string, string | undefined> =
          subjectKind === "IDENTITY"
            ? { identity_id: subjectId, since: sinceOverride ?? undefined }
            : { operator_id: subjectId, since: sinceOverride ?? undefined };
        const res = await apiRequest<RemoteEnrollStatusResponse>(
          `/api/v1/adms/devices/${encodeURIComponent(selectedSerial)}/enroll-status`,
          { token, params }
        );
        setStatusData(res);
        return res;
      } catch (err) {
        setErrorMsg(formatOperatorError(err, "Unable to read FRT capture status"));
        return null;
      }
    },
    [isOpen, selectedSerial, subjectId, subjectKind, token]
  );

  const cancelFrtRegistration = useCallback(
    async (reason: "COMPLETED_INSTANT_CLOSE" | "TIMEOUT_60S" | "OPERATOR_CANCELLED") => {
      if (closingCancelRef.current) return;
      closingCancelRef.current = true;
      setActiveFactor(null);
      try {
        if (subjectKind === "IDENTITY") {
          await apiRequest<CancelRemoteEnrollResponse>(
            `/api/v1/adms/devices/${encodeURIComponent(selectedSerial)}/cancel-enroll`,
            {
              method: "POST",
              token,
              body: { identity_id: subjectId, reason },
            }
          );
        } else {
          await apiRequest<CancelRemoteEnrollResponse>(
            `/api/v1/operators/${subjectId}/cancel-enroll`,
            {
              method: "POST",
              token,
              params: { device_serial: selectedSerial, reason },
            }
          );
        }
      } catch {
        // Ignore transient disconnect when closing enrollment mode
      } finally {
        closingCancelRef.current = false;
      }
    },
    [selectedSerial, subjectId, subjectKind, token]
  );

  const startTimedCapture = useCallback(
    async (factor: "FACE" | "FINGERPRINT") => {
      setErrorMsg(null);
      setStatusMsg(null);
      setBusy(true);
      const bioType: 1 | 9 = factor === "FACE" ? 9 : 1;
      const startedAt = new Date(Date.now() - 1000).toISOString();
      try {
        if (subjectKind === "IDENTITY") {
          await apiRequest<TriggerRemoteEnrollResponse>(
            `/api/v1/adms/devices/${encodeURIComponent(selectedSerial)}/trigger-enroll`,
            {
              method: "POST",
              token,
              body: {
                identity_id: subjectId,
                bio_type: bioType,
                slot_no: 0,
                overwrite: true,
              },
            }
          );
        } else {
          await apiRequest<TriggerRemoteEnrollResponse>(
            `/api/v1/operators/${subjectId}/trigger-enroll`,
            {
              method: "POST",
              token,
              body: {
                device_serial: selectedSerial,
                bio_type: bioType,
                slot_no: 0,
                overwrite: true,
              },
            }
          );
        }
        setScanSinceIso(startedAt);
        setSecondsLeft(FRT_CAPTURE_COUNTDOWN_SECONDS);
        setActiveFactor(factor);
        setStatusMsg(
          `FRT ${selectedSerial} activated for ${factor} scan (${FRT_CAPTURE_COUNTDOWN_SECONDS}s window). Please look at camera / place finger now.`
        );
      } catch (err) {
        setErrorMsg(formatOperatorError(err, `Failed to start ${factor} capture on FRT`));
      } finally {
        setBusy(false);
      }
    },
    [selectedSerial, subjectId, subjectKind, token]
  );

  useEffect(() => {
    if (!isOpen) {
      setActiveFactor(null);
      setScanSinceIso(null);
      setStatusMsg(null);
      setErrorMsg(null);
      autoTriggeredRef.current = false;
      return;
    }
    void loadEnrollStatus();
    if (initialFactor && !autoTriggeredRef.current) {
      autoTriggeredRef.current = true;
      void startTimedCapture(initialFactor);
    }
  }, [initialFactor, isOpen, loadEnrollStatus, startTimedCapture]);

  // Fixed 1-second countdown + instant auto-close when timeout reaches 0
  useEffect(() => {
    if (!isOpen || !activeFactor) return;
    const timer = window.setInterval(() => {
      setSecondsLeft((prev) => {
        if (prev <= 1) {
          window.clearInterval(timer);
          void cancelFrtRegistration("TIMEOUT_60S").then(() => {
            setStatusMsg(
              "60s FRT capture window elapsed — enrollment mode closed automatically."
            );
          });
          return 0;
        }
        return prev - 1;
      });
    }, 1000);
    return () => window.clearInterval(timer);
  }, [activeFactor, cancelFrtRegistration, isOpen]);

  // Poll captured credentials every 1.2s and INSTANTLY close FRT once captured
  useEffect(() => {
    if (!isOpen || !activeFactor || !scanSinceIso) return;
    const poller = window.setInterval(() => {
      void loadEnrollStatus(scanSinceIso).then((res) => {
        if (!res) return;
        const capturedTarget =
          activeFactor === "FACE"
            ? res.captured_kinds.some(
                (k) => k === "VISIBLE_FACE_BIODATA" || k === "VISIBLE_FACE_BIOPHOTO"
              )
            : res.captured_kinds.includes("FINGERPRINT_TMP");
        if (capturedTarget || res.captured_since_start) {
          window.clearInterval(poller);
          void cancelFrtRegistration("COMPLETED_INSTANT_CLOSE").then(async () => {
            setStatusMsg(
              `${activeFactor} template captured & stored! FRT registration closed immediately.`
            );
            await onCredentialsChanged?.();
          });
        } else if (res.last_error) {
          window.clearInterval(poller);
          void cancelFrtRegistration("OPERATOR_CANCELLED").then(() => {
            setErrorMsg(`FRT reader returned error: ${res.last_error}`);
          });
        }
      });
    }, 1200);
    return () => window.clearInterval(poller);
  }, [
    activeFactor,
    cancelFrtRegistration,
    isOpen,
    loadEnrollStatus,
    onCredentialsChanged,
    scanSinceIso,
  ]);

  async function handleClearFactor(factor: "face" | "fingerprint" | "all") {
    setErrorMsg(null);
    setStatusMsg(null);
    setBusy(true);
    try {
      if (activeFactor) {
        await cancelFrtRegistration("OPERATOR_CANCELLED");
      }
      const endpoint =
        subjectKind === "IDENTITY"
          ? `/api/v1/biometrics/identities/${subjectId}/credentials`
          : `/api/v1/operators/${subjectId}/biometrics`;
      const res = await apiRequest<BiometricClearResponse>(endpoint, {
        method: "DELETE",
        token,
        params: { factor },
      });
      await loadEnrollStatus();
      await onCredentialsChanged?.();
      setStatusMsg(
        `Cleared ${res.cleared_count} ${factor} template(s) from database and queued ${res.queued_delete_commands} terminal wipe command(s). Ready to re-register.`
      );
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to clear FRT biometric templates"));
    } finally {
      setBusy(false);
    }
  }

  async function handleCloseDialog() {
    if (activeFactor) {
      await cancelFrtRegistration("OPERATOR_CANCELLED");
    }
    onClose();
  }

  const creds: BiometricCredentialSummary[] = statusData?.credentials ?? [];
  const faceCred = creds.find(
    (c) => c.credential_kind === "VISIBLE_FACE_BIODATA" || c.credential_kind === "VISIBLE_FACE_BIOPHOTO"
  );
  const fpCred = creds.find((c) => c.credential_kind === "FINGERPRINT_TMP");
  const timerFormatted = `00:${String(secondsLeft).padStart(2, "0")}`;

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open) {
          void handleCloseDialog();
        }
      }}
      purpose="required"
      width={660}
      maxHeight="88dvh"
    >
      <Layout
        header={
          <LayoutHeader hasDivider>
            <DialogHeader
              title="Timed FRT Biometric Registration (Face & Finger)"
              subtitle={`${subjectLabel}${
                (statusData?.device_pin ?? subjectPin)
                  ? ` · FRT PIN ${statusData?.device_pin ?? subjectPin}`
                  : ""
              }`}
              onOpenChange={(open) => {
                if (!open) {
                  void handleCloseDialog();
                }
              }}
            />
          </LayoutHeader>
        }
        content={
          <LayoutContent>
            <VStack gap={3}>
              <FeedbackBanner statusMsg={statusMsg} errorMsg={errorMsg} />

              <Card padding={3} variant={activeFactor ? "blue" : "default"}>
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <Selector
                      label="Pass Section FRT Desk"
                      value={selectedSerial}
                      onChange={setSelectedSerial}
                      options={
                        deskDevices.length > 0
                          ? deskDevices.map((d) => ({
                              label: `${d.display_name} (${d.serial_number})`,
                              value: d.serial_number,
                            }))
                          : [
                              {
                                label: "Pass Section Counter 1 (ESSL-SULUR-001)",
                                value: "ESSL-SULUR-001",
                              },
                            ]
                      }
                      size="sm"
                      isDisabled={Boolean(activeFactor)}
                    />
                    <VStack gap={0.5} hAlign="end">
                      <Text type="supporting" color="secondary">
                        Fixed Capture Timer
                      </Text>
                      <span className="afs-frt-countdown-ring">
                        {activeFactor ? timerFormatted : "01:00"}
                      </span>
                    </VStack>
                  </HStack>

                  {activeFactor && (
                    <>
                      <ProgressBar
                        label={`${activeFactor} capture timer`}
                        value={secondsLeft}
                        max={FRT_CAPTURE_COUNTDOWN_SECONDS}
                        variant={secondsLeft <= 10 ? "warning" : "accent"}
                      />
                      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                        <Banner
                          status="info"
                          title={`Scanning ${activeFactor} on ${selectedSerial}...`}
                          description="FRT closes registration automatically the instant capture completes or timer ends."
                        />
                        <Button
                          size="sm"
                          variant="destructive"
                          label="Stop & Close FRT Now"
                          onClick={() => void cancelFrtRegistration("OPERATOR_CANCELLED")}
                        />
                      </HStack>
                    </>
                  )}
                </VStack>
              </Card>

              <Grid columns={{ minWidth: 260, max: 2 }} gap={3}>
                <Card padding={3}>
                  <VStack gap={2}>
                    <HStack hAlign="between" vAlign="center">
                      <Heading level={5}>Visible Face (Type 9)</Heading>
                      <Badge
                        variant={statusData?.face_enrolled ? "green" : "neutral"}
                        label={statusData?.face_enrolled ? "Captured" : "Not Registered"}
                      />
                    </HStack>
                    <Text type="supporting" color="secondary">
                      {faceCred
                        ? `${(faceCred.byte_size / 1024).toFixed(1)} KB · Captured ${formatIstTimestamp(faceCred.updated_at)}`
                        : "No Face template stored in encrypted vault."}
                    </Text>
                    <HStack gap={2} wrap="wrap">
                      <Button
                        size="sm"
                        variant="primary"
                        label={statusData?.face_enrolled ? "Re-Register Face" : "Scan Face (60s)"}
                        isDisabled={busy || Boolean(activeFactor)}
                        onClick={() => void startTimedCapture("FACE")}
                      />
                      {statusData?.face_enrolled && (
                        <Button
                          size="sm"
                          variant="destructive"
                          label="Clean Face"
                          isDisabled={busy}
                          onClick={() => void handleClearFactor("face")}
                        />
                      )}
                    </HStack>
                  </VStack>
                </Card>

                <Card padding={3}>
                  <VStack gap={2}>
                    <HStack hAlign="between" vAlign="center">
                      <Heading level={5}>Fingerprint (Type 1)</Heading>
                      <Badge
                        variant={statusData?.fingerprint_enrolled ? "green" : "neutral"}
                        label={
                          statusData?.fingerprint_enrolled ? "Captured" : "Not Registered"
                        }
                      />
                    </HStack>
                    <Text type="supporting" color="secondary">
                      {fpCred
                        ? `${(fpCred.byte_size / 1024).toFixed(1)} KB · Captured ${formatIstTimestamp(fpCred.updated_at)}`
                        : "No Fingerprint template stored in encrypted vault."}
                    </Text>
                    <HStack gap={2} wrap="wrap">
                      <Button
                        size="sm"
                        variant="primary"
                        label={
                          statusData?.fingerprint_enrolled
                            ? "Re-Register Finger"
                            : "Scan Finger (60s)"
                        }
                        isDisabled={busy || Boolean(activeFactor)}
                        onClick={() => void startTimedCapture("FINGERPRINT")}
                      />
                      {statusData?.fingerprint_enrolled && (
                        <Button
                          size="sm"
                          variant="destructive"
                          label="Clean Finger"
                          isDisabled={busy}
                          onClick={() => void handleClearFactor("fingerprint")}
                        />
                      )}
                    </HStack>
                  </VStack>
                </Card>
              </Grid>

              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <Button
                  size="sm"
                  variant="ghost"
                  label="Clean All Face & Finger Templates"
                  isDisabled={
                    busy || (!statusData?.face_enrolled && !statusData?.fingerprint_enrolled)
                  }
                  onClick={() => void handleClearFactor("all")}
                />
                <HStack gap={2}>
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Refresh Status"
                    onClick={() => void loadEnrollStatus()}
                  />
                  <Button
                    size="sm"
                    variant="primary"
                    label="Done & Close"
                    onClick={() => void handleCloseDialog()}
                  />
                </HStack>
              </HStack>
            </VStack>
          </LayoutContent>
        }
      />
    </Dialog>
  );
}
