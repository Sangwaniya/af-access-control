# CONSTITUTION — Air Force Station Sulur Unified Biometric, ANPR & Visitor Command Platform (`afs-sulur`)

**Project:** Trident Access Management (`afs-sulur`)  
**Rule:** Read this file before executing every task. Every code change, database migration, UI asset, and hardware integration MUST preserve all four architectural invariants below without exception.

---

## 1. 100% Air-Gapped Linux Stack

- **Central Server:** Ubuntu Server 24.04 LTS on HPE ProLiant ML110 Gen11 (Intel Xeon Bronze 3508U, 32 GB DDR5 RAM, single `1x 2TB` SATA HDD).
- **Edge Workstations (5 units):** Linux Mint 22 LTS (Intel Core i9-14900, 32 GB RAM, `1 TB` NVMe SSD + `1 TB` SATA HDD).
  - Main Gate and Tech Gate PCs run PostgreSQL 16 Hot-Standby Replicas on their `1 TB` NVMe SSDs, encrypted `pgBackRest` archives on their `1 TB` HDDs, and dual-HDMI outputs:
    - `HDMI-1`: 22" Sentry UI
    - `HDMI-2`: 55" Smart TV Kiosk (with TV Wi-Fi hardware/interface disabled)
- **Strictly Forbidden:**
  - Any external internet calls at runtime or build-time dependency lookups
  - Google Fonts, external CDNs, or remote JavaScript/CSS assets
  - Windows `.exe` binaries or `zkemkeeper.dll` COM bridges
  - Cloud SDKs, telemetry beacons, or remote SaaS webhooks

---

## 2. Hardware Protocol (Native Linux eSSL ADMS HTTP Push/Pull)

- **Fleet Communication:** 38x eSSL Earth Face Pro terminals communicate outbound over HTTP using native ADMS endpoints:
  - `/iclock/cdata`
  - `/iclock/getrequest`
  - `/iclock/devicecmd`
- **ADMS Wire Rules:**
  - Command IDs (`C:<id>:...`) MUST be positive 32-bit integers (`1 .. 2_147_483_647`).
  - Table names MUST be lowercase (`user`, `biodata`, `biophoto`, `userauthorize`, `timezone`).
  - Payload field keys MUST be mixed-case and separated strictly by `\t` (TAB).
  - Terminal clock MUST remain locked to IST (`TimeZone=330`, `Asia/Kolkata`).
  - Downstream server responses MUST be paginated well below the `4 MB` (`-15106`) firmware ceiling.
- **Dual-ID Mapping:**
  - Hardware `Pin` is strictly a sequential positive 32-bit integer (`100001+`) stored and mapped in PostgreSQL to authentic Service Numbers + category suffixes (`.F`, `.S`, `.G`, `.C`).

---

## 3. Core Gate & Pass-Gate Operational Physics

- **Device Registry & Naming:**
  - Devices bind by immutable `serial_number` (plus `mac_address` to survive `Gumti` indoor rain-docking IP swaps without triggering false tamper alerts).
  - Devices expose server-editable `display_name`, `gate_id`, `lane_type`, and `operational_mode` (`BIDIRECTIONAL_GATE`, `PASS_GATE_ENROLL_IN`, `ENROLLMENT_DESK`, `HANDHELD_ROAMING`, `DORMANT_STANDBY`).
- **Universal Bi-Directional 60-Second Cooldown:**
  - Every `BIDIRECTIONAL_GATE` device handles both `IN` and `OUT`.
  - If an authenticated user scans again within `duplicate_cooldown_sec` (default `60` seconds, configurable via policy), reject the state flip, log `decision = DUPLICATE_IGNORED`, and preserve the current `presence_state` (`INSIDE` or `OUTSIDE`).
  - Scans at `>= duplicate_cooldown_sec` (default `>= 60` seconds) automatically toggle to the opposite of the user's last accepted state (`IN` <-> `OUT`).
- **Pass Gate Dual-Biometric Approval + Immediate First `IN` (`PASS_GATE_ENROLL_IN`):**
  - Creating, activating, or renewing a pass at Pass Gate requires a live `FACE` or `FINGERPRINT` scan from an authorized Approver (`CAN_APPROVE_PASS` role, PIN/RFID bypass disabled).
  - Permanently store and return `ApprovalLineage` (`approved_by_id`, name, rank, service number, biometric method, device display name, timestamp, plus `last_renewed_by`) on all user detail views.
  - Upon approval at Pass Gate, automatically log the new user's initial transaction as `ACCEPTED_IN` and arm their 60-second duplicate cooldown.
- **Server-Controlled `Gate x Time-Window` Access Matrix:**
  - Admins grant/revoke gate access and time windows per user, category, or group from the Server UI.
  - The server translates matrix rules into per-device ADMS `timezone` + two-step `userauthorize` (`DELETE` then `UPDATE`) or `DATA DELETE user` commands queued per device `serial_number` (including offline battery handheld watermark queues).

---

## 4. Storage Efficiency, Privacy & Zero-Downtime Upgrades

- **Partitioned Logs & Tamper-Evident Ledger:**
  - Store all gate attempts, punches, and approvals in monthly range-partitioned `gate_transactions` (`PARTITION BY RANGE (event_time)`) with idempotent `event_uid` deduplication.
  - Store security and configuration mutations in an append-only SHA-256 hash-chained `forensic_audit_ledger` protected by PostgreSQL `UPDATE`/`DELETE` rejection triggers.
- **DPDP-23 Privacy:**
  - Never store, log, or echo raw Aadhaar, RRN, or MyNumber digits anywhere.
  - Scrub matching identifier keys and Aadhaar-like digit sequences in memory and structured logs to `[Aadhaar Redacted]`.
  - Encrypt biometric templates, photos, and sensitive payloads at rest with `AES-256-GCM`.
- **Expand-and-Contract Migrations:**
  - Alembic migrations MUST NEVER drop or rename live columns destructively in the same release version, ensuring Ed25519-signed `.afspkg` pen-drive updates can roll back cleanly with zero downtime.
