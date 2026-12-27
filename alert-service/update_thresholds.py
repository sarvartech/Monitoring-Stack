#!/usr/bin/env python3
"""
Enterprise VM Monitoring — Alert Threshold Manager
Updates .env, re-renders Grafana provisioned alert rules from template,
and triggers live Grafana alerting reload (zero hardcoded UIDs!).

Usage:
  Interactive: sudo vm-thresholds
  CLI:         sudo vm-thresholds <CPU%> <RAM%> <DISK%> <NET_MBPS> <PROCESSES>
  Example:     sudo vm-thresholds 85 85 90 500 1000
"""
import base64
import os
import re
import sys
import urllib.request
from pathlib import Path

ENV_PATH = Path(os.getenv("ENV_FILE", "/opt/enterprise-vm-monitor/.env"))
TEMPLATE_PATH = Path("/etc/grafana/enterprise-alert-rules.yml.tpl")
TARGET_YAML = Path("/etc/grafana/provisioning/alerting/enterprise-alert-rules.yml")


def load_env(path: Path) -> dict:
    data = {}
    if not path.is_file():
        return data
    for line in path.read_text(encoding="utf-8").splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        data[k.strip()] = v.strip().strip('"').strip("'")
    return data


def update_env(path: Path, updates: dict) -> None:
    content = path.read_text(encoding="utf-8") if path.is_file() else ""
    for k, v in updates.items():
        if re.search(rf"^{k}=.*$", content, flags=re.MULTILINE):
            content = re.sub(rf"^{k}=.*$", f'{k}="{v}"', content, flags=re.MULTILINE)
        else:
            content += f'\n{k}="{v}"\n'
    path.write_text(content, encoding="utf-8")
    print(f"[OK] Updated {path}")


def render_rules(env: dict) -> None:
    if not TEMPLATE_PATH.is_file():
        print(f"[ERROR] Alert template not found at {TEMPLATE_PATH}", file=sys.stderr)
        sys.exit(1)
    tpl = TEMPLATE_PATH.read_text(encoding="utf-8")
    net_bps = int(float(env["THRESHOLD_NETWORK_MBPS"]) * 1_000_000)
    replacements = {
        "__THRESHOLD_CPU__": str(env["THRESHOLD_CPU"]),
        "__THRESHOLD_RAM__": str(env["THRESHOLD_RAM"]),
        "__THRESHOLD_DISK__": str(env["THRESHOLD_DISK"]),
        "__THRESHOLD_NETWORK_MBPS__": str(env["THRESHOLD_NETWORK_MBPS"]),
        "__THRESHOLD_NETWORK_BPS__": str(net_bps),
        "__THRESHOLD_PROCESS__": str(env["THRESHOLD_PROCESS"]),
        "__ALERT_FOR_DURATION__": str(env.get("ALERT_FOR_DURATION", "1m")),
    }
    for placeholder, val in replacements.items():
        tpl = tpl.replace(placeholder, val)
    TARGET_YAML.write_text(tpl, encoding="utf-8")
    print(f"[OK] Rendered {TARGET_YAML}")


def reload_grafana(env: dict) -> None:
    grafana_url = env.get("GRAFANA_INTERNAL_URL", "http://127.0.0.1:3000").rstrip("/")
    user = env.get("GRAFANA_ADMIN_USER", "admin")
    pwd = env.get("GRAFANA_ADMIN_PASSWORD", "")
    token = env.get("GRAFANA_API_TOKEN", "")

    headers = {"Content-Type": "application/json"}
    if token:
        headers["Authorization"] = f"Bearer {token}"
    elif pwd:
        auth = base64.b64encode(f"{user}:{pwd}".encode()).decode()
        headers["Authorization"] = f"Basic {auth}"

    url = f"{grafana_url}/api/admin/provisioning/alerting/reload"
    req = urllib.request.Request(url, data=b"{}", headers=headers, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=15) as resp:
            print(f"[OK] Grafana alerting reloaded live (HTTP {resp.status})!")
    except Exception as exc:
        print(f"[WARN] Live reload failed ({exc}); restarting grafana-server...")
        os.system("systemctl restart grafana-server")
        print("[OK] grafana-server restarted.")


def main() -> None:
    env = load_env(ENV_PATH)
    defaults = {
        "THRESHOLD_CPU": env.get("THRESHOLD_CPU", "85"),
        "THRESHOLD_RAM": env.get("THRESHOLD_RAM", "85"),
        "THRESHOLD_DISK": env.get("THRESHOLD_DISK", "85"),
        "THRESHOLD_NETWORK_MBPS": env.get("THRESHOLD_NETWORK_MBPS", "500"),
        "THRESHOLD_PROCESS": env.get("THRESHOLD_PROCESS", "1000"),
    }

    if len(sys.argv) == 6:
        updates = {
            "THRESHOLD_CPU": str(float(sys.argv[1])).rstrip("0").rstrip("."),
            "THRESHOLD_RAM": str(float(sys.argv[2])).rstrip("0").rstrip("."),
            "THRESHOLD_DISK": str(float(sys.argv[3])).rstrip("0").rstrip("."),
            "THRESHOLD_NETWORK_MBPS": str(float(sys.argv[4])).rstrip("0").rstrip("."),
            "THRESHOLD_PROCESS": str(int(sys.argv[5])),
        }
    else:
        print("=" * 60)
        print("  ENTERPRISE VM MONITORING — ALERT THRESHOLDS")
        print("=" * 60)
        print("Press Enter to keep current value:\n")
        c = input(f"1. CPU limit [%]          (current: {defaults['THRESHOLD_CPU']}): ").strip()
        r = input(f"2. RAM limit [%]          (current: {defaults['THRESHOLD_RAM']}): ").strip()
        d = input(f"3. Disk limit [%]         (current: {defaults['THRESHOLD_DISK']}): ").strip()
        n = input(f"4. Network limit [Mbps]   (current: {defaults['THRESHOLD_NETWORK_MBPS']}): ").strip()
        p = input(f"5. Process limit [count]  (current: {defaults['THRESHOLD_PROCESS']}): ").strip()
        updates = {
            "THRESHOLD_CPU": c or defaults["THRESHOLD_CPU"],
            "THRESHOLD_RAM": r or defaults["THRESHOLD_RAM"],
            "THRESHOLD_DISK": d or defaults["THRESHOLD_DISK"],
            "THRESHOLD_NETWORK_MBPS": n or defaults["THRESHOLD_NETWORK_MBPS"],
            "THRESHOLD_PROCESS": p or defaults["THRESHOLD_PROCESS"],
        }

    env.update(updates)
    update_env(ENV_PATH, updates)
    render_rules(env)
    reload_grafana(env)
    print("\nAll alert thresholds updated successfully!\n")


if __name__ == "__main__":
    main()
