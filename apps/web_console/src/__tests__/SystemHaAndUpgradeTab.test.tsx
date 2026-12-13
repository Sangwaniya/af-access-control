import {
  cleanup,
  fireEvent,
  render,
  screen,
  waitFor,
} from "@testing-library/react";
import { afterEach, beforeEach, describe, expect, it, vi } from "vitest";
import type {
  ActiveReleaseInfoResponse,
  BackupSnapshotResponse,
  CycloneDxSbomResponse,
  HaClusterStatusResponse,
  OperatorMeResponse,
  SoftwareReleaseRecordResponse,
  WorkstationNodeResponse,
} from "../api/types";
import { ConsoleProviders } from "../components/ConsoleProviders";
import { SystemHaAndUpgradeTab } from "../pages/SystemHaAndUpgradeTab";

const MASTER_ME: OperatorMeResponse = {
  operator_id: "op-master-1",
  service_no: "IAF-10001",
  rank: "Wing Commander",
  full_name: "Arjun Menon",
  role: "MASTER_ADMIN",
  can_approve_passes: true,
  effective_capabilities: [],
};

const SAMPLE_BACKUP: BackupSnapshotResponse = {
  id: "bkp-1",
  snapshot_code: "AFSBKP-20261207-001",
  created_at: "2026-12-07T08:00:00Z",
  retain_until: "2027-06-25T08:00:00Z",
  status: "AVAILABLE",
  archive_filename: "afs-sulur-20261207-001.afsbkp",
  byte_size: 4096,
  ciphertext_sha256: "a".repeat(64),
  row_counts_json: { identities: 24, transactions: 120 },
  audit_tip_seq_no: 42,
  audit_tip_hash: "b".repeat(64),
  last_drill_verified_at: null,
  created_by_service_no: "IAF-10001",
};

const SAMPLE_CLUSTER: HaClusterStatusResponse = {
  generated_at_utc: "2026-12-07T09:00:00Z",
  station_code: "AFS-SULUR-43WG",
  primary_role: "PRIMARY_SERVER",
  primary_postgres_connected: true,
  primary_valkey_connected: true,
  backup_retention_days: 200,
  six_month_retention_compliant: true,
  total_available_backups: 1,
  latest_backup: SAMPLE_BACKUP,
  latest_backup_age_hours: 1.0,
  hot_standby_nodes: [],
  workstations: [
    {
      node_id: "node-g2",
      workstation_code: "WKS-G2-MAIN",
      display_name: "Main Gate PC",
      assigned_gate_id: "G2_MAIN",
      ha_role: "HOT_STANDBY",
      is_hot_standby: true,
      operating_mode: "ONLINE_SYNCED",
      replication_lag_ms: 120,
      last_mirrored_backup_id: "bkp-1",
      last_mirrored_at: "2026-12-07T08:05:00Z",
      ssd_free_gb: 210.5,
      hdd_free_gb: 840.2,
      last_heartbeat_at: "2026-12-07T08:59:30Z",
      is_mirror_current: true,
    },
  ],
  mirrored_workstations_count: 1,
  total_workstations_count: 1,
};

const SAMPLE_NODES: WorkstationNodeResponse[] = [
  {
    id: "node-g2",
    workstation_code: "WKS-G2-MAIN",
    display_name: "Main Gate PC",
    assigned_gate_id: "G2_MAIN",
    lan_ip_address: "10.43.2.21",
    is_enabled: true,
    is_hot_standby: true,
    operating_mode: "ONLINE_SYNCED",
    software_version: "1.0.1",
    outbox_pending_count: 0,
    last_heartbeat_at: "2026-12-07T08:59:30Z",
  },
];

const SAMPLE_ACTIVE_RELEASE: ActiveReleaseInfoResponse = {
  active_version: "1.0.1",
  previous_version: "1.0.0",
  release_record: null,
  pinned_pubkey_fingerprint_sha256: "c".repeat(64),
  can_rollback: true,
};

const SAMPLE_HISTORY: SoftwareReleaseRecordResponse[] = [
  {
    id: "rel-1",
    version: "1.0.1",
    min_compatible_version: "1.0.0",
    alembic_head_revision: "0012_software_releases_and_rollouts",
    package_filename: "afs-sulur-1.0.1.afspkg",
    package_sha256: "d".repeat(64),
    payload_tar_sha256: "e".repeat(64),
    package_byte_size: 8192,
    signer_key_id: "afs-sulur-prod-ed25519-01",
    signature_algo: "Ed25519",
    status: "ACTIVE_LIVE",
    release_notes: "GA v1.0.1 field patch",
    pre_upgrade_backup_id: "bkp-1",
    pre_upgrade_backup_code: "AFSBKP-20261207-001",
    smoke_checks_passed: true,
    rolled_back_from_version: null,
    rollback_reason: null,
    installed_by_service_no: "IAF-10001",
    approver_service_no: "IAF-20002",
    installed_at: "2026-12-07T08:10:00Z",
    activated_at: "2026-12-07T08:11:00Z",
    rolled_back_at: null,
  },
];

const SAMPLE_SBOM: CycloneDxSbomResponse = {
  bomFormat: "CycloneDX",
  specVersion: "1.5",
  serialNumber: "urn:uuid:00000000-0000-4000-8000-000000000001",
  version: 1,
  generated_at: "2026-12-07T09:00:00Z",
  station_code: "AFS-SULUR-43WG",
  active_software_version: "1.0.1",
  components: [
    {
      type: "library",
      name: "fastapi",
      version: "0.115.0",
      ecosystem: "pypi",
      purl: "pkg:pypi/fastapi@0.115.0",
      sha256: null,
    },
  ],
  ui_bundle_digests: { "index.html": "f".repeat(64) },
  security_posture: {
    air_gapped_mode: true,
    encryption_at_rest: "AES-256-GCM (NIST SP 800-38D)",
    release_signing_algo: "Ed25519 (RFC 8032)",
    audit_chain_algo: "SHA-256 Hash Chain",
    audit_chain_valid: true,
    audit_chain_entries_checked: 42,
    dpdp_23_redaction_enforced: true,
    pinned_pubkey_fingerprint_sha256: "c".repeat(64),
    external_cdn_count: 0,
  },
};

function jsonResponse(payload: unknown): Response {
  return new Response(JSON.stringify(payload), {
    status: 200,
    headers: { "Content-Type": "application/json" },
  });
}

describe("SystemHaAndUpgradeTab", () => {
  beforeEach(() => {
    vi.restoreAllMocks();
  });

  afterEach(() => {
    cleanup();
  });

  it("renders HA cluster mesh, 6-month vault, release history, live restore drill & SBOM", async () => {
    const fetchMock = vi.spyOn(globalThis, "fetch").mockImplementation((input, init) => {
      const url = typeof input === "string" ? input : input.toString();
      if (url.endsWith("/api/v1/ha/cluster-status")) {
        return Promise.resolve(jsonResponse(SAMPLE_CLUSTER));
      }
      if (url.endsWith("/api/v1/edge-sync/nodes")) {
        return Promise.resolve(jsonResponse(SAMPLE_NODES));
      }
      if (url.includes("/api/v1/ha/backups?")) {
        return Promise.resolve(jsonResponse([SAMPLE_BACKUP]));
      }
      if (url.endsWith("/api/v1/system-updates/active")) {
        return Promise.resolve(jsonResponse(SAMPLE_ACTIVE_RELEASE));
      }
      if (url.includes("/api/v1/system-updates/history")) {
        return Promise.resolve(jsonResponse(SAMPLE_HISTORY));
      }
      if (url.endsWith("/api/v1/system-updates/compliance/sbom.json")) {
        return Promise.resolve(jsonResponse(SAMPLE_SBOM));
      }
      if (
        url.includes("/api/v1/ha/backups/bkp-1/verify-restore-drill") &&
        init?.method === "POST"
      ) {
        return Promise.resolve(
          jsonResponse({
            backup_id: "bkp-1",
            snapshot_code: "AFSBKP-20261207-001",
            valid: true,
            status: "DRILL_VERIFIED",
            verified_tables: { identities: 24 },
            verified_audit_entries: 42,
            audit_tip_hash: "b".repeat(64),
            drill_duration_ms: 19,
            verified_at_utc: "2026-12-07T09:05:00Z",
            failure_reason: null,
          })
        );
      }
      return Promise.resolve(jsonResponse({}));
    });

    render(
      <ConsoleProviders>
        <SystemHaAndUpgradeTab me={MASTER_ME} token="tok-master" />
      </ConsoleProviders>
    );

    expect(
      await screen.findByText(/WKS-G2-MAIN/i)
    ).toBeTruthy();
    expect(screen.getByText(/Active Release v1\.0\.1/i)).toBeTruthy();
    expect(screen.getByText(/VALID \(42 entries\)/i)).toBeTruthy();

    fireEvent.click(screen.getByRole("button", { name: /Run Restore Drill/i }));

    await waitFor(() => {
      expect(screen.getByText("DRILL PASSED")).toBeTruthy();
    });
    expect(fetchMock).toHaveBeenCalled();
  });
});
