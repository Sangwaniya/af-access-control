#!/usr/bin/env bash
# Turnkey Ubuntu 24.04 LTS Provisioning & Hardening Script — HPE ProLiant ML110 Gen11
# 100% Air-Gapped: installs local units, chrony Stratum-10 NTP, ufw VLAN rules, TPM2 LUKS, USBGuard & offline ClamAV.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="${AFS_APP_ROOT:-/opt/afs-sulur}"
SECRETS_FILE="${AFS_SECRETS_FILE:-/etc/afs-sulur/secrets.env}"
LUKS_DATA_DEVICE="${AFS_LUKS_DATA_DEVICE:-}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: provision_ubuntu_ml110.sh must be executed as root" >&2
  exit 1
fi

echo "[1/7] Locking station timezone to Asia/Kolkata (IST +05:30)..."
timedatectl set-timezone Asia/Kolkata

echo "[2/7] Configuring air-gapped chrony Stratum-10 local NTP master..."
cat > /etc/chrony/conf.d/afs-sulur-airgap.conf <<'EOF'
# Strictly offline authoritative local station clock (no external NTP pools)
local stratum 10
allow 10.43.0.0/16
allow 10.48.0.0/16
makestep 1.0 3
rtcsync
EOF
systemctl enable --now chrony
systemctl restart chrony

echo "[3/7] Enforcing strict ufw VLAN firewall rules (VLAN-10 :80 ADMS + :443 TLS 1.3 + standby :5432)..."
ufw --force reset
ufw default deny incoming
ufw default allow outgoing
# ZAM70-NF70VA FRT terminals on VLAN 10 push/poll /iclock/* over port 80
ufw allow from 10.48.0.0/16 to any port 80 proto tcp comment "VLAN-10 FRT ADMS port 80"
# Operator console, 55-inch TV walls, and edge agents over HTTPS TLS 1.3
ufw allow from 10.43.0.0/16 to any port 443 proto tcp comment "Station LAN HTTPS TLS 1.3"
# PostgreSQL 16 streaming replication strictly to Main Gate & Tech Gate NVMe hot-standbys
ufw allow from 10.43.0.21 to any port 5432 proto tcp comment "WKS-G2-MAIN NVMe Hot-Standby"
ufw allow from 10.43.0.22 to any port 5432 proto tcp comment "WKS-G5-TECH NVMe Hot-Standby"
# Air-gapped NTP serving to gate workstations and terminals
ufw allow from 10.43.0.0/16 to any port 123 proto udp comment "Chrony LAN NTP"
ufw allow from 10.48.0.0/16 to any port 123 proto udp comment "Chrony VLAN-10 FRT NTP"
# Zero-IP mDNS (.local) & signed UDP LAN auto-discovery beacon
ufw allow from 10.43.0.0/16 to any port 5353 proto udp comment "Avahi mDNS .local"
ufw allow from 10.43.0.0/16 to any port 43430 proto udp comment "Trident LAN Auto-Discovery"
ufw --force enable

if command -v avahi-daemon >/dev/null 2>&1; then
  hostnamectl set-hostname trident || true
  systemctl enable --now avahi-daemon || true
fi

echo "[4/7] Configuring TPM 2.0 unattended LUKS disk unlock (when AFS_LUKS_DATA_DEVICE is provided)..."
if [[ -n "${LUKS_DATA_DEVICE}" ]]; then
  systemd-cryptenroll --tpm2-device=auto --tpm2-pcrs=0+7 "${LUKS_DATA_DEVICE}"
fi

echo "[5/7] Deploying Annexure L Cl.13 USBGuard port lockdown policy..."
install -d -m 0750 /etc/usbguard
install -m 0600 "${SCRIPT_DIR}/usbguard-ml110.conf" /etc/usbguard/rules.conf
systemctl enable --now usbguard
systemctl restart usbguard

echo "[6/7] Preparing offline ClamAV local signature directory (no external freshclam)..."
install -d -m 0755 /var/lib/clamav-offline /var/lib/afs-sulur/backup-vault /var/lib/afs-sulur/pgbackrest
if [[ -f /etc/clamav/freshclam.conf ]]; then
  sed -i 's/^DatabaseMirror /# DatabaseMirror /g' /etc/clamav/freshclam.conf
fi
systemctl enable --now clamav-daemon || true

echo "[7/7] Installing unattended cold-boot systemd units & 02:15 IST persistent backup timer..."
install -d -m 0750 /etc/afs-sulur
if [[ ! -f "${SECRETS_FILE}" ]]; then
  echo "WARNING: Create ${SECRETS_FILE} before starting afs-ml110-stack.service" >&2
fi
install -m 0644 "${SCRIPT_DIR}/systemd/afs-ml110-stack.service" /etc/systemd/system/afs-ml110-stack.service
install -m 0644 "${SCRIPT_DIR}/systemd/afs-nightly-backup.service" /etc/systemd/system/afs-nightly-backup.service
install -m 0644 "${SCRIPT_DIR}/systemd/afs-nightly-backup.timer" /etc/systemd/system/afs-nightly-backup.timer
systemctl daemon-reload
systemctl enable afs-ml110-stack.service afs-nightly-backup.timer

echo "ML110 Ubuntu 24.04 LTS appliance provisioning complete under ${APP_ROOT}."
