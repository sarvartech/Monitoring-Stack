import logging
import os
import re
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional
import httpx
from fastapi import APIRouter, HTTPException
from pydantic import BaseModel, Field

from config import ENV_FILE_PATH, settings
from alert_poller import alert_poller
from telegram_notifier import telegram_notifier

logger = logging.getLogger("AlertBuilder")
router = APIRouter(prefix="/api/builder", tags=["Custom Alert Builder"])

SAFE_VAL_RE = re.compile(r"[^A-Za-z0-9._:/ -]")

METRIC_CATALOG: Dict[str, Dict[str, Any]] = {
    "cpu": {
        "name": "CPU Utilization",
        "expr_base": "vm:cpu_usage_percent",
        "unit": "%",
        "panel_id": 5,
        "default_op": "gt",
        "default_threshold": 90,
        "scale": 1.0,
    },
    "ram": {
        "name": "RAM / Memory Utilization",
        "expr_base": "vm:memory_usage_percent",
        "unit": "%",
        "panel_id": 5,
        "default_op": "gt",
        "default_threshold": 85,
        "scale": 1.0,
    },
    "disk": {
        "name": "Disk Space Usage",
        "expr_base": "vm:disk_usage_percent",
        "unit": "%",
        "panel_id": 9,
        "default_op": "gt",
        "default_threshold": 85,
        "scale": 1.0,
    },
    "network": {
        "name": "Network Traffic (In + Out)",
        "expr_base": "vm:network_total_bps",
        "unit": "Mbps",
        "panel_id": 6,
        "default_op": "gt",
        "default_threshold": 500,
        "scale": 1_000_000.0,  # Mbps -> bits/sec
    },
    "process": {
        "name": "Process Count",
        "expr_base": "vm:processes_count",
        "unit": "ta",
        "panel_id": 10,
        "default_op": "gt",
        "default_threshold": 1000,
        "scale": 1.0,
    },
    "status": {
        "name": "Host Status (UP / DOWN)",
        "expr_base": "vm:up",
        "unit": "status",
        "panel_id": 2,
        "default_op": "lt",
        "default_threshold": 1,
        "scale": 1.0,
    },
    "uptime": {
        "name": "Host Reboot (Uptime < sec)",
        "expr_base": "vm:uptime_seconds",
        "unit": "s",
        "panel_id": 3,
        "default_op": "lt",
        "default_threshold": 120,
        "scale": 1.0,
    },
}


class CustomAlertRulePayload(BaseModel):
    title: str = Field(..., min_length=2, max_length=140)
    scope_type: str = Field("all", description="all | project | host")
    scope_value: str = Field("", description="Project name or hostname")
    os_filter: str = Field("all", description="all | linux | windows")
    metric: str = Field("cpu", description="cpu | ram | disk | network | process | status")
    operator: str = Field("gt", description="gt | lt")
    threshold: float = Field(90.0)
    for_duration: str = Field("1m", description="e.g. 30s, 1m, 2m, 5m, 10m")
    severity: str = Field("critical", description="critical | warning | info")
    summary: str = Field("", max_length=300)
    description: str = Field("", max_length=600)
    telegram_chat_id: str = Field("", max_length=64, description="Optional override chat ID")


class GroupCreatePayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)


class GroupRenamePayload(BaseModel):
    old_name: str = Field(..., min_length=1, max_length=64)
    new_name: str = Field(..., min_length=1, max_length=64)


class GroupDeletePayload(BaseModel):
    name: str = Field(..., min_length=1, max_length=64)
    move_to: str = Field("GENERAL", max_length=64)


class TargetMovePayload(BaseModel):
    host: str = Field(..., min_length=1, max_length=128)
    os: str = Field("all", max_length=16)
    target_group: str = Field(..., min_length=1, max_length=64)
    env: str = Field("", max_length=32)


class BulkMovePayload(BaseModel):
    hosts: List[str] = Field(..., min_length=1)
    target_group: str = Field(..., min_length=1, max_length=64)


class BotSettingsUpdatePayload(BaseModel):
    bot_token: Optional[str] = Field(None, description="Leave empty to keep existing token")
    chat_id: str = Field("", max_length=64)
    thread_id: str = Field("", max_length=32)
    company_name: Optional[str] = Field(None, max_length=120)
    alert_language: Optional[str] = Field(None, max_length=8)
    display_timezone: Optional[str] = Field(None, max_length=64)


class BotTokenOnlyPayload(BaseModel):
    bot_token: Optional[str] = None
    chat_id: Optional[str] = None
    thread_id: Optional[str] = None


def _mask_token(tok: str) -> str:
    t = (tok or "").strip()
    if not t:
        return ""
    if len(t) <= 12:
        return "*" * len(t)
    return f"{t[:10]}...{t[-4:]}"


def _persist_env_updates(updates: Dict[str, str]) -> None:
    """Atomically persist updated settings into .env so changes survive restarts."""
    env_path = Path(ENV_FILE_PATH)
    content = env_path.read_text(encoding="utf-8") if env_path.is_file() else ""
    for k, v in updates.items():
        safe_v = str(v).replace("\n", "").replace("\r", "").replace('"', '\\"')
        line = f'{k}="{safe_v}"'
        if re.search(rf"^{k}=.*$", content, flags=re.MULTILINE):
            content = re.sub(rf"^{k}=.*$", lambda _m: line, content, flags=re.MULTILINE)
        else:
            if content and not content.endswith("\n"):
                content += "\n"
            content += line + "\n"

    env_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(prefix=".env.tmp.", dir=str(env_path.parent))
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(content)
        os.chmod(tmp_name, 0o640)
        os.replace(tmp_name, str(env_path))
    except Exception:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        raise


def _enroll_headers() -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if settings.AGENT_JOIN_TOKEN:
        headers["Authorization"] = f"Bearer {settings.AGENT_JOIN_TOKEN}"
    return headers


def _grafana_headers(disable_provenance: bool = False) -> Dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if settings.GRAFANA_API_TOKEN:
        headers["Authorization"] = f"Bearer {settings.GRAFANA_API_TOKEN}"
    if disable_provenance:
        headers["X-Disable-Provenance"] = "true"
    return headers


def _sanitize_selector(val: str) -> str:
    return SAFE_VAL_RE.sub("", (val or "").strip())


def _build_promql(payload: CustomAlertRulePayload) -> str:
    meta = METRIC_CATALOG.get(payload.metric)
    if not meta:
        raise HTTPException(status_code=400, detail=f"Unsupported metric: {payload.metric}")

    filters: List[str] = []
    if payload.os_filter in ("linux", "windows"):
        filters.append(f'os="{payload.os_filter}"')
    if payload.scope_type == "project" and payload.scope_value.strip():
        filters.append(f'project="{_sanitize_selector(payload.scope_value)}"')
    elif payload.scope_type == "host" and payload.scope_value.strip():
        filters.append(f'host="{_sanitize_selector(payload.scope_value)}"')

    if filters:
        return f"{meta['expr_base']}{{{', '.join(filters)}}}"
    return meta["expr_base"]


async def _ensure_folder_uid(client: httpx.AsyncClient) -> str:
    base = settings.GRAFANA_INTERNAL_URL.rstrip("/")
    try:
        r = await client.get(f"{base}/api/folders", headers=_grafana_headers())
        if r.status_code == 200:
            for f in r.json():
                if f.get("uid") == "enterprise-monitoring" or f.get("title") == "Enterprise Monitoring":
                    return f["uid"]
    except Exception as exc:
        logger.warning(f"Folder lookup warning: {exc}")

    # Create folder if not present
    r_create = await client.post(
        f"{base}/api/folders",
        headers=_grafana_headers(),
        json={"uid": "enterprise-monitoring", "title": "Enterprise Monitoring"},
    )
    if r_create.status_code in (200, 201):
        return r_create.json().get("uid", "enterprise-monitoring")
    return "enterprise-monitoring"


def _build_grafana_rule_json(payload: CustomAlertRulePayload, folder_uid: str) -> Dict[str, Any]:
    meta = METRIC_CATALOG[payload.metric]
    expr = _build_promql(payload)
    eval_param = float(payload.threshold) * float(meta["scale"])
    if payload.metric == "process":
        eval_param = int(round(eval_param))

    dash_uid = (
        settings.GRAFANA_WINDOWS_DASHBOARD_UID
        if payload.os_filter == "windows"
        else settings.GRAFANA_LINUX_DASHBOARD_UID
    )

    op_symbol = ">" if payload.operator == "gt" else "<"
    unit_suffix = f" {meta['unit']}" if meta["unit"] not in ("%", "status") else ("%" if meta["unit"] == "%" else "")
    default_summary = (
        f"Host {{{{ $labels.host }}}} {meta['name']} {op_symbol} {payload.threshold:g}{unit_suffix}"
        if payload.metric != "status"
        else "Host {{ $labels.host }} is DOWN or unreachable"
    )
    summary = payload.summary.strip() or default_summary
    description = payload.description.strip() or summary

    annotations: Dict[str, str] = {
        "__dashboardUid__": dash_uid,
        "__panelId__": str(meta["panel_id"]),
        "metric_type": payload.metric,
        "summary": summary,
        "description": description,
        "builder_scope_type": payload.scope_type,
        "builder_scope_value": payload.scope_value,
        "builder_os_filter": payload.os_filter,
        "builder_threshold_display": str(payload.threshold),
        "builder_operator": payload.operator,
    }
    if payload.telegram_chat_id.strip():
        annotations["telegram_chat_id"] = payload.telegram_chat_id.strip()

    return {
        "orgID": 1,
        "folderUID": folder_uid,
        "ruleGroup": "Custom-VM-Alerts",
        "title": payload.title.strip(),
        "condition": "C",
        "data": [
            {
                "refId": "A",
                "relativeTimeRange": {"from": 300, "to": 0},
                "datasourceUid": "prometheus-main",
                "model": {
                    "datasource": {"type": "prometheus", "uid": "prometheus-main"},
                    "editorMode": "code",
                    "expr": expr,
                    "instant": False,
                    "intervalMs": 15000,
                    "maxDataPoints": 100,
                    "refId": "A",
                },
            },
            {
                "refId": "B",
                "relativeTimeRange": {"from": 0, "to": 0},
                "datasourceUid": "__expr__",
                "model": {
                    "datasource": {"type": "__expr__", "uid": "__expr__"},
                    "expression": "A",
                    "reducer": "last",
                    "refId": "B",
                    "type": "reduce",
                },
            },
            {
                "refId": "C",
                "relativeTimeRange": {"from": 0, "to": 0},
                "datasourceUid": "__expr__",
                "model": {
                    "conditions": [
                        {
                            "evaluator": {
                                "params": [eval_param],
                                "type": "lt" if payload.operator == "lt" else "gt",
                            },
                            "operator": {"type": "and"},
                            "query": {"params": ["B"]},
                            "reducer": {"params": [], "type": "last"},
                            "type": "query",
                        }
                    ],
                    "datasource": {"type": "__expr__", "uid": "__expr__"},
                    "expression": "B",
                    "refId": "C",
                    "type": "threshold",
                },
            },
        ],
        "noDataState": "Alerting" if payload.metric == "status" else "OK",
        "execErrState": "Alerting" if payload.metric == "status" else "Error",
        "for": payload.for_duration.strip() or "1m",
        "annotations": annotations,
        "labels": {
            "severity": payload.severity.lower(),
            "managed_by": "custom-alert-builder",
            "metric": payload.metric,
        },
    }


@router.get("/inventory")
async def get_live_inventory():
    """Fetch all live VMs, groups/projects, and instant CPU/RAM/Disk stats from Prometheus."""
    prom = settings.PROMETHEUS_URL.rstrip("/")
    queries = {
        "up": "vm:up",
        "cpu": "vm:cpu_usage_percent",
        "ram": "vm:memory_usage_percent",
        "disk": "vm:disk_max_usage_percent",
    }
    raw: Dict[str, list] = {}
    async with httpx.AsyncClient(timeout=10.0) as client:
        for key, q in queries.items():
            try:
                r = await client.get(f"{prom}/api/v1/query", params={"query": q})
                if r.status_code == 200:
                    raw[key] = r.json().get("data", {}).get("result", [])
                else:
                    raw[key] = []
            except Exception as exc:
                logger.warning(f"Prometheus inventory query '{q}' failed: {exc}")
                raw[key] = []

    hosts_map: Dict[str, Dict[str, Any]] = {}
    for item in raw.get("up", []):
        m = item.get("metric", {})
        h = m.get("host") or m.get("instance", "").split(":")[0]
        if not h:
            continue
        hosts_map[h] = {
            "host": h,
            "instance": m.get("instance", ""),
            "os": (m.get("os") or "linux").lower(),
            "project": m.get("project") or "GENERAL",
            "env": m.get("env") or "prod",
            "up": float(item["value"][1]) >= 1.0,
            "cpu": None,
            "ram": None,
            "disk": None,
        }

    for key in ("cpu", "ram", "disk"):
        for item in raw.get(key, []):
            h = item.get("metric", {}).get("host")
            if h in hosts_map:
                try:
                    hosts_map[h][key] = round(float(item["value"][1]), 1)
                except Exception:
                    pass

    # Also fetch authoritative group registry & targets from Prometheus Enrollment API (:9095)
    reg_groups: List[str] = []
    reg_targets: List[Dict[str, Any]] = []
    enroll_connected = False
    if settings.AGENT_JOIN_TOKEN:
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                rg = await client.get(f"{settings.enroll_api_url}/api/groups", headers=_enroll_headers())
                if rg.status_code == 200:
                    gdata = rg.json()
                    reg_groups = gdata.get("groups", [])
                    reg_targets = gdata.get("targets", [])
                    enroll_connected = True
        except Exception as exc:
            logger.warning(f"Prometheus enroll API ({settings.enroll_api_url}) unreachable: {exc}")

    # Merge authoritative Prometheus target file entries (so newly moved VMs reflect immediately!)
    for t in reg_targets:
        h = t.get("host")
        if not h:
            continue
        if h in hosts_map:
            hosts_map[h]["project"] = t.get("project") or hosts_map[h]["project"]
            hosts_map[h]["env"] = t.get("env") or hosts_map[h]["env"]
            hosts_map[h]["os"] = t.get("os") or hosts_map[h]["os"]
            hosts_map[h]["target"] = t.get("target") or hosts_map[h]["instance"]
        else:
            hosts_map[h] = {
                "host": h,
                "instance": t.get("target", ""),
                "target": t.get("target", ""),
                "os": (t.get("os") or "linux").lower(),
                "project": t.get("project") or "GENERAL",
                "env": t.get("env") or "prod",
                "up": False,
                "cpu": None,
                "ram": None,
                "disk": None,
            }

    hosts = sorted(hosts_map.values(), key=lambda x: (x["project"], x["host"]))
    projects = sorted({h["project"] for h in hosts if h["project"]} | set(reg_groups))
    return {
        "company": settings.COMPANY_NAME,
        "grafana_public_url": settings.GRAFANA_PUBLIC_URL.rstrip("/"),
        "default_chat_id": settings.TELEGRAM_CHAT_ID,
        "enroll_connected": enroll_connected,
        "hosts": hosts,
        "projects": projects,
    }


@router.get("/tree")
async def get_vm_groups_tree():
    """Returns hierarchical Group -> VMs tree merged with live Prometheus metrics & Grafana alert rules."""
    inv = await get_live_inventory()
    rules_data = {"rules": []}
    try:
        rules_data = await list_rules()
    except Exception:
        pass

    tree_groups = []
    for grp in inv["projects"]:
        grp_hosts = [h for h in inv["hosts"] if h["project"] == grp]
        # Find alert rules that explicitly target this group OR apply globally to all VMs
        direct_rules = [
            {"uid": r["uid"], "title": r["title"], "severity": r["severity"], "firing": r["firing"]}
            for r in rules_data.get("rules", [])
            if (r.get("scope_type") == "project" and r.get("scope_value") == grp)
            or f'project="{grp}"' in (r.get("expr") or "")
        ]
        tree_groups.append({
            "name": grp,
            "vm_count": len(grp_hosts),
            "up_count": sum(1 for h in grp_hosts if h["up"]),
            "vms": grp_hosts,
            "group_rules": direct_rules,
        })

    return {
        "company": inv["company"],
        "enroll_connected": inv["enroll_connected"],
        "total_groups": len(tree_groups),
        "total_vms": len(inv["hosts"]),
        "groups": tree_groups,
    }


async def _proxy_enroll_post(path: str, payload: dict) -> dict:
    if not settings.AGENT_JOIN_TOKEN:
        raise HTTPException(
            status_code=503,
            detail="AGENT_JOIN_TOKEN is not configured in alert-service .env (cannot contact Prometheus enrollment API)",
        )
    async with httpx.AsyncClient(timeout=12.0) as client:
        r = await client.post(
            f"{settings.enroll_api_url}{path}",
            headers=_enroll_headers(),
            json=payload,
        )
        if r.status_code != 200:
            try:
                detail = r.json().get("error", r.text)
            except Exception:
                detail = r.text
            raise HTTPException(status_code=r.status_code, detail=detail)
        return r.json()


@router.post("/groups")
async def api_create_group(payload: GroupCreatePayload):
    return await _proxy_enroll_post("/api/groups", payload.model_dump())


@router.post("/groups/rename")
async def api_rename_group(payload: GroupRenamePayload):
    return await _proxy_enroll_post("/api/groups/rename", payload.model_dump())


@router.post("/groups/delete")
async def api_delete_group(payload: GroupDeletePayload):
    return await _proxy_enroll_post("/api/groups/delete", payload.model_dump())


@router.post("/targets/move")
async def api_move_target(payload: TargetMovePayload):
    res = await _proxy_enroll_post("/api/targets/move", payload.model_dump())
    return res


@router.post("/targets/bulk-move")
async def api_bulk_move_targets(payload: BulkMovePayload):
    return await _proxy_enroll_post("/api/targets/bulk-move", payload.model_dump())


@router.get("/join-commands")
async def api_join_commands(project: str = "GENERAL", env: str = "prod", host: str = ""):
    if not settings.AGENT_JOIN_TOKEN:
        raise HTTPException(status_code=503, detail="AGENT_JOIN_TOKEN not configured")
    async with httpx.AsyncClient(timeout=10.0) as client:
        r = await client.get(
            f"{settings.enroll_api_url}/api/join-commands",
            headers=_enroll_headers(),
            params={"project": project, "env": env, "host": host},
        )
        if r.status_code != 200:
            raise HTTPException(status_code=r.status_code, detail=r.text)
        return r.json()


@router.get("/rules")
async def list_rules():
    """List all Grafana alert rules (marking which are editable custom rules vs built-in)."""
    base = settings.GRAFANA_INTERNAL_URL.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.get(f"{base}/api/v1/provisioning/alert-rules", headers=_grafana_headers())
        if r.status_code != 200:
            raise HTTPException(status_code=r.status_code, detail=f"Grafana error: {r.text[:250]}")
        rules_raw = r.json()

        # Also fetch active alert states from Alertmanager API
        firing_titles = set()
        try:
            r_act = await client.get(
                f"{base}/api/alertmanager/grafana/api/v2/alerts", headers=_grafana_headers()
            )
            if r_act.status_code == 200:
                for a in r_act.json():
                    if a.get("status", {}).get("state") == "active":
                        firing_titles.add(a.get("labels", {}).get("alertname"))
        except Exception:
            pass

    formatted = []
    for rule in rules_raw:
        ann = rule.get("annotations", {})
        lbl = rule.get("labels", {})
        expr = ""
        threshold = None
        op = "gt"
        for d in rule.get("data", []):
            if d.get("refId") == "A":
                expr = d.get("model", {}).get("expr", "")
            elif d.get("refId") == "C":
                conds = d.get("model", {}).get("conditions", [])
                if conds:
                    ev = conds[0].get("evaluator", {})
                    op = ev.get("type", "gt")
                    params = ev.get("params", [])
                    if params:
                        threshold = params[0]

        metric = ann.get("metric_type") or lbl.get("metric") or "cpu"
        display_threshold = ann.get("builder_threshold_display")
        if display_threshold is None and threshold is not None:
            if metric == "network" and float(threshold) >= 10000:
                display_threshold = str(round(float(threshold) / 1_000_000.0, 2)).rstrip("0").rstrip(".")
            else:
                display_threshold = str(threshold)

        formatted.append({
            "uid": rule.get("uid"),
            "title": rule.get("title"),
            "ruleGroup": rule.get("ruleGroup"),
            "provenance": rule.get("provenance", ""),
            "editable": rule.get("provenance", "") == "",
            "firing": rule.get("title") in firing_titles,
            "expr": expr,
            "metric": metric,
            "operator": ann.get("builder_operator", op),
            "threshold": display_threshold,
            "for_duration": rule.get("for", "1m"),
            "severity": lbl.get("severity", "warning"),
            "scope_type": ann.get("builder_scope_type", "all"),
            "scope_value": ann.get("builder_scope_value", ""),
            "os_filter": ann.get("builder_os_filter", "all"),
            "summary": ann.get("summary", ""),
            "description": ann.get("description", ""),
            "telegram_chat_id": ann.get("telegram_chat_id", ""),
        })

    return {"count": len(formatted), "rules": formatted}


async def _ensure_fast_rule_group_interval(client: httpx.AsyncClient, folder_uid: str, group_name: str = "Custom-VM-Alerts", interval_sec: int = 10) -> None:
    """Force Grafana custom rule group evaluation interval to 10s (instead of slow 60s default)."""
    base = settings.GRAFANA_INTERNAL_URL.rstrip("/")
    url = f"{base}/api/v1/provisioning/folder/{folder_uid}/rule-groups/{group_name}"
    try:
        r = await client.get(url, headers=_grafana_headers())
        if r.status_code == 200:
            grp = r.json()
            if grp.get("interval") != interval_sec:
                grp["interval"] = interval_sec
                r_put = await client.put(url, headers=_grafana_headers(disable_provenance=True), json=grp)
                logger.info(f"Updated rule group '{group_name}' evaluation interval to {interval_sec}s (HTTP {r_put.status_code})")
    except Exception as exc:
        logger.warning(f"Could not set fast interval on '{group_name}': {exc}")


@router.post("/rules")
async def create_custom_rule(payload: CustomAlertRulePayload):
    base = settings.GRAFANA_INTERNAL_URL.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        folder_uid = await _ensure_folder_uid(client)
        rule_json = _build_grafana_rule_json(payload, folder_uid)
        r = await client.post(
            f"{base}/api/v1/provisioning/alert-rules",
            headers=_grafana_headers(disable_provenance=True),
            json=rule_json,
        )
        if r.status_code not in (200, 201):
            logger.error(f"Failed creating rule: {r.status_code} {r.text}")
            raise HTTPException(status_code=r.status_code, detail=r.text)
        res = r.json()
        await _ensure_fast_rule_group_interval(client, folder_uid, "Custom-VM-Alerts", 10)
        logger.info(f"Created custom Grafana alert rule '{res.get('title')}' (uid={res.get('uid')})")
        return {"status": "created", "uid": res.get("uid"), "title": res.get("title"), "expr": rule_json["data"][0]["model"]["expr"]}


@router.put("/rules/{uid}")
async def update_custom_rule(uid: str, payload: CustomAlertRulePayload):
    base = settings.GRAFANA_INTERNAL_URL.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        folder_uid = await _ensure_folder_uid(client)
        rule_json = _build_grafana_rule_json(payload, folder_uid)
        rule_json["uid"] = uid
        r = await client.put(
            f"{base}/api/v1/provisioning/alert-rules/{uid}",
            headers=_grafana_headers(disable_provenance=True),
            json=rule_json,
        )
        if r.status_code not in (200, 201):
            raise HTTPException(status_code=r.status_code, detail=r.text)
        res = r.json()
        await _ensure_fast_rule_group_interval(client, folder_uid, "Custom-VM-Alerts", 10)
        logger.info(f"Updated custom Grafana alert rule '{res.get('title')}' (uid={uid})")
        return {"status": "updated", "uid": res.get("uid"), "title": res.get("title")}


@router.delete("/rules/{uid}")
async def delete_custom_rule(uid: str):
    base = settings.GRAFANA_INTERNAL_URL.rstrip("/")
    async with httpx.AsyncClient(timeout=15.0) as client:
        r = await client.delete(
            f"{base}/api/v1/provisioning/alert-rules/{uid}",
            headers=_grafana_headers(disable_provenance=True),
        )
        if r.status_code not in (200, 204):
            raise HTTPException(status_code=r.status_code, detail=r.text)
        logger.info(f"Deleted custom Grafana alert rule uid={uid}")
        return {"status": "deleted", "uid": uid}


@router.post("/test-rule")
async def test_custom_rule(payload: CustomAlertRulePayload):
    """Send a live Telegram preview alert with a real Grafana panel screenshot for this rule."""
    meta = METRIC_CATALOG.get(payload.metric, METRIC_CATALOG["cpu"])
    inv = await get_live_inventory()

    host = payload.scope_value if payload.scope_type == "host" and payload.scope_value else ""
    project = payload.scope_value if payload.scope_type == "project" and payload.scope_value else ""
    os_type = payload.os_filter if payload.os_filter in ("linux", "windows") else ""

    # Always resolve real OS and project from live Prometheus inventory!
    if host:
        match = next((h for h in inv["hosts"] if h["host"] == host), None)
        if match:
            os_type = match["os"]
            project = match["project"]
    else:
        for h in inv["hosts"]:
            if os_type and h["os"] != os_type:
                continue
            if project and h["project"] != project:
                continue
            host = h["host"]
            os_type = h["os"]
            project = h["project"]
            break

    if not host:
        host = "demo-vm-01"
    if not os_type:
        os_type = "windows" if "win" in host.lower() else "linux"
    if not project:
        project = "GENERAL"

    test_val = payload.threshold * meta["scale"]
    if payload.operator == "gt":
        test_val = (payload.threshold + 2.5) * meta["scale"]
    elif payload.metric == "status":
        test_val = 0

    annotations = {
        "__panelId__": str(meta["panel_id"]),
        "metric_type": payload.metric,
        "summary": payload.summary.strip() or f"TEST: {payload.title}",
        "description": payload.description.strip() or f"Custom Alert Builder test for {host}",
    }
    if payload.telegram_chat_id.strip():
        annotations["telegram_chat_id"] = payload.telegram_chat_id.strip()

    sample_alert = {
        "status": "firing",
        "labels": {
            "alertname": f"{payload.title} [TEST]",
            "host": host,
            "os": os_type,
            "project": project,
            "severity": payload.severity.lower(),
        },
        "annotations": annotations,
        "values": {"B": test_val},
    }
    ok = await alert_poller.dispatch_alert(sample_alert, state="active", include_screenshot=True)
    if not ok:
        raise HTTPException(status_code=502, detail="Telegram delivery failed — check BOT_TOKEN and CHAT_ID")
    return {"status": "sent", "host": host, "os": os_type}


# ==============================================================================
# TELEGRAM BOT & BRANDING SETTINGS (Web UI — zero .env editing required!)
# ==============================================================================

@router.get("/settings")
async def get_bot_settings():
    tok = telegram_notifier.bot_token or ""
    bot_info = None
    if tok:
        try:
            async with httpx.AsyncClient(timeout=6.0) as client:
                r = await client.get(f"https://api.telegram.org/bot{tok}/getMe")
                if r.status_code == 200 and r.json().get("ok"):
                    res = r.json()["result"]
                    bot_info = {
                        "id": res.get("id"),
                        "username": res.get("username"),
                        "first_name": res.get("first_name"),
                    }
        except Exception:
            pass

    return {
        "telegram_configured": telegram_notifier.is_configured,
        "bot_token_configured": bool(tok),
        "bot_token_masked": _mask_token(tok),
        "bot_info": bot_info,
        "chat_id": telegram_notifier.chat_id or "",
        "thread_id": str(telegram_notifier.thread_id) if telegram_notifier.thread_id else "",
        "company_name": settings.COMPANY_NAME,
        "alert_language": settings.ALERT_LANGUAGE,
        "display_timezone": settings.DISPLAY_TIMEZONE,
    }


@router.post("/settings")
async def save_bot_settings(payload: BotSettingsUpdatePayload):
    new_token = (payload.bot_token or "").strip()
    effective_token = new_token if new_token else (telegram_notifier.bot_token or "")
    effective_chat = (payload.chat_id or "").strip()
    effective_thread = (payload.thread_id or "").strip()

    # Validate token with Telegram getMe if a token is provided/present
    bot_info = None
    if effective_token:
        try:
            async with httpx.AsyncClient(timeout=8.0) as client:
                r = await client.get(f"https://api.telegram.org/bot{effective_token}/getMe")
                data = r.json()
                if r.status_code != 200 or not data.get("ok"):
                    raise HTTPException(
                        status_code=400,
                        detail=f"Telegram Bot Token noto'g'ri: {data.get('description', 'Unauthorized')}",
                    )
                res = data["result"]
                bot_info = {
                    "id": res.get("id"),
                    "username": res.get("username"),
                    "first_name": res.get("first_name"),
                }
        except HTTPException:
            raise
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"Telegram API ga ulanib bo'lmadi: {exc}")

    # Hot-reload in memory immediately!
    telegram_notifier.configure(
        bot_token=effective_token,
        chat_id=effective_chat,
        thread_id=effective_thread,
    )
    settings.TELEGRAM_BOT_TOKEN = effective_token
    settings.TELEGRAM_CHAT_ID = effective_chat
    settings.TELEGRAM_MESSAGE_THREAD_ID = effective_thread or None

    env_updates: Dict[str, str] = {
        "TELEGRAM_BOT_TOKEN": effective_token,
        "TELEGRAM_CHAT_ID": effective_chat,
        "TELEGRAM_MESSAGE_THREAD_ID": effective_thread,
    }

    if payload.company_name is not None and payload.company_name.strip():
        settings.COMPANY_NAME = payload.company_name.strip()
        env_updates["COMPANY_NAME"] = settings.COMPANY_NAME
    if payload.alert_language is not None and payload.alert_language.lower() in ("uz", "en", "ru"):
        settings.ALERT_LANGUAGE = payload.alert_language.lower()
        env_updates["ALERT_LANGUAGE"] = settings.ALERT_LANGUAGE
    if payload.display_timezone is not None and payload.display_timezone.strip():
        settings.DISPLAY_TIMEZONE = payload.display_timezone.strip()
        env_updates["DISPLAY_TIMEZONE"] = settings.DISPLAY_TIMEZONE

    try:
        _persist_env_updates(env_updates)
    except Exception as exc:
        logger.error(f"Failed persisting .env updates: {exc}")
        raise HTTPException(status_code=500, detail=f"Sozlamalar xotirada yangilandi, lekin .env yozishda xato: {exc}")

    logger.info(f"Bot settings updated via Web UI (bot=@{bot_info['username'] if bot_info else 'none'}, chat_id={effective_chat})")
    return {
        "status": "saved",
        "telegram_configured": telegram_notifier.is_configured,
        "bot_token_masked": _mask_token(effective_token),
        "bot_info": bot_info,
        "chat_id": effective_chat,
        "thread_id": effective_thread,
        "company_name": settings.COMPANY_NAME,
        "alert_language": settings.ALERT_LANGUAGE,
        "display_timezone": settings.DISPLAY_TIMEZONE,
    }


@router.post("/settings/discover-chats")
async def discover_telegram_chats(payload: BotTokenOnlyPayload):
    """Calls Telegram getUpdates so the admin can pick their group Chat ID with 1 click!"""
    tok = (payload.bot_token or "").strip() or (telegram_notifier.bot_token or "")
    if not tok:
        raise HTTPException(status_code=400, detail="Avval Telegram Bot Token kiriting!")

    async with httpx.AsyncClient(timeout=10.0) as client:
        r_me = await client.get(f"https://api.telegram.org/bot{tok}/getMe")
        me_data = r_me.json()
        if r_me.status_code != 200 or not me_data.get("ok"):
            raise HTTPException(status_code=400, detail=f"Token noto'g'ri: {me_data.get('description', 'Unauthorized')}")
        bot_user = me_data["result"].get("username", "")

        r_upd = await client.get(f"https://api.telegram.org/bot{tok}/getUpdates", params={"limit": 50})
        upd_data = r_upd.json()
        chats: Dict[str, Dict[str, Any]] = {}
        for u in upd_data.get("result", []):
            msg = (
                u.get("message")
                or u.get("channel_post")
                or u.get("edited_message")
                or (u.get("my_chat_member") or {})
            )
            chat = msg.get("chat") if isinstance(msg, dict) else None
            if not chat or "id" not in chat:
                continue
            cid = str(chat["id"])
            title = (
                chat.get("title")
                or " ".join(filter(None, [chat.get("first_name"), chat.get("last_name")]))
                or chat.get("username")
                or cid
            )
            chats[cid] = {
                "id": cid,
                "title": title,
                "type": chat.get("type", "chat"),
                "thread_id": str(msg.get("message_thread_id") or "") if isinstance(msg, dict) else "",
            }

    return {"bot_username": bot_user, "chats": list(chats.values())}


@router.post("/settings/test-telegram")
async def test_telegram_connection(payload: BotTokenOnlyPayload):
    """Send an instant connection verification message using typed or saved credentials."""
    tok = (payload.bot_token or "").strip() or (telegram_notifier.bot_token or "")
    cid = (payload.chat_id or "").strip() or (telegram_notifier.chat_id or "")
    tid = (payload.thread_id or "").strip() or (str(telegram_notifier.thread_id) if telegram_notifier.thread_id else "")

    if not tok or not cid:
        raise HTTPException(status_code=400, detail="Bot Token va Chat ID kiritilishi shart!")

    text = (
        f"✅ <b>Telegram Bot Muvaffaqiyatli Ulandi!</b>\n"
        f"<i>{settings.COMPANY_NAME}</i>\n\n"
        f"🔔 Barcha Linux va Windows VM alertlari (Grafana panel skrinshotlari bilan) endi ushbu chatga yuboriladi.\n"
        f"🆔 Chat ID: <code>{cid}</code>"
    )
    req_body: Dict[str, Any] = {
        "chat_id": cid,
        "text": text,
        "parse_mode": "HTML",
    }
    if tid:
        try:
            req_body["message_thread_id"] = int(tid)
        except ValueError:
            pass

    async with httpx.AsyncClient(timeout=12.0) as client:
        r = await client.post(f"https://api.telegram.org/bot{tok}/sendMessage", json=req_body)
        data = r.json()
        if r.status_code != 200 or not data.get("ok"):
            raise HTTPException(
                status_code=400,
                detail=f"Telegram xatosi: {data.get('description', r.text)}",
            )

    return {"status": "sent", "chat_id": cid}
