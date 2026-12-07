#!/usr/bin/env bash
# Emergency <3s NVMe PostgreSQL 16 Standby Promotion Script (WKS-G2-MAIN / WKS-G5-TECH)
# Triggered automatically by keepalived when ML110 Primary VIP 10.43.0.10 fails over.

set -euo pipefail

PG_CONTAINER="${AFS_STANDBY_CONTAINER:-afs-pg-standby}"
PG_USER="${POSTGRES_USER:-afs_admin}"
PG_DB="${POSTGRES_DB:-afs_sulur}"

logger -t afs-ha-failover "Initiating <3s PostgreSQL 16 NVMe hot-standby promotion on $(hostname)"

docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${PG_DB}" -tAc \
  "SELECT pg_promote(wait => true, wait_seconds => 3);" >/dev/null

# Verify read-write state within 3s SLA (15 x 200ms checks)
for _ in $(seq 1 15); do
  in_recovery="$(docker exec "${PG_CONTAINER}" psql -U "${PG_USER}" -d "${PG_DB}" -tAc "SELECT pg_is_in_recovery();")"
  if [[ "${in_recovery}" == "f" ]]; then
    logger -t afs-ha-failover "Standby promoted to read-write PRIMARY cleanly."
    exit 0
  fi
  sleep 0.2
done

logger -t afs-ha-failover "ERROR: Standby promotion did not leave recovery within 3 seconds."
exit 1
