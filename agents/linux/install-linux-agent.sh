#!/usr/bin/env bash
# ==============================================================================
# Enterprise VM Monitoring — Linux Agent Installer (Prometheus node_exporter)
# Supports: Ubuntu / Debian AND CentOS / Rocky / AlmaLinux / RHEL (amd64/arm64)
# Usage: sudo ./install-linux-agent.sh [VERSION] [PORT]
# ==============================================================================
set -euo pipefail

NODE_EXPORTER_VERSION="${1:-${NODE_EXPORTER_VERSION:-1.8.2}}"
LISTEN_PORT="${2:-9100}"

GREEN='\033[0;32m'
YELLOW='\033[1;33m'
RED='\033[0;31m'
CYAN='\033[0;36m'
NC='\033[0m'

log_info()  { echo -e "${CYAN}[INFO]${NC}  $*"; }
log_ok()    { echo -e "${GREEN}[OK]${NC}    $*"; }
log_err()   { echo -e "${RED}[ERROR]${NC} $*" >&2; }

if [[ "${EUID}" -ne 0 ]]; then
  log_err "Please run as root (sudo ./install-linux-agent.sh)"
  exit 1
fi

ARCH="$(uname -m)"
case "${ARCH}" in
  x86_64)  EXP_ARCH="amd64" ;;
  aarch64) EXP_ARCH="arm64" ;;
  armv7l)  EXP_ARCH="armv7" ;;
  *)
    log_err "Unsupported architecture: ${ARCH}"
    exit 1
    ;;
esac

# Ensure curl & tar exist
if ! command -v curl >/dev/null 2>&1 || ! command -v tar >/dev/null 2>&1; then
  if command -v apt-get >/dev/null 2>&1; then
    export DEBIAN_FRONTEND=noninteractive
    apt-get update -qq && apt-get install -y -qq curl tar ca-certificates
  elif command -v dnf >/dev/null 2>&1; then
    dnf install -y -q curl tar ca-certificates
  elif command -v yum >/dev/null 2>&1; then
    yum install -y -q curl tar ca-certificates
  fi
fi

if ! id -u node_exporter >/dev/null 2>&1; then
  log_info "Creating system user 'node_exporter'..."
  useradd --no-create-home --shell /sbin/nologin node_exporter
fi

TARBALL="node_exporter-${NODE_EXPORTER_VERSION}.linux-${EXP_ARCH}.tar.gz"
URL="https://github.com/prometheus/node_exporter/releases/download/v${NODE_EXPORTER_VERSION}/${TARBALL}"
TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${TMP_DIR}"' EXIT

log_info "Downloading node_exporter v${NODE_EXPORTER_VERSION} (${EXP_ARCH})..."
curl -fsSL --retry 3 -o "${TMP_DIR}/${TARBALL}" "${URL}"
tar -xzf "${TMP_DIR}/${TARBALL}" -C "${TMP_DIR}"

systemctl stop node_exporter 2>/dev/null || true
install -m 0755 "${TMP_DIR}/node_exporter-${NODE_EXPORTER_VERSION}.linux-${EXP_ARCH}/node_exporter" /usr/local/bin/node_exporter
chown node_exporter:node_exporter /usr/local/bin/node_exporter

if command -v restorecon >/dev/null 2>&1; then
  restorecon -v /usr/local/bin/node_exporter >/dev/null 2>&1 || true
fi

log_info "Creating systemd service /etc/systemd/system/node_exporter.service..."
cat > /etc/systemd/system/node_exporter.service <<EOF
[Unit]
Description=Enterprise Monitoring - Prometheus Node Exporter
Wants=network-online.target
After=network-online.target

[Service]
User=node_exporter
Group=node_exporter
Type=simple
ExecStart=/usr/local/bin/node_exporter \\
  --web.listen-address=:${LISTEN_PORT} \\
  --collector.processes \\
  --collector.systemd
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

# Open firewall port if active
if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi "active"; then
  log_info "Opening port ${LISTEN_PORT}/tcp in UFW..."
  ufw allow "${LISTEN_PORT}/tcp" comment "Prometheus node_exporter" >/dev/null
elif command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active --quiet firewalld; then
  log_info "Opening port ${LISTEN_PORT}/tcp in firewalld..."
  firewall-cmd --permanent --add-port="${LISTEN_PORT}/tcp" >/dev/null
  firewall-cmd --reload >/dev/null
fi

systemctl daemon-reload
systemctl enable --now node_exporter

sleep 1
if curl -fsS "http://127.0.0.1:${LISTEN_PORT}/metrics" | grep -c "node_cpu_seconds_total" >/dev/null; then
  HOST_IP="$(hostname -I | awk '{print $1}')"
  HOST_NAME="$(hostname -s)"
  log_ok "Linux Monitoring Agent (node_exporter v${NODE_EXPORTER_VERSION}) is RUNNING!"
  echo ""
  echo "  Endpoint: http://${HOST_IP}:${LISTEN_PORT}/metrics"
  echo "  Register on Prometheus VM:"
  echo "    sudo vm-targets add linux ${HOST_IP}:${LISTEN_PORT} ${HOST_NAME} CORE-INFRA prod"
  echo ""
else
  log_err "node_exporter failed verification! Check: journalctl -u node_exporter -n 30"
  exit 1
fi
