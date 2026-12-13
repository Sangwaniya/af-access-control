# AFS Sulur — Air-Gapped Smart Access Control System (`v1.0.0` GA)
## High-Level Design (HLD), Low-Level Design (LLD), Data Flows, Cryptography & Patch Policy

**Document Reference:** `AFS-SULUR-43WG-HANDOVER-V1.0.0`  
**Compliance Alignment:** IAF Tender Annexure K (§5.2–5.4) & Annexure L (Clauses 10–16), DPDP Act 2023, CERT-In Cybersecurity Directions  
**Deployment Model:** 100% Air-Gapped Station LAN (Zero Internet / Zero External CDN)

---

## 1. High-Level Architecture (HLD)

The **AFS Sulur Trident Access Management System** isolates all biometric, identity, vehicle, and gate-decision workloads inside the physical Station Optical-Fiber LAN across three tiers:

1. **Tier 1 — Core Station Server (HPE ProLiant ML110 Gen11)**
   - **OS & Runtime:** Debian/Linux hardened host, Python 3.12 (`apps/core_server`), FastAPI async service, offline compiled React + Astryx SPA (`apps/core_server/ui_dist`).
   - **Persistence:** PostgreSQL 16 with monthly `RANGE`-partitioned `gate_transactions` and Alembic Expand-and-Contract schema migrations (`0001` through `0012`).
   - **Ephemeral Coordination:** Valkey 8 (`db 0`) holding biometric approver 60s single-use tickets, live WebSocket `/ws/live` gate-wall broadcasts, and short-lived operational caches.
   - **Cryptographic Storage:** `.afsbkp` AES-256-GCM station snapshots retained for >= 200 days (exceeding 6-month tender mandate).

2. **Tier 2 — 5 Hardened Linux Mint 22 Gate Workstations (`apps/edge_agent`)**
   - Deployed at `PASS_SECTION`, `G2_MAIN` (configured with `IS_HOT_STANDBY=true` + NVMe standby role), `G3_KADAMPADI`, `G4_KV_SCHOOL`, and `G5_TECH` (with multi-gate telemetry coverage spanning `G1_TRICHY` through `G7_TARANG`).
   - Each workstation maintains:
     - Local SQLite cache (`edge_cache.sqlite3`) synchronized via signed incremental delta snapshots.
     - Local AES-256-GCM buffered `edge_outbox_queue` enabling full **Island Mode** autonomy when ML110 or core fiber is unreachable.
     - 1 TB SATA HDD mirror replicating the station's latest encrypted `.afsbkp` snapshot (`HDD_BACKUP_MIRROR_DIR`).
     - Same-origin Workstation Hardware Bridge (`EdgeHardwareBridge`): USB 2D QR RAM Decoder, Android ADB Breathalyzer (`ABA-2380A / SC806`) driver, and RTSP/ANPR edge forwarder.

3. **Tier 3 — Perimeter Biometric & Sensor Terminals**
   - **38× eSSL FRT Terminals** communicating natively over HTTP ADMS (`/iclock/cdata`, `/iclock/getrequest`, `/iclock/devicecmd`) using deterministic **Dual-ID (`device_pin`)** mapping (`<= 2^31 - 1`), `FINGERPRINT` (`1`), `RFID_CARD` (`4`), and `FACE` (`15`), and server-enforced 60-second duplicate punch cooldown.
   - **ANPR Cameras** at `G2_MAIN` & `G5_TECH`, normalizing Indian HSRP, Bharat Series (`BH`), and Military Broad Arrow (`↑`) plates.
   - **ABA-2380A / SC806 Breathalyzer** queried over restricted ADB USB (`udev` non-root `uaccess`, mass-storage disabled via `usbguard`).

---

## 2. System Data Flow Diagrams (DFD)

```mermaid
flowchart LR
    FRT["38 eSSL FRTs (ADMS HTTP)"] --> CORE["ML110 Core Server (FastAPI + PostgreSQL 16 + Valkey 8)"]
    CORE <-->|"Outbox Flush / Delta Pull / .afsbkp Mirror / .afspkg LAN Upgrade"| WKS["5x Linux Mint Workstations (apps/edge_agent)"]
    QR["USB 2D QR Scanner"] -->|"RAM-Only Zero-Digit Decode"| WKS
    BA["ADB Breathalyzer (SC806)"] -->|"Pure-Python BIFF8 .xls Parser"| WKS
    ANPR["Gate ANPR Streams"] --> WKS
    WKS -->|"Live Push when ONLINE_SYNCED / Outbox Queue when ISLAND"| CORE
    ADMIN["Master Admin / Verifying Officer UI"] -->|"Same-Origin HTTPS + Bio Ticket"| CORE
```

### Signed USB Release Propagation Flow (`.afspkg`)

```mermaid
sequenceDiagram
    participant Admin as Master Admin + Verifying Officer
    participant ML110 as ML110 Core Server
    participant Vault as Backup Vault (.afsbkp)
    participant Edge as Gate Workstations (x5)

    Admin->>ML110: Upload signed release.afspkg + X-Approver-Biometric-Ticket
    ML110->>ML110: Verify Ed25519 signature + SHA-256 + tar-slip/zip-bomb checks
    ML110->>Vault: Create mandatory pre-upgrade encrypted .afsbkp snapshot
    ML110->>ML110: Stage payload & execute 5-point internal smoke gate
    alt Smoke Gate Fails
        ML110->>ML110: Clean staging, keep active version, log SOFTWARE_UPGRADE_AUTO_ROLLED_BACK
    else Smoke Gate Passes
        ML110->>ML110: Promote release to ACTIVE_LIVE & log SOFTWARE_UPGRADE_ACTIVATED
        Edge->>ML110: Poll /api/v1/system-updates/edge/target-release
        Edge->>ML110: Download .afspkg over LAN
        Edge->>Edge: Independently verify Ed25519 signature against pinned pubkey & stage atomically
        Edge->>ML110: Report upgraded software_version in heartbeat
    end
```

---

## 3. Low-Level Design (LLD)

### 3.1 Core Modules (`apps/core_server/`)
- **Security (`security/`):**
  - `crypto_vault.py`: AES-256-GCM envelope encryption (`KEY_ID:NONCE:CIPHERTEXT:TAG` with explicit AAD context binding and dual-key rotation via `ACTIVE_KEY_ID` + `RETIRED_ENCRYPTION_KEYS`).
  - `auth_rbac.py`: Argon2id credential verification, HS256 operator tokens, `X-Edge-Node-Token` / `X-Wall-Kiosk-Token` separation, and 5-role capability enforcement (`MASTER_ADMIN`, `PASS_AUTHORIZER`, `DATA_FEEDER`, `GATE_SENTRY`, `COMMAND_VIEWER`).
  - `approver_stamp.py`: Live Verifying Officer biometric ticket issuance (`60s` TTL, single-use replay rejection in Valkey/store).
  - `release_signer.py`: Offline Ed25519 (`AFS-SULUR-RELEASE-V1:` domain separator) canonical manifest signing & verification, tar-slip/symlink/hardlink/device/250 MiB zip-bomb protection.
- **Services (`services/`):**
  - `adms_ingestion_service.py`: Raw ATTLOG parser, Dual-ID resolver, Gate Access Window & Custom Policy evaluator, 60-second anti-passback/dedup cooldown, partitioned `GateTransaction` writer.
  - `ha_backup_service.py`: Serialized table export + audit tip seal -> AES-256-GCM `.afsbkp` snapshot, 200-day retention pruning guard, non-destructive in-memory Restore Drill verifier.
  - `usb_update_service.py`: Transactional `.afspkg` inspection, pre-flight `.afsbkp` creation, 5-point smoke gate (`db_connectivity_probe`, `staged_payload_integrity_probe`, `policy_cache_readiness_probe`, `forensic_audit_chain_probe`, `core_parsers_self_test`), automatic rollback, explicit operator rollback, and LAN edge target distribution.
  - `sbom_compliance_service.py`: Offline CycloneDX 1.5 SBOM builder enumerating Python PyPI distributions, npm UI dependencies, and SHA-256 hashes of every asset under `ui_dist/`.

### 3.2 Edge Agent Modules (`apps/edge_agent/`)
- `hardware/qr_reader_adapter.py`: Offline UIDAI/PAN/AFS1 QR parser operating exclusively in volatile RAM, scrubbing raw 12-digit Aadhaar strings via `[Aadhaar Redacted]`.
- `hardware/adb_ba_adapter.py`: Subprocess-hardened (`shell=False`, strict device serial regex, timeout protection) Android `ABA-2380A / SC806` BIFF8 `.xls` record extractor.
- `hardware/anpr_edge_adapter.py`: Gate ANPR frame/plate pre-evaluator and debounce filter.
- `upstream_bridge.py`: Live-first upstream delivery with automatic fallback to encrypted `edge_outbox_queue`.
- `sync_worker.py`: Cold-boot & reconnect cycle: **Outbox Flush First -> Paginated Delta Pull -> `.afsbkp` HDD Mirror -> LAN `.afspkg` Auto-Upgrade -> Heartbeat**.

---

## 4. Cryptographic Standards & DPDP Act 2023 Matrix

| Control Area | Algorithm / Mechanism | Scope / Invariant |
|---|---|---|
| Data at Rest | **AES-256-GCM** (NIST SP 800-38D) | Biometric templates, identity supporting docs, `.afsbkp` vaults, edge outbox payloads, with AAD binding |
| Software Integrity | **Ed25519** (RFC 8032) + SHA-256 | Pen-drive `.afspkg` manifests verified independently on ML110 AND every Workstation PC |
| Forensic Audit Trail | **SHA-256 Chained Ledger** (`forensic_audit_ledger`) | Append-only `seq_no`, `prev_entry_hash`, canonical `payload_digest`, `entry_hash` |
| Pass / Operator Auth | **Argon2id** + HS256 JWT + Biometric Ticket | Live FRT Verifying Officer stamp required for approvals, policy updates, and upgrades |
| Privacy (DPDP-23) | Regex + Schema Redaction (`[Aadhaar Redacted]`) | Raw 12-digit Aadhaar/UIDAI IDs rejected at Pydantic boundaries and scrubbed from structured logs |

---

## 5. Standard Operating Procedure: Offline Patching & Rollback Policy

1. **Offline Package Generation (Air-Gapped Build Machine)**
   - Generate Ed25519 keypair once: `python -m infra.usb_updater.build_afspkg_cli keygen --out-private release.priv --out-public release.pub`.
   - Pin public key on ML110 & workstations via `RELEASE_ED25519_PUBKEY_B64`.
   - Package & sign release bundle: `python -m infra.usb_updater.build_afspkg_cli build --source-dir dist_stage --output afs-sulur-1.0.1.afspkg --version 1.0.1 --private-key-file release.priv --alembic-head 0012_software_releases_and_rollouts --notes "Maintenance patch"`.
2. **Station Deployment via `System HA, Backups & USB Upgrade`**
   - Authenticate as `MASTER_ADMIN`, upload `.afspkg` from sanitized USB media, inspect Ed25519 verification badge and payload manifest, then obtain live **Verifying Officer Biometric Stamp** (`SYSTEM_UPGRADE`) to apply.
   - Server automatically creates a pre-upgrade `.afsbkp` backup, validates migrations via Expand-and-Contract discipline, and runs the 5-point smoke gate. Any failure auto-rolls back without human intervention.
3. **Zero-Walk LAN Propagation**
   - All 5 workstations detect the activated target release during their periodic `EdgeSyncWorker` heartbeat cycle, download `.afspkg`, independently verify its Ed25519 signature, extract atomically, and report the new version.
4. **SBOM & CERT-In Compliance Export**
   - Export offline CycloneDX 1.5 JSON directly from **System HA, Backups & USB Upgrade** or `GET /api/v1/system-updates/compliance/sbom.json`.
