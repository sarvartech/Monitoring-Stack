#!/usr/bin/env bash
# ==============================================================================
# Enterprise VM Monitoring — Native Telegram Alert & Screenshot Service Installer
# Supports: Ubuntu / Debian (apt) AND CentOS / Rocky / AlmaLinux / RHEL (dnf/yum)
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
INSTALL_DIR="/opt/enterprise-vm-monitor"
SERVICE_USER="vm-alert"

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
  log_err "Please run as root (e.g., sudo ./install-alert-service.sh)"
  exit 1
fi

if [[ ! -f "${ROOT_DIR}/.env" ]]; then
  log_err ".env not found at ${ROOT_DIR}/.env! Run grafana/install-grafana.sh first or copy .env.example."
  exit 1
fi

set -a
# shellcheck disable=SC1090
source "${ROOT_DIR}/.env"
set +a

ALERT_SERVICE_PORT="${ALERT_SERVICE_PORT:-8088}"

# Install Python3 + venv + Chromium prerequisites
if command -v apt-get >/dev/null 2>&1; then
  log_info "Installing Python3 & venv dependencies on Debian/Ubuntu..."
  export DEBIAN_FRONTEND=noninteractive
  apt-get update -qq
  apt-get install -y -qq python3 python3-venv python3-pip curl ca-certificates
elif command -v dnf >/dev/null 2>&1; then
  log_info "Installing Python3 & dependencies on RHEL/Rocky/Alma..."
  dnf install -y -q python3 python3-pip curl ca-certificates
elif command -v yum >/dev/null 2>&1; then
  log_info "Installing Python3 & dependencies on CentOS/RHEL..."
  yum install -y -q python3 python3-pip curl ca-certificates
fi

# Create service user with home dir (Playwright caches browser binaries cleanly under user or shared path)
if ! id -u "${SERVICE_USER}" >/dev/null 2>&1; then
  log_info "Creating service user '${SERVICE_USER}'..."
  useradd --system --create-home --home-dir "/var/lib/${SERVICE_USER}" --shell /sbin/nologin "${SERVICE_USER}"
fi

# Deploy files into standardized /opt/enterprise-vm-monitor
log_info "Deploying service files to ${INSTALL_DIR}..."
mkdir -p "${INSTALL_DIR}/alert-service/static" "${INSTALL_DIR}/config"
cp "${ROOT_DIR}/.env" "${INSTALL_DIR}/.env"
cp -r "${ROOT_DIR}/config/"* "${INSTALL_DIR}/config/"
cp "${SCRIPT_DIR}/"*.py "${SCRIPT_DIR}/requirements.txt" "${INSTALL_DIR}/alert-service/"
if [[ -d "${SCRIPT_DIR}/static" ]]; then
  cp -r "${SCRIPT_DIR}/static/"* "${INSTALL_DIR}/alert-service/static/"
fi

# Ensure GROUPS_CONFIG_PATH points to /opt/enterprise-vm-monitor/config/groups.yml
chmod 640 "${INSTALL_DIR}/.env"

# Create Python virtual environment
log_info "Setting up Python virtual environment..."
python3 -m venv "${INSTALL_DIR}/alert-service/venv"
"${INSTALL_DIR}/alert-service/venv/bin/pip" install --upgrade pip -q
"${INSTALL_DIR}/alert-service/venv/bin/pip" install -r "${INSTALL_DIR}/alert-service/requirements.txt" -q

# Install Playwright Chromium into shared browser path so vm-alert user can access it cleanly
export PLAYWRIGHT_BROWSERS_PATH="${INSTALL_DIR}/playwright-browsers"
mkdir -p "${PLAYWRIGHT_BROWSERS_PATH}"
log_info "Installing Playwright Headless Chromium & OS dependencies (this may take 1-2 min)..."
"${INSTALL_DIR}/alert-service/venv/bin/playwright" install chromium
"${INSTALL_DIR}/alert-service/venv/bin/playwright" install-deps chromium

# Install threshold manager CLI globally
install -m 0755 "${SCRIPT_DIR}/update_thresholds.py" /usr/local/bin/vm-thresholds

# Ownership
chown -R "${SERVICE_USER}:${SERVICE_USER}" "${INSTALL_DIR}"

# Create systemd unit file
log_info "Creating systemd unit /etc/systemd/system/vm-alert-service.service..."
cat > /etc/systemd/system/vm-alert-service.service <<EOF
[Unit]
Description=Enterprise VM Monitoring - Telegram Alert & Screenshot Service
After=network-online.target grafana-server.service
Wants=network-online.target

[Service]
Type=simple
User=${SERVICE_USER}
Group=${SERVICE_USER}
WorkingDirectory=${INSTALL_DIR}/alert-service
Environment=ENV_FILE=${INSTALL_DIR}/.env
Environment=PLAYWRIGHT_BROWSERS_PATH=${PLAYWRIGHT_BROWSERS_PATH}
Environment=PYTHONUNBUFFERED=1
ExecStart=${INSTALL_DIR}/alert-service/venv/bin/python main.py
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

# Open firewall port if active
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi "active"; then
  ufw allow "${ALERT_SERVICE_PORT}/tcp" comment "VM Alert Service" >/dev/null
elif command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active --quiet firewalld; then
  firewall-cmd --permanent --add-port="${ALERT_SERVICE_PORT}/tcp" >/dev/null
  firewall-cmd --reload >/dev/null
fi

systemctl daemon-reload
systemctl enable vm-alert-service
systemctl restart vm-alert-service

log_info "Waiting for Alert Service health check on http://127.0.0.1:${ALERT_SERVICE_PORT}/health..."
for i in $(seq 1 20); do
  if curl -fsS "http://127.0.0.1:${ALERT_SERVICE_PORT}/health" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

HEALTH_JSON="$(curl -fsS "http://127.0.0.1:${ALERT_SERVICE_PORT}/health" || true)"
if [[ -n "${HEALTH_JSON}" ]]; then
  log_ok "Alert Service is RUNNING!"
  echo "  Health: ${HEALTH_JSON}"
  echo "  Logs:   journalctl -u vm-alert-service -f"
  echo "  Tune:   sudo vm-thresholds"
else
  log_err "Alert Service failed health check. Inspect: journalctl -u vm-alert-service -n 50"
  exit 1
fi
