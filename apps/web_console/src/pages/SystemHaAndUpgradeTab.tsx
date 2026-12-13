import { useCallback, useEffect, useRef, useState, type ChangeEvent } from "react";
import { Badge } from "@astryxdesign/core/Badge";
import { Banner } from "@astryxdesign/core/Banner";
import { Button } from "@astryxdesign/core/Button";
import { Card } from "@astryxdesign/core/Card";
import { Dialog, DialogHeader } from "@astryxdesign/core/Dialog";
import { Grid } from "@astryxdesign/core/Grid";
import { Heading } from "@astryxdesign/core/Heading";
import { HStack } from "@astryxdesign/core/HStack";
import { Layout, LayoutContent, LayoutFooter } from "@astryxdesign/core/Layout";
import { MetadataList, MetadataListItem } from "@astryxdesign/core/MetadataList";
import { StatusDot } from "@astryxdesign/core/StatusDot";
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
import {
  apiRequest,
  fileToBase64,
  formatIstTimestamp,
  triggerJsonDownload,
} from "../api/client";
import type {
  ActiveReleaseInfoResponse,
  AfspkgInspectionResponse,
  BackupRestoreDrillResponse,
  BackupSnapshotResponse,
  CycloneDxSbomResponse,
  HaClusterStatusResponse,
  OperatorMeResponse,
  ReleaseApplyResponse,
  SoftwareReleaseRecordResponse,
  WorkstationNodeResponse,
} from "../api/types";
import { BiometricApproverModal } from "../components/BiometricApproverModal";
import { FeedbackBanner, formatOperatorError } from "../components/FeedbackBanner";
import {
  DownloadIcon,
  RefreshIcon,
  ServerStackIcon,
  ShieldIcon,
} from "../components/Icons";
import {
  HA_ROLE_LABELS,
  humanGateLabel,
  RELEASE_STATUS_LABELS,
} from "../utils/humanLabels";

interface SystemHaAndUpgradeTabProps {
  me: OperatorMeResponse;
  token: string;
  refreshSignal?: number;
}

type PendingUpgradeBioAction =
  | { kind: "APPLY_AFSPKG"; filename: string; package_b64: string }
  | { kind: "ROLLBACK_RELEASE"; reason: string };

export function SystemHaAndUpgradeTab({
  me,
  token,
  refreshSignal = 0,
}: SystemHaAndUpgradeTabProps) {
  const isMasterAdmin = me.role === "MASTER_ADMIN";
  const fileInputRef = useRef<HTMLInputElement | null>(null);

  const [clusterStatus, setClusterStatus] =
    useState<HaClusterStatusResponse | null>(null);
  const [nodes, setNodes] = useState<WorkstationNodeResponse[]>([]);
  const [backups, setBackups] = useState<BackupSnapshotResponse[]>([]);
  const [activeRelease, setActiveRelease] =
    useState<ActiveReleaseInfoResponse | null>(null);
  const [releaseHistory, setReleaseHistory] = useState<
    SoftwareReleaseRecordResponse[]
  >([]);
  const [sbom, setSbom] = useState<CycloneDxSbomResponse | null>(null);

  const [loading, setLoading] = useState(false);
  const [drillResult, setDrillResult] =
    useState<BackupRestoreDrillResponse | null>(null);
  const [selectedFile, setSelectedFile] = useState<{
    filename: string;
    package_b64: string;
  } | null>(null);
  const [inspection, setInspection] =
    useState<AfspkgInspectionResponse | null>(null);
  const [lastApplyResult, setLastApplyResult] =
    useState<ReleaseApplyResponse | null>(null);

  const [rollbackDialogOpen, setRollbackDialogOpen] = useState(false);
  const [rollbackReason, setRollbackReason] = useState(
    "Operator requested rollback after field verification"
  );
  const [bioAction, setBioAction] = useState<PendingUpgradeBioAction | null>(
    null
  );
  const [statusMsg, setStatusMsg] = useState<string | null>(null);
  const [errorMsg, setErrorMsg] = useState<string | null>(null);

  const loadAll = useCallback(async () => {
    setLoading(true);
    try {
      const [haRes, nodesRes, bkpRes, relActive, relHist, sbomRes] =
        await Promise.all([
          apiRequest<HaClusterStatusResponse>("/api/v1/ha/cluster-status", {
            token,
          }),
          apiRequest<WorkstationNodeResponse[]>("/api/v1/edge-sync/nodes", {
            token,
          }),
          apiRequest<BackupSnapshotResponse[]>("/api/v1/ha/backups?limit=20", {
            token,
          }),
          apiRequest<ActiveReleaseInfoResponse>(
            "/api/v1/system-updates/active",
            { token }
          ),
          apiRequest<SoftwareReleaseRecordResponse[]>(
            "/api/v1/system-updates/history?limit=20",
            { token }
          ),
          apiRequest<CycloneDxSbomResponse>(
            "/api/v1/system-updates/compliance/sbom.json",
            { token }
          ),
        ]);
      setClusterStatus(haRes);
      setNodes(nodesRes);
      setBackups(bkpRes);
      setActiveRelease(relActive);
      setReleaseHistory(relHist);
      setSbom(sbomRes);
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Operation failed; verify station connectivity and permissions."));
    } finally {
      setLoading(false);
    }
  }, [token]);

  useEffect(() => {
    void loadAll();
  }, [loadAll, refreshSignal]);

  const versionByNodeCode = new Map<string, string>(
    nodes.map((n) => [n.workstation_code, n.software_version])
  );

  async function handleCreateBackup() {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const created = await apiRequest<BackupSnapshotResponse>(
        "/api/v1/ha/backups/create",
        {
          method: "POST",
          token,
          body: { trigger_reason: "CONSOLE_MANUAL_SNAPSHOT" },
        }
      );
      setStatusMsg(
        `Created encrypted .afsbkp snapshot ${created.snapshot_code} (${created.byte_size} bytes).`
      );
      await loadAll();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Operation failed; verify station connectivity and permissions."));
    }
  }

  async function handleRunRestoreDrill(backupId: string) {
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      const drill = await apiRequest<BackupRestoreDrillResponse>(
        `/api/v1/ha/backups/${encodeURIComponent(backupId)}/verify-restore-drill`,
        {
          method: "POST",
          token,
        }
      );
      setDrillResult(drill);
      setStatusMsg(
        drill.valid
          ? `Restore drill PASSED for ${drill.snapshot_code} (${drill.verified_audit_entries} audit entries verified in ${drill.drill_duration_ms} ms).`
          : `Restore drill FAILED for ${drill.snapshot_code}: ${drill.failure_reason ?? "Integrity mismatch"}`
      );
      await loadAll();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Operation failed; verify station connectivity and permissions."));
    }
  }

  async function handleSelectAfspkg(event: ChangeEvent<HTMLInputElement>) {
    const file = event.target.files?.[0];
    if (!file) {
      return;
    }
    setErrorMsg(null);
    setStatusMsg(null);
    setLastApplyResult(null);
    try {
      const packageB64 = await fileToBase64(file);
      setSelectedFile({ filename: file.name, package_b64: packageB64 });
      const preview = await apiRequest<AfspkgInspectionResponse>(
        "/api/v1/system-updates/inspect",
        {
          method: "POST",
          token,
          body: { filename: file.name, package_b64: packageB64 },
        }
      );
      setInspection(preview);
      setStatusMsg(
        `Verified Ed25519 signature for ${preview.filename} (target v${preview.manifest.version}).`
      );
    } catch (err) {
      setInspection(null);
      setErrorMsg(formatOperatorError(err, "Operation failed; verify station connectivity and permissions."));
    }
  }

  async function handleConfirmBiometric(ticket: string) {
    if (!bioAction) {
      return;
    }
    const action = bioAction;
    setBioAction(null);
    setErrorMsg(null);
    setStatusMsg(null);
    try {
      if (action.kind === "APPLY_AFSPKG") {
        const res = await apiRequest<ReleaseApplyResponse>(
          "/api/v1/system-updates/apply",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: {
              filename: action.filename,
              package_b64: action.package_b64,
            },
          }
        );
        setLastApplyResult(res);
        setStatusMsg(res.detail);
      } else {
        const rolled = await apiRequest<ActiveReleaseInfoResponse>(
          "/api/v1/system-updates/rollback",
          {
            method: "POST",
            token,
            approverTicket: ticket,
            body: { reason: action.reason },
          }
        );
        setRollbackDialogOpen(false);
        setStatusMsg(`Rolled back active release to v${rolled.active_version}.`);
      }
      await loadAll();
    } catch (err) {
      setErrorMsg(formatOperatorError(err, "Operation failed; verify station connectivity and permissions."));
    }
  }

  function handleExportSbom() {
    if (!sbom) {
      return;
    }
    triggerJsonDownload(
      `afs-sulur-sbom-cyclonedx-1.5-v${sbom.active_software_version}.json`,
      sbom
    );
    setStatusMsg("Downloaded offline CycloneDX 1.5 SBOM JSON report.");
  }

  return (
    <VStack gap={4}>
      <div className="iaf-page-banner">
      <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
        <HStack gap={2} vAlign="center">
          <ServerStackIcon width={18} height={18} />
          <Heading level={3}>
            System HA Cluster, 6-Month Encrypted Vault &amp; Signed USB Upgrade
          </Heading>
        </HStack>
        <HStack gap={2} wrap="wrap">
          {activeRelease && (
            <Badge
              variant="green"
              label={`Active Release v${activeRelease.active_version}`}
            />
          )}
          <Button
            size="sm"
            variant="secondary"
            icon={<RefreshIcon width={14} height={14} />}
            label={loading ? "Refreshing..." : "Refresh HA & Releases"}
            onClick={() => void loadAll()}
            isDisabled={loading}
          />
        </HStack>
      </HStack>
      </div>

      <FeedbackBanner
        statusMsg={statusMsg}
        errorMsg={errorMsg}
        onDismissStatus={() => setStatusMsg(null)}
        onDismissError={() => setErrorMsg(null)}
      />

      {drillResult && (
        <Banner
          status={drillResult.valid ? "info" : "error"}
          container="section"
          collapsible={false}
          title={`Live Restore Drill — ${drillResult.snapshot_code}`}
          description={`${drillResult.verified_audit_entries} audit entries verified in ${drillResult.drill_duration_ms} ms. Tip SHA-256: ${(drillResult.audit_tip_hash ?? "").slice(0, 16)}...`}
          endContent={
            <Badge
              variant={drillResult.valid ? "green" : "red"}
              label={drillResult.valid ? "DRILL PASSED" : "DRILL FAILED"}
            />
          }
        />
      )}

      {/* 1. HA Cluster & 5-PC Mirror Telemetry */}
      <Card padding={4}>
        <VStack gap={3}>
          <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
            <Heading level={4}>
              ML110 Primary Server, NVMe Standby &amp; 5-Workstation LAN Mirror Mesh
            </Heading>
            <HStack gap={2}>
              <StatusDot
                variant={clusterStatus?.primary_postgres_connected ? "success" : "warning"}
                label={
                  clusterStatus?.primary_postgres_connected
                    ? "PostgreSQL Ready"
                    : "PostgreSQL Offline"
                }
              />
              <StatusDot
                variant={clusterStatus?.primary_valkey_connected ? "success" : "warning"}
                label={
                  clusterStatus?.primary_valkey_connected
                    ? "Valkey Ready"
                    : "Valkey Degraded"
                }
              />
            </HStack>
          </HStack>

          <MetadataList columns="multi">
            <MetadataListItem label="Station Identity">
              {clusterStatus?.station_code ?? "AFS-SULUR-43WG"}
            </MetadataListItem>
            <MetadataListItem label="Active Release & Ed25519 Key">
              {activeRelease
                ? `v${activeRelease.active_version} (${activeRelease.pinned_pubkey_fingerprint_sha256.slice(0, 12)}...)`
                : "v1.0.0"}
            </MetadataListItem>
            <MetadataListItem label="6-Month Retention Window">
              {clusterStatus
                ? `${clusterStatus.backup_retention_days} days (${clusterStatus.six_month_retention_compliant ? "COMPLIANT" : "NON-COMPLIANT"})`
                : "200 days"}
            </MetadataListItem>
            <MetadataListItem label="Workstation Mirrors Current">
              {clusterStatus
                ? `${clusterStatus.mirrored_workstations_count} / ${clusterStatus.total_workstations_count}`
                : "0 / 5"}
            </MetadataListItem>
          </MetadataList>

          <Table>
            <TableHeader>
              <TableRow>
                <TableHeaderCell>Workstation</TableHeaderCell>
                <TableHeaderCell>Assigned Gate</TableHeaderCell>
                <TableHeaderCell>HA Role</TableHeaderCell>
                <TableHeaderCell>Mode</TableHeaderCell>
                <TableHeaderCell>SW Version</TableHeaderCell>
                <TableHeaderCell>SSD / HDD Free</TableHeaderCell>
                <TableHeaderCell>HDD Mirror</TableHeaderCell>
                <TableHeaderCell>Last Heartbeat</TableHeaderCell>
              </TableRow>
            </TableHeader>
            <TableBody>
              {(clusterStatus?.workstations ?? []).map((ws) => (
                <TableRow key={ws.node_id}>
                  <TableCell>
                    <Text weight="semibold" type="code">
                      {ws.workstation_code}
                    </Text>
                  </TableCell>
                  <TableCell>{humanGateLabel(ws.assigned_gate_id)}</TableCell>
                  <TableCell>
                    <Badge
                      variant={ws.is_hot_standby ? "blue" : "neutral"}
                      label={HA_ROLE_LABELS[ws.ha_role] ?? ws.ha_role}
                    />
                  </TableCell>
                  <TableCell>
                    <Badge
                      variant={
                        ws.operating_mode === "ONLINE_SYNCED"
                          ? "green"
                          : ws.operating_mode === "ISLAND_AUTONOMOUS"
                            ? "yellow"
                            : "neutral"
                      }
                      label={ws.operating_mode}
                    />
                  </TableCell>
                  <TableCell>
                    <Text type="code" hasTabularNumbers>
                      v{versionByNodeCode.get(ws.workstation_code) ?? activeRelease?.active_version ?? "1.0.0"}
                    </Text>
                  </TableCell>
                  <TableCell>
                    <Text hasTabularNumbers size="sm">
                      {ws.ssd_free_gb ?? "—"} GB / {ws.hdd_free_gb ?? "—"} GB
                    </Text>
                  </TableCell>
                  <TableCell>
                    <Badge
                      variant={ws.is_mirror_current ? "green" : "yellow"}
                      label={ws.is_mirror_current ? "SYNCED" : "PENDING"}
                    />
                  </TableCell>
                  <TableCell>{formatIstTimestamp(ws.last_heartbeat_at)}</TableCell>
                </TableRow>
              ))}
            </TableBody>
          </Table>
        </VStack>
      </Card>

      <Grid columns={{ minWidth: 340, max: 2 }} gap={4}>
        {/* 2. Pen-Drive .afspkg Signed Release Updater */}
        <Card padding={4}>
          <VStack gap={3}>
            <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
              <HStack gap={2} vAlign="center">
                <ShieldIcon width={16} height={16} />
                <Heading level={4}>
                  Ed25519 Signed Pen-Drive (.afspkg) Updater
                </Heading>
              </HStack>
              <Badge variant="blue" label="ZERO-WALK LAN PROPAGATION" />
            </HStack>

            <Text type="supporting" color="secondary">
              Upload a signed <Text type="code">.afspkg</Text> bundle from USB media. ML110
              verifies its Ed25519 signature, creates a pre-flight encrypted{" "}
              <Text type="code">.afsbkp</Text> backup, runs a 5-point smoke gate with
              auto-rollback, and pushes the release to all 5 workstations over LAN.
            </Text>

            {isMasterAdmin && (
              <HStack gap={2} wrap="wrap">
                <input
                  ref={fileInputRef}
                  type="file"
                  accept=".afspkg"
                  aria-label="Upload signed .afspkg release package"
                  style={{ display: "none" }}
                  onChange={(e) => void handleSelectAfspkg(e)}
                />
                <Button
                  size="sm"
                  variant="primary"
                  label="Select Signed .afspkg Package"
                  onClick={() => fileInputRef.current?.click()}
                />
                {selectedFile && inspection?.signature_valid && !inspection.downgrade_blocked && inspection.compatibility_ok && (
                  <Button
                    size="sm"
                    variant="primary"
                    label={`Apply v${inspection.manifest.version} (Biometric Sign-Off)`}
                    onClick={() =>
                      setBioAction({
                        kind: "APPLY_AFSPKG",
                        filename: selectedFile.filename,
                        package_b64: selectedFile.package_b64,
                      })
                    }
                  />
                )}
                {activeRelease?.can_rollback && (
                  <Button
                    size="sm"
                    variant="secondary"
                    label={`Rollback from v${activeRelease.active_version}`}
                    onClick={() => setRollbackDialogOpen(true)}
                  />
                )}
              </HStack>
            )}

            {inspection && (
              <Card padding={3}>
                <VStack gap={2}>
                  <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                    <Text weight="semibold">
                      Inspecting: {inspection.filename} (v{inspection.manifest.version})
                    </Text>
                    <Badge
                      variant={
                        inspection.signature_valid &&
                        !inspection.downgrade_blocked &&
                        inspection.compatibility_ok
                          ? "green"
                          : "red"
                      }
                      label={
                        inspection.signature_valid
                          ? "Ed25519 SIGNATURE VALID"
                          : "SIGNATURE INVALID"
                      }
                    />
                  </HStack>
                  <MetadataList columns="multi">
                    <MetadataListItem label="Alembic Head">
                      {inspection.manifest.alembic_head_revision}
                    </MetadataListItem>
                    <MetadataListItem label="Signer Key ID">
                      {inspection.manifest.signer_key_id}
                    </MetadataListItem>
                    <MetadataListItem label="Payload Entries">
                      {String(inspection.payload_entries_count)}
                    </MetadataListItem>
                    <MetadataListItem label="Target Nodes">
                      {inspection.manifest.target_nodes.join(", ")}
                    </MetadataListItem>
                  </MetadataList>
                  <Text size="sm" color="secondary">
                    {inspection.manifest.release_notes}
                  </Text>
                </VStack>
              </Card>
            )}

            {lastApplyResult && (
              <Banner
                status={lastApplyResult.applied ? "info" : "warning"}
                container="section"
                collapsible={false}
                title={
                  lastApplyResult.applied
                    ? `Release v${lastApplyResult.active_version} Activated`
                    : `Auto-Rolled Back to v${lastApplyResult.active_version}`
                }
                description={`Pre-upgrade snapshot: ${lastApplyResult.pre_upgrade_backup.snapshot_code} · Smoke checks passed: ${lastApplyResult.smoke_checks.filter((c) => c.passed).length}/${lastApplyResult.smoke_checks.length}`}
              />
            )}

            <Table>
              <TableHeader>
                <TableRow>
                  <TableHeaderCell>Version</TableHeaderCell>
                  <TableHeaderCell>Status</TableHeaderCell>
                  <TableHeaderCell>Pre-Upgrade .afsbkp</TableHeaderCell>
                  <TableHeaderCell>Approver</TableHeaderCell>
                </TableRow>
              </TableHeader>
              <TableBody>
                {releaseHistory.map((rel) => {
                  const meta = RELEASE_STATUS_LABELS[rel.status];
                  return (
                    <TableRow key={rel.id}>
                      <TableCell>
                        <Text weight="semibold" type="code">
                          v{rel.version}
                        </Text>
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={meta?.variant ?? "neutral"}
                          label={meta?.label ?? rel.status}
                        />
                      </TableCell>
                      <TableCell>
                        <Text type="code" size="sm">
                          {rel.pre_upgrade_backup_code ?? "—"}
                        </Text>
                      </TableCell>
                      <TableCell>
                        <Text size="sm">
                          {rel.approver_service_no ?? rel.installed_by_service_no}
                        </Text>
                      </TableCell>
                    </TableRow>
                  );
                })}
                {releaseHistory.length === 0 && (
                  <TableRow>
                    <TableCell colSpan={4}>
                      <Text color="secondary">
                        Station running factory v{activeRelease?.active_version ?? "1.0.0"} — no USB packages applied yet.
                      </Text>
                    </TableCell>
                  </TableRow>
                )}
              </TableBody>
            </Table>
          </VStack>
        </Card>

        {/* 3. Encrypted Vault & CERT-In CycloneDX SBOM */}
        <VStack gap={4}>
          <Card padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <Heading level={4}>
                  AES-256-GCM Backup Vault (.afsbkp)
                </Heading>
                {isMasterAdmin && (
                  <Button
                    size="sm"
                    variant="primary"
                    label="Create Encrypted Snapshot"
                    onClick={() => void handleCreateBackup()}
                  />
                )}
              </HStack>

              <Table>
                <TableHeader>
                  <TableRow>
                    <TableHeaderCell>Snapshot Code</TableHeaderCell>
                    <TableHeaderCell>Status</TableHeaderCell>
                    <TableHeaderCell>Created</TableHeaderCell>
                    <TableHeaderCell>Verify</TableHeaderCell>
                  </TableRow>
                </TableHeader>
                <TableBody>
                  {backups.map((bkp) => (
                    <TableRow key={bkp.id}>
                      <TableCell>
                        <Text type="code" size="sm" weight="semibold">
                          {bkp.snapshot_code}
                        </Text>
                      </TableCell>
                      <TableCell>
                        <Badge
                          variant={
                            bkp.status === "DRILL_VERIFIED"
                              ? "green"
                              : bkp.status === "AVAILABLE"
                                ? "blue"
                                : "red"
                          }
                          label={bkp.status}
                        />
                      </TableCell>
                      <TableCell>{formatIstTimestamp(bkp.created_at)}</TableCell>
                      <TableCell>
                        <Button
                          size="sm"
                          variant="secondary"
                          label="Run Restore Drill"
                          onClick={() => void handleRunRestoreDrill(bkp.id)}
                        />
                      </TableCell>
                    </TableRow>
                  ))}
                  {backups.length === 0 && (
                    <TableRow>
                      <TableCell colSpan={4}>
                        <Text color="secondary">No encrypted snapshots recorded yet.</Text>
                      </TableCell>
                    </TableRow>
                  )}
                </TableBody>
              </Table>
            </VStack>
          </Card>

          <Card padding={4}>
            <VStack gap={3}>
              <HStack hAlign="between" vAlign="center" wrap="wrap" gap={2}>
                <Heading level={4}>
                  CERT-In / MoD CycloneDX 1.5 SBOM &amp; Security Posture
                </Heading>
                <Button
                  size="sm"
                  variant="secondary"
                  icon={<DownloadIcon width={14} height={14} />}
                  label="Export CycloneDX 1.5 SBOM"
                  onClick={handleExportSbom}
                  isDisabled={!sbom}
                />
              </HStack>

              {sbom && (
                <MetadataList columns="multi">
                  <MetadataListItem label="Air-Gapped Mode">
                    {sbom.security_posture.air_gapped_mode
                      ? "100% Air-Gapped"
                      : "Degraded"}
                  </MetadataListItem>
                  <MetadataListItem label="External CDN URLs">
                    {String(sbom.security_posture.external_cdn_count)}
                  </MetadataListItem>
                  <MetadataListItem label="SHA-256 Audit Chain">
                    {sbom.security_posture.audit_chain_valid
                      ? `VALID (${sbom.security_posture.audit_chain_entries_checked} entries)`
                      : "BROKEN"}
                  </MetadataListItem>
                  <MetadataListItem label="Cataloged Components">
                    {String(sbom.components.length)}
                  </MetadataListItem>
                  <MetadataListItem label="Data Encryption">
                    {sbom.security_posture.encryption_at_rest}
                  </MetadataListItem>
                  <MetadataListItem label="Release Signing">
                    {sbom.security_posture.release_signing_algo}
                  </MetadataListItem>
                </MetadataList>
              )}
            </VStack>
          </Card>
        </VStack>
      </Grid>

      <Dialog
        isOpen={rollbackDialogOpen}
        onOpenChange={(open) => {
          if (!open) setRollbackDialogOpen(false);
        }}
        aria-label="Rollback Active Software Release"
        width={480}
      >
        <Layout
          header={
            <DialogHeader
              hasDivider
              title="Rollback Active Software Release"
              onOpenChange={(open) => {
                if (!open) setRollbackDialogOpen(false);
              }}
            />
          }
          content={<LayoutContent>
            <VStack gap={3}>
              <Text>
                Confirm rolling back from v{activeRelease?.active_version ?? "—"} to{" "}
                v{activeRelease?.previous_version ?? "1.0.0"}. Requires Verifying Officer
                live biometric authorization.
              </Text>
              <TextInput
                label="Rollback Justification"
                value={rollbackReason}
                onChange={setRollbackReason}
              />
            </VStack>
          </LayoutContent>}
          footer={
            <LayoutFooter hasDivider>
              <HStack hAlign="end" gap={2} width="100%">
                <Button
                  variant="secondary"
                  label="Cancel"
                  onClick={() => setRollbackDialogOpen(false)}
                />
                <Button
                  variant="primary"
                  label="Authenticate & Rollback"
                  onClick={() =>
                    setBioAction({
                      kind: "ROLLBACK_RELEASE",
                      reason: rollbackReason,
                    })
                  }
                />
              </HStack>
            </LayoutFooter>
          }
        />
      </Dialog>

      <BiometricApproverModal
        isOpen={bioAction !== null}
        actionLabel={
          bioAction?.kind === "ROLLBACK_RELEASE"
            ? "Rollback Station Software Release"
            : `Apply Signed Release (${bioAction?.filename ?? ".afspkg"})`
        }
        expectedAction="SYSTEM_UPGRADE"
        operatorRole={me.role}
        token={token}
        onConfirm={(ticket) => handleConfirmBiometric(ticket)}
        onCancel={() => setBioAction(null)}
      />
    </VStack>
  );
}
