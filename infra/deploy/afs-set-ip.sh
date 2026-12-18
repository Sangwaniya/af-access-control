#!/usr/bin/env bash
set -euo pipefail

# AFS Sulur 1-Command IP Changer (Server & Workstations)
# Updates NetworkManager IPv4, /etc/hosts (afs-core.lan), Caddy, Chrony,
# edge.env, and Chromium/Chrome local network policies in one atomic pass.

if [[ "${EUID}" -ne 0 ]]; then
  echo "Run with sudo: sudo afs-set-ip [server|workstation] ..." >&2
  exit 1
fi

ROLE=""
NEW_IP_CIDR=""
SERVER_IP=""
GATEWAY=""
DNS_SERVERS=""
KEEP_IP_CIDR=""
IFACE_OVERRIDE=""

usage() {
  cat <<'EOF'
Usage:
  Interactive:
    sudo afs-set-ip

  Server:
    sudo afs-set-ip server --ip 10.43.10.10/24 [--gateway 10.43.10.1|none] [--dns 8.8.8.8|none] [--keep-ip 192.168.137.10/24]

  Workstation:
    sudo afs-set-ip workstation --ip 10.43.10.21/24 --server-ip 10.43.10.10 [--gateway 10.43.10.1|none] [--dns 8.8.8.8|none]

Notes:
  - Omit --gateway or pass '--gateway none' when running on an isolated PoE switch.
  - On Server, '--keep-ip 192.168.137.10/24' keeps the old IP as a secondary address
    during field cutover so existing FRTs keep syncing while you reconfigure them one by one.
EOF
}

if [[ $# -gt 0 ]]; then
  case "$1" in
    server|workstation)
      ROLE="$1"
      shift
      ;;
    -h|--help)
      usage
      exit 0
      ;;
  esac
fi

while [[ $# -gt 0 ]]; do
  case "$1" in
    --ip)
      NEW_IP_CIDR="${2:?Missing value for --ip}"
      shift 2
      ;;
    --server-ip)
      SERVER_IP="${2:?Missing value for --server-ip}"
      shift 2
      ;;
    --gateway)
      GATEWAY="${2:?Missing value for --gateway}"
      shift 2
      ;;
    --dns)
      DNS_SERVERS="${2:?Missing value for --dns}"
      shift 2
      ;;
    --keep-ip)
      KEEP_IP_CIDR="${2:?Missing value for --keep-ip}"
      shift 2
      ;;
    --iface)
      IFACE_OVERRIDE="${2:?Missing value for --iface}"
      shift 2
      ;;
    -h|--help)
      usage
      exit 0
      ;;
    *)
      echo "Unknown argument: $1" >&2
      usage
      exit 1
      ;;
  esac
done

if [[ -z "${ROLE}" ]]; then
  if [[ -d /opt/afs-sulur ]]; then
    ROLE="server"
  elif [[ -d /opt/afs-sulur-edge ]]; then
    ROLE="workstation"
  else
    echo "Cannot auto-detect role; pass 'server' or 'workstation'." >&2
    exit 1
  fi
fi

detect_iface() {
  local candidate=""
  if [[ -n "${IFACE_OVERRIDE}" ]]; then
    echo "${IFACE_OVERRIDE}"
    return
  fi
  candidate="$(ip -o link show up | awk -F': ' '$2 ~ /^(en|eth)/ {print $2; exit}')"
  if [[ -z "${candidate}" ]]; then
    candidate="$(ip -o link show | awk -F': ' '$2 ~ /^(en|eth)/ {print $2; exit}')"
  fi
  echo "${candidate}"
}

IFACE="$(detect_iface)"
if [[ -z "${IFACE}" ]]; then
  echo "ERROR: Could not find an Ethernet interface (en* / eth*)." >&2
  exit 1
fi

CURRENT_IP="$(ip -4 -o addr show dev "${IFACE}" | awk '{print $4; exit}' || true)"

if [[ -z "${NEW_IP_CIDR}" ]]; then
  echo "Detected role: ${ROLE} | Interface: ${IFACE} | Current IP: ${CURRENT_IP:-none}"
  read -rp "New static IP/CIDR (e.g. 10.43.10.10/24 or 192.168.137.10/24): " NEW_IP_CIDR
  read -rp "Default gateway (leave blank for isolated switch / none): " GATEWAY
  read -rp "DNS server(s) comma-separated (leave blank for none): " DNS_SERVERS
  if [[ "${ROLE}" == "workstation" ]]; then
    read -rp "Core Server IP (e.g. 10.43.10.10 or 192.168.137.10): " SERVER_IP
  else
    read -rp "Keep an extra transition IP/CIDR? (optional, leave blank to replace): " KEEP_IP_CIDR
  fi
fi

if [[ "${NEW_IP_CIDR}" != */* ]]; then
  NEW_IP_CIDR="${NEW_IP_CIDR}/24"
fi
NEW_IP_ONLY="${NEW_IP_CIDR%%/*}"

if [[ "${ROLE}" == "server" && -z "${SERVER_IP}" ]]; then
  SERVER_IP="${NEW_IP_ONLY}"
fi
if [[ "${ROLE}" == "workstation" && -z "${SERVER_IP}" ]]; then
  if [[ -f /etc/afs-sulur/edge.env ]]; then
    SERVER_IP="$(awk -F= '/^AFS_EDGE_CORE_SERVER_URL=/{print $2}' /etc/afs-sulur/edge.env | sed -E 's#https?://([^:/]+).*#\1#')"
  fi
  SERVER_IP="${SERVER_IP:-192.168.137.10}"
fi

# 1. Update /etc/hosts alias afs-core.lan
if grep -qE '[[:space:]]afs-core\.lan([[:space:]]|$)' /etc/hosts; then
  sed -i -E "s/^.*[[:space:]]afs-core\.lan([[:space:]]|$).*/${SERVER_IP} afs-core.lan/" /etc/hosts
else
  echo "${SERVER_IP} afs-core.lan" >> /etc/hosts
fi

# 2. Update NetworkManager connection profile cleanly
ensure_nm_connection() {
  local con_name=""
  con_name="$(nmcli -t -f NAME,DEVICE con show --active | awk -F: -v dev="${IFACE}" '$2==dev {print $1; exit}' || true)"
  if [[ -z "${con_name}" ]]; then
    con_name="$(nmcli -t -f NAME,DEVICE con show | awk -F: -v dev="${IFACE}" '$2==dev {print $1; exit}' || true)"
  fi
  if [[ -z "${con_name}" ]]; then
    con_name="AFS-Station-LAN"
    nmcli con add type ethernet ifname "${IFACE}" con-name "${con_name}" ipv4.method manual ipv4.addresses "${NEW_IP_CIDR}"
  fi

  local addr_list="${NEW_IP_CIDR}"
  if [[ -n "${KEEP_IP_CIDR}" && "${KEEP_IP_CIDR}" != "none" ]]; then
    if [[ "${KEEP_IP_CIDR}" != */* ]]; then
      KEEP_IP_CIDR="${KEEP_IP_CIDR}/24"
    fi
    if [[ "${KEEP_IP_CIDR}" != "${NEW_IP_CIDR}" ]]; then
      addr_list="${NEW_IP_CIDR},${KEEP_IP_CIDR}"
    fi
  fi

  nmcli con mod "${con_name}" ipv4.method manual ipv4.addresses "${addr_list}" connection.autoconnect yes

  if [[ -n "${GATEWAY}" && "${GATEWAY}" != "none" ]]; then
    nmcli con mod "${con_name}" ipv4.never-default no ipv4.gateway "${GATEWAY}"
  elif [[ "${GATEWAY}" == "none" ]]; then
    nmcli con mod "${con_name}" ipv4.gateway ""
  fi

  if [[ -n "${DNS_SERVERS}" && "${DNS_SERVERS}" != "none" ]]; then
    nmcli con mod "${con_name}" ipv4.dns "${DNS_SERVERS}" ipv4.ignore-auto-dns yes
  elif [[ "${DNS_SERVERS}" == "none" ]]; then
    nmcli con mod "${con_name}" ipv4.dns "" ipv4.ignore-auto-dns no
  fi

  # Apply in a short detached subshell if IP is changing so SSH callers get a clean reply before IP swap
  if [[ "${CURRENT_IP%%/*}" != "${NEW_IP_ONLY}" && -z "${KEEP_IP_CIDR}" ]]; then
    nohup bash -c "sleep 1; nmcli con up '${con_name}' >/dev/null 2>&1 || true" >/dev/null 2>&1 &
  else
    nmcli con up "${con_name}" >/dev/null 2>&1 || true
  fi
}

# 3. Role-specific service configs
if [[ "${ROLE}" == "server" ]]; then
  cat << CADDY_EOF > /etc/caddy/Caddyfile
{
    auto_https disable_redirects
}

:80, :88 {
    reverse_proxy 127.0.0.1:8000
}

https://${NEW_IP_ONLY}, https://10.43.10.10, https://192.168.137.10, https://afs-core.lan, https://localhost {
    tls internal
    reverse_proxy 127.0.0.1:8000 {
        flush_interval -1
    }
}
CADDY_EOF
  caddy validate --config /etc/caddy/Caddyfile >/dev/null
  systemctl reload caddy || systemctl restart caddy

  cat << 'CHRONY_EOF' > /etc/chrony/conf.d/afs-sulur-airgap.conf
local stratum 10
allow 192.168.137.0/24
allow 10.43.0.0/16
allow 10.48.0.0/16
makestep 1.0 3
rtcsync
CHRONY_EOF
  systemctl restart chrony || true

  if command -v ufw >/dev/null 2>&1; then
    for p in 22/tcp 80/tcp 88/tcp 443/tcp 8000/tcp 9090/tcp 123/udp; do
      ufw allow "${p}" >/dev/null 2>&1 || true
    done
  fi

  ensure_nm_connection
  echo "Server IP transition scheduled/applied: ${NEW_IP_CIDR} (keep=${KEEP_IP_CIDR:-none})"
  echo "  - Console HTTP  : http://${NEW_IP_ONLY}:8000/login"
  echo "  - Console HTTPS : https://${NEW_IP_ONLY}/login"
  echo "  - Cockpit GUI   : https://${NEW_IP_ONLY}:9090/network"
else
  # Update edge.env
  if [[ -f /etc/afs-sulur/edge.env ]]; then
    if grep -q '^AFS_EDGE_CORE_SERVER_URL=' /etc/afs-sulur/edge.env; then
      sed -i -E "s|^AFS_EDGE_CORE_SERVER_URL=.*|AFS_EDGE_CORE_SERVER_URL=http://${SERVER_IP}:8000|" /etc/afs-sulur/edge.env
    else
      echo "AFS_EDGE_CORE_SERVER_URL=http://${SERVER_IP}:8000" >> /etc/afs-sulur/edge.env
    fi
  fi

  # Update local Caddy reverse proxy (:8080)
  cat << WCADDY > /etc/caddy/Caddyfile
:8080 {
    handle /api/v1/edge/* {
        reverse_proxy 127.0.0.1:8085
    }
    handle /ws/edge/* {
        reverse_proxy 127.0.0.1:8085
    }
    handle {
        reverse_proxy ${SERVER_IP}:8000 {
            flush_interval -1
        }
    }
}
WCADDY
  caddy validate --config /etc/caddy/Caddyfile >/dev/null
  systemctl reload caddy || systemctl restart caddy

  # Update Chrony client
  cat << CHRONY_C > /etc/chrony/conf.d/afs-sulur-client.conf
server ${SERVER_IP} iburst prefer
makestep 1.0 3
rtcsync
CHRONY_C
  systemctl restart chrony || true

  # Update Chrome/Chromium policy if present
  for pol in /etc/opt/chrome/policies/managed/afs_station_policy.json /etc/chromium/policies/managed/afs_station_policy.json; do
    if [[ -f "${pol}" ]]; then
      python3 - "${pol}" "${SERVER_IP}" <<'PY_POL'
import json, sys
path, srv = sys.argv[1], sys.argv[2]
with open(path, "r", encoding="utf-8") as f:
    data = json.load(f)
urls = [
    "http://127.0.0.1:8080",
    "http://127.0.0.1:8085",
    "http://localhost:8080",
    "http://localhost:8085",
    f"http://{srv}:8000",
    f"https://{srv}",
    "http://10.43.10.10:8000",
    "https://10.43.10.10",
    "http://192.168.137.10:8000",
    "https://192.168.137.10",
]
data["LocalNetworkAccessAllowedForUrls"] = list(dict.fromkeys(urls))
for bm in data.get("ManagedBookmarks", []):
    if isinstance(bm, dict) and "ML110 Server" in str(bm.get("name", "")):
        bm["url"] = f"https://{srv}:9090/network"
with open(path, "w", encoding="utf-8") as f:
    json.dump(data, f, indent=2)
PY_POL
    fi
  done

  # Update ANPR config/env if installed on Gate CPU
  if [[ -f /etc/anpr/anpr.env ]]; then
    sed -i -E "s|^ANPR_EVENT_URL=.*|ANPR_EVENT_URL=http://${SERVER_IP}:8000/api/v1/vehicles/edge/anpr-event|" /etc/anpr/anpr.env || true
  fi
  if [[ -f /etc/anpr/config.yaml ]]; then
    sed -i -E "s|https?://[0-9]+\.[0-9]+\.[0-9]+\.[0-9]+:8000/api/v1/vehicles|http://${SERVER_IP}:8000/api/v1/vehicles|g" /etc/anpr/config.yaml || true
  fi

  systemctl restart afs-edge-agent.service || true
  systemctl restart afs-anpr.service || true
  ensure_nm_connection
  echo "Workstation IP transition scheduled/applied: ${NEW_IP_CIDR} -> Core Server ${SERVER_IP}"
  echo "  - Local Console : http://127.0.0.1:8080/login"
  echo "  - ANPR TV Screen: http://${NEW_IP_ONLY}:8790/display"
  echo "  - Cockpit GUI   : https://${NEW_IP_ONLY}:9090/network"
fi
