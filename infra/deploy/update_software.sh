#!/usr/bin/env bash
set -euo pipefail

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo: sudo bash update_software.sh" >&2
  exit 1
fi

USB_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
BUNDLE_PATH="${USB_DIR}/afs-bundle.tar.gz"

if [[ ! -f "${BUNDLE_PATH}" ]]; then
  echo "ERROR: Missing ${BUNDLE_PATH}" >&2
  exit 1
fi

if [[ -d /opt/afs-sulur ]]; then
  echo "Updating AFS Central Server (/opt/afs-sulur)..."
  rm -rf /opt/afs-sulur/apps/core_server/ui_dist
  tar -xzf "${BUNDLE_PATH}" -C /opt/afs-sulur
  /opt/afs-sulur/.venv/bin/pip install --no-build-isolation --no-deps -e /opt/afs-sulur
  set -a && source /etc/afs-sulur/secrets.env && set +a
  cd /opt/afs-sulur && /opt/afs-sulur/.venv/bin/alembic upgrade head
  systemctl restart afs-core.service
  echo "Server updated and restarted cleanly!"
fi

if [[ -d /opt/afs-sulur-edge ]]; then
  echo "Updating AFS Workstation Edge Agent (/opt/afs-sulur-edge)..."
  rm -rf /opt/afs-sulur-edge/apps/core_server/ui_dist
  tar -xzf "${BUNDLE_PATH}" -C /opt/afs-sulur-edge
  cp -f /opt/afs-sulur-edge/infra/mint_workstation/51-afs-workstation-hardware.rules /etc/udev/rules.d/
  udevadm control --reload-rules && udevadm trigger || true
  /opt/afs-sulur-edge/.venv/bin/pip install --no-build-isolation --no-deps -e /opt/afs-sulur-edge
  systemctl restart afs-edge-agent.service
  if [[ -d /opt/afs-sulur-anpr && -d /opt/afs-sulur-edge/apps/anpr ]]; then
    echo "Updating Gate ANPR service (/opt/afs-sulur-anpr)..."
    cp -a /opt/afs-sulur-edge/apps/anpr/anpr.py /opt/afs-sulur-edge/apps/anpr/anpr_ctl.py \
          /opt/afs-sulur-edge/apps/anpr/requirements.txt /opt/afs-sulur-edge/apps/anpr/branding.yaml \
          /opt/afs-sulur-edge/apps/anpr/assets.lock.json /opt/afs-sulur-edge/apps/anpr/anpr_core \
          /opt/afs-sulur-edge/apps/anpr/branding /opt/afs-sulur-edge/apps/anpr/theme /opt/afs-sulur-anpr/
    systemctl restart afs-anpr.service || true
  fi
  echo "Workstation updated and restarted cleanly!"
fi
