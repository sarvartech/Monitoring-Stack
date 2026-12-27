#!/usr/bin/env python3
"""
Enterprise VM Monitoring — Client Auto-Enrollment Server (Zero External Dependencies)
Runs natively alongside Prometheus on port 9095 (systemd: vm-enroll-server).

Allows ANY Linux or Windows VM to install its exporter AND automatically register
itself into Prometheus file_sd_configs with a single CLI command!

Linux 1-liner:
  curl -fsSL "http://<PROM_IP>:9095/install/linux?token=<TOKEN>&project=CORE" | sudo bash

Windows 1-liner (Admin PowerShell):
  irm "http://<PROM_IP>:9095/install/windows?token=<TOKEN>&project=WIN" | iex
"""

import hmac
import json
import logging
import os
import re
import socket
import sys
import tempfile
import threading
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] EnrollServer: %(message)s",
)
logger = logging.getLogger("EnrollServer")

LISTEN_HOST = os.getenv("ENROLL_LISTEN_HOST", "0.0.0.0")
LISTEN_PORT = int(os.getenv("ENROLL_PORT", "9095"))
PROMETHEUS_PUBLIC_HOST = os.getenv("PROMETHEUS_HOST", "").strip()
JOIN_TOKEN = os.getenv("AGENT_JOIN_TOKEN", "").strip()
TARGETS_DIR = Path(os.getenv("TARGETS_DIR", "/etc/prometheus/targets"))
GROUPS_REGISTRY_FILE = TARGETS_DIR / "groups_registry.json"
PACKAGES_DIR = Path(os.getenv("PACKAGES_DIR", "/var/lib/prometheus/agent-packages"))
NODE_EXPORTER_VERSION = os.getenv("NODE_EXPORTER_VERSION", "1.8.2")
WINDOWS_EXPORTER_VERSION = os.getenv("WINDOWS_EXPORTER_VERSION", "0.30.5")

FILE_LOCK = threading.Lock()
SAFE_LABEL_RE = re.compile(r"[^A-Za-z0-9._:/ -]")


def sanitize(val: str, default: str = "", max_len: int = 64) -> str:
    cleaned = SAFE_LABEL_RE.sub("", (val or "").strip())[:max_len].strip()
    return cleaned or default


def verify_token(provided: str) -> bool:
    if not JOIN_TOKEN:
        return False
    return hmac.compare_digest(str(provided or "").strip(), JOIN_TOKEN)


def load_targets(path: Path):
    if not path.is_file():
        return []
    entries = []
    current = None
    in_targets = False
    in_labels = False
    for raw in path.read_text(encoding="utf-8").splitlines():
        stripped = raw.strip()
        if not stripped or stripped.startswith("#") or stripped == "[]":
            continue
        if stripped.startswith("- targets:"):
            if current:
                entries.append(current)
            current = {"targets": [], "labels": {}}
            in_targets = True
            in_labels = False
            m = re.search(r"\[(.*)\]", stripped)
            if m:
                for item in m.group(1).split(","):
                    v = item.strip().strip('"').strip("'")
                    if v:
                        current["targets"].append(v)
                in_targets = False
        elif stripped.startswith("labels:"):
            in_targets = False
            in_labels = True
        elif in_targets and stripped.startswith("- "):
            v = stripped[2:].strip().strip('"').strip("'")
            if v and current is not None:
                current["targets"].append(v)
        elif in_labels and ":" in stripped and current is not None:
            k, v = stripped.split(":", 1)
            current["labels"][k.strip()] = v.strip().strip('"').strip("'")
    if current:
        entries.append(current)
    return entries


def save_targets_atomic(path: Path, entries, os_type: str) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    header = (
        f"# Managed by Enterprise VM Enrollment Server ({os_type})\n"
        "# Prometheus auto-reloads this file within 30s — no restart needed.\n"
    )
    if not entries:
        content = header + "[]\n"
    else:
        lines = [header]
        for e in entries:
            lines.append("- targets:")
            for t in e["targets"]:
                lines.append(f'    - "{t}"')
            lines.append("  labels:")
            for k, v in e["labels"].items():
                safe_v = str(v).replace('"', '\\"')
                lines.append(f'    {k}: "{safe_v}"')
            lines.append("")
        content = "\n".join(lines)

    fd, tmp_name = tempfile.mkstemp(prefix=f".{path.name}.", dir=str(path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, str(path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def load_groups_registry() -> list:
    groups = {"GENERAL"}
    if GROUPS_REGISTRY_FILE.is_file():
        try:
            data = json.loads(GROUPS_REGISTRY_FILE.read_text(encoding="utf-8"))
            for g in data.get("groups", []):
                clean = sanitize(str(g), default="")
                if clean:
                    groups.add(clean)
        except Exception as exc:
            logger.warning(f"Failed reading {GROUPS_REGISTRY_FILE}: {exc}")
    for fname in ("linux_targets.yml", "windows_targets.yml"):
        for e in load_targets(TARGETS_DIR / fname):
            proj = sanitize(e.get("labels", {}).get("project", ""), default="")
            if proj:
                groups.add(proj)
    return sorted(groups)


def save_groups_registry(groups: list) -> None:
    TARGETS_DIR.mkdir(parents=True, exist_ok=True)
    clean_groups = sorted({sanitize(str(g), default="") for g in groups if sanitize(str(g), default="")})
    if "GENERAL" not in clean_groups:
        clean_groups.insert(0, "GENERAL")
    fd, tmp_name = tempfile.mkstemp(prefix=".groups_registry.", dir=str(TARGETS_DIR))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            json.dump({"groups": clean_groups}, f, indent=2)
        os.chmod(tmp_name, 0o644)
        os.replace(tmp_name, str(GROUPS_REGISTRY_FILE))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def get_all_targets_and_groups() -> dict:
    with FILE_LOCK:
        groups = load_groups_registry()
        items = []
        for os_type, fname in (("linux", "linux_targets.yml"), ("windows", "windows_targets.yml")):
            for e in load_targets(TARGETS_DIR / fname):
                lbl = e.get("labels", {})
                target_addr = e["targets"][0] if e.get("targets") else ""
                proj = lbl.get("project") or "GENERAL"
                items.append({
                    "host": lbl.get("host") or target_addr.split(":")[0],
                    "target": target_addr,
                    "os": os_type,
                    "project": proj,
                    "env": lbl.get("env") or "prod",
                })
        return {"groups": groups, "targets": items}


def create_group(name: str) -> list:
    clean = sanitize(name, default="")
    if not clean:
        raise ValueError("Group name cannot be empty")
    with FILE_LOCK:
        groups = load_groups_registry()
        if clean not in groups:
            groups.append(clean)
            save_groups_registry(groups)
        return sorted(set(groups))


def rename_group(old_name: str, new_name: str) -> dict:
    old_c = sanitize(old_name, default="")
    new_c = sanitize(new_name, default="")
    if not old_c or not new_c:
        raise ValueError("Both old_name and new_name are required")
    if old_c == "GENERAL":
        raise ValueError("Cannot rename default GENERAL group")
    moved = 0
    with FILE_LOCK:
        for os_type, fname in (("linux", "linux_targets.yml"), ("windows", "windows_targets.yml")):
            path = TARGETS_DIR / fname
            entries = load_targets(path)
            changed = False
            for e in entries:
                if e.get("labels", {}).get("project") == old_c:
                    e["labels"]["project"] = new_c
                    moved += 1
                    changed = True
            if changed:
                save_targets_atomic(path, entries, os_type)
        groups = [g for g in load_groups_registry() if g != old_c]
        if new_c not in groups:
            groups.append(new_c)
        save_groups_registry(groups)
    logger.info(f"Renamed group '{old_c}' -> '{new_c}' ({moved} VM(s) updated)")
    return {"status": "renamed", "old_name": old_c, "new_name": new_c, "moved_vms": moved, "groups": sorted(set(groups))}


def delete_group(name: str, move_to: str = "GENERAL") -> dict:
    clean = sanitize(name, default="")
    fallback = sanitize(move_to, default="GENERAL")
    if not clean or clean == "GENERAL":
        raise ValueError("Cannot delete default GENERAL group")
    if fallback == clean:
        fallback = "GENERAL"
    moved = 0
    with FILE_LOCK:
        for os_type, fname in (("linux", "linux_targets.yml"), ("windows", "windows_targets.yml")):
            path = TARGETS_DIR / fname
            entries = load_targets(path)
            changed = False
            for e in entries:
                if e.get("labels", {}).get("project") == clean:
                    e["labels"]["project"] = fallback
                    moved += 1
                    changed = True
            if changed:
                save_targets_atomic(path, entries, os_type)
        groups = [g for g in load_groups_registry() if g != clean]
        if fallback not in groups:
            groups.append(fallback)
        save_groups_registry(groups)
    logger.info(f"Deleted group '{clean}' ({moved} VM(s) moved to '{fallback}')")
    return {"status": "deleted", "deleted": clean, "moved_to": fallback, "moved_vms": moved, "groups": sorted(set(groups))}


def move_target_group(host: str, target_group: str, os_type: str = "all", env: str = "") -> dict:
    clean_host = sanitize(host, default="")
    clean_group = sanitize(target_group, default="GENERAL")
    clean_env = sanitize(env, default="")
    if not clean_host:
        raise ValueError("host is required")

    files = []
    if os_type.lower() in ("linux", "all"):
        files.append(("linux", TARGETS_DIR / "linux_targets.yml"))
    if os_type.lower() in ("windows", "all"):
        files.append(("windows", TARGETS_DIR / "windows_targets.yml"))

    updated = None
    with FILE_LOCK:
        for ot, path in files:
            entries = load_targets(path)
            changed = False
            for e in entries:
                lbl = e.get("labels", {})
                if lbl.get("host") == clean_host or clean_host in e.get("targets", []):
                    old_group = lbl.get("project", "GENERAL")
                    lbl["project"] = clean_group
                    if clean_env:
                        lbl["env"] = clean_env
                    changed = True
                    updated = {
                        "host": lbl.get("host", clean_host),
                        "os": ot,
                        "old_group": old_group,
                        "new_group": clean_group,
                        "env": lbl.get("env", "prod"),
                        "target": e["targets"][0] if e.get("targets") else "",
                    }
            if changed:
                save_targets_atomic(path, entries, ot)
                break
        if updated:
            groups = load_groups_registry()
            if clean_group not in groups:
                groups.append(clean_group)
            save_groups_registry(groups)

    if not updated:
        raise LookupError(f"VM '{clean_host}' not found in Prometheus targets")
    logger.info(f"Moved VM '{updated['host']}' ({updated['os']}): {updated['old_group']} -> {updated['new_group']}")
    return {"status": "moved", **updated}


def bulk_move_targets(hosts: list, target_group: str) -> dict:
    clean_group = sanitize(target_group, default="GENERAL")
    clean_hosts = {sanitize(str(h), default="") for h in (hosts or []) if sanitize(str(h), default="")}
    if not clean_hosts:
        raise ValueError("hosts list cannot be empty")

    moved = []
    with FILE_LOCK:
        for ot, fname in (("linux", "linux_targets.yml"), ("windows", "windows_targets.yml")):
            path = TARGETS_DIR / fname
            entries = load_targets(path)
            changed = False
            for e in entries:
                lbl = e.get("labels", {})
                h = lbl.get("host", "")
                if h in clean_hosts or any(t in clean_hosts for t in e.get("targets", [])):
                    lbl["project"] = clean_group
                    changed = True
                    moved.append(h or (e["targets"][0] if e.get("targets") else ""))
            if changed:
                save_targets_atomic(path, entries, ot)
        if moved:
            groups = load_groups_registry()
            if clean_group not in groups:
                groups.append(clean_group)
            save_groups_registry(groups)

    logger.info(f"Bulk moved {len(moved)} VM(s) -> '{clean_group}'")
    return {"status": "moved", "count": len(moved), "target_group": clean_group, "moved_hosts": moved}


def register_target(os_type: str, ip: str, port: int, host: str, project: str, env: str) -> dict:
    os_type = os_type.lower()
    if os_type == "linux":
        path = TARGETS_DIR / "linux_targets.yml"
    elif os_type == "windows":
        path = TARGETS_DIR / "windows_targets.yml"
    else:
        raise ValueError("os must be 'linux' or 'windows'")

    addr = f"{ip}:{port}"
    with FILE_LOCK:
        entries = load_targets(path)
        entries = [
            e for e in entries
            if addr not in e["targets"] and e["labels"].get("host") != host
        ]
        entries.append({
            "targets": [addr],
            "labels": {
                "host": host,
                "project": project,
                "env": env,
            },
        })
        save_targets_atomic(path, entries, os_type)
        groups = load_groups_registry()
        if project not in groups:
            groups.append(project)
            save_groups_registry(groups)

    # Best-effort immediate connectivity probe from Prometheus VM -> Client Exporter
    reachable = False
    try:
        with urllib.request.urlopen(f"http://{addr}/metrics", timeout=3) as r:
            reachable = (r.status == 200)
    except Exception:
        reachable = False

    logger.info(
        f"Registered {os_type} VM: host={host} target={addr} project={project} env={env} reachable={reachable}"
    )
    return {
        "status": "registered",
        "os": os_type,
        "target": addr,
        "host": host,
        "project": project,
        "env": env,
        "metrics_reachable_from_prometheus": reachable,
    }


def unregister_target(os_type: str, needle: str) -> int:
    os_type = os_type.lower()
    paths = []
    if os_type in ("linux", "all"):
        paths.append(("linux", TARGETS_DIR / "linux_targets.yml"))
    if os_type in ("windows", "all"):
        paths.append(("windows", TARGETS_DIR / "windows_targets.yml"))

    removed_total = 0
    with FILE_LOCK:
        for ot, path in paths:
            entries = load_targets(path)
            new_entries = [
                e for e in entries
                if needle != e["labels"].get("host")
                and needle not in e["targets"]
                and not any(t.startswith(needle + ":") for t in e["targets"])
            ]
            diff = len(entries) - len(new_entries)
            if diff > 0:
                save_targets_atomic(path, new_entries, ot)
                removed_total += diff
    return removed_total


def render_linux_script(server_base: str, token: str, host: str, project: str, env: str, port: int) -> str:
    return f"""#!/usr/bin/env bash
# Enterprise VM Monitoring — 1-Command Linux Auto-Installer & Prometheus Auto-Registration
set -euo pipefail

PROM_ENROLL_URL="{server_base}"
JOIN_TOKEN="{token}"
NODE_EXPORTER_VERSION="{NODE_EXPORTER_VERSION}"
LISTEN_PORT="{port}"
HOST_NAME="{host}"
PROJECT="{project}"
ENV_NAME="{env}"

# Optional CLI overrides: --host NAME --project PROJ --env prod --port 9100
while [[ $# -gt 0 ]]; do
  case "$1" in
    --token)   JOIN_TOKEN="$2"; shift 2 ;;
    --host)    HOST_NAME="$2"; shift 2 ;;
    --project) PROJECT="$2"; shift 2 ;;
    --env)     ENV_NAME="$2"; shift 2 ;;
    --port)    LISTEN_PORT="$2"; shift 2 ;;
    *) shift ;;
  esac
done

if [[ "${{EUID}}" -ne 0 ]]; then
  echo "[ERROR] Please run with sudo (e.g. curl -fsSL ... | sudo bash)" >&2
  exit 1
fi

ARCH="$(uname -m)"
case "${{ARCH}}" in
  x86_64)  EXP_ARCH="amd64" ;;
  aarch64) EXP_ARCH="arm64" ;;
  armv7l)  EXP_ARCH="armv7" ;;
  *) echo "[ERROR] Unsupported arch: ${{ARCH}}" >&2; exit 1 ;;
esac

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

echo "[1/4] Installing Prometheus node_exporter v${{NODE_EXPORTER_VERSION}} (${{EXP_ARCH}})..."
if ! id -u node_exporter >/dev/null 2>&1; then
  useradd --no-create-home --shell /sbin/nologin node_exporter
fi

TMP_DIR="$(mktemp -d)"
trap 'rm -rf "${{TMP_DIR}}"' EXIT
TARBALL="node_exporter-${{NODE_EXPORTER_VERSION}}.linux-${{EXP_ARCH}}.tar.gz"
LOCAL_URL="${{PROM_ENROLL_URL}}/downloads/${{TARBALL}}"
GITHUB_URL="https://github.com/prometheus/node_exporter/releases/download/v${{NODE_EXPORTER_VERSION}}/${{TARBALL}}"
if curl -fsSL --retry 2 -o "${{TMP_DIR}}/${{TARBALL}}" "${{LOCAL_URL}}" 2>/dev/null; then
  echo "  -> Downloaded from local Prometheus LAN cache (no internet required)."
else
  echo "  -> Local cache miss; downloading from GitHub..."
  curl -fsSL --retry 3 -o "${{TMP_DIR}}/${{TARBALL}}" "${{GITHUB_URL}}"
fi
tar -xzf "${{TMP_DIR}}/${{TARBALL}}" -C "${{TMP_DIR}}"

systemctl stop node_exporter 2>/dev/null || true
install -m 0755 "${{TMP_DIR}}/node_exporter-${{NODE_EXPORTER_VERSION}}.linux-${{EXP_ARCH}}/node_exporter" /usr/local/bin/node_exporter
chown node_exporter:node_exporter /usr/local/bin/node_exporter
command -v restorecon >/dev/null 2>&1 && restorecon -v /usr/local/bin/node_exporter >/dev/null 2>&1 || true

echo "[2/4] Configuring systemd service & firewall (port ${{LISTEN_PORT}})..."
cat > /etc/systemd/system/node_exporter.service <<EOF
[Unit]
Description=Enterprise Monitoring - Prometheus Node Exporter
Wants=network-online.target
After=network-online.target

[Service]
User=node_exporter
Group=node_exporter
Type=simple
ExecStart=/usr/local/bin/node_exporter --web.listen-address=:${{LISTEN_PORT}} --collector.processes --collector.systemd
Restart=always
RestartSec=5

[Install]
WantedBy=multi-user.target
EOF

if command -v ufw >/dev/null 2>&1 && ufw status 2>/dev/null | grep -qi "active"; then
  ufw allow "${{LISTEN_PORT}}/tcp" comment "Prometheus node_exporter" >/dev/null
elif command -v firewall-cmd >/dev/null 2>&1 && systemctl is-active --quiet firewalld; then
  firewall-cmd --permanent --add-port="${{LISTEN_PORT}}/tcp" >/dev/null
  firewall-cmd --reload >/dev/null
fi

systemctl daemon-reload
systemctl enable --now node_exporter
sleep 1

echo "[3/4] Verifying local metrics endpoint..."
if ! curl -fsS "http://127.0.0.1:${{LISTEN_PORT}}/metrics" | grep -c "node_cpu_seconds_total" >/dev/null; then
  echo "[ERROR] node_exporter failed local check!" >&2
  exit 1
fi

# Detect exact source IP used to reach Prometheus server
PROM_HOST="$(echo "${{PROM_ENROLL_URL}}" | sed -E 's|^https?://([^:/]+).*|\\1|')"
CLIENT_IP="$(ip route get "${{PROM_HOST}}" 2>/dev/null | awk '{{for(i=1;i<=NF;i++) if($i=="src") {{print $(i+1); exit}}}}' || true)"
if [[ -z "${{CLIENT_IP}}" ]]; then
  CLIENT_IP="$(hostname -I | awk '{{print $1}}')"
fi
if [[ -z "${{HOST_NAME}}" ]]; then
  HOST_NAME="$(hostname -s)"
  # If hostname is generic like 'srv' or 'localhost', include last IP octet to avoid collisions
  if [[ "${{HOST_NAME}}" == "srv" || "${{HOST_NAME}}" == "localhost" || "${{HOST_NAME}}" == "ubuntu" ]]; then
    HOST_NAME="linux-${{CLIENT_IP//./-}}"
  fi
fi

echo "[4/4] Auto-registering '${{HOST_NAME}}' (${{CLIENT_IP}}:${{LISTEN_PORT}}) into Prometheus..."
PAYLOAD="{{\\"os\\":\\"linux\\",\\"ip\\":\\"${{CLIENT_IP}}\\",\\"port\\":${{LISTEN_PORT}},\\"host\\":\\"${{HOST_NAME}}\\",\\"project\\":\\"${{PROJECT}}\\",\\"env\\":\\"${{ENV_NAME}}\\"}}"
RESP="$(curl -fsS -X POST "${{PROM_ENROLL_URL}}/api/register" \\
  -H "Authorization: Bearer ${{JOIN_TOKEN}}" \\
  -H "Content-Type: application/json" \\
  -d "${{PAYLOAD}}")"

echo ""
echo "============================================================"
echo "  [OK] LINUX VM CONNECTED TO MONITORING!"
echo "  Host:     ${{HOST_NAME}}"
echo "  Endpoint: http://${{CLIENT_IP}}:${{LISTEN_PORT}}/metrics"
echo "  Project:  ${{PROJECT}} (${{ENV_NAME}})"
echo "  Server:   ${{RESP}}"
echo "============================================================"
"""


def render_windows_script(server_base: str, token: str, host: str, project: str, env: str, port: int) -> str:
    return f"""# Enterprise VM Monitoring — 1-Command Windows Auto-Installer & Prometheus Auto-Registration
$ErrorActionPreference = "Stop"
$ProgressPreference = "SilentlyContinue"

$PromEnrollUrl = "{server_base}"
$JoinToken = "{token}"
$Version = "{WINDOWS_EXPORTER_VERSION}"
$Port = {port}
$HostName = "{host}"
$Project = "{project}"
$EnvName = "{env}"

$principal = New-Object Security.Principal.WindowsPrincipal([Security.Principal.WindowsIdentity]::GetCurrent())
if (-not $principal.IsInRole([Security.Principal.WindowsBuiltInRole]::Administrator)) {{
    Write-Error "Please run PowerShell as Administrator!"
    exit 1
}}

[Net.ServicePointManager]::SecurityProtocol = [Net.SecurityProtocolType]::Tls12
$arch = if ([Environment]::Is64BitOperatingSystem) {{ "amd64" }} else {{ "386" }}
$msiName = "windows_exporter-$Version-$arch.msi"
$localUrl = "$PromEnrollUrl/downloads/$msiName"
$githubUrl = "https://github.com/prometheus-community/windows_exporter/releases/download/v$Version/$msiName"
$tempMsi = Join-Path $env:TEMP $msiName

Write-Host "[1/4] Downloading windows_exporter v$Version ($arch) from Prometheus LAN server..." -ForegroundColor Cyan
try {{
    Invoke-WebRequest -Uri $localUrl -OutFile $tempMsi -UseBasicParsing
    Write-Host "  -> Downloaded from local Prometheus cache (zero internet needed!)." -ForegroundColor Green
}} catch {{
    Write-Host "  -> Local cache miss; falling back to GitHub..." -ForegroundColor Yellow
    Invoke-WebRequest -Uri $githubUrl -OutFile $tempMsi -UseBasicParsing
}}

Write-Host "[2/4] Installing windows_exporter service on port $Port..." -ForegroundColor Cyan
$collectors = "cpu,logical_disk,memory,net,os,process,service,system,time"
$proc = Start-Process -FilePath "msiexec.exe" -ArgumentList @("/i", "`"$tempMsi`"", "ENABLED_COLLECTORS=`"$collectors`"", "LISTEN_PORT=$Port", "/qn", "/norestart") -Wait -PassThru
if ($proc.ExitCode -ne 0 -and $proc.ExitCode -ne 3010) {{
    Write-Error "MSI installation failed (exit code $($proc.ExitCode))"
    exit $proc.ExitCode
}}
Start-Sleep -Seconds 2
Set-Service -Name "windows_exporter" -StartupType Automatic
Start-Service -Name "windows_exporter" -ErrorAction SilentlyContinue
Remove-Item -Path $tempMsi -Force -ErrorAction SilentlyContinue

$ruleName = "Enterprise Monitoring - Prometheus windows_exporter ($Port)"
Get-NetFirewallRule -DisplayName $ruleName -ErrorAction SilentlyContinue | Remove-NetFirewallRule -ErrorAction SilentlyContinue
New-NetFirewallRule -DisplayName $ruleName -Direction Inbound -Protocol TCP -LocalPort $Port -Action Allow -Profile Any | Out-Null

Write-Host "[3/4] Verifying local metrics endpoint..." -ForegroundColor Cyan
$check = Invoke-WebRequest -Uri "http://127.0.0.1:$Port/metrics" -UseBasicParsing -TimeoutSec 10
if ($check.StatusCode -ne 200) {{
    Write-Error "Local windows_exporter check failed!"
    exit 1
}}

# Detect exact source IP used to reach Prometheus server
$promHost = ([Uri]$PromEnrollUrl).Host
$clientIp = ""
try {{
    $route = Find-NetRoute -RemoteIPAddress $promHost -ErrorAction Stop | Select-Object -First 1
    $clientIp = $route.IPAddress
}} catch {{
    $clientIp = (Get-NetIPAddress -AddressFamily IPv4 | Where-Object {{ $_.IPAddress -notlike "127.*" -and $_.IPAddress -notlike "169.254.*" }} | Select-Object -First 1 -ExpandProperty IPAddress)
}}
if (-not $HostName -or $HostName -eq "") {{
    $HostName = $env:COMPUTERNAME
}}

Write-Host "[4/4] Auto-registering '$HostName' (${{clientIp}}:$Port) into Prometheus..." -ForegroundColor Cyan
$body = @{{
    os      = "windows"
    ip      = $clientIp
    port    = $Port
    host    = $HostName
    project = $Project
    env     = $EnvName
}} | ConvertTo-Json

$headers = @{{ "Authorization" = "Bearer $JoinToken" }}
$resp = Invoke-RestMethod -Uri "$PromEnrollUrl/api/register" -Method Post -Headers $headers -ContentType "application/json" -Body $body

Write-Host ""
Write-Host "============================================================" -ForegroundColor Green
Write-Host "  [OK] WINDOWS VM CONNECTED TO MONITORING!" -ForegroundColor Green
Write-Host "  Host:      $($resp.host)"
Write-Host "  Endpoint:  http://$($resp.target)/metrics"
Write-Host "  Project:   $($resp.project) ($($resp.env))"
Write-Host "  Reachable: $($resp.metrics_reachable_from_prometheus)"
Write-Host "============================================================" -ForegroundColor Green
"""


class EnrollHandler(BaseHTTPRequestHandler):
    def log_message(self, fmt, *args):
        logger.info("%s - %s", self.client_address[0], fmt % args)

    def _send_json(self, code: int, payload: dict) -> None:
        raw = json.dumps(payload).encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _send_text(self, code: int, text: str, content_type: str = "text/plain; charset=utf-8") -> None:
        raw = text.encode("utf-8")
        self.send_response(code)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _extract_token(self, query_params: dict) -> str:
        auth = self.headers.get("Authorization", "")
        if auth.lower().startswith("bearer "):
            return auth[7:].strip()
        vals = query_params.get("token", [])
        return vals[0] if vals else ""

    def _server_base_url(self) -> str:
        host_hdr = self.headers.get("Host", "").strip()
        if host_hdr:
            return f"http://{host_hdr}"
        if PROMETHEUS_PUBLIC_HOST:
            return f"http://{PROMETHEUS_PUBLIC_HOST}:{LISTEN_PORT}"
        return f"http://{socket.gethostname()}:{LISTEN_PORT}"

    def do_GET(self):
        parsed = urllib.parse.urlparse(self.path)
        qp = urllib.parse.parse_qs(parsed.query)

        if parsed.path == "/health":
            self._send_json(200, {
                "status": "ok",
                "port": LISTEN_PORT,
                "token_configured": bool(JOIN_TOKEN),
            })
            return

        if parsed.path == "/api/targets":
            if not verify_token(self._extract_token(qp)):
                self._send_json(401, {"error": "invalid or missing token"})
                return
            with FILE_LOCK:
                linux_list = load_targets(TARGETS_DIR / "linux_targets.yml")
                win_list = load_targets(TARGETS_DIR / "windows_targets.yml")
            self._send_json(200, {"linux": linux_list, "windows": win_list})
            return

        if parsed.path == "/api/groups":
            if not verify_token(self._extract_token(qp)):
                self._send_json(401, {"error": "invalid or missing token"})
                return
            self._send_json(200, get_all_targets_and_groups())
            return

        if parsed.path == "/api/join-commands":
            if not verify_token(self._extract_token(qp)):
                self._send_json(401, {"error": "invalid or missing token"})
                return
            project = sanitize(qp.get("project", ["GENERAL"])[0], default="GENERAL")
            env = sanitize(qp.get("env", ["prod"])[0], default="prod")
            host = sanitize(qp.get("host", [""])[0], default="")
            base = self._server_base_url()
            host_q = f"&host={urllib.parse.quote(host)}" if host else ""
            proj_q = urllib.parse.quote(project)
            env_q = urllib.parse.quote(env)
            self._send_json(200, {
                "project": project,
                "env": env,
                "linux": f'curl -fsSL "{base}/install/linux?token={JOIN_TOKEN}&project={proj_q}&env={env_q}{host_q}" | sudo bash',
                "windows": f'irm "{base}/install/windows?token={JOIN_TOKEN}&project={proj_q}&env={env_q}{host_q}" | iex',
            })
            return

        if parsed.path.startswith("/downloads/"):
            fname = Path(parsed.path).name
            if not re.fullmatch(r"[A-Za-z0-9._-]+", fname):
                self._send_json(400, {"error": "invalid filename"})
                return
            fpath = PACKAGES_DIR / fname
            if not fpath.is_file():
                self._send_json(404, {"error": f"package '{fname}' not cached on server"})
                return
            size = fpath.stat().st_size
            self.send_response(200)
            self.send_header("Content-Type", "application/octet-stream")
            self.send_header("Content-Length", str(size))
            self.send_header("Content-Disposition", f'attachment; filename="{fname}"')
            self.end_headers()
            with open(fpath, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    self.wfile.write(chunk)
            return

        if parsed.path in ("/install/linux", "/install/windows"):
            token = self._extract_token(qp)
            if not verify_token(token):
                self._send_text(401, "# ERROR: Unauthorized — provide valid ?token=<JOIN_TOKEN>\nexit 1\n")
                return
            host = sanitize(qp.get("host", [""])[0], default="")
            project = sanitize(qp.get("project", ["GENERAL"])[0], default="GENERAL")
            env = sanitize(qp.get("env", ["prod"])[0], default="prod")
            default_port = 9100 if parsed.path == "/install/linux" else 9182
            try:
                port = int(qp.get("port", [str(default_port)])[0])
            except ValueError:
                port = default_port
            base = self._server_base_url()
            if parsed.path == "/install/linux":
                script = render_linux_script(base, token, host, project, env, port)
            else:
                script = render_windows_script(base, token, host, project, env, port)
            self._send_text(200, script)
            return

        self._send_json(404, {"error": "not found"})

    def do_POST(self):
        parsed = urllib.parse.urlparse(self.path)
        qp = urllib.parse.parse_qs(parsed.query)

        if not verify_token(self._extract_token(qp)):
            self._send_json(401, {"error": "invalid or missing join token"})
            return

        try:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(min(length, 65536)).decode("utf-8")
            body = json.loads(raw) if raw else {}
        except Exception as exc:
            self._send_json(400, {"error": f"invalid JSON: {exc}"})
            return

        if parsed.path == "/api/register":
            os_type = sanitize(body.get("os", ""), default="").lower()
            if os_type not in ("linux", "windows"):
                self._send_json(400, {"error": "field 'os' must be 'linux' or 'windows'"})
                return
            ip = sanitize(body.get("ip", ""), default=self.client_address[0], max_len=45)
            default_port = 9100 if os_type == "linux" else 9182
            try:
                port = int(body.get("port", default_port))
            except (ValueError, TypeError):
                port = default_port
            host = sanitize(body.get("host", ""), default=f"{os_type}-{ip.replace('.', '-')}")
            project = sanitize(body.get("project", "GENERAL"), default="GENERAL")
            env = sanitize(body.get("env", "prod"), default="prod")
            res = register_target(os_type, ip, port, host, project, env)
            self._send_json(200, res)
            return

        if parsed.path == "/api/unregister":
            os_type = sanitize(body.get("os", "all"), default="all").lower()
            needle = sanitize(body.get("host") or body.get("ip") or "", default="")
            if not needle:
                self._send_json(400, {"error": "provide 'host' or 'ip'"})
                return
            removed = unregister_target(os_type, needle)
            self._send_json(200, {"status": "ok", "removed": removed})
            return

        if parsed.path == "/api/groups":
            try:
                groups = create_group(body.get("name", ""))
                self._send_json(200, {"status": "created", "groups": groups})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if parsed.path == "/api/groups/rename":
            try:
                res = rename_group(body.get("old_name", ""), body.get("new_name", ""))
                self._send_json(200, res)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if parsed.path == "/api/groups/delete":
            try:
                res = delete_group(body.get("name", ""), body.get("move_to", "GENERAL"))
                self._send_json(200, res)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if parsed.path == "/api/targets/move":
            try:
                res = move_target_group(
                    host=body.get("host", ""),
                    target_group=body.get("target_group", "GENERAL"),
                    os_type=body.get("os", "all"),
                    env=body.get("env", ""),
                )
                self._send_json(200, res)
            except LookupError as exc:
                self._send_json(404, {"error": str(exc)})
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return

        if parsed.path == "/api/targets/bulk-move":
            try:
                res = bulk_move_targets(
                    hosts=body.get("hosts", []),
                    target_group=body.get("target_group", "GENERAL"),
                )
                self._send_json(200, res)
            except ValueError as exc:
                self._send_json(400, {"error": str(exc)})
            return

        self._send_json(404, {"error": "not found"})


def main():
    if not JOIN_TOKEN:
        logger.error("AGENT_JOIN_TOKEN is empty! Refusing to start insecure enrollment server.")
        sys.exit(1)
    server = ThreadingHTTPServer((LISTEN_HOST, LISTEN_PORT), EnrollHandler)
    logger.info(f"Enrollment Server listening on http://{LISTEN_HOST}:{LISTEN_PORT} (targets={TARGETS_DIR})")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
