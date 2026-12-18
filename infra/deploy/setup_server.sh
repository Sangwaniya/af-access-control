#!/usr/bin/env bash
set -euo pipefail

# AFS Sulur HPE ML110 / Ubuntu Server Setup Script (Idempotent & SSH-Safe)
# Works from USB stick OR laptop SSH push, preserves existing DB/secrets,
# hands NIC safely to NetworkManager + Cockpit (:9090), installs all offline deps,
# and exports all 5 workstation station-profiles/*.env.

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo: sudo bash setup_server.sh [OPTIONS]" >&2
  exit 1
fi
trap '' HUP

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUNDLE_PATH="${SCRIPT_DIR}/afs-bundle.tar.gz"
PUBKEY_FILE="${SCRIPT_DIR}/release_pubkey.txt"
PROFILES_OUT_DIR="${SCRIPT_DIR}/station-profiles"
FRT1_SN=""
SERVER_IP=""
GATEWAY=""
DNS_SERVERS=""
WKS_PREFIX=""
FIRST_WKS_IP=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server-ip)
      SERVER_IP="${2:?Missing --server-ip}"
      shift 2
      ;;
    --gateway)
      GATEWAY="${2:?Missing --gateway}"
      shift 2
      ;;
    --dns)
      DNS_SERVERS="${2:?Missing --dns}"
      shift 2
      ;;
    --wks-prefix)
      WKS_PREFIX="${2:?Missing --wks-prefix}"
      shift 2
      ;;
    --first-wks-ip)
      FIRST_WKS_IP="${2:?Missing --first-wks-ip}"
      shift 2
      ;;
    --frt1-serial)
      FRT1_SN="${2:?Missing --frt1-serial}"
      shift 2
      ;;
    --bundle)
      BUNDLE_PATH="${2:?Missing --bundle}"
      shift 2
      ;;
    --pubkey-file)
      PUBKEY_FILE="${2:?Missing --pubkey-file}"
      shift 2
      ;;
    --profiles-dir)
      PROFILES_OUT_DIR="${2:?Missing --profiles-dir}"
      shift 2
      ;;
    --help|-h)
      echo "Usage: sudo bash setup_server.sh [--server-ip 192.168.137.10] [--wks-prefix 192.168.137] [--first-wks-ip 192.168.137.20] [--frt1-serial HHB5262900075]"
      exit 0
      ;;
    *)
      if [[ -z "${FRT1_SN}" && "$1" != -* ]]; then
        FRT1_SN="$1"
        shift
      else
        echo "Unknown option: $1" >&2
        exit 1
      fi
      ;;
  esac
done

if [[ ! -f "${BUNDLE_PATH}" ]]; then
  echo "ERROR: Missing software bundle at ${BUNDLE_PATH}" >&2
  exit 1
fi
if [[ ! -f "${PUBKEY_FILE}" ]]; then
  echo "ERROR: Missing Ed25519 public key at ${PUBKEY_FILE}" >&2
  exit 1
fi

IFACE="$(ip -o link show up | awk -F': ' '$2 ~ /^(en|eth)/ {print $2; exit}')"
if [[ -z "${IFACE}" ]]; then
  IFACE="$(ip -o link show | awk -F': ' '$2 ~ /^(en|eth)/ {print $2; exit}')"
fi
CURRENT_IP_CIDR="$(ip -4 -o addr show dev "${IFACE}" 2>/dev/null | awk '{print $4; exit}' || true)"
CURRENT_IP="${CURRENT_IP_CIDR%%/*}"

SERVER_IP="${SERVER_IP:-${CURRENT_IP:-192.168.137.10}}"
if [[ -z "${WKS_PREFIX}" ]]; then
  WKS_PREFIX="${SERVER_IP%.*}"
fi
if [[ -z "${FIRST_WKS_IP}" ]]; then
  if [[ "${WKS_PREFIX}" == "192.168.137" ]]; then
    FIRST_WKS_IP="192.168.137.20"
  else
    FIRST_WKS_IP="${WKS_PREFIX}.21"
  fi
fi

PUBKEY_B64="$(tr -d '[:space:]' < "${PUBKEY_FILE}")"

echo "=== [1/6] Installing Core Packages, Docker CE, Postgres Client, Caddy, Chrony & Cockpit (:9090) ==="
export DEBIAN_FRONTEND=noninteractive
timedatectl set-timezone Asia/Kolkata
apt-get -o DPkg::Lock::Timeout=120 update -y
apt-get -o DPkg::Lock::Timeout=120 install -y \
  ca-certificates curl gnupg git make jq tar zstd openssl \
  build-essential pkg-config libpq-dev libssl-dev libffi-dev \
  python3 python3-venv python3-pip python3-dev postgresql-client \
  network-manager cockpit cockpit-networkmanager caddy chrony ufw openssh-server

if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu $(. /etc/os-release && echo "${VERSION_CODENAME}") stable" > /etc/apt/sources.list.d/docker.list
  apt-get -o DPkg::Lock::Timeout=120 update -y
  apt-get -o DPkg::Lock::Timeout=120 install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi
systemctl enable --now docker

echo "=== [2/6] Migrating Netplan -> NetworkManager + Cockpit UI (:9090) Without Dropping SSH ==="
mkdir -p /etc/NetworkManager/conf.d /etc/NetworkManager/system-connections /etc/netplan/backup-netplan
rm -f /etc/NetworkManager/conf.d/10-globally-managed-devices.conf
cat << 'NM_CONF' > /etc/NetworkManager/conf.d/99-afs-managed.conf
[keyfile]
unmanaged-devices=interface-name:veth*;interface-name:docker*;interface-name:br-*;interface-name:virbr*
NM_CONF

if [[ -n "${IFACE}" ]]; then
  CURRENT_GW="$(ip route show default dev "${IFACE}" 2>/dev/null | awk '/default/{print $3; exit}' || true)"
  EFFECTIVE_GW="${GATEWAY:-${CURRENT_GW}}"
  EFFECTIVE_DNS="${DNS_SERVERS:-${EFFECTIVE_GW:+${EFFECTIVE_GW};8.8.8.8;}}"
  ADDR_LINE="${SERVER_IP}/24"
  if [[ -n "${CURRENT_IP_CIDR}" && "${CURRENT_IP}" != "${SERVER_IP}" ]]; then
    ADDR_LINE="${SERVER_IP}/24,${CURRENT_IP_CIDR}"
  fi

  if ! ls /etc/NetworkManager/system-connections/*.nmconnection >/dev/null 2>&1; then
    CONN_UUID="$(cat /proc/sys/kernel/random/uuid)"
    cat << NMCONN > /etc/NetworkManager/system-connections/AFS-Server-LAN.nmconnection
[connection]
id=AFS-Server-LAN
uuid=${CONN_UUID}
type=ethernet
interface-name=${IFACE}
autoconnect=true

[ethernet]

[ipv4]
method=manual
address1=${ADDR_LINE}${EFFECTIVE_GW:+,${EFFECTIVE_GW}}
${EFFECTIVE_DNS:+dns=${EFFECTIVE_DNS}}

[ipv6]
method=ignore
NMCONN
    chmod 600 /etc/NetworkManager/system-connections/AFS-Server-LAN.nmconnection
  fi
fi

for yf in /etc/netplan/*.yaml; do
  [[ -e "${yf}" ]] || break
  if [[ "$(basename "${yf}")" != "01-network-manager-all.yaml" ]]; then
    mv -f "${yf}" /etc/netplan/backup-netplan/
  fi
done
cat << 'NP_CONF' > /etc/netplan/01-network-manager-all.yaml
network:
  version: 2
  renderer: NetworkManager
NP_CONF
chmod 600 /etc/netplan/01-network-manager-all.yaml

systemctl enable --now NetworkManager
systemctl restart NetworkManager
netplan apply || true
sleep 2

if [[ -n "${IFACE}" ]]; then
  if [[ -f /etc/NetworkManager/system-connections/AFS-Server-LAN.nmconnection ]]; then
    nmcli con load /etc/NetworkManager/system-connections/AFS-Server-LAN.nmconnection || true
  fi
  nmcli dev set "${IFACE}" managed yes || true
  CON="$(nmcli -t -f NAME,DEVICE con show --active | awk -F: -v dev="${IFACE}" '$2==dev {print $1; exit}' || true)"
  if [[ -z "${CON}" ]]; then
    CON="$(nmcli -t -f NAME,DEVICE con show | awk -F: -v dev="${IFACE}" '$2==dev {print $1; exit}' || true)"
  fi
  if [[ -z "${CON}" ]] && nmcli -t -f NAME con show | grep -qx "AFS-Server-LAN"; then
    CON="AFS-Server-LAN"
  fi
  if [[ -n "${CON}" ]]; then
    if ! nmcli -g ipv4.addresses con show "${CON}" | grep -q "${SERVER_IP}"; then
      nmcli con mod "${CON}" +ipv4.addresses "${SERVER_IP}/24" connection.autoconnect yes || true
    fi
    nmcli con up "${CON}" || true
  fi
  systemctl disable --now systemd-networkd systemd-networkd.socket systemd-networkd-wait-online >/dev/null 2>&1 || true
fi

if grep -qE '[[:space:]]afs-core\.lan([[:space:]]|$)' /etc/hosts; then
  sed -i -E "s/^.*[[:space:]]afs-core\.lan([[:space:]]|$).*/${SERVER_IP} afs-core.lan/" /etc/hosts
else
  echo "${SERVER_IP} afs-core.lan" >> /etc/hosts
fi
systemctl enable --now cockpit.socket

echo "=== [3/6] Starting PostgreSQL 16 + Valkey 7.2 (Preserving Existing Data) ==="
mkdir -p /opt/afs-sulur /var/lib/afs-sulur/{postgres,valkey,backups,releases} /etc/afs-sulur
if [[ ! -f /etc/afs-sulur/secrets.env ]]; then
  PG_PASS="$(openssl rand -hex 20)"
  MASTER_KEY="$(openssl rand -base64 32)"
  AUTH_SEC="$(openssl rand -hex 32)"
  cat << ENV_EOF > /etc/afs-sulur/secrets.env
APP_ENV=production
STATION_CODE=AFS-SULUR-43WG
TIMEZONE=Asia/Kolkata
AUTO_BOOT_RECONCILE=true
POSTGRES_USER=afs_core
POSTGRES_PASSWORD=${PG_PASS}
POSTGRES_DB=afs_sulur
DATABASE_URL=postgresql+asyncpg://afs_core:${PG_PASS}@127.0.0.1:5432/afs_sulur
VALKEY_URL=redis://127.0.0.1:6379/0
MASTER_ENCRYPTION_KEY_B64=${MASTER_KEY}
ACTIVE_KEY_ID=k1
AUTH_TOKEN_SECRET=${AUTH_SEC}
BACKUP_VAULT_DIR=/var/lib/afs-sulur/backups
BACKUP_RETENTION_DAYS=200
RELEASE_STAGING_DIR=/var/lib/afs-sulur/releases
RELEASE_ED25519_PUBKEY_B64=${PUBKEY_B64}
ENV_EOF
  chmod 600 /etc/afs-sulur/secrets.env
elif ! grep -q '^RELEASE_ED25519_PUBKEY_B64=' /etc/afs-sulur/secrets.env; then
  echo "RELEASE_ED25519_PUBKEY_B64=${PUBKEY_B64}" >> /etc/afs-sulur/secrets.env
fi

set -a && source /etc/afs-sulur/secrets.env && set +a

# Auto-size Postgres shared memory cleanly based on host RAM
TOTAL_MEM_GB="$(awk '/MemTotal/ {printf "%d", $2/1024/1024}' /proc/meminfo)"
if [[ "${TOTAL_MEM_GB}" -ge 28 ]]; then
  PG_SHARED_BUFFERS="4GB"
  PG_EFFECTIVE_CACHE="16GB"
  PG_SHM_SIZE="6g"
elif [[ "${TOTAL_MEM_GB}" -ge 14 ]]; then
  PG_SHARED_BUFFERS="2GB"
  PG_EFFECTIVE_CACHE="8GB"
  PG_SHM_SIZE="3g"
else
  PG_SHARED_BUFFERS="512MB"
  PG_EFFECTIVE_CACHE="2GB"
  PG_SHM_SIZE="1g"
fi

docker pull postgres:16-bookworm || docker image inspect postgres:16-bookworm >/dev/null 2>&1
docker pull valkey/valkey:7.2-bookworm || docker image inspect valkey/valkey:7.2-bookworm >/dev/null 2>&1

systemctl stop afs-core.service >/dev/null 2>&1 || true
docker stop -t 15 afs-postgres afs-valkey >/dev/null 2>&1 || true
docker rm -f afs-postgres afs-valkey 2>/dev/null || true
docker run -d --name afs-postgres --restart always --shm-size="${PG_SHM_SIZE}" -p 127.0.0.1:5432:5432 \
  -e POSTGRES_USER="${POSTGRES_USER}" -e POSTGRES_PASSWORD="${POSTGRES_PASSWORD}" -e POSTGRES_DB="${POSTGRES_DB}" \
  -v /var/lib/afs-sulur/postgres:/var/lib/postgresql/data postgres:16-bookworm \
  -c shared_buffers="${PG_SHARED_BUFFERS}" -c effective_cache_size="${PG_EFFECTIVE_CACHE}" -c timezone=Asia/Kolkata

docker run -d --name afs-valkey --restart always -p 127.0.0.1:6379:6379 \
  -v /var/lib/afs-sulur/valkey:/data valkey/valkey:7.2-bookworm valkey-server --appendonly yes

for _ in {1..40}; do
  pg_isready -h 127.0.0.1 -p 5432 -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" >/dev/null 2>&1 && break
  sleep 1
done
pg_isready -h 127.0.0.1 -p 5432 -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" >/dev/null
docker exec afs-postgres psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -c "CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS btree_gist;" >/dev/null
docker exec afs-postgres psql -U "${POSTGRES_USER}" -d "${POSTGRES_DB}" -c "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(128) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)); ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128);" >/dev/null

echo "=== [4/6] Extracting AFS Core Bundle & Installing Python Dependencies ==="
rm -rf /opt/afs-sulur/apps/core_server/ui_dist
tar -xzf "${BUNDLE_PATH}" -C /opt/afs-sulur
if [[ ! -d /opt/afs-sulur/.venv ]]; then
  python3 -m venv /opt/afs-sulur/.venv
  if [[ -d "${SCRIPT_DIR}/wheelhouse" ]]; then
    /opt/afs-sulur/.venv/bin/pip install --no-index --find-links "${SCRIPT_DIR}/wheelhouse" pip wheel || true
  else
    /opt/afs-sulur/.venv/bin/pip install --upgrade pip wheel || true
  fi
fi
if [[ -d "${SCRIPT_DIR}/wheelhouse" ]]; then
  /opt/afs-sulur/.venv/bin/pip install --no-index --find-links "${SCRIPT_DIR}/wheelhouse" hatchling -e /opt/afs-sulur "aiosqlite>=0.20.0"
elif ! /opt/afs-sulur/.venv/bin/pip install hatchling -e /opt/afs-sulur "aiosqlite>=0.20.0"; then
  /opt/afs-sulur/.venv/bin/python -c "import core_server, shared_contracts, alembic, fastapi, aiosqlite, hatchling"
  /opt/afs-sulur/.venv/bin/pip install --no-build-isolation --no-deps -e /opt/afs-sulur
fi

cd /opt/afs-sulur && /opt/afs-sulur/.venv/bin/alembic upgrade head

echo "=== [5/6] Configuring Caddy (:80, :88, :443), Chrony NTP, Systemd Units & UFW ==="
cat << CADDY_EOF > /etc/caddy/Caddyfile
{
    auto_https disable_redirects
}

:80, :88 {
    reverse_proxy 127.0.0.1:8000
}

https://${SERVER_IP}, https://10.43.10.10, https://192.168.137.10, https://afs-core.lan, https://localhost {
    tls internal
    reverse_proxy 127.0.0.1:8000 {
        flush_interval -1
    }
}
CADDY_EOF
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl enable --now caddy && systemctl reload caddy || systemctl restart caddy

cat << 'CHRONY_EOF' > /etc/chrony/conf.d/afs-sulur-airgap.conf
local stratum 10
allow 192.168.137.0/24
allow 10.43.0.0/16
allow 10.48.0.0/16
makestep 1.0 3
rtcsync
CHRONY_EOF
systemctl enable --now chrony && systemctl restart chrony

cat << 'SVC_EOF' > /etc/systemd/system/afs-core.service
[Unit]
Description=AFS Sulur Core Command Server
After=network-online.target docker.service
Requires=docker.service

[Service]
Type=simple
WorkingDirectory=/opt/afs-sulur
EnvironmentFile=/etc/afs-sulur/secrets.env
ExecStart=/opt/afs-sulur/.venv/bin/uvicorn core_server.main:app --host 0.0.0.0 --port 8000 --workers 1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
SVC_EOF

cat << 'BKSVC_EOF' > /etc/systemd/system/afs-nightly-backup.service
[Unit]
Description=AFS Sulur Nightly AES-256-GCM .afsbkp Snapshot, Restore Drill & 200-Day Prune
After=afs-core.service docker.service
Requires=docker.service

[Service]
Type=oneshot
WorkingDirectory=/opt/afs-sulur
EnvironmentFile=/etc/afs-sulur/secrets.env
ExecStart=/opt/afs-sulur/.venv/bin/python -m core_server.services.ha_backup_service
StandardOutput=journal
StandardError=journal
BKSVC_EOF

cat << 'BKTIM_EOF' > /etc/systemd/system/afs-nightly-backup.timer
[Unit]
Description=AFS Sulur 02:15 IST Daily Encrypted Backup Timer

[Timer]
OnCalendar=*-*-* 02:15:00
Persistent=true
RandomizedDelaySec=0
Unit=afs-nightly-backup.service

[Install]
WantedBy=timers.target
BKTIM_EOF

if [[ -f "${SCRIPT_DIR}/afs-set-ip.sh" ]]; then
  install -m 0755 "${SCRIPT_DIR}/afs-set-ip.sh" /usr/local/bin/afs-set-ip
fi

systemctl daemon-reload
systemctl enable --now afs-core.service afs-nightly-backup.timer
systemctl restart afs-core.service
for _ in {1..30}; do
  curl -fsS http://127.0.0.1:8000/api/v1/system/health >/dev/null 2>&1 && break
  sleep 1
done

ufw allow 22/tcp >/dev/null
ufw allow 80/tcp >/dev/null
ufw allow 88/tcp >/dev/null
ufw allow 443/tcp >/dev/null
ufw allow 8000/tcp >/dev/null
ufw allow 9090/tcp >/dev/null
ufw allow 123/udp >/dev/null
ufw --force enable

echo "=== [6/6] Seeding Admin/Windows/RFID & Minting Workstation Profiles ==="
mkdir -p "${PROFILES_OUT_DIR}"
/opt/afs-sulur/.venv/bin/python - << PY_EOF
import asyncio, os, pathlib, uuid
from datetime import datetime, timezone
import httpx
from sqlalchemy import select
from core_server.config import get_settings
from core_server.db import InfraManager
from core_server.models.operator import SystemOperator
from core_server.models.identity import DevicePinAllocator
from core_server.security.auth_rbac import hash_password
from shared_contracts.enums import SystemRole

FRT1_SN = "${FRT1_SN}".strip().upper()
SERVER_IP = "${SERVER_IP}"
WKS_PREFIX = "${WKS_PREFIX}"
FIRST_WKS_IP = "${FIRST_WKS_IP}"
PUBKEY_B64 = "${PUBKEY_B64}"
PROFILES_OUT_DIR = pathlib.Path("${PROFILES_OUT_DIR}")

PROFILES = [
    ("WKS-G2-MAIN",    "Main Gate Sentry Workstation",   "G2_MAIN",      "MAIN_GATE_WORKSTATION",     FIRST_WKS_IP,         True,  True,  True),
    ("WKS-G5-TECH",    "Tech Gate Sentry Workstation",   "G5_TECH",      "TECH_GATE_WORKSTATION",     f"{WKS_PREFIX}.22",   True,  True,  True),
    ("WKS-PASS-SEC",   "Pass Section Enrollment Desk",   "PASS_SECTION", "PASS_SECTION_WORKSTATION",  f"{WKS_PREFIX}.23",   False, False, False),
    ("WKS-G6-WELFARE", "Welfare & Reception Desk",       "G6_WELFARE",   "DATA_FEEDING_WORKSTATION",  f"{WKS_PREFIX}.24",   False, False, False),
    ("WKS-ADMIN-CMD",  "Station Command & Policy Desk",  "G2_MAIN",      "DATA_FEEDING_WORKSTATION",  f"{WKS_PREFIX}.25",   False, False, False),
]

async def main():
    infra = InfraManager(get_settings())
    try:
        async with infra.session_factory() as session:
            res = await session.execute(select(SystemOperator).where(SystemOperator.service_no == "ADMIN-01"))
            if res.scalar_one_or_none() is None:
                session.add(SystemOperator(
                    id=uuid.uuid4(),
                    service_no="ADMIN-01",
                    rank="WG CDR",
                    full_name="Station Master Admin",
                    role=SystemRole.MASTER_ADMIN,
                    password_hash=hash_password("Sulur@43Wing"),
                    can_approve_passes=True,
                    device_pin=100001,
                    is_active=True,
                    created_at=datetime.now(timezone.utc),
                ))
            ares = await session.execute(select(DevicePinAllocator).where(DevicePinAllocator.singleton_id == 1))
            alloc = ares.scalar_one_or_none()
            if alloc is None:
                session.add(DevicePinAllocator(singleton_id=1, last_allocated_pin=100100))
            elif alloc.last_allocated_pin < 100100:
                alloc.last_allocated_pin = 100100
            await session.commit()
    finally:
        await infra.engine.dispose()

    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", timeout=20.0) as c:
        lr = await c.post("/api/v1/auth/login", json={"service_no": "ADMIN-01", "password": "Sulur@43Wing"})
        lr.raise_for_status()
        tok = lr.json()["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}

        await c.post("/api/v1/visitors/rfid-cards/seed", headers=hdr)

        if FRT1_SN:
            dv = await c.post("/api/v1/devices", headers=hdr, json={
                "serial_number": FRT1_SN,
                "display_name": "Pass Section Counter 1",
                "gate_id": "PASS_SECTION",
                "lane_type": "PASS_COUNTER",
                "operational_mode": "PASS_GATE_ENROLL_IN",
                "duplicate_cooldown_sec": 60,
            })
            if dv.status_code not in (200, 201, 409):
                dv.raise_for_status()

        bio_status = (await c.get("/api/v1/auth/approver-biometric-status", headers=hdr)).json()
        devs = (await c.get("/api/v1/devices", headers=hdr)).json()
        enroll_dev = next(
            (
                d["serial_number"]
                for d in devs
                if d.get("is_enabled") and d.get("operational_mode") in {"PASS_GATE_ENROLL_IN", "ENROLLMENT_DESK"}
            ),
            None,
        )

        async def get_ticket(action: str) -> str:
            if bio_status.get("bootstrap_password_allowed"):
                r = await c.post("/api/v1/auth/approver-tickets/bootstrap-password", headers=hdr, json={
                    "service_no": "ADMIN-01",
                    "password": "Sulur@43Wing",
                    "action": action,
                })
                r.raise_for_status()
                return r.json()["ticket"]
            if enroll_dev is None:
                raise RuntimeError("No enabled PASS_GATE_ENROLL_IN/ENROLLMENT_DESK FRT found to mint approver ticket")
            approver_sn = (bio_status.get("enrolled_service_nos") or ["ADMIN-01"])[0]
            r = await c.post("/api/v1/auth/approver-tickets", headers=hdr, json={
                "device_serial": enroll_dev,
                "verify_method": "FACE",
                "action": action,
                "approver_service_no": approver_sn,
            })
            r.raise_for_status()
            return r.json()["ticket"]

        windows = (await c.get("/api/v1/access-windows", headers=hdr)).json()
        if not any(w.get("window_code") == "ALL-DAY" for w in windows):
            aw = await c.post("/api/v1/access-windows", headers={**hdr, "X-Approver-Biometric-Ticket": await get_ticket("ACCESS_WINDOW_MUTATION")}, json={
                "window_code": "ALL-DAY",
                "adms_timezone_id": 1,
                "display_name": "24x7 All Gates",
                "start_time_ist": "00:00:00",
                "end_time_ist": "23:59:00",
                "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
                "allowed_gate_ids": ["G1_TRICHY", "G2_MAIN", "G3_KADAMPADI", "G4_KV_SCHOOL", "G5_TECH", "G6_WELFARE", "G7_TARANG"],
            })
            if aw.status_code not in (200, 201, 409):
                aw.raise_for_status()

        for code, name, gate, role, ip, hot, ba, anpr in PROFILES:
            nr = await c.post("/api/v1/edge-sync/nodes/register", headers={**hdr, "X-Approver-Biometric-Ticket": await get_ticket("POLICY_GOVERNANCE_MUTATION")}, json={
                "workstation_code": code,
                "display_name": name,
                "assigned_gate_id": gate,
                "workstation_role": role,
                "lan_ip_address": ip,
                "is_hot_standby": hot,
                "ttl_days": 1825,
            })
            nr.raise_for_status()
            tv_gate = gate if gate != "PASS_SECTION" else "G2_MAIN"
            kr = await c.post("/api/v1/auth/kiosk-display-token", headers={**hdr, "X-Approver-Biometric-Ticket": await get_ticket("POLICY_GOVERNANCE_MUTATION")}, json={
                "gate_id": tv_gate,
                "ttl_days": 365,
                "workstation_label": f"{code}-TV",
            })
            kr.raise_for_status()
            cam_prefix = "G5" if gate == "G5_TECH" else "G2"
            env_text = f"""# Generated for {code} ({name})
AFS_STATIC_STATION_IP={ip}
AFS_EDGE_WORKSTATION_CODE={code}
AFS_EDGE_ASSIGNED_GATE_ID={gate}
AFS_EDGE_IS_HOT_STANDBY={'true' if hot else 'false'}
AFS_EDGE_CORE_SERVER_URL=http://{SERVER_IP}:8000
AFS_EDGE_EDGE_NODE_TOKEN={nr.json()['edge_node_token']}
AFS_EDGE_LOCAL_DB_PATH=/var/lib/afs-sulur-edge/edge_cache.sqlite3
AFS_EDGE_HDD_BACKUP_MIRROR_DIR=/var/lib/afs-sulur-edge/mirrors
AFS_EDGE_EDGE_RELEASE_STAGING_DIR=/var/lib/afs-sulur-edge/releases
AFS_EDGE_RELEASE_ED25519_PUBKEY_B64={PUBKEY_B64}
AFS_EDGE_MASTER_ENCRYPTION_KEY_B64={os.environ['MASTER_ENCRYPTION_KEY_B64']}
AFS_EDGE_AUTH_TOKEN_SECRET={os.environ['AUTH_TOKEN_SECRET']}
AFS_EDGE_ENABLE_BACKGROUND_SYNC_LOOP=true
AFS_EDGE_SYNC_INTERVAL_SEC=5
AFS_EDGE_ENABLE_LOCAL_QR_READER=true
AFS_EDGE_ENABLE_LOCAL_ADB_BA={'true' if ba else 'false'}
AFS_EDGE_ENABLE_LOCAL_ANPR={'true' if anpr else 'false'}
AFS_EDGE_ENABLE_LOCAL_SCANNER=true
AFS_EDGE_ENABLE_LOCAL_PRINTER=true
AFS_EDGE_ANPR_CAMERA_IDS=["{cam_prefix}_CAM_ENTRY_FRONT","{cam_prefix}_CAM_ENTRY_REAR"]
AFS_TV_WALL_GATE_ID={tv_gate}
AFS_WALL_KIOSK_TOKEN={kr.json()['kiosk_token']}
"""
            (PROFILES_OUT_DIR / f"{code}.env").write_text(env_text, encoding="utf-8")

asyncio.run(main())
PY_EOF

# Also mirror profiles into /etc/afs-sulur/station-profiles so laptop deployer can pull them later
mkdir -p /etc/afs-sulur/station-profiles
cp -f "${PROFILES_OUT_DIR}"/*.env /etc/afs-sulur/station-profiles/
chmod 600 /etc/afs-sulur/station-profiles/*.env

echo ""
echo "===================================================================="
echo " AFS SULUR CENTRAL SERVER READY (${SERVER_IP})"
echo "  - Console HTTP  : http://${SERVER_IP}:8000/login"
echo "  - Console HTTPS : https://${SERVER_IP}/login (PWA + Camera)"
echo "  - Cockpit GUI   : https://${SERVER_IP}:9090/network"
echo "  - IP Switcher   : sudo afs-set-ip server --ip 10.43.10.10/24"
echo "  - Profiles Dir  : ${PROFILES_OUT_DIR}"
echo "===================================================================="
