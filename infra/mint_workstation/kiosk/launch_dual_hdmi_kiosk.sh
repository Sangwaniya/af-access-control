#!/usr/bin/env bash
# Dual-HDMI Kiosk Launcher — Linux Mint 22 LTS Gate Workstation
# HDMI-1 (Primary): 22" Sentry Operator Console
# HDMI-2 (Extended Right): 55" Smart TV Wall Kiosk (DPMS & screen blanking permanently disabled)
# Strictly air-gapped: zero external URLs.

set -euo pipefail

EDGE_ENV_FILE="${AFS_EDGE_ENV_FILE:-/etc/afs-sulur/edge.env}"
if [[ -f "${EDGE_ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${EDGE_ENV_FILE}"
  set +a
fi

AFS_GATE_ID="${AFS_GATE_ID:?Set AFS_GATE_ID in /etc/afs-sulur/edge.env}"
AFS_WALL_KIOSK_TOKEN="${AFS_WALL_KIOSK_TOKEN:?Set AFS_WALL_KIOSK_TOKEN in /etc/afs-sulur/edge.env}"
AFS_CORE_HOST="${AFS_CORE_HOST:-trident.local}"
BROWSER_BIN="${AFS_KIOSK_BROWSER:-/usr/bin/chromium}"

if [[ ! -x "${BROWSER_BIN}" ]] && command -v google-chrome >/dev/null 2>&1; then
  BROWSER_BIN="$(command -v google-chrome)"
fi

# Configure dual 1080p outputs: HDMI-1 left primary (22" console) + HDMI-2 right (55" Smart TV)
xrandr \
  --output HDMI-1 --mode 1920x1080 --pos 0x0 --primary \
  --output HDMI-2 --mode 1920x1080 --right-of HDMI-1

# Disable screen saver, DPMS sleep, and blanking so the 55" Smart TV never sleeps
xset s off -dpms
xset s noblank

OPERATOR_URL="https://${AFS_CORE_HOST}/app"
WALL_KIOSK_URL="https://${AFS_CORE_HOST}/wall/${AFS_GATE_ID}?kiosk_token=${AFS_WALL_KIOSK_TOKEN}"

"${BROWSER_BIN}" \
  --user-data-dir=/var/tmp/afs-kiosk-hdmi1 \
  --no-first-run \
  --disable-background-networking \
  --window-position=0,0 \
  --window-size=1920,1080 \
  --app="${OPERATOR_URL}" &

"${BROWSER_BIN}" \
  --user-data-dir=/var/tmp/afs-kiosk-hdmi2 \
  --no-first-run \
  --disable-background-networking \
  --kiosk \
  --window-position=1920,0 \
  --window-size=1920,1080 \
  "${WALL_KIOSK_URL}" &

wait
