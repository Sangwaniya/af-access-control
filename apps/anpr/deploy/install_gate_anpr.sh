#!/usr/bin/env bash
set -euo pipefail

# Standalone AF-Station Main Gate ANPR CPU Installer (Ubuntu 24.04 / Linux Mint 22 LTS)
# Configures 24/7 background dual-camera (Entry IN + Exit OUT) ANPR engine + :8790 HDMI/LAN display.

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run as root: sudo bash install_gate_anpr.sh [OPTIONS]" >&2
  exit 1
fi

SRC_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
if [[ ! -f "${SRC_DIR}/anpr.py" && -f "${SRC_DIR}/../anpr.py" ]]; then
  SRC_DIR="$(cd "${SRC_DIR}/.." && pwd)"
fi
PREFIX="/opt/afs-sulur-anpr"
ETC_DIR="/etc/anpr"
DATA_DIR="/var/lib/anpr/data"
KEY_DIR="/var/lib/anpr/keys"
LOG_DIR="/var/log/anpr"
DESK_USER="${SUDO_USER:-$(logname 2>/dev/null || awk -F: '$3>=1000 && $3<60000 {print $1; exit}' /etc/passwd)}"

SERVER_IP="192.168.137.10"
SERVER_URL=""
GATE_ID="G2_MAIN"
SERVER_TOKEN=""
ENTRY_RTSP="rtsp://admin:password@192.168.1.101:554/Streaming/Channels/101"
EXIT_RTSP="rtsp://admin:password@192.168.1.102:554/Streaming/Channels/101"
HOLD_SEC="90"
DOWNLOAD_MODELS="false"
WHEELHOUSE_DIR=""

while [[ $# -gt 0 ]]; do
  case "$1" in
    --server-ip) SERVER_IP="${2:?Missing --server-ip}"; shift 2 ;;
    --server-url) SERVER_URL="${2:?Missing --server-url}"; shift 2 ;;
    --gate-id) GATE_ID="${2:?Missing --gate-id}"; shift 2 ;;
    --token) SERVER_TOKEN="${2:?Missing --token}"; shift 2 ;;
    --entry-rtsp) ENTRY_RTSP="${2:?Missing --entry-rtsp}"; shift 2 ;;
    --exit-rtsp) EXIT_RTSP="${2:?Missing --exit-rtsp}"; shift 2 ;;
    --hold-sec) HOLD_SEC="${2:?Missing --hold-sec}"; shift 2 ;;
    --user) DESK_USER="${2:?Missing --user}"; shift 2 ;;
    --wheelhouse) WHEELHOUSE_DIR="${2:?Missing --wheelhouse}"; shift 2 ;;
    --download-models) DOWNLOAD_MODELS="true"; shift ;;
    --help|-h)
      echo "Usage: sudo bash install_gate_anpr.sh --server-ip 192.168.137.10 --token afse1... [--gate-id G2_MAIN] [--entry-rtsp rtsp://...] [--exit-rtsp rtsp://...] [--hold-sec 90] [--download-models]"
      exit 0
      ;;
    *) echo "Unknown flag: $1" >&2; exit 1 ;;
  esac
done

BASE_SERVER="${SERVER_URL:-http://${SERVER_IP}:8000}"
BASE_SERVER="${BASE_SERVER%/}"
DESK_HOME="$(getent passwd "${DESK_USER}" | cut -d: -f6 || echo /root)"

mkdir -p "${PREFIX}" "${ETC_DIR}" "${DATA_DIR}" "${KEY_DIR}" "${LOG_DIR}"
cp -a "${SRC_DIR}/anpr.py" "${SRC_DIR}/anpr_ctl.py" "${SRC_DIR}/requirements.txt" \
      "${SRC_DIR}/branding.yaml" "${SRC_DIR}/assets.lock.json" \
      "${SRC_DIR}/config.yaml" "${SRC_DIR}/config.main_gate.yaml" \
      "${SRC_DIR}/anpr_core" "${SRC_DIR}/branding" "${SRC_DIR}/theme" "${SRC_DIR}/deploy" "${PREFIX}/"
if [[ -d "${SRC_DIR}/models_cache" ]]; then
  cp -a "${SRC_DIR}/models_cache" "${PREFIX}/"
fi

if [[ ! -d "${PREFIX}/.venv" ]]; then
  python3 -m venv "${PREFIX}/.venv"
fi
WH_PATH="${WHEELHOUSE_DIR:-${SRC_DIR}/wheelhouse}"
if [[ -d "${WH_PATH}" ]]; then
  "${PREFIX}/.venv/bin/pip" install --no-index --find-links "${WH_PATH}" -r "${PREFIX}/requirements.txt"
else
  "${PREFIX}/.venv/bin/pip" install --upgrade pip || true
  "${PREFIX}/.venv/bin/pip" install -r "${PREFIX}/requirements.txt" || true
fi

cat << ENV_EOF > "${ETC_DIR}/anpr.env"
ANPR_GATE_ID=${GATE_ID}
ANPR_EVENT_URL=${BASE_SERVER}/api/v1/vehicles/edge/anpr-event
ANPR_SERVER_TOKEN=${SERVER_TOKEN}
ANPR_EVENT_HOLD_SEC=${HOLD_SEC}
ANPR_PRESENCE_CACHE_SEC=${HOLD_SEC}
ANPR_DISPLAY_REMOTE=true
ENV_EOF
chmod 600 "${ETC_DIR}/anpr.env"

if [[ ! -f "${ETC_DIR}/config.yaml" ]]; then
  cat << CFG_EOF > "${ETC_DIR}/config.yaml"
power_mode: adaptive

cameras:
  - camera_id: ${GATE_ID}_CAM_ENTRY
    label: "MAIN GATE ENTRY (IN)"
    gate_id: ${GATE_ID}
    direction: IN
    lane_type: FOUR_WHEELER
    enabled: true
    source: ${ENTRY_RTSP}
    rtsp_transport: tcp
  - camera_id: ${GATE_ID}_CAM_EXIT
    label: "MAIN GATE EXIT (OUT)"
    gate_id: ${GATE_ID}
    direction: OUT
    lane_type: FOUR_WHEELER
    enabled: true
    source: ${EXIT_RTSP}
    rtsp_transport: tcp

models:
  cache_dir: ${PREFIX}/models_cache
  allow_download_on_start: false
  detector_model: yolo-v9-s-608-license-plate-end2end
  ocr_model: cct-s-v2-global-model
  device: auto

voter:
  min_votes: 3
  min_votes_on_track_end: 2
  min_avg_confidence: 0.75
  cooldown_seconds: ${HOLD_SEC}.0

adaptive:
  idle_fps: 6.0
  min_motion_area_pct: 1.2
  wake_confirm_frames: 2
  hangover_sec: 5.0
  probe_interval_sec: 20.0
  probe_on_startup: true
  idle_decode_mode: auto

storage:
  output_dir: ${DATA_DIR}

sinks:
  jsonl:
    enabled: true
    path: ${DATA_DIR}/events.jsonl
  sqlite:
    enabled: true
    path: ${DATA_DIR}/anpr_events.db
  stdout:
    enabled: true

supervisor:
  health_file: ${DATA_DIR}/health.json

logging:
  level: INFO
  file: ${LOG_DIR}/anpr.log

display:
  enabled: true
  host: 0.0.0.0
  port: 8790
  event_hold_sec: ${HOLD_SEC}.0
  queue_policy: replace
  defence_policy: show
  remote_enabled: true
  theme: iaf
  branding_file: ${PREFIX}/branding.yaml
  stream_fps: 15.0
  stream_overlay: true

branding:
  require_official: false
  tokens_file: ${PREFIX}/theme/tokens.json
  assets_lock_file: ${PREFIX}/assets.lock.json

vehicle_lookup:
  enabled: true
  mode: anpr_event
  base_url: ${BASE_SERVER}/api/v1/vehicles
  event_url: ${BASE_SERVER}/api/v1/vehicles/edge/anpr-event
  gate_id: ${GATE_ID}
  direction: AUTO
  save_only_if_valid: true
  presence_cache_sec: ${HOLD_SEC}.0
  display_refresh_interval_sec: 3.0
  timeout_sec: 2.0
  cache_ttl_sec: 10.0
CFG_EOF
  chmod 640 "${ETC_DIR}/config.yaml"
fi

if [[ "${DOWNLOAD_MODELS}" == "true" ]]; then
  mkdir -p "${PREFIX}/models_cache"
  "${PREFIX}/.venv/bin/python" "${PREFIX}/anpr.py" --config "${ETC_DIR}/config.yaml" --download-models --model-cache-dir "${PREFIX}/models_cache" || true
fi

cat << SVC_EOF > /etc/systemd/system/afs-anpr.service
[Unit]
Description=AFS Sulur Gate ANPR Multi-Camera Engine & TV Display (${GATE_ID})
After=network-online.target
Wants=network-online.target

[Service]
Type=simple
User=${DESK_USER}
SupplementaryGroups=video
WorkingDirectory=${PREFIX}
Environment=ANPR_CONFIG=${ETC_DIR}/config.yaml
EnvironmentFile=${ETC_DIR}/anpr.env
ExecStart=${PREFIX}/.venv/bin/python ${PREFIX}/anpr.py --config ${ETC_DIR}/config.yaml
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
SVC_EOF

if [[ -f "${SRC_DIR}/deploy/udev/99-anpr-camera.rules" ]]; then
  cp -f "${SRC_DIR}/deploy/udev/99-anpr-camera.rules" /etc/udev/rules.d/
  udevadm control --reload-rules && udevadm trigger || true
fi

if command -v ufw >/dev/null 2>&1; then
  ufw allow 8790/tcp >/dev/null 2>&1 || true
fi

chown -R "${DESK_USER}" "${PREFIX}" "${ETC_DIR}" /var/lib/anpr "${LOG_DIR}"
systemctl daemon-reload
systemctl enable --now afs-anpr.service
systemctl restart afs-anpr.service

BROWSER_BIN="$(command -v google-chrome || command -v chromium || command -v chromium-browser || true)"
if [[ -n "${BROWSER_BIN}" && -d "${DESK_HOME}" ]]; then
  mkdir -p "${DESK_HOME}/.config/autostart" "${DESK_HOME}/Desktop"
  cat << KIOSK_EOF > "${DESK_HOME}/.config/autostart/afs-anpr-display.desktop"
[Desktop Entry]
Type=Application
Name=AFS ANPR Gate TV Display
Exec=${BROWSER_BIN} --start-fullscreen --app=http://127.0.0.1:8790/display
Terminal=false
X-GNOME-Autostart-enabled=true
KIOSK_EOF
  cp -f "${DESK_HOME}/.config/autostart/afs-anpr-display.desktop" "${DESK_HOME}/Desktop/afs-anpr-display.desktop"
  chmod +x "${DESK_HOME}/Desktop/afs-anpr-display.desktop" "${DESK_HOME}/.config/autostart/afs-anpr-display.desktop"
  chown -R "${DESK_USER}:${DESK_USER}" "${DESK_HOME}/.config/autostart" "${DESK_HOME}/Desktop"
fi

echo "===================================================================="
echo " AF-STATION ANPR GATE SERVICE ACTIVE (${GATE_ID})"
echo "  - Config File    : ${ETC_DIR}/config.yaml"
echo "  - Token/Env File : ${ETC_DIR}/anpr.env"
echo "  - HDMI TV URL    : http://127.0.0.1:8790/display"
echo "  - Service Status : systemctl status afs-anpr.service"
echo "===================================================================="
