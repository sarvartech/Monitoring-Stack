#!/usr/bin/env bash
# ==============================================================================
# Enterprise VM Monitoring — Native Grafana Server Installer & Auto-Provisioner
# Supports: Ubuntu / Debian (apt) AND CentOS / Rocky / AlmaLinux / RHEL (dnf/yum)
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${ROOT_DIR}/.env"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'

log_info()  { echo -e "${CYAN}[INFO]${NC}  $*"; }
log_ok()    { echo -e "${GREEN}[OK]${NC}    $*"; }
log_warn()  { echo -e "${YELLOW}[WARN]${NC}  $*"; }
log_err()   { echo -e "${RED}[ERROR]${NC} $*" >&2; }

if [[ "${EUID}" -ne 0 ]]; then
  log_err "Please run as root (e.g., sudo ./install-grafana.sh)"
  exit 1
fi

if [[ ! -f "${ENV_FILE}" ]]; then
  log_err ".env file not found at ${ENV_FILE}!"
  log_err "Run: cp ${ROOT_DIR}/.env.example ${ENV_FILE} && nano ${ENV_FILE}"
  exit 1
fi

log_info "Loading configuration from ${ENV_FILE}"
set -a
# shellcheck disable=SC1090
source "${ENV_FILE}"
set +a

GRAFANA_PORT="${GRAFANA_PORT:-3000}"
GRAFANA_ADMIN_USER="${GRAFANA_ADMIN_USER:-admin}"
GRAFANA_ADMIN_PASSWORD="${GRAFANA_ADMIN_PASSWORD:-ChangeMe_StrongPass123!}"
PROMETHEUS_URL="${PROMETHEUS_URL:-http://127.0.0.1:9090}"
PROMETHEUS_SCRAPE_INTERVAL="${PROMETHEUS_SCRAPE_INTERVAL:-15s}"

THRESHOLD_CPU="${THRESHOLD_CPU:-85}"
THRESHOLD_RAM="${THRESHOLD_RAM:-85}"
THRESHOLD_DISK="${THRESHOLD_DISK:-85}"
THRESHOLD_NETWORK_MBPS="${THRESHOLD_NETWORK_MBPS:-500}"
THRESHOLD_PROCESS="${THRESHOLD_PROCESS:-1000}"
ALERT_FOR_DURATION="${ALERT_FOR_DURATION:-1m}"

# Convert Mbps to bits/sec for PromQL threshold comparison
THRESHOLD_NETWORK_BPS="$(python3 -c "print(int(float('${THRESHOLD_NETWORK_MBPS}') * 1_000_000))" 2>/dev/null || echo $((THRESHOLD_NETWORK_MBPS * 1000000)))"

install_grafana_apt() {
  log_info "Installing Grafana OSS on Debian/Ubuntu (apt)..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq apt-transport-https software-properties-common wget curl gnupg2 python3

  mkdir -p /etc/apt/keyrings/
  wget -q -O - https://apt.grafana.com/gpg.key | gpg --dearmor --yes -o /etc/apt/keyrings/grafana.gpg
  echo "deb [signed-by=/etc/apt/keyrings/grafana.gpg] https://apt.grafana.com stable main" > /etc/apt/sources.list.d/grafana.list

  apt-get update -qq
  apt-get install -y -qq grafana
}

install_grafana_rpm() {
  local PKG_MGR="$1"
  log_info "Installing Grafana OSS on RHEL/Rocky/Alma/CentOS (${PKG_MGR})..."
  "${PKG_MGR}" install -y -q curl wget python3

  rpm --import https://rpm.grafana.com/gpg.key
  cat > /etc/yum.repos.d/grafana.repo <<'EOF'
[grafana]
name=grafana
baseurl=https://rpm.grafana.com
repo_gpgcheck=1
enabled=1
gpgcheck=1
gpgkey=https://rpm.grafana.com/gpg.key
sslverify=1
sslcacert=/etc/pki/tls/certs/ca-bundle.crt
EOF

  "${PKG_MGR}" install -y -q grafana
}

if command -v apt-get >/dev/null 2>&1; then
  install_grafana_apt
elif command -v dnf >/dev/null 2>&1; then
  install_grafana_rpm "dnf"
elif command -v yum >/dev/null 2>&1; then
  install_grafana_rpm "yum"
else
  log_err "Unsupported Linux distribution (neither apt, dnf, nor yum found)."
  exit 1
fi

# Configure /etc/grafana/grafana.ini cleanly via drop-in overrides / sed
log_info "Configuring /etc/grafana/grafana.ini..."
python3 - "${GRAFANA_PORT}" "${GRAFANA_ADMIN_USER}" "${GRAFANA_ADMIN_PASSWORD}" <<'PYEOF'
import sys, configparser

port, admin_user, admin_pass = sys.argv[1], sys.argv[2], sys.argv[3]
ini_path = "/etc/grafana/grafana.ini"

with open(ini_path, "r", encoding="utf-8") as f:
    lines = f.readlines()

# Ensure clean custom overrides section or direct edits via configparser-safe approach
cfg = configparser.RawConfigParser()
cfg.optionxform = str

# Rather than re-writing commented grafana.ini (which strips helpful comments),
# Grafana supports setting overrides cleanly in /etc/grafana/grafana.ini or via env vars in systemd drop-in!
PYEOF

# Use systemd environment drop-in for Grafana settings (cleanest, upgrade-safe corporate practice!)
mkdir -p /etc/systemd/system/grafana-server.service.d
cat > /etc/systemd/system/grafana-server.service.d/enterprise-override.conf <<EOF
[Service]
Environment="GF_SERVER_HTTP_PORT=${GRAFANA_PORT}"
Environment="GF_SECURITY_ADMIN_USER=${GRAFANA_ADMIN_USER}"
Environment="GF_SECURITY_ADMIN_PASSWORD=${GRAFANA_ADMIN_PASSWORD}"
Environment="GF_SECURITY_ALLOW_EMBEDDING=true"
Environment="GF_UNIFIED_ALERTING_ENABLED=true"
Environment="GF_ANALYTICS_REPORTING_ENABLED=false"
Environment="GF_ANALYTICS_CHECK_FOR_UPDATES=false"
Environment="GF_USERS_ALLOW_SIGN_UP=false"
EOF

# Provisioning directories
mkdir -p /etc/grafana/provisioning/datasources \
         /etc/grafana/provisioning/dashboards \
         /etc/grafana/provisioning/alerting \
         /var/lib/grafana/dashboards/enterprise

# 1. Provision Prometheus Datasource
log_info "Provisioning Prometheus datasource (${PROMETHEUS_URL})..."
sed \
  -e "s|__PROMETHEUS_URL__|${PROMETHEUS_URL}|g" \
  -e "s|__SCRAPE_INTERVAL__|${PROMETHEUS_SCRAPE_INTERVAL}|g" \
  "${SCRIPT_DIR}/provisioning/datasources/prometheus.yml.tpl" \
  > /etc/grafana/provisioning/datasources/prometheus.yml

# 2. Provision Dashboards
log_info "Provisioning Fleet Overview, Linux VM, and Windows VM dashboards..."
cp "${SCRIPT_DIR}/provisioning/dashboards/dashboards.yml" /etc/grafana/provisioning/dashboards/enterprise-dashboards.yml
cp "${SCRIPT_DIR}/provisioning/dashboards/"*.json /var/lib/grafana/dashboards/enterprise/

# 3. Provision Unified Alert Rules
log_info "Provisioning Unified Alert Rules (CPU>${THRESHOLD_CPU}%, RAM>${THRESHOLD_RAM}%, Disk>${THRESHOLD_DISK}%, Net>${THRESHOLD_NETWORK_MBPS}Mbps, Proc>${THRESHOLD_PROCESS})..."
sed \
  -e "s|__THRESHOLD_CPU__|${THRESHOLD_CPU}|g" \
  -e "s|__THRESHOLD_RAM__|${THRESHOLD_RAM}|g" \
  -e "s|__THRESHOLD_DISK__|${THRESHOLD_DISK}|g" \
  -e "s|__THRESHOLD_NETWORK_MBPS__|${THRESHOLD_NETWORK_MBPS}|g" \
  -e "s|__THRESHOLD_NETWORK_BPS__|${THRESHOLD_NETWORK_BPS}|g" \
  -e "s|__THRESHOLD_PROCESS__|${THRESHOLD_PROCESS}|g" \
  -e "s|__ALERT_FOR_DURATION__|${ALERT_FOR_DURATION}|g" \
  "${SCRIPT_DIR}/provisioning/alerting/alert-rules.yml.tpl" \
  > /etc/grafana/provisioning/alerting/enterprise-alert-rules.yml

# Keep a copy of the template outside provisioning dir for update_thresholds.py
rm -f /etc/grafana/provisioning/alerting/alert-rules.yml.tpl
cp "${SCRIPT_DIR}/provisioning/alerting/alert-rules.yml.tpl" /etc/grafana/enterprise-alert-rules.yml.tpl

chown -R grafana:grafana /etc/grafana/provisioning /var/lib/grafana/dashboards/enterprise

# Configure Firewall (UFW or firewalld)
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi "active"; then
  log_info "Opening port ${GRAFANA_PORT}/tcp in UFW..."
  ufw allow "${GRAFANA_PORT}/tcp" comment "Grafana Server" >/dev/null
elif command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active --quiet firewalld; then
  log_info "Opening port ${GRAFANA_PORT}/tcp in firewalld..."
  firewall-cmd --permanent --add-port="${GRAFANA_PORT}/tcp" >/dev/null
  firewall-cmd --reload >/dev/null
fi

# Start Grafana
log_info "Starting grafana-server service..."
systemctl daemon-reload
systemctl enable grafana-server
systemctl restart grafana-server

# Wait for Grafana HTTP API to be ready
log_info "Waiting for Grafana API on http://127.0.0.1:${GRAFANA_PORT}/api/health..."
READY=0
for i in $(seq 1 30); do
  if curl -fsS "http://127.0.0.1:${GRAFANA_PORT}/api/health" >/dev/null 2>&1; then
    READY=1
    break
  fi
  sleep 2
done

if [[ "${READY}" -ne 1 ]]; then
  log_err "Grafana failed to start! Check: journalctl -u grafana-server -n 50"
  exit 1
fi

# Reset admin password explicitly via grafana-cli if Grafana DB already existed with a different password
grafana cli admin reset-admin-password "${GRAFANA_ADMIN_PASSWORD}" >/dev/null 2>&1 || true

# Auto-create Grafana Service Account + API Token for Alert Service (ZERO manual clicks!)
log_info "Auto-provisioning Grafana Service Account token for Alert Service..."
NEW_TOKEN="$(python3 - "http://127.0.0.1:${GRAFANA_PORT}" "${GRAFANA_ADMIN_USER}" "${GRAFANA_ADMIN_PASSWORD}" <<'PYEOF'
import sys, json, base64, urllib.request, urllib.error, time

base_url, user, pwd = sys.argv[1], sys.argv[2], sys.argv[3]
auth = base64.b64encode(f"{user}:{pwd}".encode()).decode()
headers = {
    "Authorization": f"Basic {auth}",
    "Content-Type": "application/json",
}

def req(method, path, body=None):
    data = json.dumps(body).encode() if body is not None else None
    r = urllib.request.Request(f"{base_url}{path}", data=data, headers=headers, method=method)
    with urllib.request.urlopen(r, timeout=15) as resp:
        return json.loads(resp.read().decode())

# 1. Search existing service account
sa_id = None
try:
    res = req("GET", "/api/serviceaccounts/search?query=enterprise-alert-bot")
    for sa in res.get("serviceAccounts", []):
        if sa.get("name") == "enterprise-alert-bot":
            sa_id = sa["id"]
            break
except Exception:
    pass

# 2. Create service account if not exists
if sa_id is None:
    sa = req("POST", "/api/serviceaccounts", {
        "name": "enterprise-alert-bot",
        "role": "Admin",
        "isDisabled": False,
    })
    sa_id = sa["id"]

# 3. Create fresh token with unique name
tok_name = f"alert-service-{int(time.time())}"
tok = req("POST", f"/api/serviceaccounts/{sa_id}/tokens", {"name": tok_name})
print(tok["key"])
PYEOF
)"

if [[ -n "${NEW_TOKEN}" ]]; then
  # Write token cleanly into .env
  python3 - "${ENV_FILE}" "${NEW_TOKEN}" <<'PYEOF'
import sys, re
env_path, token = sys.argv[1], sys.argv[2]
with open(env_path, "r", encoding="utf-8") as f:
    content = f.read()
if re.search(r"^GRAFANA_API_TOKEN=.*$", content, flags=re.MULTILINE):
    content = re.sub(r"^GRAFANA_API_TOKEN=.*$", f'GRAFANA_API_TOKEN="{token}"', content, flags=re.MULTILINE)
else:
    content += f'\nGRAFANA_API_TOKEN="{token}"\n'
with open(env_path, "w", encoding="utf-8") as f:
    f.write(content)
PYEOF
  log_ok "Service Account token generated and saved into ${ENV_FILE}!"
else
  log_warn "Could not auto-generate Service Account token. Please create one manually in Grafana UI."
fi

SERVER_IP="$(hostname -I | awk '{print $1}')"
echo ""
log_ok "Grafana Server installed and fully provisioned!"
echo "  URL:         http://${SERVER_IP}:${GRAFANA_PORT}"
echo "  Username:    ${GRAFANA_ADMIN_USER}"
echo "  Datasource:  Prometheus (${PROMETHEUS_URL})"
echo "  Dashboards:  Enterprise Monitoring -> Fleet Overview, Linux VM, Windows VM"
echo "  Alerts:      6 Unified Alert Rules active (Linux + Windows)"
echo ""
echo "Next step on this VM: sudo ./alert-service/install-alert-service.sh"
echo ""
