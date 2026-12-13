import { useCallback, useEffect, useMemo, useRef, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Collapsible } from "@astryxdesign/core/Collapsible";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { HStack } from "@astryxdesign/core/HStack";
import {
  Layout,
  LayoutContent,
  LayoutFooter,
  LayoutHeader,
} from "@astryxdesign/core/Layout";
import { Selector } from "@astryxdesign/core/Selector";
import { StatusDot } from "@astryxdesign/core/StatusDot";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { ApiError, apiRequest } from "../api/client";
import type {
  ApproverBiometricStatusResponse,
  ApproverStampRecord,
  ApproverTicketResponse,
  DeskLatestApproverTicketResponse,
  DeviceResponse,
  OperatorDetailResponse,
  SystemRole,
  VerificationMethod,
} from "../api/types";
import { translateErrorMessage } from "../utils/humanLabels";
import { formatOperatorError } from "./FeedbackBanner";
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

const DESK_PREF_STORAGE_KEY = "afs_sulur_selected_approver_desk";

function readStoredDeskSerial(): string {
  try {
    return window.localStorage.getItem(DESK_PREF_STORAGE_KEY) || "";
  } catch {
    return "";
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
  const [bioStatus, setBioStatus] = useState<ApproverBiometricStatusResponse | null>(null);
  const [bootstrapServiceNo, setBootstrapServiceNo] = useState("ADMIN-01");
  const [bootstrapPassword, setBootstrapPassword] = useState("");
  const [bootstrapBusy, setBootstrapBusy] = useState(false);
  const consumedTicketsRef = useRef<Set<string>>(new Set());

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

  const loadApproverBioStatus = useCallback(async () => {
    if (!token) {
      setBioStatus(null);
      return;
    }
    try {
      const statusResp = await apiRequest<ApproverBiometricStatusResponse>(
        "/api/v1/auth/approver-biometric-status",
        { token }
      );
      setBioStatus(statusResp);
    } catch {
      setBioStatus(null);
    }
  }, [token]);

  useEffect(() => {
    if (!isOpen) {
      return;
    }
    setDetectedTicket("");
    setDetectedStamp(null);
    setCountdownSec(0);
    setManualTicket("");
    setBootstrapPassword("");
    setErrorMsg(null);
    void loadApproverBioStatus();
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
        const deviceList = Array.isArray(devices) ? devices : [];
        const approverDesks = deviceList.filter(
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
        } else {
          setSelectedSerial("");
          setPollingStatus(
            "No Desk FRT registered yet — use Admin/Verifier ID & Password above until an officer enrolls biometrics."
          );
        }
      } catch {
        // Keep stored/default desk serial when device list is unavailable
      }
    })();

    return () => {
      cancelled = true;
    };
  }, [isOpen, loadApproverBioStatus, token]);

  const pollDeskTicket = useCallback(async () => {
    if (
      !isOpen ||
      !selectedSerial ||
      !canPollDesk ||
      !desks.some((d) => d.serial_number === selectedSerial)
    ) {
      return;
    }
    try {
      const resp = await apiRequest<DeskLatestApproverTicketResponse>(
        `/api/v1/adms/desks/${encodeURIComponent(selectedSerial)}/latest-approver-ticket`,
        { token }
      );
      if (
        resp.available &&
        resp.ticket &&
        resp.approver_stamp &&
        !consumedTicketsRef.current.has(resp.ticket)
      ) {
        setDetectedTicket(resp.ticket);
        setDetectedStamp(resp.approver_stamp);
        setCountdownSec(resp.expires_in_sec);
        setPollingStatus("Live biometric Authorizer Stamp verified");
      } else if (!resp.available && detectedTicket) {
        setDetectedTicket("");
        setDetectedStamp(null);
        setCountdownSec(0);
      }
    } catch (err) {
      if (err instanceof ApiError && err.status !== 404) {
        setPollingStatus(`Desk poll notice: ${err.detail}`);
      }
    }
  }, [canPollDesk, desks, detectedTicket, isOpen, selectedSerial, token]);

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
      setCountdownSec((prev) => {
        if (prev <= 1) {
          setDetectedTicket("");
          setDetectedStamp(null);
          setPollingStatus(
            "Previous scan timed out — scan Face or Fingerprint on Desk FRT again."
          );
          return 0;
        }
        return prev - 1;
      });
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
    return found ? found.display_name : "Pass Gate / Enrollment Desk FRT";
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
        value: "",
        label: "No Desk FRT approved yet — approve FRT #1 in Devices & Queues",
      },
    ];
  }, [desks]);

  async function handleBootstrapPasswordSubmit() {
    setErrorMsg(null);
    setBootstrapBusy(true);
    try {
      const resp = await apiRequest<ApproverTicketResponse>(
        "/api/v1/auth/approver-tickets/bootstrap-password",
        {
          method: "POST",
          token,
          body: {
            service_no: bootstrapServiceNo.trim(),
            password: bootstrapPassword,
            action: expectedAction,
          },
        }
      );
      setBootstrapPassword("");
      await onConfirm(resp.ticket, resp.approver_stamp);
    } catch (err) {
      setErrorMsg(
        formatOperatorError(
          err,
          "Admin/Verifier ID or password verification failed"
        )
      );
    } finally {
      setBootstrapBusy(false);
    }
  }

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
    const ticketToUse = activeTicket;
    const stampToUse = detectedStamp;
    if (!ticketToUse) {
      setErrorMsg(
        "Scan a live Face/Fingerprint at the Pass Gate FRT or enter a valid approver ticket."
      );
      return;
    }
    consumedTicketsRef.current.add(ticketToUse);
    setErrorMsg(null);
    setSubmitting(true);
    try {
      await onConfirm(ticketToUse, stampToUse);
    } catch (err) {
      setDetectedTicket("");
      setDetectedStamp(null);
      setCountdownSec(0);
      if (manualTicket.trim()) {
        setManualTicket("");
      }
      setPollingStatus(
        "Scan consumed — scan Face or Fingerprint on Desk FRT again to retry."
      );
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
      width={580}
      maxHeight="88dvh"
      purpose="form"
    >
      <Layout
        header={
          <LayoutHeader hasDivider>
            <DialogHeader
              title="Authorizer Verification"
              subtitle={actionLabel}
              onOpenChange={(open) => {
                if (!open && !submitting) {
                  onCancel();
                }
              }}
              endContent={
                <Badge variant="blue" label="60s Single-Use Scan" />
              }
            />
          </LayoutHeader>
        }
        content={
          <LayoutContent>
            <VStack gap={3}>
              {token && (
                <Card padding={3}>
                  <VStack gap={2}>
                    <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                      <Text type="supporting" weight="bold">
                        Authorized Verifying Officer
                      </Text>
                      <Button
                        size="sm"
                        variant="secondary"
                        label="Manage Verifying Officers & FRT"
                        onClick={() => setOfficersModalOpen(true)}
                      />
                    </HStack>
                    {officerOptions.length > 0 ? (
                      <Selector
                        placement="below"
                        label="Verifying Officer"
                        value={selectedApproverServiceNo}
                        options={officerOptions}
                        onChange={(val) => {
                          if (val) setSelectedApproverServiceNo(val);
                        }}
                      />
                    ) : (
                      <Text type="supporting" color="secondary">
                        No verifying officers registered yet. Add one via Manage Verifying Officers &amp; FRT.
                      </Text>
                    )}
                    {selectedOfficer && (
                      <HStack gap={1.5} wrap="wrap">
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

              {bioStatus?.bootstrap_password_allowed && (
                <Card padding={3} variant="blue">
                  <VStack gap={2}>
                    <Banner
                      status="info"
                      collapsible={false}
                      title="First-Time Setup Approval (Admin / Verifier Password)"
                      description="No Admin or Verifier biometrics are registered on an FRT yet. Enter your active Service No and Password below to approve; once biometrics are registered, ID/Password fallback locks automatically."
                    />
                    <Grid columns={{ minWidth: 200, max: 2 }} gap={2}>
                      <TextInput
                        label="Admin / Verifier Service No"
                        value={bootstrapServiceNo}
                        onChange={setBootstrapServiceNo}
                        placeholder="e.g., ADMIN-01"
                        isRequired
                      />
                      <TextInput
                        label="Admin / Verifier Password"
                        type="password"
                        value={bootstrapPassword}
                        onChange={setBootstrapPassword}
                        placeholder="Enter approver password"
                        isRequired
                      />
                    </Grid>
                    <HStack hAlign="end">
                      <Button
                        size="sm"
                        variant="primary"
                        label="Verify ID & Password & Authorize"
                        isLoading={bootstrapBusy}
                        isDisabled={
                          bootstrapBusy ||
                          submitting ||
                          !bootstrapServiceNo.trim() ||
                          !bootstrapPassword
                        }
                        onClick={() => void handleBootstrapPasswordSubmit()}
                      />
                    </HStack>
                  </VStack>
                </Card>
              )}

              {(desks.length > 0 || !bioStatus?.bootstrap_password_allowed) && (
                <Grid columns={{ minWidth: 220, max: 2 }} gap={2}>
                  <Selector
                    placement="below"
                    label="Pass Gate / Desk FRT"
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
                    placement="below"
                    label="Verification Sensor"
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
              )}

              {detectedStamp ? (
                <Banner
                  status="success"
                  collapsible={false}
                  title={`Verified: ${detectedStamp.approver_rank} ${detectedStamp.approver_full_name} (${detectedStamp.approver_service_no})`}
                  description={`${detectedStamp.device_display_name} · ${detectedStamp.verify_method} scan accepted · click Confirm & Execute`}
                  endContent={
                    <Badge variant="yellow" label={`Expires in ${countdownSec}s`} />
                  }
                />
              ) : canPollDesk && desks.length > 0 ? (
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
                  title={`Scan Face or Fingerprint on ${selectedDeskName}`}
                  description={pollingStatus}
                  endContent={
                    <Button
                      size="sm"
                      variant="secondary"
                      label="Check Now"
                      isDisabled={submitting}
                      onClick={() => void pollDeskTicket()}
                    />
                  }
                />
              ) : null}

              {canMintDirect &&
                desks.length > 0 &&
                expectedAction !== "PASS_APPROVAL" && (
                  <HStack hAlign="start">
                    <Button
                      size="sm"
                      variant="secondary"
                      icon={<FingerprintIcon width={15} height={15} />}
                      label="Mint Live Approver Stamp"
                      isDisabled={submitting}
                      onClick={() => void handleMintDirect()}
                    />
                  </HStack>
                )}

              <Collapsible
                defaultIsOpen={operatorRole === "GATE_SENTRY"}
                trigger={
                  <Text type="supporting" color="secondary">
                    Offline Manual Ticket Override (Sentry / Air-Gapped)
                  </Text>
                }
              >
                <VStack gap={2}>
                  <TextInput
                    label="Approver Ticket Override"
                    description="Manual approval token for disconnected consoles; leave blank when scanning at Desk FRT"
                    value={manualTicket}
                    onChange={(val) => setManualTicket(val)}
                    placeholder="apv1..."
                    hasClear
                  />
                </VStack>
              </Collapsible>

              {errorMsg && (
                <Banner status="error" title={errorMsg} collapsible={false} />
              )}
            </VStack>
          </LayoutContent>
        }
        footer={
          <LayoutFooter hasDivider>
            <HStack hAlign="between" vAlign="center" width="100%" gap={2}>
              <Text type="supporting" color="secondary">
                {bioStatus && !bioStatus.bootstrap_password_allowed
                  ? `FRT lock active (${bioStatus.enrolled_officer_count} enrolled officer${bioStatus.enrolled_officer_count === 1 ? "" : "s"})`
                  : "Single-use biometric authorization"}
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
            void loadApproverBioStatus();
          }}
        />
      )}
    </Dialog>
  );
}
