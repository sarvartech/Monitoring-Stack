# Enterprise VM Monitoring Stack (Linux & Windows -> Prometheus -> Grafana -> Telegram)

Production-ready, white-label, **100% Native (Systemd, no Docker required)** corporate infrastructure monitoring suite for **Linux** and **Windows** virtual machines — complete with auto-provisioned **Grafana** dashboards, **1-command offline-LAN client onboarding**, a **Drag-and-Drop VM Groups Tree UI**, a **No-Code Custom Alert Builder**, **Web UI Telegram Bot Settings**, and **real-time FIRING / RESOLVED Telegram alerts with live Grafana panel screenshots**.

Supports both **Ubuntu / Debian (`apt`)** and **CentOS / Rocky / AlmaLinux / RHEL (`dnf` / `yum`)** automatically.

---

## Architecture

![Enterprise VM Monitoring Topology](docs/screenshots/architecture-topology.svg)

```
 [Linux VMs]   ── node_exporter (:9100) ──────────┐
                                                   ▼
                                          [Prometheus VM]
                                           • Prometheus (:9090) + unified vm:* recording rules
                                           • Dynamic file_sd_configs (zero-restart updates)
                                           • Auto-Enrollment & Group Tree API (:9095)
                                           • Offline LAN exporter cache (/downloads/*)
                                                   │
 [Windows VMs] ── windows_exporter (:9182) ───────┘
                                                   ▼
                                          [Grafana & Control Center VM]
                                           • Grafana OSS (:3000) — auto-provisioned datasource,
                                             3 dashboards (Fleet, Linux, Windows) & alert rules
                                           • Control Center & Alert Engine (:8088)
                                             - VM Groups Tree (Drag & Drop + 100+ VM Bulk Move)
                                             - Custom Alert Rule Builder (writes directly to Grafana)
                                             - Web UI Bot Settings (hot-reload, zero .env edits!)
                                             - Real-time FIRING & RESOLVED Telegram alerts
                                               with Playwright Chromium Grafana panel screenshots
```

---

## Key Features

- **Turnkey Multi-Distro Native Installers:** 1-command systemd installers for Ubuntu/Debian and RHEL/Rocky/Alma/CentOS with automatic UFW/firewalld setup and Grafana Service Account token provisioning.
- **3 Auto-Provisioned Grafana Dashboards:**
  1. `01 - Enterprise Fleet Overview` (all Linux & Windows VMs side-by-side)
  2. `02 - Linux Servers Monitoring Dashboard` (Status, CPU + Cores, RAM + Total, Processes, Uptime, Network, Disk, Load Average, Disk I/O)
  3. `03 - Windows Servers Monitoring Dashboard` (compatible with `windows_exporter` v0.25 through v0.31+)
- **1-Command Client Onboarding (Zero Internet Required on Clients!):** Prometheus pre-caches `node_exporter` and `windows_exporter` locally so even air-gapped corporate LAN VMs install and self-register in one command.
- **Prometheus-Backed VM Grouping (Tree UI):** Organize 100–500+ VMs into project/business groups via Drag & Drop or multi-select Bulk Move, with instant search, OS/Status filters, and automatic Grafana alert rule inheritance.
- **No-Code Custom Alert Rule Builder:** Select any VM, Group, or OS, set metric & threshold, and publish real Grafana alert rules with live Telegram preview.
- **Instant FIRING & RESOLVED Telegram Alerts:** Polls Grafana's live Rules Engine every 5s, fetches exact real-time Prometheus values, captures Grafana solo panel PNG screenshots via Playwright Headless Chromium, and sends recovery (`RESOLVED`) notifications with incident duration and a fresh chart screenshot.
- **Web UI Bot Settings:** Configure Telegram Bot Token, auto-discover group Chat IDs (`getUpdates`), change Company Name, Language (`UZ / EN / RU`), and Timezone directly from the browser — zero `.env` or code edits needed.

---

## Screenshots & Live Preview

### 1. Linux Servers Monitoring Dashboard (Grafana)
![Linux Servers Monitoring Dashboard](docs/screenshots/01-linux-dashboard.png)

### 2. Windows Servers Monitoring Dashboard (Grafana)
![Windows Servers Monitoring Dashboard](docs/screenshots/02-windows-dashboard.png)

### 3. Prometheus VM Groups Tree (Drag & Drop + 100+ VM Bulk Move)
![VM Groups Tree](docs/screenshots/03-vm-groups-tree.png)

### 4. No-Code Custom Alert Rule Builder (Live Telegram Preview)
![Custom Alert Rule Builder](docs/screenshots/04-custom-alert-builder.png)

### 5. Web UI Telegram Bot & Branding Settings (Zero `.env` Edits)
![Bot Settings](docs/screenshots/05-bot-settings.png)

### 6. Real-Time Telegram Alert (`FIRING` -> `RESOLVED` with Grafana Screenshot)
![Telegram Alert with Grafana Screenshot](docs/screenshots/06-telegram-alert.jpg)

---

## Quick Start Deployment

### 1. Clone & Configure Master `.env`
```bash
git clone https://github.com/sarvartech/Monitoring-Stack.git
cd Monitoring-Stack
cp .env.example .env
nano .env
```
Set your server IPs (`GRAFANA_HOST`, `GRAFANA_PUBLIC_URL`, `PROMETHEUS_HOST`, `PROMETHEUS_URL`) and a strong `GRAFANA_ADMIN_PASSWORD`.
*(You can leave `TELEGRAM_BOT_TOKEN` and `TELEGRAM_CHAT_ID` empty and configure them later from the Web UI under **Bot Sozlamalari**!)*

### 2. Deploy Prometheus Server (VM 2)
```bash
sudo ./prometheus/install-prometheus.sh
```
This installs Prometheus (`:9090`), unified recording rules, the Auto-Enrollment & Grouping Server (`:9095`), offline LAN exporter packages, `vm-targets`, and `vm-join-cmd`.
Note the auto-generated `AGENT_JOIN_TOKEN` printed at the end (copy it into `.env` on the Grafana VM so the Web UI can manage Prometheus groups).

### 3. Deploy Grafana + Control Center & Alert Service (VM 1)
```bash
sudo ./grafana/install-grafana.sh
sudo ./alert-service/install-alert-service.sh
```
- **Grafana:** `http://<GRAFANA_IP>:3000`
- **Control Center Web UI:** `http://<GRAFANA_IP>:8088/`
  - **VM Guruhlar (Tree):** `/vm-groups.html`
  - **Alert Yaratish (Builder):** `/custom-alert.html`
  - **Bot Sozlamalari:** `/bot-settings.html`

### 4. Connect Any Linux or Windows Client (1 Command)
Open **`Client Qo'shish`** in the Web UI (or run `sudo vm-join-cmd <PROJECT> prod` on the Prometheus VM) to get your copy-paste commands:

- **Linux VM:**
  ```bash
  curl -fsSL "http://<PROMETHEUS_IP>:9095/install/linux?token=<JOIN_TOKEN>&project=CORE-APP&env=prod" | sudo bash
  ```
- **Windows VM (Administrator PowerShell):**
  ```powershell
  irm "http://<PROMETHEUS_IP>:9095/install/windows?token=<JOIN_TOKEN>&project=AD-INFRA&env=prod" | iex
  ```

---

## Operations CLI Cheatsheet

| Task | Server | Command |
|---|---|---|
| Show 1-line client join commands | Prometheus | `sudo vm-join-cmd <PROJECT> [env] [hostname]` |
| List all monitored VMs | Prometheus | `sudo vm-targets list` |
| Manually add/remove VM | Prometheus | `sudo vm-targets add\|remove <linux\|windows> ...` |
| Tune default alert thresholds | Grafana | `sudo vm-thresholds` |
| End-to-end stack health check | Grafana | `./scripts/check-health.sh` |
| Build clean white-label archive | Any | `./scripts/package-release.sh v2.0.0` (or `.ps1`) |

---

## Security Notes
- Never commit `.env` files, API tokens, or real target inventories (`.gitignore` excludes them by default).
- Change `GRAFANA_ADMIN_PASSWORD` before deploying to production.
- Protect port `8088` and `9095` within your internal management VLAN / firewall.
