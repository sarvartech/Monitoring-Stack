#!/usr/bin/env bash
# ==============================================================================
# Enterprise VM Monitoring — Native Prometheus Server Installer (Systemd)
# Supports: Ubuntu / Debian AND CentOS / Rocky / AlmaLinux / RHEL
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
  log_err "Please run as root (e.g., sudo ./install-prometheus.sh)"
  exit 1
fi

# Load .env if present
if [[ -f "${ENV_FILE}" ]]; then
  log_info "Loading configuration from ${ENV_FILE}"
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
else
  log_warn ".env not found at ${ENV_FILE} — using defaults (you can copy .env.example to .env)."
fi

PROMETHEUS_VERSION="${PROMETHEUS_VERSION:-2.55.1}"
PROMETHEUS_PORT="${PROMETHEUS_PORT:-9090}"
ENROLL_PORT="${ENROLL_PORT:-9095}"
PROMETHEUS_RETENTION_TIME="${PROMETHEUS_RETENTION_TIME:-30d}"
PROMETHEUS_SCRAPE_INTERVAL="${PROMETHEUS_SCRAPE_INTERVAL:-15s}"
COMPANY_NAME="${COMPANY_NAME:-Enterprise Infrastructure}"
NODE_EXPORTER_VERSION="${NODE_EXPORTER_VERSION:-1.8.2}"
WINDOWS_EXPORTER_VERSION="${WINDOWS_EXPORTER_VERSION:-0.30.5}"
AGENT_JOIN_TOKEN="${AGENT_JOIN_TOKEN:-}"

# Detect architecture
ARCH="$(uname -m)"
case "${ARCH}" in
  x86_64)  PROM_ARCH="amd64" ;;
  aarch64) PROM_ARCH="arm64" ;;
  armv7l)  PROM_ARCH="armv7" ;;
  *)
    log_err "Unsupported architecture: ${ARCH}"
    exit 1
    ;;
esac

# Detect OS family and ensure curl/tar/python3 are installed
install_prereqs() {
  if command -v apt-get >/dev/null 2>&1; then
    log_info "Detected Debian/Ubuntu (apt)"
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq
    apt-get install -y -qq curl tar ca-certificates python3
  elif command -v dnf >/dev/null 2>&1; then
    log_info "Detected RHEL/Rocky/Alma/Fedora (dnf)"
    dnf install -y -q curl tar ca-certificates python3
  elif command -v yum >/dev/null 2>&1; then
    log_info "Detected CentOS/RHEL (yum)"
    yum install -y -q curl tar ca-certificates python3
  else
    log_warn "Unknown package manager — assuming curl, tar, python3 are already installed."
  fi
}

install_prereqs

# Create dedicated prometheus user
if ! id -u prometheus >/dev/null 2>&1; then
  log_info "Creating system user 'prometheus'..."
  useradd --no-create-home --shell /sbin/nologin prometheus
fi

# Create directories
mkdir -p /etc/prometheus/rules /etc/prometheus/targets /var/lib/prometheus

# Download and install Prometheus binary
TARBALL="prometheus-${PROMETHEUS_VERSION}.linux-${PROM_ARCH}.tar.gz"
DOWNLOAD_URL="https://github.com/prometheus/prometheus/releases/download/v${PROMETHEUS_VERSION}/${TARBALL}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

log_info "Downloading Prometheus v${PROMETHEUS_VERSION} (${PROM_ARCH})..."
curl -fsSL --retry 3 -o "${TMP_DIR}/${TARBALL}" "${DOWNLOAD_URL}"

log_info "Extracting Prometheus..."
tar -xzf "${TMP_DIR}/${TARBALL}" -C "${TMP_DIR}"
EXTRACT_DIR="${TMP_DIR}/prometheus-${PROMETHEUS_VERSION}.linux-${PROM_ARCH}"

# Stop existing service if upgrading
systemctl stop prometheus 2>/dev/null || true

install -m 0755 "${EXTRACT_DIR}/prometheus" /usr/local/bin/prometheus
install -m 0755 "${EXTRACT_DIR}/promtool" /usr/local/bin/promtool
cp -r "${EXTRACT_DIR}/consoles" "${EXTRACT_DIR}/console_libraries" /etc/prometheus/

# Render prometheus.yml from template
log_info "Rendering /etc/prometheus/prometheus.yml..."
sed \
  -e "s|__SCRAPE_INTERVAL__|${PROMETHEUS_SCRAPE_INTERVAL}|g" \
  -e "s|__COMPANY_NAME__|${COMPANY_NAME}|g" \
  -e "s|__PROMETHEUS_PORT__|${PROMETHEUS_PORT}|g" \
  "${SCRIPT_DIR}/prometheus.yml.tpl" > /etc/prometheus/prometheus.yml

# Copy recording rules
cp "${SCRIPT_DIR}/rules/recording_rules.yml" /etc/prometheus/rules/recording_rules.yml

# Copy target files ONLY if they don't already exist (preserve customer targets on re-run!)
for tf in linux_targets.yml windows_targets.yml; do
  if [[ ! -f "/etc/prometheus/targets/${tf}" ]]; then
    cp "${SCRIPT_DIR}/targets/${tf}" "/etc/prometheus/targets/${tf}"
    log_info "Initialized /etc/prometheus/targets/${tf}"
  else
    log_info "Preserving existing /etc/prometheus/targets/${tf}"
  fi
done

# Install target manager CLI & Auto-Enrollment Server
install -m 0755 "${SCRIPT_DIR}/manage-targets.sh" /usr/local/bin/vm-targets
install -m 0755 "${SCRIPT_DIR}/enroll_server.py" /usr/local/bin/vm-enroll-server.py

# Auto-generate strong AGENT_JOIN_TOKEN if not set
if [[ -z "${AGENT_JOIN_TOKEN}" ]]; then
  AGENT_JOIN_TOKEN="$(python3 -c 'import secrets; print(secrets.token_urlsafe(24))')"
  log_info "Generated fresh AGENT_JOIN_TOKEN for 1-command client onboarding."
  if [[ -f "${ENV_FILE}" ]]; then
    python3 - "${ENV_FILE}" "${AGENT_JOIN_TOKEN}" <<'PYEOF'
import sys, re
p, tok = sys.argv[1], sys.argv[2]
txt = open(p, encoding="utf-8").read()
if re.search(r"^AGENT_JOIN_TOKEN=.*$", txt, flags=re.MULTILINE):
    txt = re.sub(r"^AGENT_JOIN_TOKEN=.*$", f'AGENT_JOIN_TOKEN="{tok}"', txt, flags=re.MULTILINE)
else:
    txt += f'\nAGENT_JOIN_TOKEN="{tok}"\n'
open(p, "w", encoding="utf-8").write(txt)
PYEOF
  fi
fi

# Pre-cache Linux & Windows exporter binaries locally so client VMs NEVER need internet!
PACKAGES_DIR="/var/lib/prometheus/agent-packages"
mkdir -p "${PACKAGES_DIR}"
WIN_MSI="windows_exporter-${WINDOWS_EXPORTER_VERSION}-amd64.msi"
LIN_TGZ="node_exporter-${NODE_EXPORTER_VERSION}.linux-amd64.tar.gz"
if [[ ! -f "${PACKAGES_DIR}/${WIN_MSI}" ]]; then
  log_info "Pre-caching ${WIN_MSI} for offline/LAN Windows clients..."
  curl -fsSL --retry 3 -o "${PACKAGES_DIR}/${WIN_MSI}" \
    "https://github.com/prometheus-community/windows_exporter/releases/download/v${WINDOWS_EXPORTER_VERSION}/${WIN_MSI}" || \
    log_warn "Could not pre-cache ${WIN_MSI} (will fallback to GitHub)."
fi
if [[ ! -f "${PACKAGES_DIR}/${LIN_TGZ}" ]]; then
  log_info "Pre-caching ${LIN_TGZ} for offline/LAN Linux clients..."
  curl -fsSL --retry 3 -o "${PACKAGES_DIR}/${LIN_TGZ}" \
    "https://github.com/prometheus/node_exporter/releases/download/v${NODE_EXPORTER_VERSION}/${LIN_TGZ}" || \
    log_warn "Could not pre-cache ${LIN_TGZ} (will fallback to GitHub)."
fi

# Persist enrollment env cleanly for systemd & vm-join-cmd
SERVER_IP_DETECTED="$(hostname -I | awk '{print $1}')"
PROMETHEUS_PUBLIC_IP="${PROMETHEUS_HOST:-${SERVER_IP_DETECTED}}"
cat > /etc/prometheus/enroll.env <<EOF
ENROLL_PORT=${ENROLL_PORT}
PROMETHEUS_HOST=${PROMETHEUS_PUBLIC_IP}
AGENT_JOIN_TOKEN=${AGENT_JOIN_TOKEN}
TARGETS_DIR=/etc/prometheus/targets
PACKAGES_DIR=${PACKAGES_DIR}
NODE_EXPORTER_VERSION=${NODE_EXPORTER_VERSION}
WINDOWS_EXPORTER_VERSION=${WINDOWS_EXPORTER_VERSION}
EOF
chmod 640 /etc/prometheus/enroll.env

# Install vm-join-cmd helper CLI (prints copy-paste 1-liner for ANY Linux or Windows VM!)
cat > /usr/local/bin/vm-join-cmd <<'JEOF'
#!/usr/bin/env bash
set -euo pipefail
source /etc/prometheus/enroll.env
PROJECT="${1:-GENERAL}"
ENV_NAME="${2:-prod}"
HOST_PARAM=""
if [[ -n "${3:-}" ]]; then
  HOST_PARAM="&host=${3}"
fi
echo ""
echo "========================================================================"
echo "  1-COMMAND CLIENT ONBOARDING (Project: ${PROJECT}, Env: ${ENV_NAME})"
echo "========================================================================"
echo ""
echo "[LINUX VM] Run on any Linux client (Ubuntu/Debian/Rocky/Alma/CentOS):"
echo "  curl -fsSL \"http://${PROMETHEUS_HOST}:${ENROLL_PORT}/install/linux?token=${AGENT_JOIN_TOKEN}&project=${PROJECT}&env=${ENV_NAME}${HOST_PARAM}\" | sudo bash"
echo ""
echo "[WINDOWS VM] Run in Administrator PowerShell on any Windows client:"
echo "  irm \"http://${PROMETHEUS_HOST}:${ENROLL_PORT}/install/windows?token=${AGENT_JOIN_TOKEN}&project=${PROJECT}&env=${ENV_NAME}${HOST_PARAM}\" | iex"
echo ""
echo "========================================================================"
JEOF
chmod 755 /usr/local/bin/vm-join-cmd

# Create systemd service for Auto-Enrollment Server
cat > /etc/systemd/system/vm-enroll-server.service <<EOF
[Unit]
Description=Enterprise Monitoring - Client Auto-Enrollment Server
Wants=network-online.target prometheus.service
After=network-online.target prometheus.service

[Service]
User=prometheus
Group=prometheus
Type=simple
EnvironmentFile=/etc/prometheus/enroll.env
ExecStart=/usr/bin/python3 /usr/local/bin/vm-enroll-server.py
Restart=always
RestartSec=3

[Install]
WantedBy=multi-user.target
EOF

# Set permissions
chown -R prometheus:prometheus /etc/prometheus /var/lib/prometheus

# Validate configuration before starting
log_info "Validating Prometheus config and recording rules..."
/usr/local/bin/promtool check config /etc/prometheus/prometheus.yml
/usr/local/bin/promtool check rules /etc/prometheus/rules/recording_rules.yml

# Write systemd unit file
log_info "Creating systemd service /etc/systemd/system/prometheus.service..."
cat > /etc/systemd/system/prometheus.service <<EOF
[Unit]
Description=Enterprise Monitoring - Prometheus Server
Wants=network-online.target
After=network-online.target

[Service]
User=prometheus
Group=prometheus
Type=simple
ExecStart=/usr/local/bin/prometheus \\
  --config.file=/etc/prometheus/prometheus.yml \\
  --storage.tsdb.path=/var/lib/prometheus/ \\
  --storage.tsdb.retention.time=${PROMETHEUS_RETENTION_TIME} \\
  --web.console.templates=/etc/prometheus/consoles \\
  --web.console.libraries=/etc/prometheus/console_libraries \\
  --web.listen-address=0.0.0.0:${PROMETHEUS_PORT} \\
  --web.enable-lifecycle
ExecReload=/bin/kill -HUP \$MAINPID
Restart=always
RestartSec=5
LimitNOFILE=65536

[Install]
WantedBy=multi-user.target
EOF

# Configure Firewall (UFW or firewalld)
configure_firewall() {
  if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi "active"; then
    log_info "Opening ports ${PROMETHEUS_PORT}/tcp & ${ENROLL_PORT}/tcp in UFW..."
    ufw allow "${PROMETHEUS_PORT}/tcp" comment "Prometheus Server" >/dev/null
    ufw allow "${ENROLL_PORT}/tcp" comment "VM Client Enrollment" >/dev/null
  elif command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active --quiet firewalld; then
    log_info "Opening ports ${PROMETHEUS_PORT}/tcp & ${ENROLL_PORT}/tcp in firewalld..."
    firewall-cmd --permanent --add-port="${PROMETHEUS_PORT}/tcp" >/dev/null
    firewall-cmd --permanent --add-port="${ENROLL_PORT}/tcp" >/dev/null
    firewall-cmd --reload >/dev/null
  else
    log_info "No active firewall (ufw/firewalld) detected — skipping firewall rule."
  fi
}

# Handle SELinux context if enforcing (RHEL/Rocky/Alma)
if command -v restorecon >/dev/null 2>&1; then
  restorecon -Rv /usr/local/bin/prometheus /usr/local/bin/promtool /etc/prometheus /var/lib/prometheus >/dev/null 2>&1 || true
fi

configure_firewall

# Enable and start services
systemctl daemon-reload
systemctl enable --now prometheus
systemctl enable --now vm-enroll-server
systemctl restart vm-enroll-server

# Wait and verify health
log_info "Waiting for Prometheus to become ready..."
for i in $(seq 1 20); do
  if curl -fsS "http://127.0.0.1:${PROMETHEUS_PORT}/-/ready" >/dev/null 2>&1; then
    break
  fi
  sleep 1
done

if curl -fsS "http://127.0.0.1:${PROMETHEUS_PORT}/-/ready" >/dev/null 2>&1; then
  SERVER_IP="$(hostname -I | awk '{print $1}')"
  log_ok "Prometheus v${PROMETHEUS_VERSION} is RUNNING and READY!"
  echo ""
  echo "  URL:         http://${SERVER_IP}:${PROMETHEUS_PORT}"
  echo "  Targets UI:  http://${SERVER_IP}:${PROMETHEUS_PORT}/targets"
  echo "  Enroll API:  http://${SERVER_IP}:${ENROLL_PORT}/health"
  echo "  1-Line Join: sudo vm-join-cmd <PROJECT> [env] [hostname]"
  echo "  List VMs:    sudo vm-targets list"
  echo ""
  /usr/local/bin/vm-join-cmd CORE-INFRA prod || true
else
  log_err "Prometheus failed to become ready. Check logs: journalctl -u prometheus -n 50"
  exit 1
fi
