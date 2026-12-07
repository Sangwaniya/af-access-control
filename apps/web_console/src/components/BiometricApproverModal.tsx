import { useCallback, useEffect, useMemo, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Step, Stepper } from "@astryxdesign/core/Stepper";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { ApiError, apiRequest } from "../api/client";
import type {
  ApproverStampRecord,
  ApproverTicketResponse,
  DeskLatestApproverTicketResponse,
  DeviceResponse,
  OperatorDetailResponse,
  SystemRole,
  VerificationMethod,
} from "../api/types";
import { translateErrorMessage } from "../utils/humanLabels";
import { FingerprintIcon } from "./Icons";
import { VerifyingOfficersModal } from "./VerifyingOfficersModal";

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
const DESK_PREF_STORAGE_KEY = "afs_sulur_selected_approver_desk";

function readStoredDeskSerial(): string {
  try {
    return window.localStorage.getItem(DESK_PREF_STORAGE_KEY) || DEFAULT_DESK_SERIAL;
  } catch {
    return DEFAULT_DESK_SERIAL;
  }
}

function saveStoredDeskSerial(serial: string): void {
  try {
    window.localStorage.setItem(DESK_PREF_STORAGE_KEY, serial);
  } catch {
    // Ignore storage constraints
  }
}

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
  const [selectedSerial, setSelectedSerial] = useState<string>(() =>
    readStoredDeskSerial()
  );
  const [detectedTicket, setDetectedTicket] = useState<string>("");
  const [detectedStamp, setDetectedStamp] = useState<ApproverStampRecord | null>(
    null
  );
  const [countdownSec, setCountdownSec] = useState<number>(0);
  const [verifyMethod, setVerifyMethod] = useState<VerificationMethod>("FACE");
  const [manualTicket, setManualTicket] = useState<string>("");
  const [pollingStatus, setPollingStatus] = useState<string>(
    "Waiting for Authorizer Face or Fingerprint on Pass Gate FRT..."
  );
  const [submitting, setSubmitting] = useState(false);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [verifyingOfficers, setVerifyingOfficers] = useState<
    OperatorDetailResponse[]
  >([]);
  const [selectedApproverServiceNo, setSelectedApproverServiceNo] =
    useState<string>("");
  const [officersModalOpen, setOfficersModalOpen] = useState(false);

  const loadVerifyingOfficers = useCallback(async () => {
    if (!isOpen || !token) return;
    try {
      const list = await apiRequest<OperatorDetailResponse[]>("/api/v1/operators", {
        token,
        params: { approvers_only: true },
      });
      const safeList = Array.isArray(list) ? list : [];
      setVerifyingOfficers(safeList);
      setSelectedApproverServiceNo((prev) => {
        if (prev && safeList.some((op) => op.service_no === prev)) return prev;
        return safeList[0]?.service_no ?? "";
      });
    } catch {
      // Keep fallback state when offline or lacking permission
    }
  }, [isOpen, token]);

  useEffect(() => {
    void loadVerifyingOfficers();
  }, [loadVerifyingOfficers]);

  const selectedOfficer = useMemo(
    () =>
      verifyingOfficers.find(
        (op) => op.service_no === selectedApproverServiceNo
      ) ?? null,
    [verifyingOfficers, selectedApproverServiceNo]
  );

  const officerOptions = useMemo(
    () =>
      verifyingOfficers.map((op) => ({
        value: op.service_no,
        label: `${op.rank} ${op.full_name} (${op.service_no})${op.device_pin ? ` · PIN ${op.device_pin}` : ""}`,
      })),
    [verifyingOfficers]
  );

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
    const saved = readStoredDeskSerial();
    setSelectedSerial(saved);
    setPollingStatus(
      "Waiting for Authorizer Face or Fingerprint on Pass Gate FRT..."
    );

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
        if (approverDesks.length > 0) {
          const matchingSaved = approverDesks.find(
            (d) => d.serial_number === saved
          );
          const chosen = matchingSaved ?? approverDesks[0];
          if (chosen) {
            setSelectedSerial(chosen.serial_number);
            saveStoredDeskSerial(chosen.serial_number);
          }
        }
      } catch {
        // Keep stored/default desk serial when device list is unavailable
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
        setPollingStatus("Live biometric Authorizer Stamp verified");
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

  const selectedDeskName = useMemo(() => {
    const found = desks.find((d) => d.serial_number === selectedSerial);
    return found ? found.display_name : "Pass Gate Counter 1";
  }, [desks, selectedSerial]);

  const deskOptions = useMemo(() => {
    if (desks.length > 0) {
      return desks.map((desk) => ({
        value: desk.serial_number,
        label: `${desk.display_name} (${desk.serial_number})`,
      }));
    }
    return [
      {
        value: DEFAULT_DESK_SERIAL,
        label: `Pass Gate Counter 1 (${DEFAULT_DESK_SERIAL})`,
      },
    ];
  }, [desks]);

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
            approver_service_no: selectedApproverServiceNo || undefined,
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
          ? translateErrorMessage(err.status, err.detail)
          : "Failed to mint biometric approver ticket"
      );
    } finally {
      setSubmitting(false);
    }
  }

  async function handleSubmit() {
    if (submitting) {
      return;
    }
    if (!activeTicket) {
      setErrorMsg(
        "Scan a live Face/Fingerprint at the Pass Gate FRT or enter a valid approver ticket."
      );
      return;
    }
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onConfirm(activeTicket, detectedStamp);
    } catch (err) {
      setErrorMsg(
        err instanceof ApiError
          ? translateErrorMessage(err.status, err.detail)
          : err instanceof Error
            ? err.message
            : "Privileged action failed"
      );
    } finally {
      setSubmitting(false);
    }
  }

  return (
    <Dialog
      isOpen={isOpen}
      onOpenChange={(open) => {
        if (!open && !submitting) {
          onCancel();
        }
      }}
      width={620}
      purpose="form"
      padding={0}
    >
      <Layout
        padding={4}
        header={
          <DialogHeader
            title="Maker-Checker Biometric Approver Lock"
            subtitle={`Action: ${actionLabel}`}
            onOpenChange={(open) => {
              if (!open && !submitting) {
                onCancel();
              }
            }}
            endContent={
              <Badge variant="blue" label="60s Single-Use Stamp" />
            }
          />
        }
        content={
          <LayoutContent>
            <VStack gap={4}>
              <Stepper
                activeStep={activeTicket ? 1 : 0}
                density="compact"
                label="Biometric Authorization Steps"
              >
                <Step
                  step={0}
                  label="Select Workstation Desk"
                  description="Saved for this workstation"
                />
                <Step
                  step={1}
                  label="Authorizer Face / Finger Scan"
                  description={activeTicket ? "Verified" : "Listening every 1.5s"}
                />
              </Stepper>

              {token && (
                <Card padding={3}>
                  <VStack gap={2}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <Text type="supporting" weight="bold">
                        Verifying Officer Registry (Authorized Signatory)
                      </Text>
                      <Button
                        size="sm"
                        variant="secondary"
                        label="Manage Verifying Officers &amp; FRT"
                        onClick={() => setOfficersModalOpen(true)}
                      />
                    </HStack>
                    {officerOptions.length > 0 ? (
                      <Selector
                        label="Verifying Officer Issuing / Checking Pass"
                        value={selectedApproverServiceNo}
                        options={officerOptions}
                        onChange={(val) => {
                          if (val) setSelectedApproverServiceNo(val);
                        }}
                      />
                    ) : (
                      <Text type="supporting" color="secondary">
                        No verifying officers registered yet. Register and enroll face/finger on Pass Desk FRT.
                      </Text>
                    )}
                    {selectedOfficer && (
                      <HStack gap={2} wrap="wrap">
                        <Badge
                          variant="blue"
                          label={`Desk FRT PIN: ${selectedOfficer.device_pin ?? "Unassigned"}`}
                        />
                        <Badge
                          variant={selectedOfficer.face_enrolled ? "green" : "yellow"}
                          label={selectedOfficer.face_enrolled ? "Face Registered" : "Face Pending"}
                        />
                        <Badge
                          variant={selectedOfficer.fingerprint_enrolled ? "green" : "yellow"}
                          label={
                            selectedOfficer.fingerprint_enrolled
                              ? "Finger Registered"
                              : "Finger Pending"
                          }
                        />
                      </HStack>
                    )}
                  </VStack>
                </Card>
              )}

              <Grid columns={{ minWidth: 220 }} gap={3}>
                <Selector
                  label="Pass Gate / Enrollment Desk FRT"
                  value={selectedSerial}
                  options={deskOptions}
                  onChange={(val) => {
                    if (val) {
                      setSelectedSerial(val);
                      saveStoredDeskSerial(val);
                    }
                  }}
                />
                <Selector
                  label="Biometric Modality"
                  value={verifyMethod}
                  options={[
                    { value: "FACE", label: "Face Scan (Visible Light)" },
                    { value: "FINGERPRINT", label: "Fingerprint Sensor" },
                  ]}
                  onChange={(val) => {
                    if (val) {
                      setVerifyMethod(val as VerificationMethod);
                    }
                  }}
                />
              </Grid>

              {detectedStamp ? (
                <Banner
                  status="success"
                  collapsible={false}
                  title={`Verified: ${detectedStamp.approver_rank} ${detectedStamp.approver_full_name} (${detectedStamp.approver_service_no})`}
                  description={`Terminal: ${detectedStamp.device_display_name} · ${detectedStamp.verify_method} · ${countdownSec}s remaining`}
                  endContent={
                    <HStack gap={1.5}>
                      <Badge variant="green" label={detectedStamp.verify_method} />
                      <Badge variant="yellow" label={`Expires in ${countdownSec}s`} />
                    </HStack>
                  }
                />
              ) : (
                <Banner
                  status="info"
                  collapsible={false}
                  icon={
                    <StatusDot
                      variant="accent"
                      isPulsing
                      label="Listening for Authorizer biometric scan"
                    />
                  }
                  title={`Waiting for Authorizer Face or Fingerprint on ${selectedDeskName}...`}
                  description={pollingStatus}
                />
              )}

              <TextInput
                label="Approver Ticket Override"
                description="Air-gapped manual entry only; leave blank when using Desk FRT"
                value={manualTicket}
                onChange={(val) => setManualTicket(val)}
                placeholder="apv1..."
                hasClear
              />

              {errorMsg && (
                <Banner status="error" title={errorMsg} collapsible={false} />
              )}

              <HStack gap={2} wrap="wrap">
                {canPollDesk && (
                  <Button
                    size="sm"
                    variant="secondary"
                    label="Poll Desk FRT"
                    isDisabled={submitting}
                    onClick={() => void pollDeskTicket()}
                  />
                )}
                {canMintDirect && (
                  <Button
                    size="sm"
                    variant="secondary"
                    icon={<FingerprintIcon width={15} height={15} />}
                    label="Mint Live Approver Stamp"
                    isDisabled={submitting}
                    onClick={() => void handleMintDirect()}
                  />
                )}
              </HStack>
            </VStack>
          </LayoutContent>
        }
        footer={
          <LayoutFooter hasDivider>
            <HStack hAlign="between" vAlign="center" width="100%" gap={2}>
              <Text type="supporting" color="secondary">
                PIN/RFID bypass disabled ({expectedAction})
              </Text>
              <HStack gap={2}>
                <Button
                  variant="secondary"
                  label="Cancel"
                  isDisabled={submitting}
                  onClick={onCancel}
                />
                <Button
                  variant="primary"
                  label="Confirm & Execute"
                  isLoading={submitting}
                  isDisabled={submitting || !activeTicket}
                  onClick={() => void handleSubmit()}
                />
              </HStack>
            </HStack>
          </LayoutFooter>
        }
      />
      {token && (
        <VerifyingOfficersModal
          isOpen={officersModalOpen}
          token={token}
          canCreateOperator={
            operatorRole === "MASTER_ADMIN" || operatorRole === "PASS_AUTHORIZER"
          }
          devices={desks}
          onClose={() => setOfficersModalOpen(false)}
          onUpdated={() => {
            void loadVerifyingOfficers();
          }}
        />
      )}
    </Dialog>
  );
}
