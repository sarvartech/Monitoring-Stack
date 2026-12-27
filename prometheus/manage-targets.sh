#!/usr/bin/env bash
# ==============================================================================
# Enterprise VM Monitoring — Dynamic Target Inventory Manager (vm-targets)
# Add, remove, or list Linux & Windows VMs without restarting Prometheus!
# ==============================================================================
set -euo pipefail

TARGETS_DIR="${TARGETS_DIR:-/etc/prometheus/targets}"
LINUX_FILE="${TARGETS_DIR}/linux_targets.yml"
WINDOWS_FILE="${TARGETS_DIR}/windows_targets.yml"

usage() {
  cat <<EOF
Usage:
  vm-targets list
  vm-targets add <linux|windows> <IP[:PORT]> <HOSTNAME> [PROJECT] [ENV]
  vm-targets remove <linux|windows> <IP_OR_HOSTNAME>
  vm-targets test <IP[:PORT]>

Examples:
  sudo vm-targets add linux 192.168.100.40 linux-client-01 CORE-APP prod
  sudo vm-targets add windows 192.168.100.30 windows-client-01 AD-INFRA prod
  sudo vm-targets list
  sudo vm-targets remove linux linux-client-01
EOF
  exit 1
}

if [[ $# -lt 1 ]]; then
  usage
fi

CMD="$1"
shift

python3 - "${CMD}" "${LINUX_FILE}" "${WINDOWS_FILE}" "$@" <<'PYEOF'
import os
import sys
import re
import urllib.request

cmd = sys.argv[1]
linux_file = sys.argv[2]
windows_file = sys.argv[3]
args = sys.argv[4:]

def load_targets(path):
    """Minimal dependency-free YAML parser for Prometheus file_sd target lists."""
    if not os.path.exists(path):
        return []
    entries = []
    current = None
    in_targets = False
    in_labels = False
    with open(path, "r", encoding="utf-8") as f:
        for raw in f:
            line = raw.rstrip("\r\n")
            stripped = line.strip()
            if not stripped or stripped.startswith("#") or stripped == "[]":
                continue
            if stripped.startswith("- targets:"):
                if current:
                    entries.append(current)
                current = {"targets": [], "labels": {}}
                in_targets = True
                in_labels = False
                # Inline list support: - targets: ["1.2.3.4:9100"]
                m = re.search(r"\[(.*)\]", stripped)
                if m:
                    for item in m.group(1).split(","):
                        val = item.strip().strip('"').strip("'")
                        if val:
                            current["targets"].append(val)
                    in_targets = False
            elif stripped.startswith("labels:"):
                in_targets = False
                in_labels = True
            elif in_targets and stripped.startswith("- "):
                val = stripped[2:].strip().strip('"').strip("'")
                if val and current is not None:
                    current["targets"].append(val)
            elif in_labels and ":" in stripped and current is not None:
                k, v = stripped.split(":", 1)
                current["labels"][k.strip()] = v.strip().strip('"').strip("'")
    if current:
        entries.append(current)
    return entries

def save_targets(path, entries, os_type):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    header = (
        f"# Managed by vm-targets ({os_type})\n"
        "# Prometheus auto-reloads this file within 30s.\n"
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
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)

def target_file_for(os_type):
    if os_type.lower() == "linux":
        return linux_file, 9100
    elif os_type.lower() == "windows":
        return windows_file, 9182
    else:
        print(f"[ERROR] Invalid OS type '{os_type}'. Use 'linux' or 'windows'.", file=sys.stderr)
        sys.exit(1)

if cmd == "list":
    for label, path in [("LINUX", linux_file), ("WINDOWS", windows_file)]:
        entries = load_targets(path)
        print(f"\n=== {label} TARGETS ({len(entries)}) [{path}] ===")
        if not entries:
            print("  (none)")
            continue
        print(f"  {'TARGET':<24} {'HOST':<24} {'PROJECT':<18} {'ENV':<8}")
        print(f"  {'-'*24} {'-'*24} {'-'*18} {'-'*8}")
        for e in entries:
            t = ", ".join(e["targets"])
            lbl = e["labels"]
            print(f"  {t:<24} {lbl.get('host', '-'):<24} {lbl.get('project', '-'):<18} {lbl.get('env', '-'):<8}")
    print()

elif cmd == "add":
    if len(args) < 2:
        print("[ERROR] Usage: vm-targets add <linux|windows> <IP[:PORT]> <HOSTNAME> [PROJECT] [ENV]", file=sys.stderr)
        sys.exit(1)
    os_type = args[0].lower()
    addr = args[1]
    host = args[2] if len(args) >= 3 else addr.split(":")[0]
    project = args[3] if len(args) >= 4 else "GENERAL"
    env = args[4] if len(args) >= 5 else "prod"

    path, default_port = target_file_for(os_type)
    if ":" not in addr:
        addr = f"{addr}:{default_port}"

    entries = load_targets(path)
    # Remove any duplicate with same address or host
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
        }
    })
    save_targets(path, entries, os_type)
    print(f"[OK] Added {os_type} target: {host} ({addr}) [project={project}, env={env}]")
    print("     Prometheus will pick it up automatically within 30 seconds.")

elif cmd == "remove":
    if len(args) < 2:
        print("[ERROR] Usage: vm-targets remove <linux|windows> <IP_OR_HOSTNAME>", file=sys.stderr)
        sys.exit(1)
    os_type = args[0].lower()
    needle = args[1]
    path, _ = target_file_for(os_type)
    entries = load_targets(path)
    new_entries = [
        e for e in entries
        if needle != e["labels"].get("host")
        and needle not in e["targets"]
        and not any(t.startswith(needle + ":") for t in e["targets"])
    ]
    removed = len(entries) - len(new_entries)
    if removed == 0:
        print(f"[WARN] No {os_type} target matched '{needle}'.")
        sys.exit(1)
    save_targets(path, new_entries, os_type)
    print(f"[OK] Removed {removed} {os_type} target(s) matching '{needle}'.")

elif cmd == "test":
    if len(args) < 1:
        print("[ERROR] Usage: vm-targets test <IP:PORT>", file=sys.stderr)
        sys.exit(1)
    addr = args[0]
    url = f"http://{addr}/metrics" if not addr.startswith("http") else addr
    try:
        with urllib.request.urlopen(url, timeout=5) as resp:
            body = resp.read(512).decode("utf-8", errors="ignore")
            print(f"[OK] Reachable: {url} (HTTP {resp.status}, sample: {len(body)} bytes)")
    except Exception as exc:
        print(f"[FAIL] Cannot reach {url}: {exc}", file=sys.stderr)
        sys.exit(1)

else:
    print(f"[ERROR] Unknown command: {cmd}", file=sys.stderr)
    sys.exit(1)
PYEOF

# Ensure prometheus user retains ownership when run as root
if id -u prometheus >/dev/null 2>&1 && [[ -d "${TARGETS_DIR}" ]]; then
  chown -R prometheus:prometheus "${TARGETS_DIR}" 2>/dev/null || true
fi
