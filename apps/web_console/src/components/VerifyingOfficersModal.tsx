import { useCallback, useEffect, useState } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutHeader } from "@astryxdesign/core/Layout";
import { Selector } from "@astryxdesign/core/Selector";
import {
  Table,
  TableBody,
  TableCell,
  TableHeader,
  TableHeaderCell,
  TableRow,
} from "@astryxdesign/core/Table";
import { Text } from "@astryxdesign/core/Text";
import { TextInput } from "@astryxdesign/core/TextInput";
import { VStack } from "@astryxdesign/core/VStack";
import { apiRequest } from "../api/client";
import type {
  DeviceResponse,
  OperatorDetailResponse,
  SystemRole,
} from "../api/types";
import { FeedbackBanner, formatOperatorError } from "./FeedbackBanner";
import { TimedFrtCaptureDialog } from "./TimedFrtCaptureDialog";

interface VerifyingOfficersModalProps {
  isOpen: boolean;
  token: string;
  canCreateOperator: boolean;
  devices: DeviceResponse[];
  onClose: () => void;
  onUpdated?: () => void;
}

export function VerifyingOfficersModal({
  isOpen,
  token,
  canCreateOperator,
  devices,
  onClose,
  onUpdated,
}: VerifyingOfficersModalProps) {
  const [operators, setOperators] = useState<OperatorDetailResponse[]>([]);
  const [serviceNo, setServiceNo] = useState("");
  const [rank, setRank] = useState("Sqn Ldr");
  const [fullName, setFullName] = useState("");
  const [role, setRole] = useState<SystemRole>("PASS_AUTHORIZER");
  const [password, setPassword] = useState("Sulur@2026!");
  const [showAddForm, setShowAddForm] = useState(false);

  const [frtTarget, setFrtTarget] = useState<OperatorDetailResponse | null>(null);
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);
  const [busy, setBusy] = useState(false);

  const loadOperators = useCallback(async () => {
    if (!isOpen) return;
    try {
      const list = await apiRequest<OperatorDetailResponse[]>("/api/v1/operators", {
        token,
        params: { approvers_only: false },
      });
      setOperators(Array.isArray(list) ? list : []);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Unable to fetch Verifying Officers"));
    }
  }, [isOpen, token]);

  useEffect(() => {
    void loadOperators();
  }, [loadOperators]);

  async function handleCreateOperator() {
    setErrorMsg(null);
    setStatusMsg(null);
    setBusy(true);
    try {
      const created = await apiRequest<OperatorDetailResponse>("/api/v1/operators", {
        method: "POST",
        token,
        body: {
          service_no: serviceNo.trim().toUpperCase(),
          rank: rank.trim(),
          full_name: fullName.trim().toUpperCase(),
          role,
          password,
          can_approve_passes: role === "MASTER_ADMIN" || role === "PASS_AUTHORIZER",
          enroll_on_frt: true,
        },
      });
      setServiceNo("");
      setFullName("");
      setShowAddForm(false);
      setStatusMsg(
        `Registered ${created.rank} ${created.full_name} (${created.service_no}) with Desk FRT PIN ${created.device_pin ?? "N/A"}. Click Register FRT Biometrics to scan Face & Finger.`
      );
      await loadOperators();
      onUpdated?.();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Failed to register Verifying Officer"));
    } finally {
      setBusy(false);
    }
  }

  return (
    <>
      <Dialog
        isOpen={isOpen}
        onOpenChange={(open) => {
          if (!open) onClose();
        }}
        width={820}
        maxHeight="88dvh"
      >
        <Layout
          header={
            <LayoutHeader hasDivider>
              <DialogHeader
                title="Verifying Officers & Desk FRT Biometric Registry"
                subtitle="Enroll Face & Finger templates for authorizing officers so every issued pass records verified biometric custody."
                onOpenChange={(open) => {
                  if (!open) onClose();
                }}
              />
            </LayoutHeader>
          }
          content={
            <LayoutContent>
              <VStack gap={3}>
                <FeedbackBanner statusMsg={statusMsg} errorMsg={errorMsg} />

                <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                  <Text type="supporting" color="secondary">
                    Authorizers with enrolled Face &amp; Finger scans at Pass Section Desk automatically mint live pass approval stamps when punching on the desk FRT.
                  </Text>
                  {canCreateOperator && (
                    <Button
                      size="sm"
                      variant={showAddForm ? "secondary" : "primary"}
                      label={showAddForm ? "Hide New Officer Form" : "+ Register Verifying Officer"}
                      onClick={() => setShowAddForm((prev) => !prev)}
                    />
                  )}
                </HStack>

                {showAddForm && canCreateOperator && (
                  <Card padding={3}>
                    <VStack gap={2}>
                      <Heading level={5}>New Verifying Officer Account</Heading>
                      <Grid columns={{ minWidth: 190, max: 3 }} gap={2}>
                        <TextInput
                          label="Service No"
                          isRequired
                          value={serviceNo}
                          onChange={setServiceNo}
                          placeholder="e.g., 30512-F"
                        />
                        <TextInput
                          label="Rank"
                          isRequired
                          value={rank}
                          onChange={setRank}
                          placeholder="e.g., Wg Cdr / Flt Lt"
                        />
                        <TextInput
                          label="Full Name"
                          isRequired
                          value={fullName}
                          onChange={setFullName}
                          placeholder="e.g., ANITA RAO"
                        />
                        <Selector
                          placement="below"
                          label="Authority Role"
                          value={role}
                          onChange={(v) => setRole(v as SystemRole)}
                          options={[
                            { label: "Pass Authorizing Officer", value: "PASS_AUTHORIZER" },
                            { label: "Station Security Master Admin", value: "MASTER_ADMIN" },
                            { label: "Pass Section Clerk (Data Feeder)", value: "DATA_FEEDER" },
                          ]}
                        />
                        <TextInput
                          label="Initial Console Password"
                          isRequired
                          type="password"
                          value={password}
                          onChange={setPassword}
                        />
                      </Grid>
                      <HStack hAlign="end" gap={2}>
                        <Button
                          size="sm"
                          variant="primary"
                          label="Save Officer & Allocate FRT PIN"
                          isDisabled={
                            busy || !serviceNo.trim() || !rank.trim() || !fullName.trim()
                          }
                          onClick={() => void handleCreateOperator()}
                        />
                      </HStack>
                    </VStack>
                  </Card>
                )}

                <Table aria-label="Verifying Officers and FRT Biometric Status">
                  <TableHeader>
                    <TableRow>
                      <TableHeaderCell>Officer &amp; Service No</TableHeaderCell>
                      <TableHeaderCell>Desk FRT PIN</TableHeaderCell>
                      <TableHeaderCell>Face (Type 9)</TableHeaderCell>
                      <TableHeaderCell>Finger (Type 1)</TableHeaderCell>
                      <TableHeaderCell>FRT Biometrics</TableHeaderCell>
                    </TableRow>
                  </TableHeader>
                  <TableBody>
                    {operators.map((op) => (
                      <TableRow key={op.id}>
                        <TableCell>
                          <VStack gap={0}>
                            <Text weight="semibold">
                              {op.rank} {op.full_name}
                            </Text>
                            <Text type="supporting" color="secondary">
                              {op.service_no} ·{" "}
                              {op.can_approve_passes ? "Authorized Verifier" : op.role}
                            </Text>
                          </VStack>
                        </TableCell>
                        <TableCell>
                          <span className="afs-mono">{op.device_pin ?? "Unassigned"}</span>
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={op.face_enrolled ? "green" : "yellow"}
                            label={op.face_enrolled ? "Registered" : "Missing"}
                          />
                        </TableCell>
                        <TableCell>
                          <Badge
                            variant={op.fingerprint_enrolled ? "green" : "yellow"}
                            label={op.fingerprint_enrolled ? "Registered" : "Missing"}
                          />
                        </TableCell>
                        <TableCell>
                          <Button
                            size="sm"
                            variant={
                              op.face_enrolled && op.fingerprint_enrolled
                                ? "secondary"
                                : "primary"
                            }
                            label="Register / Manage Face & Finger"
                            onClick={() => setFrtTarget(op)}
                          />
                        </TableCell>
                      </TableRow>
                    ))}
                  </TableBody>
                </Table>

                <HStack hAlign="end">
                  <Button size="sm" variant="primary" label="Close" onClick={onClose} />
                </HStack>
              </VStack>
            </LayoutContent>
          }
        />
      </Dialog>

      {frtTarget && (
        <TimedFrtCaptureDialog
          isOpen={frtTarget !== null}
          token={token}
          subjectKind="OPERATOR"
          subjectId={frtTarget.id}
          subjectLabel={`${frtTarget.rank} ${frtTarget.full_name} (${frtTarget.service_no})`}
          subjectPin={frtTarget.device_pin}
          devices={devices}
          onClose={() => setFrtTarget(null)}
          onCredentialsChanged={async () => {
            await loadOperators();
            onUpdated?.();
          }}
        />
      )}
    </>
  );
}
