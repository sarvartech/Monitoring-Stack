import asyncio
import html
import json
import logging
import time
from datetime import datetime
from typing import Any, Dict, Optional
from zoneinfo import ZoneInfo
import httpx

from config import settings
from grafana_client import grafana_client
from group_classifier import group_classifier
from telegram_notifier import telegram_notifier

logger = logging.getLogger("AlertPoller")

METRIC_QUERY_MAP = {
    "cpu": "vm:cpu_usage_percent",
    "ram": "vm:memory_usage_percent",
    "disk": "vm:disk_usage_percent",
    "network": "vm:network_total_bps",
    "process": "vm:processes_count",
    "status": "vm:up",
    "uptime": "vm:uptime_seconds",
}

I18N = {
    "uz": {
        "firing": "🚨 <b>MUAMMO / ALARM (FIRING)</b>",
        "resolved": "✅ <b>NORMALLASHDI / TIKLANDI (RESOLVED)</b>",
        "alert": "Alert",
        "project": "Loyiha (Group)",
        "host": "Server (VM)",
        "os": "Tizim (OS)",
        "disk": "Disk",
        "severity": "Daraja",
        "value": "Joriy qiymat",
        "duration": "Davomiyligi",
        "summary": "Qisqacha",
        "details": "Tafsilot",
        "resolved_summary": "Ko'rsatkich me'yorga qaytdi (Normallashdi).",
        "time": "Vaqt",
        "open_dash": "Grafana Dashboardga o'tish",
        "down_val": "0 (Aloqa yo'q / DOWN)",
        "up_val": "1 (Ishlamoqda / UP)",
        "proc_unit": "ta",
    },
    "en": {
        "firing": "🚨 <b>PROBLEM / ALARM (FIRING)</b>",
        "resolved": "✅ <b>RECOVERED / NORMALIZED (RESOLVED)</b>",
        "alert": "Alert",
        "project": "Project / Group",
        "host": "Host (VM)",
        "os": "OS",
        "disk": "Disk",
        "severity": "Severity",
        "value": "Current Value",
        "duration": "Duration",
        "summary": "Summary",
        "details": "Details",
        "resolved_summary": "Metric returned to normal range.",
        "time": "Time",
        "open_dash": "Open Grafana Dashboard",
        "down_val": "0 (Unreachable / DOWN)",
        "up_val": "1 (Online / UP)",
        "proc_unit": "processes",
    },
    "ru": {
        "firing": "🚨 <b>ПРОБЛЕМА / ТРЕВОГА (FIRING)</b>",
        "resolved": "✅ <b>НОРМАЛИЗОВАНО / ВОССТАНОВЛЕНО (RESOLVED)</b>",
        "alert": "Алерт",
        "project": "Проект / Группа",
        "host": "Сервер (VM)",
        "os": "ОС",
        "disk": "Диск",
        "severity": "Уровень",
        "value": "Текущее значение",
        "duration": "Длительность",
        "summary": "Сводка",
        "details": "Подробности",
        "resolved_summary": "Показатель вернулся в норму.",
        "time": "Время",
        "open_dash": "Открыть Grafana Dashboard",
        "down_val": "0 (Недоступен / DOWN)",
        "up_val": "1 (Работает / UP)",
        "proc_unit": "шт.",
    },
}


class AlertPoller:
    """
    Real-time Grafana Rule State Poller (5s default interval).
    Polls `/api/prometheus/grafana/api/v1/rules` directly so both FIRING and
    RESOLVED (normalized) transitions are detected within seconds (without waiting
    for Alertmanager's 3-5 minute endsAt expiry).
    """

    def __init__(self) -> None:
        self.base_url = settings.GRAFANA_INTERNAL_URL.rstrip("/")
        self.prom_url = settings.PROMETHEUS_URL.rstrip("/")
        self.api_token = settings.GRAFANA_API_TOKEN
        self.running = False
        # key: "{rule_uid}|{host}|{disk}", value: {"state", "started_at", "last_notified", "alert"}
        self.known_alerts: Dict[str, Dict[str, Any]] = {}
        self.repeat_interval = settings.ALERT_REPEAT_INTERVAL_SECONDS
        self._dedup_lock = asyncio.Lock()

    def _get_headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    def _lang(self) -> Dict[str, str]:
        return I18N.get(settings.ALERT_LANGUAGE.lower(), I18N["uz"])

    def _now_formatted(self) -> str:
        try:
            tz = ZoneInfo(settings.DISPLAY_TIMEZONE)
            return datetime.now(tz).strftime("%Y-%m-%d %H:%M:%S %Z")
        except Exception:
            return time.strftime("%Y-%m-%d %H:%M:%S")

    def _format_duration(self, seconds: Optional[float]) -> str:
        if seconds is None or seconds < 0:
            return ""
        total = int(round(seconds))
        hours, rem = divmod(total, 3600)
        mins, secs = divmod(rem, 60)
        lang = settings.ALERT_LANGUAGE.lower()
        if lang == "uz":
            parts = []
            if hours:
                parts.append(f"{hours} soat")
            if mins:
                parts.append(f"{mins} daqiqa")
            if secs or not parts:
                parts.append(f"{secs} soniya")
            return " ".join(parts)
        if lang == "ru":
            parts = []
            if hours:
                parts.append(f"{hours} ч")
            if mins:
                parts.append(f"{mins} мин")
            if secs or not parts:
                parts.append(f"{secs} сек")
            return " ".join(parts)
        parts = []
        if hours:
            parts.append(f"{hours}h")
        if mins:
            parts.append(f"{mins}m")
        if secs or not parts:
            parts.append(f"{secs}s")
        return " ".join(parts)

    def _detect_metric_type(self, alert: dict) -> str:
        annotations = alert.get("annotations", {})
        labels = alert.get("labels", {})
        mtype = (annotations.get("metric_type") or labels.get("metric") or "").lower()
        if mtype in METRIC_QUERY_MAP:
            return mtype
        name = (labels.get("alertname") or "").lower()
        if "reboot" in name or "uptime" in name:
            return "uptime"
        if any(k in name for k in ("down", "ping", "status", "unreachable")):
            return "status"
        if "cpu" in name:
            return "cpu"
        if "ram" in name or "memory" in name:
            return "ram"
        if "disk" in name or "space" in name:
            return "disk"
        if any(k in name for k in ("network", "traffic", "net")):
            return "network"
        if "process" in name:
            return "process"
        return ""

    async def _fetch_live_prometheus_value(self, alert: dict, host: str) -> Optional[float]:
        """Query Prometheus for the exact current real-time metric value for FIRING & RESOLVED."""
        if not host or host == "Unknown Host":
            return None
        labels = alert.get("labels", {})
        metric_name = labels.get("__name__")
        if not metric_name:
            mtype = self._detect_metric_type(alert)
            metric_name = METRIC_QUERY_MAP.get(mtype)
        if not metric_name:
            return None

        disk = labels.get("disk") or labels.get("mountpoint") or labels.get("volume") or ""
        safe_host = host.replace('"', "")
        if disk and metric_name == "vm:disk_usage_percent":
            safe_disk = str(disk).replace('"', "")
            query = f'{metric_name}{{host="{safe_host}", disk="{safe_disk}"}}'
        else:
            query = f'{metric_name}{{host="{safe_host}"}}'

        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(f"{self.prom_url}/api/v1/query", params={"query": query})
                if r.status_code == 200:
                    res = r.json().get("data", {}).get("result", [])
                    if res:
                        return float(res[0]["value"][1])
        except Exception as exc:
            logger.debug(f"Live Prometheus value lookup failed for '{query}': {exc}")
        return None

    def _extract_numeric_value(self, alert: dict) -> Optional[float]:
        raw_vals = alert.get("annotations", {}).get("__values__")
        if raw_vals:
            try:
                parsed = json.loads(raw_vals) if isinstance(raw_vals, str) else raw_vals
                for key in ("B", "A", "C"):
                    val = parsed.get(key)
                    if isinstance(val, (int, float)):
                        return float(val)
            except Exception:
                pass
        values = alert.get("values")
        if isinstance(values, dict):
            for key in ("B", "A", "load", "value"):
                val = values.get(key)
                if isinstance(val, (int, float)):
                    return float(val)
            for val in values.values():
                if isinstance(val, (int, float)):
                    return float(val)
        return None

    def _format_value(self, alert: dict, raw_val: Optional[float], state: str = "active") -> str:
        if raw_val is None:
            return ""
        t = self._lang()
        mtype = self._detect_metric_type(alert)

        if mtype in ("cpu", "ram", "disk"):
            return f"{raw_val:.1f}%"
        if mtype == "network":
            mbps = raw_val / 1_000_000.0
            mbs = raw_val / 8.0 / 1_000_000.0
            if mbps >= 1000:
                return f"{mbps / 1000:.2f} Gbps ({mbs / 1000:.2f} GB/s)"
            if mbps >= 1:
                return f"{mbps:.2f} Mbps ({mbs:.2f} MB/s)"
            return f"{raw_val / 1000:.1f} Kbps"
        if mtype == "process":
            return f"{int(round(raw_val))} {t['proc_unit']}"
        if mtype == "uptime":
            return f"{int(round(raw_val))}s" + (" (Rebooted)" if state == "active" else " (Stable)")
        if mtype == "status":
            return t["down_val"] if raw_val < 1 else t["up_val"]
        return f"{raw_val:.2f}"

    def get_panel_id(self, alert: dict) -> int:
        annotations = alert.get("annotations", {})
        if "__panelId__" in annotations:
            try:
                return int(annotations["__panelId__"])
            except (ValueError, TypeError):
                pass
        mtype = self._detect_metric_type(alert)
        if mtype == "status":
            return settings.PANEL_ID_STATUS
        if mtype == "uptime":
            return 3
        if mtype in ("cpu", "ram"):
            return settings.PANEL_ID_PERFORMANCE
        if mtype == "disk":
            return settings.PANEL_ID_DISK
        if mtype == "network":
            return settings.PANEL_ID_NETWORK
        if mtype == "process":
            return settings.PANEL_ID_PROCESS
        return settings.PANEL_ID_PERFORMANCE

    def format_alert_message(
        self,
        alert: dict,
        state: str,
        host: str,
        os_type: str,
        project: str,
        live_value: Optional[float] = None,
        duration_sec: Optional[float] = None,
    ) -> str:
        t = self._lang()
        labels = alert.get("labels", {})
        annotations = alert.get("annotations", {})

        alert_name = html.escape(str(labels.get("alertname", "VM Alert")))
        severity = str(labels.get("severity", "WARNING")).upper()
        disk_label = labels.get("disk") or labels.get("mountpoint") or labels.get("volume") or ""
        company = html.escape(settings.COMPANY_NAME)

        if state == "active":
            header = t["firing"]
            sev_icon = "🔥" if severity == "CRITICAL" else "⚠️"
        else:
            header = t["resolved"]
            sev_icon = "🟢"

        os_badge = "🪟 Windows" if os_type == "windows" else "🐧 Linux"
        numeric_val = live_value if live_value is not None else self._extract_numeric_value(alert)
        val_str = self._format_value(alert, numeric_val, state=state)

        summary = html.escape(str(annotations.get("summary", "")).strip())
        description = html.escape(str(annotations.get("description", "")).strip())

        lines = [
            header,
            f"<i>{company}</i>",
            "",
            f"<b>{t['alert']}:</b> {alert_name}",
            f"<b>{t['project']}:</b> 🏷️ <code>{html.escape(project)}</code>",
            f"<b>{t['host']}:</b> <code>{html.escape(host)}</code>",
            f"<b>{t['os']}:</b> {os_badge}",
        ]
        if disk_label:
            lines.append(f"<b>{t['disk']}:</b> 💾 <code>{html.escape(str(disk_label))}</code>")
        lines.append(f"<b>{t['severity']}:</b> {sev_icon} {html.escape(severity)}")
        if val_str:
            lines.append(f"<b>{t['value']}:</b> <code>{html.escape(val_str)}</code>")
        if state == "resolved":
            dur_str = self._format_duration(duration_sec)
            if dur_str:
                lines.append(f"<b>{t['duration']}:</b> ⏱️ <code>{html.escape(dur_str)}</code>")
            lines.append(f"<b>{t['summary']}:</b> {t['resolved_summary']}")
        else:
            if summary:
                lines.append(f"<b>{t['summary']}:</b> {summary}")
            if description and description != summary:
                lines.append(f"<b>{t['details']}:</b> {description}")
        lines.append(f"<b>{t['time']}:</b> {self._now_formatted()}")

        dash_url = grafana_client.build_public_dashboard_url(host=host, os_type=os_type, project=project)
        lines.append("")
        lines.append(f"📊 <a href='{dash_url}'>{t['open_dash']}</a>")
        return "\n".join(lines)

    async def dispatch_alert(
        self,
        alert: dict,
        state: str,
        include_screenshot: bool = True,
        duration_sec: Optional[float] = None,
    ) -> bool:
        labels = alert.get("labels", {})
        host = (
            labels.get("host")
            or labels.get("hostname")
            or (labels.get("instance", "").split(":")[0] if labels.get("instance") else "")
            or "Unknown Host"
        )
        meta = await grafana_client.get_host_meta(
            host=host,
            label_os=labels.get("os"),
            label_project=labels.get("project"),
        )
        os_type = meta["os"]
        project = group_classifier.classify(host, meta["project"])
        panel_id = self.get_panel_id(alert)

        # Fetch live real-time metric value from Prometheus (unless synthetic test already supplied values)
        live_val = self._extract_numeric_value(alert)
        if live_val is None or state == "resolved":
            prom_val = await self._fetch_live_prometheus_value(alert, host)
            if prom_val is not None:
                live_val = prom_val

        image_bytes = None
        if include_screenshot and host != "Unknown Host":
            try:
                image_bytes = await grafana_client.render_panel_image(
                    panel_id=panel_id,
                    host=host,
                    os_type=os_type,
                )
            except Exception as exc:
                logger.error(f"Panel screenshot error for '{host}': {exc}")

        caption = self.format_alert_message(
            alert=alert,
            state=state,
            host=host,
            os_type=os_type,
            project=project,
            live_value=live_val,
            duration_sec=duration_sec,
        )
        chat_override = alert.get("annotations", {}).get("telegram_chat_id", "")
        return await telegram_notifier.send_alert(
            caption=caption,
            image_bytes=image_bytes,
            chat_id_override=chat_override or None,
        )

    async def handle_webhook_alert(self, alert: dict, overall_status: str) -> None:
        status_raw = str(alert.get("status", overall_status)).lower()
        state = "active" if status_raw in ("firing", "active") else "resolved"
        fp = alert.get("fingerprint") or (
            f"{alert.get('labels', {}).get('alertname')}:{alert.get('labels', {}).get('host')}"
        )
        now = time.time()
        dur = None

        async with self._dedup_lock:
            existing = self.known_alerts.get(fp)
            if existing and existing["state"] == state and (now - existing["last_notified"]) < 60:
                logger.info(f"Skipping duplicate webhook alert '{fp}' ({state})")
                return
            if state == "resolved" and existing:
                dur = now - existing.get("started_at", now)
            self.known_alerts[fp] = {
                "state": state,
                "started_at": now if state == "active" else existing.get("started_at", now) if existing else now,
                "last_notified": now,
                "alert": alert,
            }

        await self.dispatch_alert(alert, state=state, include_screenshot=True, duration_sec=dur)

    async def poll_once(self) -> None:
        """
        Polls Grafana's real-time Rules API (`/api/prometheus/grafana/api/v1/rules`).
        Immediately detects both FIRING (`Alerting`) and RESOLVED (`Normal` / disappeared)
        transitions within 1 evaluation cycle (~10s)!
        """
        url = f"{self.base_url}/api/prometheus/grafana/api/v1/rules"
        try:
            async with httpx.AsyncClient(timeout=15.0) as client:
                resp = await client.get(url, headers=self._get_headers())
                if resp.status_code != 200:
                    logger.error(f"Grafana Rules API returned HTTP {resp.status_code}: {resp.text[:200]}")
                    return
                payload = resp.json()
        except Exception as exc:
            logger.error(f"Error polling Grafana rules: {exc}")
            return

        current_firing: Dict[str, dict] = {}
        for group in payload.get("data", {}).get("groups", []):
            for rule in group.get("rules", []):
                if rule.get("isPaused"):
                    continue
                rule_uid = rule.get("uid") or rule.get("name", "rule")
                rule_annotations = rule.get("annotations") or {}
                for inst in rule.get("alerts", []):
                    inst_state = str(inst.get("state", "")).lower()
                    if inst_state != "alerting":
                        continue
                    labels = dict(inst.get("labels") or {})
                    if "alertname" not in labels:
                        labels["alertname"] = rule.get("name", "VM Alert")
                    annotations = dict(rule_annotations)
                    annotations.update(inst.get("annotations") or {})
                    host = labels.get("host") or labels.get("instance", "").split(":")[0] or "unknown"
                    disk = labels.get("disk") or labels.get("mountpoint") or labels.get("volume") or ""
                    key = f"{rule_uid}|{host}|{disk}"
                    current_firing[key] = {
                        "fingerprint": key,
                        "labels": labels,
                        "annotations": annotations,
                        "status": {"state": "active"},
                    }

        now = time.time()
        to_notify_active = []
        to_notify_resolved = []

        async with self._dedup_lock:
            for key, alert_obj in current_firing.items():
                existing = self.known_alerts.get(key)
                if not existing or existing["state"] != "active":
                    self.known_alerts[key] = {
                        "state": "active",
                        "started_at": now,
                        "last_notified": now,
                        "alert": alert_obj,
                    }
                    to_notify_active.append(alert_obj)
                elif (now - existing["last_notified"]) >= self.repeat_interval:
                    existing["last_notified"] = now
                    existing["alert"] = alert_obj
                    to_notify_active.append(alert_obj)

            for key, info in list(self.known_alerts.items()):
                if key not in current_firing and info["state"] == "active":
                    dur = now - info.get("started_at", now)
                    info["state"] = "resolved"
                    info["last_notified"] = now
                    to_notify_resolved.append((info["alert"], dur))

        for a in to_notify_active:
            logger.info(
                f"Dispatching FIRING alert: {a.get('labels', {}).get('alertname')} "
                f"host={a.get('labels', {}).get('host')}"
            )
            await self.dispatch_alert(a, state="active", include_screenshot=True)
            await asyncio.sleep(1.0)

        for a, dur in to_notify_resolved:
            logger.info(
                f"Dispatching RESOLVED (Normalized) alert: {a.get('labels', {}).get('alertname')} "
                f"host={a.get('labels', {}).get('host')} duration={int(dur)}s"
            )
            await self.dispatch_alert(a, state="resolved", include_screenshot=True, duration_sec=dur)
            await asyncio.sleep(1.0)

    async def run_loop(self) -> None:
        self.running = True
        logger.info(
            f"Starting Real-Time Alert Poller loop (interval={settings.ALERT_POLL_INTERVAL_SECONDS}s, "
            f"mode={settings.ALERT_INGEST_MODE})..."
        )
        await grafana_client.refresh_host_metadata()
        while self.running:
            try:
                await self.poll_once()
            except Exception as exc:
                logger.error(f"Unexpected error in Alert Poller loop: {exc}", exc_info=True)
            await asyncio.sleep(settings.ALERT_POLL_INTERVAL_SECONDS)


alert_poller = AlertPoller()
