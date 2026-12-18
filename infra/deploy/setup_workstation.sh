#!/usr/bin/env bash
set -euo pipefail

# AFS Sulur Workstation Setup Script (Ubuntu 24.04 GNOME & Linux Mint 22 Cinnamon)
# Installs all hardware drivers (ADB BA, USB QR, CUPS Printer, SANE Scanner),
# Cockpit + NetworkManager GUI (:9090), Chrony NTP client, Caddy (:8080),
# Chrome/Chromium managed policies, Desktop shortcuts, and afs-edge-agent.

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo: sudo bash setup_workstation.sh [OPTIONS]" >&2
  exit 1
fi

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUNDLE_PATH="${SCRIPT_DIR}/afs-bundle.tar.gz"
PROFILES_DIR="${SCRIPT_DIR}/station-profiles"
DESK_USER="${SUDO_USER:-$(logname 2>/dev/null || awk -F: '$3>=1000 && $3<60000 {print $1; exit}' /etc/passwd)}"

WKS_CODE=""
ENV_FILE=""
STATIC_IP_OVERRIDE=""
SERVER_IP_OVERRIDE=""
GATEWAY_OVERRIDE=""
DNS_OVERRIDE=""
NON_INTERACTIVE="false"
SKIP_IP_CHANGE="false"

while [[ $# -gt 0 ]]; do
  case "$1" in
    --role|--code)
      WKS_CODE="${2:?Missing --role}"
      shift 2
      ;;
    --env-file)
      ENV_FILE="${2:?Missing --env-file}"
      shift 2
      ;;
    --bundle)
      BUNDLE_PATH="${2:?Missing --bundle}"
      shift 2
      ;;
    --ip)
      STATIC_IP_OVERRIDE="${2:?Missing --ip}"
      shift 2
      ;;
    --server-ip)
      SERVER_IP_OVERRIDE="${2:?Missing --server-ip}"
      shift 2
      ;;
    --gateway)
      GATEWAY_OVERRIDE="${2:?Missing --gateway}"
      shift 2
      ;;
    --dns)
      DNS_OVERRIDE="${2:?Missing --dns}"
      shift 2
      ;;
    --user)
      DESK_USER="${2:?Missing --user}"
      shift 2
      ;;
    --keep-current-ip)
      SKIP_IP_CHANGE="true"
      shift
      ;;
    --non-interactive)
      NON_INTERACTIVE="true"
      shift
      ;;
    --help|-h)
      echo "Usage: sudo bash setup_workstation.sh [--role WKS-G2-MAIN] [--ip 192.168.137.20/24] [--server-ip 192.168.137.10] [--env-file path] [--keep-current-ip] [--non-interactive]"
      exit 0
      ;;
    *)
      echo "Unknown option: $1" >&2
      exit 1
      ;;
  esac
done

DESK_UID="$(id -u "${DESK_USER}")"
DESK_HOME="$(getent passwd "${DESK_USER}" | cut -d: -f6)"

if [[ -z "${ENV_FILE}" && -z "${WKS_CODE}" ]]; then
  if [[ "${NON_INTERACTIVE}" == "true" ]]; then
    echo "ERROR: Pass --role or --env-file in --non-interactive mode." >&2
    exit 1
  fi
  if [[ ! -d "${PROFILES_DIR}" ]]; then
    echo "ERROR: station-profiles/ not found next to setup_workstation.sh. Run setup_server.sh first or pass --env-file." >&2
    exit 1
  fi
  echo ""
  echo "=========================================================="
  echo "   SELECT WHICH AFS SULUR WORKSTATION THIS PC WILL BE:"
  echo "=========================================================="
  echo "  1) WKS-G2-MAIN    - Main Gate (USB BA + ANPR + QR + 55\" TV)"
  echo "  2) WKS-G5-TECH    - Tech Gate (USB BA + ANPR + QR + 55\" TV)"
  echo "  3) WKS-PASS-SEC   - Pass Section Desk (QR + Scanner/Printer + FRT)"
  echo "  4) WKS-G6-WELFARE - Welfare & Reception Desk (QR + Visitors)"
  echo "  5) WKS-ADMIN-CMD  - Command & Policy Admin Workstation"
  echo "=========================================================="
  read -rp "Enter choice [1-5]: " CHOICE
  case "${CHOICE}" in
    1) WKS_CODE="WKS-G2-MAIN" ;;
    2) WKS_CODE="WKS-G5-TECH" ;;
    3) WKS_CODE="WKS-PASS-SEC" ;;
    4) WKS_CODE="WKS-G6-WELFARE" ;;
    5) WKS_CODE="WKS-ADMIN-CMD" ;;
    *) echo "Invalid selection" >&2; exit 1 ;;
  esac
fi

PROFILE_SRC="${ENV_FILE:-${PROFILES_DIR}/${WKS_CODE}.env}"
if [[ ! -f "${PROFILE_SRC}" ]]; then
  echo "ERROR: Missing workstation profile file: ${PROFILE_SRC}" >&2
  exit 1
fi
if [[ ! -f "${BUNDLE_PATH}" ]]; then
  echo "ERROR: Missing software bundle: ${BUNDLE_PATH}" >&2
  exit 1
fi

set -a && source "${PROFILE_SRC}" && set +a
WKS_CODE="${AFS_EDGE_WORKSTATION_CODE}"
TV_WALL_GATE_ID="${AFS_TV_WALL_GATE_ID:-${AFS_EDGE_ASSIGNED_GATE_ID}}"
TV_WALL_KIOSK_TOKEN="${AFS_WALL_KIOSK_TOKEN:-}"

if [[ -n "${SERVER_IP_OVERRIDE}" ]]; then
  CORE_SERVER_IP="${SERVER_IP_OVERRIDE}"
else
  CORE_SERVER_IP="$(echo "${AFS_EDGE_CORE_SERVER_URL}" | sed -E 's#https?://([^:/]+).*#\1#')"
fi

TARGET_IP_CIDR="${STATIC_IP_OVERRIDE:-${AFS_STATIC_STATION_IP:-}}"
if [[ -n "${TARGET_IP_CIDR}" && "${TARGET_IP_CIDR}" != */* ]]; then
  TARGET_IP_CIDR="${TARGET_IP_CIDR}/24"
fi

echo "=== [1/6] Installing All Workstation Hardware, Networking, Cockpit & Browser Packages ==="
export DEBIAN_FRONTEND=noninteractive
timedatectl set-timezone Asia/Kolkata
add-apt-repository -y universe >/dev/null 2>&1 || true
apt-get -o DPkg::Lock::Timeout=120 update -y

# Critical functional packages (fail fast if any core dependency fails)
apt-get -o DPkg::Lock::Timeout=120 install -y \
  ca-certificates curl jq tar zstd dbus-x11 dconf-cli openssh-server \
  python3 python3-venv python3-pip python3-dev build-essential libpq-dev libssl-dev libffi-dev \
  adb android-sdk-platform-tools-common \
  caddy cockpit cockpit-networkmanager network-manager network-manager-gnome \
  cups cups-client cups-filters ipp-usb sane-utils sane-airscan hplip chrony ufw

# Optional visual theme & typography polish (best-effort across Ubuntu/Mint repos)
for opt_pkg in papirus-icon-theme bibata-cursor-theme yaru-theme-gtk yaru-theme-icon fonts-inter fonts-jetbrains-mono; do
  apt-get -o DPkg::Lock::Timeout=60 install -y "${opt_pkg}" >/dev/null 2>&1 || true
done

if ! command -v google-chrome >/dev/null 2>&1; then
  if curl -fsSL https://dl.google.com/linux/direct/google-chrome-stable_current_amd64.deb -o /tmp/chrome.deb; then
    apt-get -o DPkg::Lock::Timeout=120 install -y /tmp/chrome.deb || true
    rm -f /tmp/chrome.deb
  fi
fi
if ! command -v google-chrome >/dev/null 2>&1 && ! command -v chromium >/dev/null 2>&1 && ! command -v chromium-browser >/dev/null 2>&1; then
  apt-get -o DPkg::Lock::Timeout=120 install -y chromium >/dev/null 2>&1 || apt-get install -y chromium-browser >/dev/null 2>&1 || true
fi

usermod -aG plugdev,lp,lpadmin,scanner "${DESK_USER}" || true
systemctl enable --now cups ipp-usb cockpit.socket ssh

echo "=== [2/6] Configuring NetworkManager IP, Chrony NTP & /etc/hosts ==="
IFACE="$(ip -o link show up | awk -F': ' '$2 ~ /^(en|eth)/ {print $2; exit}')"
if [[ -z "${IFACE}" ]]; then
  IFACE="$(ip -o link show | awk -F': ' '$2 ~ /^(en|eth)/ {print $2; exit}')"
fi
CURRENT_IP_CIDR="$(ip -4 -o addr show dev "${IFACE}" 2>/dev/null | awk '{print $4; exit}' || true)"

if grep -qE '[[:space:]]afs-core\.lan([[:space:]]|$)' /etc/hosts; then
  sed -i -E "s/^.*[[:space:]]afs-core\.lan([[:space:]]|$).*/${CORE_SERVER_IP} afs-core.lan/" /etc/hosts
else
  echo "${CORE_SERVER_IP} afs-core.lan" >> /etc/hosts
fi

if [[ "${SKIP_IP_CHANGE}" != "true" && -n "${IFACE}" && -n "${TARGET_IP_CIDR}" ]]; then
  CON="$(nmcli -t -f NAME,DEVICE con show --active | awk -F: -v dev="${IFACE}" '$2==dev {print $1; exit}' || true)"
  if [[ -z "${CON}" ]]; then
    CON="$(nmcli -t -f NAME,DEVICE con show | awk -F: -v dev="${IFACE}" '$2==dev {print $1; exit}' || true)"
  fi
  if [[ -z "${CON}" ]]; then
    CON="AFS-Workstation-LAN"
    nmcli con add type ethernet ifname "${IFACE}" con-name "${CON}" ipv4.method manual ipv4.addresses "${TARGET_IP_CIDR}"
  fi
  if [[ -n "${GATEWAY_OVERRIDE}" && "${GATEWAY_OVERRIDE}" != "none" ]]; then
    nmcli con mod "${CON}" ipv4.never-default no ipv4.gateway "${GATEWAY_OVERRIDE}"
  fi
  if [[ -n "${DNS_OVERRIDE}" && "${DNS_OVERRIDE}" != "none" ]]; then
    nmcli con mod "${CON}" ipv4.dns "${DNS_OVERRIDE}" ipv4.ignore-auto-dns yes
  fi
  TARGET_IP_ONLY="${TARGET_IP_CIDR%%/*}"
  if ! nmcli -g ipv4.addresses con show "${CON}" | grep -q "${TARGET_IP_ONLY}"; then
    # Add target IP without wiping existing active SSH IP during initial transition
    nmcli con mod "${CON}" +ipv4.addresses "${TARGET_IP_CIDR}" ipv4.may-fail yes connection.autoconnect yes
  else
    nmcli con mod "${CON}" connection.autoconnect yes
  fi
  nmcli con up "${CON}" || true
fi

cat << CHRONY_C > /etc/chrony/conf.d/afs-sulur-client.conf
server ${CORE_SERVER_IP} iburst prefer
makestep 1.0 3
rtcsync
CHRONY_C
systemctl enable --now chrony && systemctl restart chrony

echo "=== [3/6] Installing AFS Edge Agent, udev Rules & Same-Origin Gateway (:8080) ==="
mkdir -p /opt/afs-sulur-edge /var/lib/afs-sulur-edge/{mirrors,releases} /etc/afs-sulur
chown -R "${DESK_USER}:plugdev" /var/lib/afs-sulur-edge

cp -f "${PROFILE_SRC}" /etc/afs-sulur/edge.env
sed -i -E "s|^AFS_EDGE_CORE_SERVER_URL=.*|AFS_EDGE_CORE_SERVER_URL=http://${CORE_SERVER_IP}:8000|" /etc/afs-sulur/edge.env
chmod 600 /etc/afs-sulur/edge.env

rm -rf /opt/afs-sulur-edge/apps/core_server/ui_dist
tar -xzf "${BUNDLE_PATH}" -C /opt/afs-sulur-edge
cp -f /opt/afs-sulur-edge/infra/mint_workstation/51-afs-workstation-hardware.rules /etc/udev/rules.d/
udevadm control --reload-rules && udevadm trigger || true

if [[ ! -d /opt/afs-sulur-edge/.venv ]]; then
  python3 -m venv /opt/afs-sulur-edge/.venv
  if [[ -d "${SCRIPT_DIR}/wheelhouse" ]]; then
    /opt/afs-sulur-edge/.venv/bin/pip install --no-index --find-links "${SCRIPT_DIR}/wheelhouse" pip wheel || true
  else
    /opt/afs-sulur-edge/.venv/bin/pip install --upgrade pip wheel || true
  fi
fi
if [[ -d "${SCRIPT_DIR}/wheelhouse" ]]; then
  /opt/afs-sulur-edge/.venv/bin/pip install --no-index --find-links "${SCRIPT_DIR}/wheelhouse" hatchling -e /opt/afs-sulur-edge "aiosqlite>=0.20.0"
elif ! /opt/afs-sulur-edge/.venv/bin/pip install hatchling -e /opt/afs-sulur-edge "aiosqlite>=0.20.0"; then
  /opt/afs-sulur-edge/.venv/bin/python -c "import edge_agent, core_server, shared_contracts, aiosqlite, hatchling"
  /opt/afs-sulur-edge/.venv/bin/pip install --no-build-isolation --no-deps -e /opt/afs-sulur-edge
fi

cat << WCADDY > /etc/caddy/Caddyfile
:8080 {
    handle /api/v1/edge/* {
        reverse_proxy 127.0.0.1:8085
    }
    handle /ws/edge/* {
        reverse_proxy 127.0.0.1:8085
    }
    handle {
        reverse_proxy ${CORE_SERVER_IP}:8000 {
            flush_interval -1
        }
    }
}
WCADDY
caddy validate --config /etc/caddy/Caddyfile >/dev/null
systemctl enable --now caddy && systemctl reload caddy || systemctl restart caddy

cat << ESVC > /etc/systemd/system/afs-edge-agent.service
[Unit]
Description=AFS Sulur Workstation Edge & Hardware Daemon (${WKS_CODE})
After=network-online.target

[Service]
Type=simple
User=${DESK_USER}
Group=plugdev
SupplementaryGroups=plugdev lp lpadmin scanner
WorkingDirectory=/opt/afs-sulur-edge
EnvironmentFile=/etc/afs-sulur/edge.env
ExecStart=/opt/afs-sulur-edge/.venv/bin/uvicorn edge_agent.main:app --host 127.0.0.1 --port 8085 --workers 1
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
ESVC

if [[ -f "${SCRIPT_DIR}/afs-set-ip.sh" ]]; then
  install -m 0755 "${SCRIPT_DIR}/afs-set-ip.sh" /usr/local/bin/afs-set-ip
fi

systemctl daemon-reload
systemctl enable --now afs-edge-agent.service
systemctl restart afs-edge-agent.service

set -a
# shellcheck disable=SC1091
source /etc/afs-sulur/edge.env
set +a
if [[ "${AFS_EDGE_ENABLE_LOCAL_ANPR:-false}" == "true" && -f "/opt/afs-sulur-edge/apps/anpr/deploy/install_gate_anpr.sh" ]]; then
  echo "=== [3b/6] Installing Background Multi-Camera ANPR Engine & HDMI TV Display (:8790) ==="
  WH_ARG=()
  if [[ -d "${SCRIPT_DIR}/anpr-wheelhouse" ]]; then
    WH_ARG=(--wheelhouse "${SCRIPT_DIR}/anpr-wheelhouse")
  fi
  DL_ARG=()
  if [[ ! -d "/opt/afs-sulur-anpr/models_cache" || -z "$(ls -A /opt/afs-sulur-anpr/models_cache 2>/dev/null || true)" ]]; then
    DL_ARG=(--download-models)
  fi
  find /opt/afs-sulur-edge/apps/anpr/deploy -type f \( -name '*.sh' -o -name '*.service' -o -name '*.rules' \) -exec sed -i 's/\r$//' {} +
  chmod +x /opt/afs-sulur-edge/apps/anpr/deploy/install_gate_anpr.sh
  bash /opt/afs-sulur-edge/apps/anpr/deploy/install_gate_anpr.sh \
    --server-ip "${CORE_SERVER_IP}" \
    --gate-id "${AFS_TV_WALL_GATE_ID:-${AFS_EDGE_ASSIGNED_GATE_ID:-G2_MAIN}}" \
    --token "${AFS_EDGE_EDGE_NODE_TOKEN:-}" \
    --user "${DESK_USER}" \
    "${WH_ARG[@]}" "${DL_ARG[@]}" || echo "WARNING: ANPR engine installation reported an issue; check /var/log/anpr/anpr.log"
fi

echo "=== [4/6] Configuring Managed Browser Policies & Desktop Shortcuts ==="
mkdir -p /etc/opt/chrome/policies/managed /etc/chromium/policies/managed
cat << CHROME_POL > /etc/opt/chrome/policies/managed/afs_station_policy.json
{
  "HomepageLocation": "http://127.0.0.1:8080/login",
  "HomepageIsNewTabPage": false,
  "RestoreOnStartup": 4,
  "RestoreOnStartupURLs": ["http://127.0.0.1:8080/login"],
  "BookmarkBarEnabled": true,
  "PasswordManagerEnabled": false,
  "BrowserSignin": 0,
  "PromotionsEnabled": false,
  "DefaultBrowserSettingEnabled": false,
  "LocalNetworkAccessAllowedForUrls": [
    "http://127.0.0.1:8080",
    "http://127.0.0.1:8085",
    "http://127.0.0.1:8790",
    "http://localhost:8080",
    "http://localhost:8085",
    "http://localhost:8790",
    "http://${CORE_SERVER_IP}:8000",
    "https://${CORE_SERVER_IP}",
    "http://10.43.10.10:8000",
    "https://10.43.10.10",
    "http://192.168.137.10:8000",
    "https://192.168.137.10"
  ],
  "ManagedBookmarks": [
    {"toplevel_name": "AFS Sulur Shortcuts"},
    {"name": "AFS Station Console", "url": "http://127.0.0.1:8080/login"},
    {"name": "55-Inch Gate TV Wall", "url": "http://127.0.0.1:8080/wall/${TV_WALL_GATE_ID}?kiosk_token=${TV_WALL_KIOSK_TOKEN}"},
    {"name": "ANPR Gate TV Display (:8790)", "url": "http://127.0.0.1:8790/display"},
    {"name": "This Workstation IP & Health (:9090)", "url": "https://127.0.0.1:9090/network"},
    {"name": "ML110 Server IP & Health (:9090)", "url": "https://${CORE_SERVER_IP}:9090/network"}
  ]
}
CHROME_POL
cp -f /etc/opt/chrome/policies/managed/afs_station_policy.json /etc/chromium/policies/managed/afs_station_policy.json

BROWSER_BIN="$(command -v google-chrome || command -v chromium || command -v chromium-browser || command -v firefox || true)"
mkdir -p "${DESK_HOME}/Desktop" /usr/local/share/applications

if [[ -n "${BROWSER_BIN}" ]]; then
  cat << APP1 > /usr/local/share/applications/afs-console.desktop
[Desktop Entry]
Version=1.0
Type=Application
Name=AFS Station Console
Comment=Air Force Station Sulur Command & Gate Platform
Exec=${BROWSER_BIN} --app=http://127.0.0.1:8080/login
Icon=security-high
Terminal=false
Categories=System;Security;
APP1

  cat << APP2 > /usr/local/share/applications/afs-tv-wall.desktop
[Desktop Entry]
Version=1.0
Type=Application
Name=AFS 55-Inch Gate TV Wall
Comment=Live Gate Vehicle & Biometric Wall
Exec=${BROWSER_BIN} --start-fullscreen --app=http://127.0.0.1:8080/wall/${TV_WALL_GATE_ID}?kiosk_token=${TV_WALL_KIOSK_TOKEN}
Icon=video-display
Terminal=false
Categories=System;
APP2
fi

cat << APP3 > /usr/local/share/applications/afs-ip-settings.desktop
[Desktop Entry]
Version=1.0
Type=Application
Name=Workstation IP & Network UI
Comment=Graphical IPv4 Address Configuration
Exec=nm-connection-editor
Icon=preferences-system-network
Terminal=false
Categories=Settings;Network;
APP3

cp -f /usr/local/share/applications/afs-*.desktop "${DESK_HOME}/Desktop/"
chmod +x "${DESK_HOME}/Desktop"/afs-*.desktop
chown -R "${DESK_USER}:${DESK_USER}" "${DESK_HOME}/Desktop"

echo "=== [5/6] Applying Desktop UI, Wallpaper & Power/USB Automount Settings (GNOME/Cinnamon) ==="
mkdir -p /usr/share/backgrounds
cat << 'SVG_EOF' > /usr/share/backgrounds/afs-sulur-tactical.svg
<svg xmlns="http://www.w3.org/2000/svg" width="3840" height="2160" viewBox="0 0 3840 2160">
  <defs>
    <linearGradient id="bg" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="#07111f"/>
      <stop offset="50%" stop-color="#0d213a"/>
      <stop offset="100%" stop-color="#060c17"/>
    </linearGradient>
    <radialGradient id="glow" cx="75%" cy="30%" r="55%">
      <stop offset="0%" stop-color="#1e4b85" stop-opacity="0.35"/>
      <stop offset="100%" stop-color="#07111f" stop-opacity="0"/>
    </radialGradient>
  </defs>
  <rect width="3840" height="2160" fill="url(#bg)"/>
  <rect width="3840" height="2160" fill="url(#glow)"/>
  <g stroke="#1f3b63" stroke-opacity="0.28" stroke-width="2">
    <line x1="0" y1="540" x2="3840" y2="540"/>
    <line x1="0" y1="1080" x2="3840" y2="1080"/>
    <line x1="0" y1="1620" x2="3840" y2="1620"/>
    <line x1="960" y1="0" x2="960" y2="2160"/>
    <line x1="1920" y1="0" x2="1920" y2="2160"/>
    <line x1="2880" y1="0" x2="2880" y2="2160"/>
  </g>
  <circle cx="3150" cy="650" r="420" fill="none" stroke="#d4af37" stroke-opacity="0.16" stroke-width="3"/>
  <circle cx="3150" cy="650" r="280" fill="none" stroke="#38bdf8" stroke-opacity="0.18" stroke-width="2"/>
  <text x="180" y="1920" fill="#e2e8f0" fill-opacity="0.82" font-family="Inter, Ubuntu, sans-serif" font-size="54" font-weight="700" letter-spacing="6">AIR FORCE STATION SULUR • 43 WING</text>
  <text x="184" y="1985" fill="#38bdf8" fill-opacity="0.75" font-family="JetBrains Mono, monospace" font-size="28" letter-spacing="4">UNIFIED PERIMETER BIOMETRIC &amp; COMMAND WORKSTATION</text>
</svg>
SVG_EOF

if [[ -S "/run/user/${DESK_UID}/bus" ]]; then
  sudo -u "${DESK_USER}" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${DESK_UID}/bus" bash << 'GSET_EOF' || true
# Disable USB auto-open / MTP popups for Breathalyzer on both GNOME and Cinnamon
gsettings set org.gnome.desktop.media-handling automount-open false 2>/dev/null || true
gsettings set org.gnome.desktop.media-handling automount false 2>/dev/null || true
gsettings set org.cinnamon.desktop.media-handling automount-open false 2>/dev/null || true
gsettings set org.cinnamon.desktop.media-handling automount false 2>/dev/null || true

# Disable idle screen blanking & AC sleep so Gate consoles / TVs stay active
gsettings set org.gnome.desktop.session idle-delay 0 2>/dev/null || true
gsettings set org.gnome.settings-daemon.plugins.power sleep-inactive-ac-type 'nothing' 2>/dev/null || true
gsettings set org.cinnamon.desktop.session idle-delay 0 2>/dev/null || true
gsettings set org.cinnamon.settings-daemon.plugins.power sleep-inactive-ac-timeout 0 2>/dev/null || true
gsettings set org.cinnamon.settings-daemon.plugins.power sleep-display-ac 0 2>/dev/null || true

# Theme & wallpaper (GNOME)
gsettings set org.gnome.desktop.interface color-scheme 'prefer-dark' 2>/dev/null || true
gsettings set org.gnome.desktop.interface gtk-theme 'Yaru-blue-dark' 2>/dev/null || true
gsettings set org.gnome.desktop.interface icon-theme 'Papirus-Dark' 2>/dev/null || true
gsettings set org.gnome.desktop.interface cursor-theme 'Bibata-Modern-Ice' 2>/dev/null || true
gsettings set org.gnome.desktop.interface clock-show-seconds true 2>/dev/null || true
gsettings set org.gnome.desktop.background picture-uri 'file:///usr/share/backgrounds/afs-sulur-tactical.svg' 2>/dev/null || true
gsettings set org.gnome.desktop.background picture-uri-dark 'file:///usr/share/backgrounds/afs-sulur-tactical.svg' 2>/dev/null || true
gsettings set org.gnome.shell.extensions.dash-to-dock dock-position 'BOTTOM' 2>/dev/null || true
gsettings set org.gnome.shell.extensions.dash-to-dock extend-height false 2>/dev/null || true
gsettings set org.gnome.shell favorite-apps "['afs-console.desktop', 'afs-tv-wall.desktop', 'afs-ip-settings.desktop', 'google-chrome.desktop', 'org.gnome.Nautilus.desktop', 'org.gnome.Terminal.desktop']" 2>/dev/null || true

# Theme & wallpaper (Linux Mint Cinnamon)
gsettings set org.cinnamon.desktop.interface icon-theme 'Papirus-Dark' 2>/dev/null || true
gsettings set org.cinnamon.desktop.interface cursor-theme 'Bibata-Modern-Ice' 2>/dev/null || true
gsettings set org.cinnamon.desktop.background picture-uri 'file:///usr/share/backgrounds/afs-sulur-tactical.svg' 2>/dev/null || true
GSET_EOF

  for f in "${DESK_HOME}/Desktop"/afs-*.desktop; do
    sudo -u "${DESK_USER}" DBUS_SESSION_BUS_ADDRESS="unix:path=/run/user/${DESK_UID}/bus" gio set "$f" metadata::trusted true 2>/dev/null || true
  done
fi

echo "=== [6/6] Verifying Edge Agent Health ==="
for _ in {1..20}; do
  curl -fsS http://127.0.0.1:8085/api/v1/edge/status >/dev/null 2>&1 && break
  sleep 1
done

LIVE_IP="$(ip -4 -o addr show dev "${IFACE}" 2>/dev/null | awk '{print $4; exit}' || echo "${TARGET_IP_CIDR}")"
echo ""
echo "===================================================================="
echo " WORKSTATION ${WKS_CODE} CONFIGURED!"
echo "  - Station IP       : ${LIVE_IP}"
echo "  - Core Server URL  : http://${CORE_SERVER_IP}:8000"
echo "  - Local Console    : http://127.0.0.1:8080/login"
echo "  - Edge Status      : $(curl -sS http://127.0.0.1:8085/api/v1/edge/status || echo 'starting')"
echo "  - Cockpit Web UI   : https://${LIVE_IP%%/*}:9090/network"
echo "  - Change IP Later  : sudo afs-set-ip workstation --ip 10.43.10.21/24 --server-ip 10.43.10.10"
echo "===================================================================="
