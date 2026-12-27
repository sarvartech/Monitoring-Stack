# ==============================================================================
# Enterprise VM Monitoring — Unified Grafana Alert Rules (Linux + Windows)
# Auto-generated from alert-rules.yml.tpl
# ==============================================================================
apiVersion: 1

groups:
  - orgId: 1
    name: "Enterprise-VM-Alerts"
    folder: "Enterprise Monitoring"
    interval: 10s
    rules:
      # ------------------------------------------------------------------------
      # 1. Host Down / Unreachable (Linux & Windows)
      # ------------------------------------------------------------------------
      - uid: ent_vm_host_down
        title: "VM - Host DOWN (Unreachable)"
        condition: C
        data:
          - refId: A
            relativeTimeRange:
              from: 180
              to: 0
            datasourceUid: prometheus-main
            model:
              datasource:
                type: prometheus
                uid: prometheus-main
              editorMode: code
              expr: 'vm:up'
              instant: false
              intervalMs: 15000
              maxDataPoints: 100
              refId: A
          - refId: B
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: A
              reducer: last
              refId: B
              type: reduce
          - refId: C
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              conditions:
                - evaluator:
                    params:
                      - 1
                    type: lt
                  operator:
                    type: and
                  query:
                    params:
                      - B
                  reducer:
                    params: []
                    type: last
                  type: query
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: B
              refId: C
              type: threshold
        noDataState: Alerting
        execErrState: Alerting
        for: 20s
        annotations:
          __dashboardUid__: "enterprise-linux-vm"
          __panelId__: "2"
          metric_type: "status"
          summary: "Host {{ $labels.host }} is DOWN or exporter unreachable"
          description: "VM {{ $labels.host }} ({{ $labels.os }} / {{ $labels.project }}) stopped responding on {{ $labels.instance }}."
        labels:
          severity: critical
          category: availability

      # ------------------------------------------------------------------------
      # 1b. Host Rebooted / Restart Detected (Catches even fast 10s reboots!)
      # ------------------------------------------------------------------------
      - uid: ent_vm_host_rebooted
        title: "VM - Host Rebooted (Restart Detected)"
        condition: C
        data:
          - refId: A
            relativeTimeRange:
              from: 120
              to: 0
            datasourceUid: prometheus-main
            model:
              datasource:
                type: prometheus
                uid: prometheus-main
              editorMode: code
              expr: 'vm:uptime_seconds'
              instant: false
              intervalMs: 10000
              maxDataPoints: 100
              refId: A
          - refId: B
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: A
              reducer: last
              refId: B
              type: reduce
          - refId: C
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              conditions:
                - evaluator:
                    params:
                      - 120
                    type: lt
                  operator:
                    type: and
                  query:
                    params:
                      - B
                  reducer:
                    params: []
                    type: last
                  type: query
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: B
              refId: C
              type: threshold
        noDataState: OK
        execErrState: OK
        for: 0s
        annotations:
          __dashboardUid__: "enterprise-linux-vm"
          __panelId__: "3"
          metric_type: "uptime"
          summary: "Host {{ $labels.host }} was just REBOOTED (Uptime < 2m)"
          description: "VM {{ $labels.host }} ({{ $labels.os }} / {{ $labels.project }}) restarted recently."
        labels:
          severity: warning
          category: availability

      # ------------------------------------------------------------------------
      # 2. High CPU Usage (Linux & Windows)
      # ------------------------------------------------------------------------
      - uid: ent_vm_high_cpu
        title: "VM - High CPU Usage (> __THRESHOLD_CPU__%)"
        condition: C
        data:
          - refId: A
            relativeTimeRange:
              from: 300
              to: 0
            datasourceUid: prometheus-main
            model:
              datasource:
                type: prometheus
                uid: prometheus-main
              editorMode: code
              expr: 'vm:cpu_usage_percent'
              instant: false
              intervalMs: 15000
              maxDataPoints: 100
              refId: A
          - refId: B
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: A
              reducer: last
              refId: B
              type: reduce
          - refId: C
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              conditions:
                - evaluator:
                    params:
                      - __THRESHOLD_CPU__
                    type: gt
                  operator:
                    type: and
                  query:
                    params:
                      - B
                  reducer:
                    params: []
                    type: last
                  type: query
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: B
              refId: C
              type: threshold
        noDataState: OK
        execErrState: Error
        for: __ALERT_FOR_DURATION__
        annotations:
          __dashboardUid__: "enterprise-linux-vm"
          __panelId__: "5"
          metric_type: "cpu"
          summary: "CPU utilization exceeded __THRESHOLD_CPU__%"
          description: "Host {{ $labels.host }} ({{ $labels.os }}) CPU usage exceeded __THRESHOLD_CPU__%."
        labels:
          severity: critical
          category: compute

      # ------------------------------------------------------------------------
      # 3. High RAM Usage (Linux & Windows)
      # ------------------------------------------------------------------------
      - uid: ent_vm_high_ram
        title: "VM - High RAM Usage (> __THRESHOLD_RAM__%)"
        condition: C
        data:
          - refId: A
            relativeTimeRange:
              from: 300
              to: 0
            datasourceUid: prometheus-main
            model:
              datasource:
                type: prometheus
                uid: prometheus-main
              editorMode: code
              expr: 'vm:memory_usage_percent'
              instant: false
              intervalMs: 15000
              maxDataPoints: 100
              refId: A
          - refId: B
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: A
              reducer: last
              refId: B
              type: reduce
          - refId: C
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              conditions:
                - evaluator:
                    params:
                      - __THRESHOLD_RAM__
                    type: gt
                  operator:
                    type: and
                  query:
                    params:
                      - B
                  reducer:
                    params: []
                    type: last
                  type: query
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: B
              refId: C
              type: threshold
        noDataState: OK
        execErrState: Error
        for: __ALERT_FOR_DURATION__
        annotations:
          __dashboardUid__: "enterprise-linux-vm"
          __panelId__: "5"
          metric_type: "ram"
          summary: "Memory utilization exceeded __THRESHOLD_RAM__%"
          description: "Host {{ $labels.host }} ({{ $labels.os }}) RAM usage exceeded __THRESHOLD_RAM__%."
        labels:
          severity: critical
          category: memory

      # ------------------------------------------------------------------------
      # 4. High Disk Space Usage (Linux & Windows)
      # ------------------------------------------------------------------------
      - uid: ent_vm_high_disk
        title: "VM - High Disk Usage (> __THRESHOLD_DISK__%)"
        condition: C
        data:
          - refId: A
            relativeTimeRange:
              from: 300
              to: 0
            datasourceUid: prometheus-main
            model:
              datasource:
                type: prometheus
                uid: prometheus-main
              editorMode: code
              expr: 'vm:disk_usage_percent'
              instant: false
              intervalMs: 15000
              maxDataPoints: 100
              refId: A
          - refId: B
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: A
              reducer: last
              refId: B
              type: reduce
          - refId: C
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              conditions:
                - evaluator:
                    params:
                      - __THRESHOLD_DISK__
                    type: gt
                  operator:
                    type: and
                  query:
                    params:
                      - B
                  reducer:
                    params: []
                    type: last
                  type: query
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: B
              refId: C
              type: threshold
        noDataState: OK
        execErrState: Error
        for: __ALERT_FOR_DURATION__
        annotations:
          __dashboardUid__: "enterprise-linux-vm"
          __panelId__: "9"
          metric_type: "disk"
          summary: "Disk {{ $labels.disk }} usage exceeded __THRESHOLD_DISK__%"
          description: "Host {{ $labels.host }} disk {{ $labels.disk }} usage exceeded __THRESHOLD_DISK__%."
        labels:
          severity: warning
          category: storage

      # ------------------------------------------------------------------------
      # 5. High Network Traffic (Linux & Windows)
      # ------------------------------------------------------------------------
      - uid: ent_vm_high_network
        title: "VM - High Network Traffic (> __THRESHOLD_NETWORK_MBPS__ Mbps)"
        condition: C
        data:
          - refId: A
            relativeTimeRange:
              from: 300
              to: 0
            datasourceUid: prometheus-main
            model:
              datasource:
                type: prometheus
                uid: prometheus-main
              editorMode: code
              expr: 'vm:network_total_bps'
              instant: false
              intervalMs: 15000
              maxDataPoints: 100
              refId: A
          - refId: B
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: A
              reducer: last
              refId: B
              type: reduce
          - refId: C
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              conditions:
                - evaluator:
                    params:
                      - __THRESHOLD_NETWORK_BPS__
                    type: gt
                  operator:
                    type: and
                  query:
                    params:
                      - B
                  reducer:
                    params: []
                    type: last
                  type: query
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: B
              refId: C
              type: threshold
        noDataState: OK
        execErrState: Error
        for: __ALERT_FOR_DURATION__
        annotations:
          __dashboardUid__: "enterprise-linux-vm"
          __panelId__: "6"
          metric_type: "network"
          summary: "Network traffic exceeded __THRESHOLD_NETWORK_MBPS__ Mbps"
          description: "Host {{ $labels.host }} total network throughput exceeded __THRESHOLD_NETWORK_MBPS__ Mbps."
        labels:
          severity: warning
          category: network

      # ------------------------------------------------------------------------
      # 6. High Process Count (Linux & Windows)
      # ------------------------------------------------------------------------
      - uid: ent_vm_high_process
        title: "VM - High Process Count (> __THRESHOLD_PROCESS__)"
        condition: C
        data:
          - refId: A
            relativeTimeRange:
              from: 300
              to: 0
            datasourceUid: prometheus-main
            model:
              datasource:
                type: prometheus
                uid: prometheus-main
              editorMode: code
              expr: 'vm:processes_count'
              instant: false
              intervalMs: 15000
              maxDataPoints: 100
              refId: A
          - refId: B
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: A
              reducer: last
              refId: B
              type: reduce
          - refId: C
            relativeTimeRange:
              from: 0
              to: 0
            datasourceUid: "__expr__"
            model:
              conditions:
                - evaluator:
                    params:
                      - __THRESHOLD_PROCESS__
                    type: gt
                  operator:
                    type: and
                  query:
                    params:
                      - B
                  reducer:
                    params: []
                    type: last
                  type: query
              datasource:
                type: "__expr__"
                uid: "__expr__"
              expression: B
              refId: C
              type: threshold
        noDataState: OK
        execErrState: Error
        for: __ALERT_FOR_DURATION__
        annotations:
          __dashboardUid__: "enterprise-linux-vm"
          __panelId__: "10"
          metric_type: "process"
          summary: "Process count exceeded __THRESHOLD_PROCESS__"
          description: "Host {{ $labels.host }} active process count exceeded __THRESHOLD_PROCESS__."
        labels:
          severity: warning
          category: processes
