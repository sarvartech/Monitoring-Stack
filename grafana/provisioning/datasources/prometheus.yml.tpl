apiVersion: 1

datasources:
  - name: Prometheus
    type: prometheus
    uid: prometheus-main
    access: proxy
    url: __PROMETHEUS_URL__
    isDefault: true
    editable: true
    jsonData:
      httpMethod: POST
      timeInterval: __SCRAPE_INTERVAL__
      prometheusType: Prometheus
