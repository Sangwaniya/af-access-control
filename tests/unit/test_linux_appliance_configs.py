"""Static security & structural verification suite for Ubuntu 24.04 & Mint 22 configs."""

from __future__ import annotations

import configparser
import json
import re
from pathlib import Path

_REPO_ROOT = Path(__file__).resolve().parents[2]
_ML110_DIR = _REPO_ROOT / "infra" / "ubuntu_ml110"
_MINT_DIR = _REPO_ROOT / "infra" / "mint_workstation"

_EXTERNAL_HTTP_RE = re.compile(
    r"https?://(?!(?:127\.0\.0\.1|10\.\d|localhost|\$\{|:443|:88|:80|\{))"
)
_FORBIDDEN_DUMMY_SECRET_TOKENS = (
    "password_change_me",
    "changeme123",
    "admin123",
    "secret123",
)


def _read_text(path: Path) -> str:
    assert path.is_file(), f"Missing required appliance config file: {path}"
    return path.read_text(encoding="utf-8")


def test_required_ubuntu_and_mint_appliance_files_present_and_air_gapped() -> None:
    """Assert every T-13 appliance file exists with zero external URLs or dummy passwords."""
    expected_files = (
        _ML110_DIR / "docker-compose.yml",
        _ML110_DIR / "Caddyfile",
        _ML110_DIR / "pgbackrest.ml110.conf",
        _ML110_DIR / "usbguard-ml110.conf",
        _ML110_DIR / "provision_ubuntu_ml110.sh",
        _ML110_DIR / "systemd" / "afs-ml110-stack.service",
        _ML110_DIR / "systemd" / "afs-nightly-backup.service",
        _ML110_DIR / "systemd" / "afs-nightly-backup.timer",
        _MINT_DIR / "docker-compose.hot-standby.yml",
        _MINT_DIR / "postgresql.standby.conf",
        _MINT_DIR / "keepalived.standby.conf",
        _MINT_DIR / "promote_standby_to_primary.sh",
        _MINT_DIR / "usbguard-workstation.conf",
        _MINT_DIR / "51-afs-workstation-hardware.rules",
        _MINT_DIR / "afs_chromium_local_network_policy.json",
        _MINT_DIR / "provision_mint_workstation.sh",
        _MINT_DIR / "systemd" / "afs-edge-agent.service",
        _MINT_DIR / "kiosk" / "launch_dual_hdmi_kiosk.sh",
        _MINT_DIR / "kiosk" / "afs-dual-kiosk.desktop",
    )
    for path in expected_files:
        text = _read_text(path)
        assert _EXTERNAL_HTTP_RE.search(text) is None, f"External URL found in {path}"
        lowered = text.lower()
        for dummy in _FORBIDDEN_DUMMY_SECRET_TOKENS:
            assert dummy not in lowered, f"Dummy secret {dummy!r} found in {path}"
        for external_ntp in ("pool.ntp.org", "time.google.com", "time.cloudflare.com"):
            assert external_ntp not in lowered, f"External NTP {external_ntp!r} found in {path}"


def test_caddyfile_tls13_and_port80_iclock_restriction() -> None:
    """Assert Caddyfile enforces TLS 1.3 on :443 and restricts :80 strictly to /iclock/*."""
    caddy = _read_text(_ML110_DIR / "Caddyfile")

    # :443 local PKI + TLS 1.3
    assert "https://:443" in caddy
    assert "tls internal" in caddy
    assert "protocols tls1.3" in caddy

    # :80 strictly proxies /iclock/* and redirects everything else to HTTPS
    port80_match = re.search(r"http://:80\s*\{(?P<body>.*?)\n\}", caddy, flags=re.DOTALL)
    assert port80_match is not None
    port80_body = port80_match.group("body")
    assert "path /iclock/*" in port80_body
    assert "reverse_proxy afs-core:8000" in port80_body
    assert "redir https://{host}{uri}" in port80_body


def test_systemd_units_persistent_timer_and_restart_policies() -> None:
    """Assert systemd boot services and persistent 02:15 IST backup timer directives."""
    timer = configparser.ConfigParser()
    timer.read_string(_read_text(_ML110_DIR / "systemd" / "afs-nightly-backup.timer"))
    assert timer.get("Timer", "Persistent").lower() == "true"
    assert timer.get("Timer", "OnCalendar") == "*-*-* 02:15:00"
    assert timer.get("Install", "WantedBy") == "timers.target"

    ml110_unit = configparser.ConfigParser()
    ml110_unit.read_string(_read_text(_ML110_DIR / "systemd" / "afs-ml110-stack.service"))
    assert ml110_unit.get("Service", "Restart") == "always"
    assert ml110_unit.get("Install", "WantedBy") == "multi-user.target"

    edge_unit_text = _read_text(_MINT_DIR / "systemd" / "afs-edge-agent.service")
    edge_unit = configparser.ConfigParser()
    edge_unit.read_string(edge_unit_text)
    assert edge_unit.get("Service", "Restart") == "always"
    assert edge_unit.get("Install", "WantedBy") == "multi-user.target"
    assert "ENABLE_BACKGROUND_SYNC_LOOP=true" in edge_unit_text

    nightly_unit = configparser.ConfigParser()
    nightly_unit.read_string(_read_text(_ML110_DIR / "systemd" / "afs-nightly-backup.service"))
    assert nightly_unit.get("Service", "Type") == "oneshot"
    assert "core_server.services.ha_backup_service" in nightly_unit.get("Service", "ExecStart")


def test_pgbackrest_aes256_and_six_month_retention() -> None:
    """Assert pgbackrest.ml110.conf enables AES-256 encryption and >= 26 weeks retention."""
    cfg = configparser.ConfigParser()
    cfg.read_string(_read_text(_ML110_DIR / "pgbackrest.ml110.conf"))
    cipher = cfg.get("global", "repo1-cipher-type").lower()
    assert cipher.startswith("aes-256-")
    assert "${PGBACKREST_REPO1_CIPHER_PASS}" in cfg.get("global", "repo1-cipher-pass")

    retention_type = cfg.get("global", "repo1-retention-full-type").lower()
    retention_val = cfg.getint("global", "repo1-retention-full")
    if retention_type == "time":
        # time retention is in days; >= 26 weeks requires >= 182 days
        assert retention_val >= 182
    else:
        assert retention_val >= 26


def test_usbguard_and_dual_hdmi_kiosk_and_standby_failover() -> None:
    """Assert USBGuard HID/mass-storage rules, Dual-HDMI DPMS disable & NVMe standby config."""
    wks_usb = _read_text(_MINT_DIR / "usbguard-workstation.conf")
    assert "allow with-interface" in wks_usb
    assert "03:00:*" in wks_usb
    assert "03:01:*" in wks_usb
    assert "ff:42:01" in wks_usb
    assert "reject with-interface equals { 08:*:*" in wks_usb

    udev_rules = _read_text(_MINT_DIR / "51-afs-workstation-hardware.rules")
    assert 'TAG+="uaccess"' in udev_rules
    assert 'MODE="0660"' in udev_rules
    assert 'ATTRS{bInterfaceClass}=="ff"' in udev_rules
    assert "ttyACM" in udev_rules

    chromium_policy = json.loads(_read_text(_MINT_DIR / "afs_chromium_local_network_policy.json"))
    allowed_urls = chromium_policy["LocalNetworkAccessAllowedForUrls"]
    assert "http://127.0.0.1:8085" in allowed_urls
    assert "http://localhost:8085" in allowed_urls

    provision_sh = _read_text(_MINT_DIR / "provision_mint_workstation.sh")
    assert "android-sdk-platform-tools-common" in provision_sh
    assert "51-afs-workstation-hardware.rules" in provision_sh
    assert "afs_chromium_local_network_policy.json" in provision_sh

    ml110_usb = _read_text(_ML110_DIR / "usbguard-ml110.conf")
    assert "reject with-interface equals { 08:*:*" in ml110_usb

    kiosk_sh = _read_text(_MINT_DIR / "kiosk" / "launch_dual_hdmi_kiosk.sh")
    assert "set -euo pipefail" in kiosk_sh
    assert "HDMI-1" in kiosk_sh
    assert "HDMI-2" in kiosk_sh
    assert "-dpms" in kiosk_sh
    assert "--kiosk" in kiosk_sh
    assert "AFS_WALL_KIOSK_TOKEN" in kiosk_sh

    standby_conf = _read_text(_MINT_DIR / "postgresql.standby.conf")
    assert "hot_standby = on" in standby_conf
    assert "wal_retrieve_retry_interval = 2s" in standby_conf

    keepalived_conf = _read_text(_MINT_DIR / "keepalived.standby.conf")
    assert "10.43.0.10" in keepalived_conf
    assert "advert_int 1" in keepalived_conf
    assert "promote_standby_to_primary.sh" in keepalived_conf

    promote_sh = _read_text(_MINT_DIR / "promote_standby_to_primary.sh")
    assert "set -euo pipefail" in promote_sh
    assert "pg_promote" in promote_sh
    assert "pg_is_in_recovery()" in promote_sh

    compose_ml110 = _read_text(_ML110_DIR / "docker-compose.yml")
    for svc in ("afs-caddy:", "afs-core:", "afs-postgres:", "afs-valkey:"):
        assert svc in compose_ml110
    assert "AUTO_BOOT_RECONCILE" in compose_ml110
