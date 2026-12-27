#!/usr/bin/env bash
# ==============================================================================
# Enterprise VM Monitoring — End-to-End Health Check Script
# Run on Grafana VM or any machine with network access to the stack
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
ENV_FILE="${1:-${ROOT_DIR}/.env}"

if [[ -f "${ENV_FILE}" ]]; then
  set -a
  # shellcheck disable=SC1090
  source "${ENV_FILE}"
  set +a
fi

PROM_URL="${PROMETHEUS_URL:-http://127.0.0.1:9090}"
GRAF_URL="${GRAFANA_INTERNAL_URL:-http://127.0.0.1:3000}"
ALERT_PORT="${ALERT_SERVICE_PORT:-8088}"

echo "============================================================"
echo "  ENTERPRISE VM MONITORING — HEALTH CHECK"
echo "============================================================"

printf "1. Prometheus (%s): " "${PROM_URL}"
if curl -fsS "${PROM_URL}/-/ready" >/dev/null 2>&1; then
  echo "OK (Ready)"
  TARGETS_UP="$(curl -fsS "${PROM_URL}/api/v1/query?query=count(vm:up==1)" | python3 -c "import sys,json; r=json.load(sys.stdin)['data']['result']; print(r[0]['value'][1] if r else 0)" 2>/dev/null || echo "?")"
  TARGETS_DOWN="$(curl -fsS "${PROM_URL}/api/v1/query?query=count(vm:up==0)" | python3 -c "import sys,json; r=json.load(sys.stdin)['data']['result']; print(r[0]['value'][1] if r else 0)" 2>/dev/null || echo "?")"
  echo "   -> Monitored VMs: UP=${TARGETS_UP}, DOWN=${TARGETS_DOWN}"
else
  echo "FAIL"
fi

printf "2. Grafana (%s): " "${GRAF_URL}"
if curl -fsS "${GRAF_URL}/api/health" >/dev/null 2>&1; then
  echo "OK (Healthy)"
else
  echo "FAIL"
fi

printf "3. Alert Service (http://127.0.0.1:%s): " "${ALERT_PORT}"
HEALTH="$(curl -fsS "http://127.0.0.1:${ALERT_PORT}/health" 2>/dev/null || true)"
if [[ -n "${HEALTH}" ]]; then
  echo "OK"
  echo "   -> ${HEALTH}"
else
  echo "FAIL"
fi
echo "============================================================"
