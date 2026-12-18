#!/usr/bin/env bash
set -euo pipefail

ACTION="${1:-install}"
PREFIX="/opt/anpr"
ETC_DIR="/etc/anpr"
DATA_DIR="/var/lib/anpr"
LOG_DIR="/var/log/anpr"

require_root() {
  if [ "$(id -u)" -ne 0 ]; then
    echo "Please run as root (sudo $0 $*)" >&2
    exit 1
  fi
}

case "$ACTION" in
  install|upgrade)
    require_root "$@"
    getent group anpr >/dev/null || groupadd --system anpr
    id -u anpr >/dev/null 2>&1 || useradd --system --gid anpr --home-dir "$DATA_DIR" --shell /usr/sbin/nologin anpr
    usermod -aG video anpr || true

    mkdir -p "$PREFIX" "$ETC_DIR/conf.d" "$DATA_DIR" "$LOG_DIR"
    cp -a anpr.py anpr_ctl.py requirements.txt branding.yaml assets.lock.json config.yaml config.main_gate.yaml anpr_core branding theme "$PREFIX/"
    if [ -d models_cache ]; then cp -a models_cache "$PREFIX/"; fi
    if [ ! -f "$ETC_DIR/config.yaml" ]; then
      if [ -f config.main_gate.yaml ]; then
        cp config.main_gate.yaml "$ETC_DIR/config.yaml"
      else
        cp config.yaml "$ETC_DIR/config.yaml"
      fi
    else
      echo "Preserving existing $ETC_DIR/config.yaml"
    fi

    if [ ! -d "$PREFIX/.venv" ]; then
      python3 -m venv "$PREFIX/.venv"
    fi
    if [ -d wheelhouse ]; then
      "$PREFIX/.venv/bin/pip" install --no-index --find-links wheelhouse -r "$PREFIX/requirements.txt"
    else
      "$PREFIX/.venv/bin/pip" install --upgrade pip
      "$PREFIX/.venv/bin/pip" install -r "$PREFIX/requirements.txt"
    fi

    cp deploy/systemd/anpr-engine.service deploy/systemd/anpr-kiosk.service /lib/systemd/system/
    cp deploy/udev/99-anpr-camera.rules /etc/udev/rules.d/
    printf '#!/bin/sh\nexec %s/.venv/bin/python %s/anpr_ctl.py "$@"\n' "$PREFIX" "$PREFIX" > /usr/local/bin/anpr-ctl
    chmod 755 /usr/local/bin/anpr-ctl

    chown -R anpr:anpr "$PREFIX" "$DATA_DIR" "$LOG_DIR"
    udevadm control --reload-rules || true
    udevadm trigger || true
    systemctl daemon-reload
    systemctl disable anpr-display.service 2>/dev/null || true
    systemctl enable anpr-engine.service anpr-kiosk.service
    echo "ANPR $ACTION complete (unified engine + :8790 TV display)."
    ;;
  uninstall)
    require_root "$@"
    systemctl stop anpr-kiosk.service anpr-display.service anpr-engine.service || true
    systemctl disable anpr-kiosk.service anpr-display.service anpr-engine.service || true
    rm -f /lib/systemd/system/anpr-*.service /etc/udev/rules.d/99-anpr-camera.rules /usr/local/bin/anpr-ctl
    rm -rf "$PREFIX"
    systemctl daemon-reload || true
    echo "Uninstalled $PREFIX (preserved $ETC_DIR and $DATA_DIR)."
    ;;
  purge)
    require_root "$@"
    "$0" uninstall
    rm -rf "$ETC_DIR" "$DATA_DIR" "$LOG_DIR"
    echo "Purged all ANPR config, data, and logs."
    ;;
  *)
    echo "Usage: $0 {install|upgrade|uninstall|purge}" >&2
    exit 2
    ;;
esac
