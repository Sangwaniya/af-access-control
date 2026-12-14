param(
    [ValidateSet("SetupAll", "SetupServer", "UpdateSoftware", "UpdateServer", "BuildUsbUpdate", "InstallDesktopApp", "InstallShortcuts", "Status")]
    [string]$Action = "SetupAll",
    [string]$ServerUser = "afs-admin",
    [string]$WorkstationUser = "pc2",
    [string]$ServerIp = "192.168.137.10",
    [string]$WorkstationIp = "192.168.137.20",
    [string]$SshServerIp = "",
    [string]$SshWorkstationIp = "",
    [string]$Frt1Serial = "HHB5262900075",
    [string]$Version = "1.0.1"
)

$ErrorActionPreference = "Stop"
if ([string]::IsNullOrWhiteSpace($SshServerIp)) { $SshServerIp = $ServerIp }
if ([string]::IsNullOrWhiteSpace($SshWorkstationIp)) { $SshWorkstationIp = $WorkstationIp }
Set-Location $PSScriptRoot
New-Item -ItemType Directory -Force -Path ".\dist" | Out-Null

function Invoke-RemoteBash([string]$TargetUser, [string]$TargetIp, [string]$ScriptBody) {
    $CleanLf = $ScriptBody.Replace("`r`n", "`n") + "`n"
    $CleanLf | ssh "$TargetUser@$TargetIp" "tr -d '\r' | sudo bash -se"
    if ($LASTEXITCODE -ne 0) { throw "Remote execution failed on $TargetUser@$TargetIp" }
}

function Build-LocalBundle {
    Write-Host "==> [Laptop] Typechecking, building offline React UI (ui_dist) & packaging repo..." -ForegroundColor Cyan
    npm.cmd --prefix apps/web_console run typecheck
    if ($LASTEXITCODE -ne 0) { throw "UI typecheck failed" }
    npm.cmd --prefix apps/web_console run build
    if ($LASTEXITCODE -ne 0) { throw "UI build failed" }

    if (Test-Path ".\dist\afs-bundle.tar.gz") { Remove-Item ".\dist\afs-bundle.tar.gz" -Force }
    tar.exe -czf ".\dist\afs-bundle.tar.gz" `
        --exclude=".venv" --exclude="node_modules" --exclude=".git" `
        --exclude="__pycache__" --exclude="*.db" --exclude="dist" `
        --exclude=".pytest_cache" --exclude=".mypy_cache" --exclude=".ruff_cache" `
        apps packages alembic alembic.ini pyproject.toml infra simulators
    if ($LASTEXITCODE -ne 0) { throw "Tar bundle failed" }
}

if ($Action -eq "Status") {
    Write-Host "--- SERVER ($ServerUser@$SshServerIp) ---" -ForegroundColor Green
    ssh "$ServerUser@$SshServerIp" "curl -sS http://127.0.0.1:8000/api/v1/system/health && echo ''"
    Write-Host "--- WORKSTATION ($WorkstationUser@$SshWorkstationIp) ---" -ForegroundColor Green
    ssh "$WorkstationUser@$SshWorkstationIp" "curl -sS http://127.0.0.1:8085/api/v1/edge/status && echo '' && adb devices -l"
    exit 0
}

if ($Action -eq "BuildUsbUpdate") {
    Build-LocalBundle
    $KeyFile = ".\dist\release_ed25519_keypair.DO_NOT_SHARE.json"
    if (-not (Test-Path $KeyFile)) {
        throw "Run -Action SetupAll once first so the Ed25519 signing keypair is initialized in $KeyFile"
    }
    .\.venv\Scripts\python.exe -m infra.usb_updater.build_afspkg_cli build `
        --version $Version `
        --key-file $KeyFile `
        --source-tar ".\dist\afs-bundle.tar.gz" `
        --out ".\dist\afs-sulur-$Version.afspkg"
    Write-Host "READY FOR PEN DRIVE: .\dist\afs-sulur-$Version.afspkg" -ForegroundColor Green
    exit 0
}

if ($Action -eq "InstallDesktopApp" -or $Action -eq "InstallShortcuts") {
    Write-Host "==> [Laptop] Fetching Trident LAN HTTPS Root CA from $ServerUser@$SshServerIp..." -ForegroundColor Cyan
    $CertScript = @"
curl -sk https://localhost >/dev/null 2>&1 || true
for i in {1..10}; do
  CA_PATH=`$(find /var/lib/caddy /root/.local /etc/caddy -name "root.crt" 2>/dev/null | head -n1)
  [ -n "`$CA_PATH" ] && break
  sleep 1
done
[ -n "`$CA_PATH" ] || { echo "Caddy local Root CA not found yet; run UpdateSoftware first" >&2; exit 1; }
cat "`$CA_PATH"
"@.Replace("`r`n", "`n")
    $CertPem = $CertScript | ssh "$ServerUser@$SshServerIp" "tr -d '\r' | sudo bash -se"
    if ($LASTEXITCODE -ne 0) { throw "Failed to download Caddy Root CA from $ServerUser@$SshServerIp" }
    $CertOut = ".\dist\afs-caddy-root.crt"
    ($CertPem -join "`n").Trim() | Set-Content -Path $CertOut -Encoding ascii
    $IsAdmin = ([Security.Principal.WindowsPrincipal][Security.Principal.WindowsIdentity]::GetCurrent()).IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)
    $CertStore = if ($IsAdmin) { "Cert:\LocalMachine\Root" } else { "Cert:\CurrentUser\Root" }
    Import-Certificate -FilePath $CertOut -CertStoreLocation $CertStore | Out-Null

    $Desktop = [Environment]::GetFolderPath("Desktop")
    $ZeroIpLinks = @(
        @{ Name = "Trident Biometric.url"; Path = "/biometric" },
        @{ Name = "Trident Workstation Home.url"; Path = "/home" },
        @{ Name = "Trident Docs.url"; Path = "/docs" },
        @{ Name = "Trident Logs.url"; Path = "/logs" }
    )
    foreach ($lnk in $ZeroIpLinks) {
        "[InternetShortcut]`r`nURL=https://trident.local$($lnk.Path)`r`n" | Set-Content -Path (Join-Path $Desktop $lnk.Name) -Encoding ascii
    }
    Write-Host "======================================================================" -ForegroundColor Green
    Write-Host " TRIDENT DESKTOP PWA CA & ZERO-IP SHORTCUTS INSTALLED!" -ForegroundColor Green
    Write-Host "  - Zero-IP Dashboard  : https://trident.local/biometric" -ForegroundColor Yellow
    Write-Host "  - Workstation Setup  : https://trident.local/home  (PWA + Gate/FRT Wizard)" -ForegroundColor Yellow
    Write-Host "  - Station Docs/Logs  : https://trident.local/docs  |  https://trident.local/logs" -ForegroundColor Yellow
    Write-Host "  - Fallback Direct IP : https://${ServerIp}/home" -ForegroundColor Cyan
    Write-Host "======================================================================" -ForegroundColor Green
    exit 0
}

# Generate Ed25519 Release Signing Keypair on Laptop once (Public key goes to Server + Workstation)
$KeyFile = ".\dist\release_ed25519_keypair.DO_NOT_SHARE.json"
if (-not (Test-Path $KeyFile)) {
    .\.venv\Scripts\python.exe -c "import json; from apps.core_server.security.release_signer import generate_ed25519_keypair; priv, pub = generate_ed25519_keypair(); open(r'$KeyFile','w').write(json.dumps({'private_key_b64': priv, 'public_key_b64': pub}))"
}
$KeyObj = Get-Content $KeyFile -Raw | ConvertFrom-Json
$PubKeyB64 = $KeyObj.public_key_b64

Build-LocalBundle

if ($Action -eq "SetupAll" -or $Action -eq "SetupServer") {
    Write-Host "==> [1/4] Provisioning Ubuntu Server ($ServerUser@$SshServerIp -> static $ServerIp): Static IP, Docker, Postgres 16, Valkey & Caddy..." -ForegroundColor Cyan
    Invoke-RemoteBash $ServerUser $SshServerIp @"
export DEBIAN_FRONTEND=noninteractive
timedatectl set-timezone Asia/Kolkata

# Make ServerIp/24 permanent across reboots without dropping the active SSH IP
IFACE=`$(ip -o link show up | awk -F': ' '`$2 ~ /^(en|eth)/ {print `$2; exit}')
[ -n "`$IFACE" ] || IFACE=`$(ip -o link show | awk -F': ' '`$2 ~ /^(en|eth)/ {print `$2; exit}')
ip addr add ${ServerIp}/24 dev "`$IFACE" 2>/dev/null || true
if systemctl is-active --quiet NetworkManager; then
  CON=`$(nmcli -t -f NAME,DEVICE con show --active | grep ":`${IFACE}`$" | cut -d: -f1 | head -n1)
  if [ -n "`$CON" ]; then
    nmcli con mod "`$CON" +ipv4.addresses ${ServerIp}/24 ipv4.may-fail yes || true
  fi
else
  cat << NET_EOF > /etc/netplan/99-afs-static.yaml
network:
  version: 2
  ethernets:
    `${IFACE}:
      dhcp4: true
      optional: true
      addresses:
        - ${ServerIp}/24
NET_EOF
  chmod 600 /etc/netplan/99-afs-static.yaml
fi

apt-get -o DPkg::Lock::Timeout=120 update -y
apt-get -o DPkg::Lock::Timeout=120 install -y ca-certificates curl gnupg git make jq tar zstd build-essential pkg-config libpq-dev libssl-dev libffi-dev python3 python3-venv python3-pip python3-dev postgresql-client caddy chrony avahi-daemon avahi-utils
hostnamectl set-hostname trident || true
systemctl enable --now avahi-daemon || true

if ! command -v docker >/dev/null 2>&1; then
  install -m 0755 -d /etc/apt/keyrings
  curl -fsSL https://download.docker.com/linux/ubuntu/gpg -o /etc/apt/keyrings/docker.asc
  chmod a+r /etc/apt/keyrings/docker.asc
  echo "deb [arch=`$(dpkg --print-architecture) signed-by=/etc/apt/keyrings/docker.asc] https://download.docker.com/linux/ubuntu `$(. /etc/os-release && echo "`$VERSION_CODENAME") stable" > /etc/apt/sources.list.d/docker.list
  apt-get -o DPkg::Lock::Timeout=120 update -y
  apt-get -o DPkg::Lock::Timeout=120 install -y docker-ce docker-ce-cli containerd.io docker-compose-plugin
fi
systemctl enable --now docker

mkdir -p /opt/afs-sulur /var/lib/afs-sulur/postgres /var/lib/afs-sulur/valkey /var/lib/afs-sulur/backups /var/lib/afs-sulur/releases /etc/afs-sulur
if [ ! -f /etc/afs-sulur/secrets.env ]; then
  PG_PASS=`$(openssl rand -hex 20)
  MASTER_KEY=`$(openssl rand -base64 32)
  AUTH_SEC=`$(openssl rand -hex 32)
  cat << ENV_EOF > /etc/afs-sulur/secrets.env
APP_ENV=production
STATION_CODE=AFS-SULUR-43WG
TIMEZONE=Asia/Kolkata
AUTO_BOOT_RECONCILE=true
POSTGRES_USER=afs_core
POSTGRES_PASSWORD=`${PG_PASS}
POSTGRES_DB=afs_sulur
DATABASE_URL=postgresql+asyncpg://afs_core:`${PG_PASS}@127.0.0.1:5432/afs_sulur
VALKEY_URL=redis://127.0.0.1:6379/0
MASTER_ENCRYPTION_KEY_B64=`${MASTER_KEY}
ACTIVE_KEY_ID=k1
AUTH_TOKEN_SECRET=`${AUTH_SEC}
BACKUP_VAULT_DIR=/var/lib/afs-sulur/backups
BACKUP_RETENTION_DAYS=200
RELEASE_STAGING_DIR=/var/lib/afs-sulur/releases
RELEASE_ED25519_PUBKEY_B64=${PubKeyB64}
ENV_EOF
  chmod 600 /etc/afs-sulur/secrets.env
fi

set -a && source /etc/afs-sulur/secrets.env && set +a
docker rm -f afs-postgres afs-valkey 2>/dev/null || true
docker run -d --name afs-postgres --restart always -p 127.0.0.1:5432:5432 \
  -e POSTGRES_USER="`$POSTGRES_USER" -e POSTGRES_PASSWORD="`$POSTGRES_PASSWORD" -e POSTGRES_DB="`$POSTGRES_DB" \
  -v /var/lib/afs-sulur/postgres:/var/lib/postgresql/data postgres:16-bookworm \
  -c shared_buffers=4GB -c effective_cache_size=16GB -c timezone=Asia/Kolkata

docker run -d --name afs-valkey --restart always -p 127.0.0.1:6379:6379 \
  -v /var/lib/afs-sulur/valkey:/data valkey/valkey:7.2-bookworm valkey-server --appendonly yes

for i in {1..20}; do docker exec afs-postgres pg_isready -U afs_core -d afs_sulur && break; sleep 1; done
docker exec afs-postgres psql -U afs_core -d afs_sulur -c "CREATE EXTENSION IF NOT EXISTS pgcrypto; CREATE EXTENSION IF NOT EXISTS btree_gist;"

cat << CADDY_EOF > /etc/caddy/Caddyfile
{
    auto_https disable_redirects
    on_demand_tls {
        interval 2m
        burst 20
    }
}

:80, :88 {
    reverse_proxy 127.0.0.1:8000
}

https://:443 {
    tls internal {
        on_demand
    }
    reverse_proxy 127.0.0.1:8000
}
CADDY_EOF
caddy validate --config /etc/caddy/Caddyfile
if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
  ufw allow 80/tcp >/dev/null || true
  ufw allow 88/tcp >/dev/null || true
  ufw allow 443/tcp >/dev/null || true
  ufw allow 8000/tcp >/dev/null || true
  ufw allow 5353/udp >/dev/null || true
  ufw allow 43430/udp >/dev/null || true
fi
systemctl enable --now caddy
systemctl reload caddy || systemctl restart caddy
curl -sk https://localhost >/dev/null 2>&1 || true
CA_PATH=`$(find /var/lib/caddy /root/.local /etc/caddy -name "root.crt" 2>/dev/null | head -n1)
if [ -n "`$CA_PATH" ]; then
  cp -f "`$CA_PATH" /etc/afs-sulur/afs-caddy-root.crt
  chmod 644 /etc/afs-sulur/afs-caddy-root.crt
  grep -q '^LOCAL_CA_CERT_PATH=' /etc/afs-sulur/secrets.env || echo 'LOCAL_CA_CERT_PATH=/etc/afs-sulur/afs-caddy-root.crt' >> /etc/afs-sulur/secrets.env
fi

cat << 'CHRONY_EOF' > /etc/chrony/conf.d/afs-sulur-airgap.conf
local stratum 10
allow 192.168.10.0/24
allow 192.168.137.0/24
allow 10.43.0.0/16
allow 10.48.0.0/16
makestep 1.0 3
rtcsync
CHRONY_EOF
systemctl enable --now chrony
systemctl restart chrony
"@
}

Write-Host "==> [2/4] Deploying Software Bundle & Running DB Migrations on Server ($ServerUser@$SshServerIp)..." -ForegroundColor Cyan
scp ".\dist\afs-bundle.tar.gz" "${ServerUser}@${SshServerIp}:/tmp/afs-bundle.tar.gz"
Invoke-RemoteBash $ServerUser $SshServerIp @"
mkdir -p /opt/afs-sulur
rm -rf /opt/afs-sulur/apps/core_server/ui_dist
tar -xzf /tmp/afs-bundle.tar.gz -C /opt/afs-sulur
if [ ! -d /opt/afs-sulur/.venv ]; then
  python3 -m venv /opt/afs-sulur/.venv
  /opt/afs-sulur/.venv/bin/pip install --upgrade pip wheel
fi
if ! /opt/afs-sulur/.venv/bin/python -c "import core_server, shared_contracts, alembic, fastapi, aiosqlite" >/dev/null 2>&1; then
  /opt/afs-sulur/.venv/bin/pip install -e /opt/afs-sulur "aiosqlite>=0.20.0"
elif /opt/afs-sulur/.venv/bin/python -c "import hatchling" >/dev/null 2>&1; then
  /opt/afs-sulur/.venv/bin/pip install --no-build-isolation --no-deps -e /opt/afs-sulur
fi

set -a && source /etc/afs-sulur/secrets.env && set +a
docker exec afs-postgres psql -U afs_core -d afs_sulur -c "CREATE TABLE IF NOT EXISTS alembic_version (version_num VARCHAR(128) NOT NULL, CONSTRAINT alembic_version_pkc PRIMARY KEY (version_num)); ALTER TABLE alembic_version ALTER COLUMN version_num TYPE VARCHAR(128);"
cd /opt/afs-sulur && /opt/afs-sulur/.venv/bin/alembic upgrade head

cat << 'SVC_EOF' > /etc/systemd/system/afs-core.service
[Unit]
Description=AFS Sulur Core Command Server
After=network-online.target docker.service
Requires=docker.service

[Service]
Type=simple
WorkingDirectory=/opt/afs-sulur
EnvironmentFile=/etc/afs-sulur/secrets.env
ExecStart=/opt/afs-sulur/.venv/bin/uvicorn apps.core_server.main:app --host 0.0.0.0 --port 8000 --workers 1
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
Description=AFS Sulur 02:15 IST Daily Encrypted Backup Timer (Runs Missed Job After Shutdown)

[Timer]
OnCalendar=*-*-* 02:15:00
Persistent=true
RandomizedDelaySec=0
Unit=afs-nightly-backup.service

[Install]
WantedBy=timers.target
BKTIM_EOF

systemctl daemon-reload
systemctl enable afs-core.service afs-nightly-backup.timer
systemctl start afs-nightly-backup.timer
systemctl restart afs-core.service

if command -v caddy >/dev/null 2>&1; then
cat << CADDY_EOF > /etc/caddy/Caddyfile
{
    auto_https disable_redirects
    on_demand_tls {
        interval 2m
        burst 20
    }
}

:80, :88 {
    reverse_proxy 127.0.0.1:8000
}

https://:443 {
    tls internal {
        on_demand
    }
    reverse_proxy 127.0.0.1:8000
}
CADDY_EOF
caddy validate --config /etc/caddy/Caddyfile
  if command -v ufw >/dev/null 2>&1 && ufw status | grep -q "Status: active"; then
    ufw allow 80/tcp >/dev/null || true
    ufw allow 88/tcp >/dev/null || true
    ufw allow 443/tcp >/dev/null || true
    ufw allow 8000/tcp >/dev/null || true
    ufw allow 5353/udp >/dev/null || true
    ufw allow 43430/udp >/dev/null || true
  fi
  systemctl enable --now caddy || true
  systemctl reload caddy || systemctl restart caddy
  curl -sk https://localhost >/dev/null 2>&1 || true
  CA_PATH=`$(find /var/lib/caddy /root/.local /etc/caddy -name "root.crt" 2>/dev/null | head -n1)
  if [ -n "`$CA_PATH" ]; then
    cp -f "`$CA_PATH" /etc/afs-sulur/afs-caddy-root.crt
    chmod 644 /etc/afs-sulur/afs-caddy-root.crt
    grep -q '^LOCAL_CA_CERT_PATH=' /etc/afs-sulur/secrets.env || echo 'LOCAL_CA_CERT_PATH=/etc/afs-sulur/afs-caddy-root.crt' >> /etc/afs-sulur/secrets.env
  fi
fi

for i in {1..20}; do curl -fsS http://127.0.0.1:8000/api/v1/system/health >/dev/null && break; sleep 1; done
"@

if ($Action -eq "SetupAll" -or $Action -eq "SetupServer") {
    Write-Host "==> [3/4] Seeding ADMIN-01 (PIN 100001), FRT #1 ($Frt1Serial) & Minting Workstation Token..." -ForegroundColor Cyan
    $EdgePairJson = @"
set -a && source /etc/afs-sulur/secrets.env && set +a
cd /opt/afs-sulur && /opt/afs-sulur/.venv/bin/python - << 'PY_EOF'
import asyncio, json, os, uuid
from datetime import datetime, timezone
import httpx
from sqlalchemy import select
from core_server.config import get_settings
from core_server.db import InfraManager
from core_server.models.operator import SystemOperator
from core_server.models.identity import DevicePinAllocator
from core_server.security.auth_rbac import PasswordHasher
from shared_contracts.enums import SystemRole

async def main():
    infra = InfraManager(get_settings())
    async with infra.session_factory() as session:
        res = await session.execute(select(SystemOperator).where(SystemOperator.service_no == "ADMIN-01"))
        op = res.scalar_one_or_none()
        if op is None:
            ph = PasswordHasher()
            op = SystemOperator(
                id=uuid.uuid4(),
                service_no="ADMIN-01",
                rank="WG CDR",
                full_name="Station Master Admin",
                role=SystemRole.MASTER_ADMIN,
                password_hash=ph.hash("Sulur@43Wing"),
                can_approve_passes=True,
                device_pin=100001,
                is_active=True,
                created_at=datetime.now(timezone.utc),
            )
            session.add(op)
        alloc_res = await session.execute(select(DevicePinAllocator).where(DevicePinAllocator.singleton_id == 1))
        alloc = alloc_res.scalar_one_or_none()
        if alloc is None:
            session.add(DevicePinAllocator(singleton_id=1, last_allocated_pin=100100))
        elif alloc.last_allocated_pin < 100100:
            alloc.last_allocated_pin = 100100
        await session.commit()
    await infra.engine.dispose()

    async with httpx.AsyncClient(base_url="http://127.0.0.1:8000", timeout=15.0) as client:
        r = await client.post("/api/v1/auth/login", json={"service_no": "ADMIN-01", "password": "Sulur@43Wing"})
        r.raise_for_status()
        tok = r.json()["access_token"]
        hdr = {"Authorization": f"Bearer {tok}"}

        rf = await client.post("/api/v1/visitors/rfid-cards/seed", headers=hdr)
        rf.raise_for_status()

        dv = await client.post("/api/v1/devices", headers=hdr, json={
            "serial_number": "${Frt1Serial}",
            "display_name": "Pass Section Counter 1",
            "gate_id": "PASS_SECTION",
            "lane_type": "PASS_COUNTER",
            "operational_mode": "PASS_GATE_ENROLL_IN",
            "duplicate_cooldown_sec": 60
        })
        if dv.status_code not in (200, 201, 409):
            dv.raise_for_status()

        async def get_ticket(action: str):
            tr = await client.post("/api/v1/auth/approver-tickets", headers=hdr, json={
                "device_serial": "${Frt1Serial}",
                "verify_method": "FACE",
                "action": action,
                "approver_service_no": "ADMIN-01"
            })
            tr.raise_for_status()
            return tr.json()["ticket"]

        t1 = await get_ticket("ACCESS_WINDOW_MUTATION")
        aw = await client.post("/api/v1/access-windows", headers={**hdr, "X-Approver-Biometric-Ticket": t1}, json={
            "window_code": "ALL-DAY",
            "adms_timezone_id": 1,
            "display_name": "24x7 All Gates Access",
            "start_time_ist": "00:00:00",
            "end_time_ist": "23:59:00",
            "allowed_weekdays": [0, 1, 2, 3, 4, 5, 6],
            "allowed_gate_ids": ["G1_TRICHY", "G2_MAIN", "G3_KADAMPADI", "G4_KV_SCHOOL", "G5_TECH", "G6_WELFARE", "G7_TARANG"]
        })
        if aw.status_code not in (200, 201, 409):
            aw.raise_for_status()

        t2 = await get_ticket("POLICY_GOVERNANCE_MUTATION")
        nr = await client.post("/api/v1/edge-sync/nodes/register", headers={**hdr, "X-Approver-Biometric-Ticket": t2}, json={
            "workstation_code": "WKS-G2-MAIN",
            "display_name": "Main Gate Ubuntu Workstation",
            "assigned_gate_id": "G2_MAIN",
            "lan_ip_address": "${WorkstationIp}",
            "is_hot_standby": True,
            "ttl_days": 365
        })
        nr.raise_for_status()

        t3 = await get_ticket("POLICY_GOVERNANCE_MUTATION")
        kr = await client.post("/api/v1/auth/kiosk-display-token", headers={**hdr, "X-Approver-Biometric-Ticket": t3}, json={
            "gate_id": "G2_MAIN",
            "ttl_days": 180,
            "workstation_label": "WKS-G2-MAIN-TV"
        })
        kr.raise_for_status()

        backups = await client.get("/api/v1/ha/backups", headers=hdr)
        backups.raise_for_status()
        if len(backups.json()) == 0:
            t4 = await get_ticket("POLICY_GOVERNANCE_MUTATION")
            bk = await client.post("/api/v1/ha/backups/create", headers={**hdr, "X-Approver-Biometric-Ticket": t4}, json={
                "trigger_reason": "INITIAL_PILOT_BASELINE"
            })
            bk.raise_for_status()
            bid = bk.json()["id"]
            dr = await client.post(f"/api/v1/ha/backups/{bid}/verify-restore-drill", headers=hdr)
            dr.raise_for_status()
        print("PAIRING_JSON:" + json.dumps({
            "edge_token": nr.json()["edge_node_token"],
            "kiosk_token": kr.json()["kiosk_token"],
            "master_key": os.environ["MASTER_ENCRYPTION_KEY_B64"],
            "auth_secret": os.environ["AUTH_TOKEN_SECRET"]
        }))

asyncio.run(main())
PY_EOF
"@.Replace("`r`n", "`n")

    $RawOut = $EdgePairJson | ssh "$ServerUser@$SshServerIp" "tr -d '\r' | sudo bash -se"
    if ($LASTEXITCODE -ne 0) { throw "Seeding/pairing failed on $ServerUser@$SshServerIp" }
    $JsonLine = ($RawOut -split "`n" | Where-Object { $_ -like "PAIRING_JSON:*" } | Select-Object -Last 1).Substring(13)
    $Pair = $JsonLine | ConvertFrom-Json

    if ($Action -eq "SetupServer") {
        Write-Host ""
        Write-Host "======================================================================" -ForegroundColor Green
        Write-Host " AFS SULUR SERVER LIVE! CONTROL URL:" -ForegroundColor Green
        Write-Host "  - From Your Windows Laptop : https://${ServerIp}/login (PWA Desktop Install)" -ForegroundColor Yellow
Write-Host "  - Fallback Direct HTTP     : http://${ServerIp}:8000/login" -ForegroundColor Yellow
        Write-Host "  - Master Admin Login       : ADMIN-01  /  Sulur@43Wing" -ForegroundColor Yellow
        Write-Host "  - Edge Token (for WKS)     : $($Pair.edge_token)" -ForegroundColor Cyan
        Write-Host "  - 55-Inch Gate TV Wall URL : http://127.0.0.1:8080/wall/G2_MAIN?kiosk_token=$($Pair.kiosk_token)" -ForegroundColor Cyan
        Write-Host "======================================================================" -ForegroundColor Green
        exit 0
    }

    Write-Host "==> [4/4] Provisioning Ubuntu Workstation ($WorkstationUser@$SshWorkstationIp -> static $WorkstationIp): ADB BA Rules, Edge Agent & Same-Origin Gateway..." -ForegroundColor Cyan
    Invoke-RemoteBash $WorkstationUser $SshWorkstationIp @"
export DEBIAN_FRONTEND=noninteractive
timedatectl set-timezone Asia/Kolkata

IFACE=`$(ip -o link show up | awk -F': ' '`$2 ~ /^(en|eth)/ {print `$2; exit}')
[ -n "`$IFACE" ] || IFACE=`$(ip -o link show | awk -F': ' '`$2 ~ /^(en|eth)/ {print `$2; exit}')
ip addr add ${WorkstationIp}/24 dev "`$IFACE" 2>/dev/null || true
if systemctl is-active --quiet NetworkManager; then
  CON=`$(nmcli -t -f NAME,DEVICE con show --active | grep ":`${IFACE}`$" | cut -d: -f1 | head -n1)
  if [ -n "`$CON" ]; then
    nmcli con mod "`$CON" +ipv4.addresses ${WorkstationIp}/24 ipv4.may-fail yes || true
  fi
fi

apt-get -o DPkg::Lock::Timeout=120 update -y
apt-get -o DPkg::Lock::Timeout=120 install -y ca-certificates curl jq tar zstd python3 python3-venv python3-pip adb android-sdk-platform-tools-common caddy avahi-daemon libnss-mdns
systemctl enable --now avahi-daemon || true
usermod -aG plugdev ${WorkstationUser} || true

mkdir -p /opt/afs-sulur-edge /var/lib/afs-sulur-edge/mirrors /var/lib/afs-sulur-edge/releases /etc/afs-sulur
chown -R ${WorkstationUser}:plugdev /var/lib/afs-sulur-edge
printf 'reverse_proxy %s:8000\n' "${ServerIp}" > /etc/afs-sulur/caddy_core_upstream.caddy
chown ${WorkstationUser}:plugdev /etc/afs-sulur/caddy_core_upstream.caddy
cat << EDGE_EOF > /etc/afs-sulur/edge.env
AFS_EDGE_WORKSTATION_CODE=WKS-G2-MAIN
AFS_EDGE_ASSIGNED_GATE_ID=G2_MAIN
AFS_EDGE_IS_HOT_STANDBY=true
AFS_EDGE_CORE_SERVER_URL=http://${ServerIp}:8000
AFS_EDGE_AUTO_DISCOVER_CORE_SERVER=true
AFS_EDGE_CADDY_UPSTREAM_FILE_PATH=/etc/afs-sulur/caddy_core_upstream.caddy
AFS_EDGE_EDGE_NODE_TOKEN=$($Pair.edge_token)
AFS_EDGE_LOCAL_DB_PATH=/var/lib/afs-sulur-edge/edge_cache.sqlite3
AFS_EDGE_HDD_BACKUP_MIRROR_DIR=/var/lib/afs-sulur-edge/mirrors
AFS_EDGE_EDGE_RELEASE_STAGING_DIR=/var/lib/afs-sulur-edge/releases
AFS_EDGE_RELEASE_ED25519_PUBKEY_B64=${PubKeyB64}
AFS_EDGE_MASTER_ENCRYPTION_KEY_B64=$($Pair.master_key)
AFS_EDGE_AUTH_TOKEN_SECRET=$($Pair.auth_secret)
AFS_EDGE_ENABLE_BACKGROUND_SYNC_LOOP=true
AFS_EDGE_SYNC_INTERVAL_SEC=5
AFS_EDGE_ENABLE_LOCAL_QR_READER=true
AFS_EDGE_ENABLE_LOCAL_ADB_BA=true
AFS_EDGE_ENABLE_LOCAL_ANPR=true
AFS_EDGE_ANPR_CAMERA_IDS=["G2_CAM_ENTRY_FRONT","G2_CAM_ENTRY_REAR"]
AFS_WALL_KIOSK_TOKEN=$($Pair.kiosk_token)
EDGE_EOF
chmod 600 /etc/afs-sulur/edge.env

# Same-Origin Local Gateway (:8080): routes USB BA/QR/ANPR (/api/v1/edge/*) locally and UI/Core to auto-discovered ML110!
cat << WCADDY_EOF > /etc/caddy/Caddyfile
:8080 {
    handle /api/v1/edge/* {
        reverse_proxy 127.0.0.1:8085
    }
    handle /ws/edge/* {
        reverse_proxy 127.0.0.1:8085
    }
    handle {
        import /etc/afs-sulur/caddy_core_upstream.caddy
    }
}
WCADDY_EOF
systemctl enable --now caddy
systemctl restart caddy
"@
}

if ($Action -ne "UpdateServer") {
    Write-Host "==> Syncing Software Bundle to Ubuntu Workstation ($WorkstationUser@$SshWorkstationIp)..." -ForegroundColor Cyan
    scp ".\dist\afs-bundle.tar.gz" "${WorkstationUser}@${SshWorkstationIp}:/tmp/afs-bundle.tar.gz"
    Invoke-RemoteBash $WorkstationUser $SshWorkstationIp @"
rm -rf /opt/afs-sulur-edge/apps/core_server/ui_dist
tar -xzf /tmp/afs-bundle.tar.gz -C /opt/afs-sulur-edge
cp -f /opt/afs-sulur-edge/infra/mint_workstation/51-afs-workstation-hardware.rules /etc/udev/rules.d/ 2>/dev/null || true
udevadm control --reload-rules && udevadm trigger || true
if id -u ${WorkstationUser} >/dev/null 2>&1; then
  WUID=`$(id -u ${WorkstationUser})
  if [ -S "/run/user/`${WUID}/bus" ] && command -v gsettings >/dev/null 2>&1; then
    sudo -u ${WorkstationUser} DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/`${WUID}/bus" gsettings set org.cinnamon.desktop.media-handling automount-open false 2>/dev/null || true
    sudo -u ${WorkstationUser} DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/`${WUID}/bus" gsettings set org.cinnamon.desktop.media-handling automount false 2>/dev/null || true
    sudo -u ${WorkstationUser} DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/`${WUID}/bus" gsettings set org.gnome.desktop.media-handling automount-open false 2>/dev/null || true
    sudo -u ${WorkstationUser} DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/`${WUID}/bus" gsettings set org.gnome.desktop.media-handling automount false 2>/dev/null || true
  fi
fi

if [ ! -d /opt/afs-sulur-edge/.venv ]; then
  python3 -m venv /opt/afs-sulur-edge/.venv
  /opt/afs-sulur-edge/.venv/bin/pip install --upgrade pip wheel
fi
if ! /opt/afs-sulur-edge/.venv/bin/python -c "import edge_agent, core_server, shared_contracts, aiosqlite" >/dev/null 2>&1; then
  /opt/afs-sulur-edge/.venv/bin/pip install -e /opt/afs-sulur-edge "aiosqlite>=0.20.0"
elif /opt/afs-sulur-edge/.venv/bin/python -c "import hatchling" >/dev/null 2>&1; then
  /opt/afs-sulur-edge/.venv/bin/pip install --no-build-isolation --no-deps -e /opt/afs-sulur-edge
fi

cat << 'ESVC_EOF' > /etc/systemd/system/afs-edge-agent.service
[Unit]
Description=AFS Sulur Workstation Edge & Hardware Daemon
After=network-online.target

[Service]
Type=simple
User=${WorkstationUser}
Group=plugdev
WorkingDirectory=/opt/afs-sulur-edge
EnvironmentFile=/etc/afs-sulur/edge.env
ExecStart=/opt/afs-sulur-edge/.venv/bin/uvicorn apps.edge_agent.main:app --host 127.0.0.1 --port 8085 --workers 1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
ESVC_EOF

systemctl daemon-reload
systemctl enable afs-edge-agent.service
systemctl restart afs-edge-agent.service
"@
} else {
    Write-Host "==> Skipping Ubuntu Workstation sync (-Action UpdateServer)." -ForegroundColor Yellow
}

Write-Host ""
Write-Host "======================================================================" -ForegroundColor Green
Write-Host " AFS SULUR RIG LIVE! CONTROL URLS:" -ForegroundColor Green
Write-Host "  - Zero-IP Dashboard (mDNS) : https://trident.local/biometric" -ForegroundColor Yellow
Write-Host "  - Workstation Setup & PWA  : https://trident.local/home" -ForegroundColor Yellow
Write-Host "  - Docs & Help / Logs       : https://trident.local/docs  |  https://trident.local/logs" -ForegroundColor Yellow
Write-Host "  - From Your Windows Laptop : https://${ServerIp}/home (PWA + Shortcuts)" -ForegroundColor Cyan
Write-Host "  - Fallback Direct HTTP     : http://${ServerIp}:8000/home" -ForegroundColor Cyan
Write-Host "  - On Ubuntu Workstation    : http://127.0.0.1:8080/home (USB BA + QR enabled!)" -ForegroundColor Yellow
if ($Pair) {
    Write-Host "  - 55-Inch Gate TV Wall URL : http://127.0.0.1:8080/wall/G2_MAIN?kiosk_token=$($Pair.kiosk_token)" -ForegroundColor Cyan
}
Write-Host "  - Master Admin Login       : ADMIN-01  /  Sulur@43Wing" -ForegroundColor Yellow
Write-Host "======================================================================" -ForegroundColor Green
