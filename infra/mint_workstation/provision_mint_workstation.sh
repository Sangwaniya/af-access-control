#!/usr/bin/env bash
# Turnkey Linux Mint 22 LTS Workstation Provisioning & Hardening Script
# Dual storage: 1 TB NVMe SSD (/mnt/nvme_ssd) + 1 TB SATA HDD (/mnt/sata_hdd)
# 100% Air-Gapped: TPM2 LUKS unlock, chrony LAN NTP client, USBGuard, offline ClamAV, Wi-Fi disable, and edge daemon.

set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
APP_ROOT="${AFS_APP_ROOT:-/opt/afs-sulur}"
ML110_NTP_IP="${AFS_ML110_NTP_IP:-10.43.0.11}"
IS_HOT_STANDBY="${AFS_IS_HOT_STANDBY:-false}"
LUKS_NVME_DEV="${AFS_LUKS_NVME_DEVICE:-}"
LUKS_HDD_DEV="${AFS_LUKS_HDD_DEVICE:-}"

if [[ "${EUID}" -ne 0 ]]; then
  echo "ERROR: provision_mint_workstation.sh must be executed as root" >&2
  exit 1
fi

echo "[1/8] Locking workstation timezone to Asia/Kolkata (IST +05:30)..."
timedatectl set-timezone Asia/Kolkata

echo "[2/8] Preparing 1 TB NVMe SSD (/mnt/nvme_ssd) and 1 TB SATA HDD (/mnt/sata_hdd) vault paths..."
install -d -m 0750 /mnt/nvme_ssd/afs-edge /mnt/nvme_ssd/pg_standby /mnt/sata_hdd/afs-backup-mirror /etc/afs-sulur

echo "[3/8] Enrolling TPM 2.0 unattended LUKS disk unlock (when LUKS devices are specified)..."
if [[ -n "${LUKS_NVME_DEV}" ]]; then
  systemd-cryptenroll --tpm2-device=auto --tpm2-pcrs=0+7 "${LUKS_NVME_DEV}"
fi
if [[ -n "${LUKS_HDD_DEV}" ]]; then
  systemd-cryptenroll --tpm2-device=auto --tpm2-pcrs=0+7 "${LUKS_HDD_DEV}"
fi

echo "[4/8] Configuring air-gapped chrony client synchronized strictly to ML110 (${ML110_NTP_IP})..."
cat > /etc/chrony/conf.d/afs-sulur-client.conf <<EOF
# Strictly offline station NTP peer (no external NTP pools)
server ${ML110_NTP_IP} iburst prefer
makestep 1.0 3
rtcsync
EOF
systemctl enable --now chrony
systemctl restart chrony

echo "[5/8] Disabling wireless radios (air-gap policy), installing udev rules, Chromium policy & USBGuard..."
if command -v nmcli >/dev/null 2>&1; then
  nmcli radio wifi off || true
fi
if command -v rfkill >/dev/null 2>&1; then
  rfkill block wifi bluetooth || true
fi
if command -v apt-get >/dev/null 2>&1; then
  apt-get install -y --no-download adb android-sdk-platform-tools-common || true
fi
install -d -m 0755 /etc/udev/rules.d /etc/chromium/policies/managed /etc/opt/chrome/policies/managed
install -m 0644 "${SCRIPT_DIR}/51-afs-workstation-hardware.rules" /etc/udev/rules.d/51-afs-workstation-hardware.rules
install -m 0644 "${SCRIPT_DIR}/afs_chromium_local_network_policy.json" /etc/chromium/policies/managed/afs_chromium_local_network_policy.json
install -m 0644 "${SCRIPT_DIR}/afs_chromium_local_network_policy.json" /etc/opt/chrome/policies/managed/afs_chromium_local_network_policy.json
AFS_MDNS_HOST="${AFS_MDNS_HOST:-trident.local}"
cat > /etc/chromium/policies/managed/afs_shortcuts_policy.json <<EOF
{
  "ManagedBookmarks": [
    { "toplevel_name": "Trident Station Shortcuts" },
    { "name": "Trident Biometric (/biometric)", "url": "https://${AFS_MDNS_HOST}/biometric" },
    { "name": "Workstation Setup & PWA (/home)", "url": "https://${AFS_MDNS_HOST}/home" },
    { "name": "Station Docs & Help (/docs)", "url": "https://${AFS_MDNS_HOST}/docs" },
    { "name": "Station Logs (/logs)", "url": "https://${AFS_MDNS_HOST}/logs" }
  ]
}
EOF
cp -f /etc/chromium/policies/managed/afs_shortcuts_policy.json /etc/opt/chrome/policies/managed/afs_shortcuts_policy.json
if command -v avahi-daemon >/dev/null 2>&1; then
  systemctl enable --now avahi-daemon || true
fi
if [ ! -f /etc/afs-sulur/caddy_core_upstream.caddy ]; then
  printf 'reverse_proxy %s:8000\n' "${AFS_MDNS_HOST}" > /etc/afs-sulur/caddy_core_upstream.caddy
fi
if command -v udevadm >/dev/null 2>&1; then
  udevadm control --reload-rules || true
  udevadm trigger || true
fi
install -d -m 0750 /etc/usbguard
install -m 0600 "${SCRIPT_DIR}/usbguard-workstation.conf" /etc/usbguard/rules.conf
systemctl enable --now usbguard
systemctl restart usbguard

echo "[6/8] Configuring offline ClamAV daemon & local mirror database..."
install -d -m 0755 /var/lib/clamav-offline
if [[ -f /etc/clamav/freshclam.conf ]]; then
  sed -i 's/^DatabaseMirror /# DatabaseMirror /g' /etc/clamav/freshclam.conf
fi
systemctl enable --now clamav-daemon || true

echo "[7/8] Installing dual-HDMI kiosk launcher & afs-edge-agent unattended boot service..."
chmod 0755 "${SCRIPT_DIR}/kiosk/launch_dual_hdmi_kiosk.sh" "${SCRIPT_DIR}/promote_standby_to_primary.sh"
install -d -m 0755 /etc/xdg/autostart
install -m 0644 "${SCRIPT_DIR}/kiosk/afs-dual-kiosk.desktop" /etc/xdg/autostart/afs-dual-kiosk.desktop
install -m 0644 "${SCRIPT_DIR}/systemd/afs-edge-agent.service" /etc/systemd/system/afs-edge-agent.service
systemctl daemon-reload
systemctl enable afs-edge-agent.service

echo "[8/8] Configuring PostgreSQL 16 NVMe Hot-Standby + Keepalived (if AFS_IS_HOT_STANDBY=true)..."
if [[ "${IS_HOT_STANDBY}" == "true" ]]; then
  docker compose -f "${SCRIPT_DIR}/docker-compose.hot-standby.yml" up -d
  if command -v envsubst >/dev/null 2>&1 && [[ -f /etc/afs-sulur/secrets.env ]]; then
    set -a
    # shellcheck disable=SC1091
    source /etc/afs-sulur/secrets.env
    set +a
    envsubst < "${SCRIPT_DIR}/keepalived.standby.conf" > /etc/keepalived/keepalived.conf
    systemctl enable --now keepalived
    systemctl restart keepalived
  fi
fi

echo "Linux Mint 22 LTS workstation provisioning complete under ${APP_ROOT}."
