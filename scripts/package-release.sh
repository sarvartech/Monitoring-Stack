#!/usr/bin/env bash
# ==============================================================================
# Build a clean, white-label, customer-ready release archive (.tar.gz)
# Strips secrets (.env), caches, and venvs so you can deploy anywhere safely!
# ==============================================================================
set -euo pipefail

SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
ROOT_DIR="$(cd "${SCRIPT_DIR}/.." && pwd)"
PARENT_DIR="$(dirname "${ROOT_DIR}")"
VERSION="${1:-v2.0.0}"
OUT_FILE="${PARENT_DIR}/enterprise-vm-monitor-${VERSION}.tar.gz"

tar -czf "${OUT_FILE}" \
  -C "${PARENT_DIR}" \
  --exclude="enterprise-vm-monitor/.env" \
  --exclude="enterprise-vm-monitor/**/__pycache__" \
  --exclude="enterprise-vm-monitor/**/venv" \
  --exclude="enterprise-vm-monitor/**/.pytest_cache" \
  --exclude="enterprise-vm-monitor/**/*.pyc" \
  enterprise-vm-monitor

echo "[OK] Clean corporate release package built: ${OUT_FILE}"
echo "     Copy this archive to any client server, extract, copy .env.example -> .env, and run installers."
