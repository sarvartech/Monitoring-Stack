# ==============================================================================
# Enterprise VM Monitoring — Prometheus Configuration
# Auto-generated from prometheus.yml.tpl by install-prometheus.sh
# ==============================================================================
global:
  scrape_interval: __SCRAPE_INTERVAL__
  evaluation_interval: __SCRAPE_INTERVAL__
  external_labels:
    monitor: "__COMPANY_NAME__"

rule_files:
  - "/etc/prometheus/rules/*.yml"

scrape_configs:
  # Prometheus self-monitoring
  - job_name: "prometheus"
    static_configs:
      - targets: ["127.0.0.1:__PROMETHEUS_PORT__"]
        labels:
          host: "prometheus-server"
          os: "linux"
          project: "MONITORING"
          env: "prod"

  # Linux VMs (node_exporter on port 9100) — Dynamic File Service Discovery
  # Edit /etc/prometheus/targets/linux_targets.yml or run manage-targets.sh
  # Prometheus automatically detects changes within 30s (no restart needed!)
  - job_name: "linux-nodes"
    file_sd_configs:
      - files:
          - "/etc/prometheus/targets/linux_targets.yml"
        refresh_interval: 30s
    relabel_configs:
      # Ensure `os` label is always set to linux
      - target_label: os
        replacement: "linux"
      # If `host` label was not provided in target file, derive from instance IP/hostname
      - source_labels: [host, __address__]
        regex: ";([^:]+)(?::\\d+)?"
        target_label: host
        replacement: "$1"
      # Default project label if missing
      - source_labels: [project]
        regex: "^$"
        target_label: project
        replacement: "GENERAL"

  # Windows VMs (windows_exporter on port 9182) — Dynamic File Service Discovery
  # Edit /etc/prometheus/targets/windows_targets.yml or run manage-targets.sh
  - job_name: "windows-nodes"
    file_sd_configs:
      - files:
          - "/etc/prometheus/targets/windows_targets.yml"
        refresh_interval: 30s
    relabel_configs:
      # Ensure `os` label is always set to windows
      - target_label: os
        replacement: "windows"
      # If `host` label was not provided in target file, derive from instance IP/hostname
      - source_labels: [host, __address__]
        regex: ";([^:]+)(?::\\d+)?"
        target_label: host
        replacement: "$1"
      # Default project label if missing
      - source_labels: [project]
        regex: "^$"
        target_label: project
        replacement: "GENERAL"
