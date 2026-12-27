import asyncio
import logging
from contextlib import asynccontextmanager
from datetime import datetime
from pathlib import Path
from typing import Optional
from fastapi import BackgroundTasks, FastAPI, Query, Request
from fastapi.responses import FileResponse, JSONResponse, Response
import uvicorn

from config import settings
from grafana_client import grafana_client
from alert_poller import alert_poller
from telegram_notifier import telegram_notifier
from alert_builder import router as alert_builder_router

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
)
logger = logging.getLogger("Enterprise-Alert-Service")


@asynccontextmanager
async def lifespan(app: FastAPI):
    poller_task = None
    if settings.ALERT_INGEST_MODE.lower() in ("poller", "both"):
        poller_task = asyncio.create_task(alert_poller.run_loop())
    else:
        await grafana_client.refresh_host_metadata()
    yield
    alert_poller.running = False
    if poller_task:
        poller_task.cancel()
    await grafana_client.close()


app = FastAPI(
    title="Enterprise VM Monitoring — Telegram Alert & Screenshot Service",
    version="2.1.0",
    lifespan=lifespan,
)
app.include_router(alert_builder_router)

STATIC_DIR = Path(__file__).resolve().parent / "static"


@app.get("/", include_in_schema=False)
@app.get("/custom-alert.html", include_in_schema=False)
@app.get("/custo-allert.html", include_in_schema=False)
@app.get("/vm-groups.html", include_in_schema=False)
@app.get("/bot-settings.html", include_in_schema=False)
def custom_alert_builder_ui():
    html_file = STATIC_DIR / "custom-alert.html"
    if not html_file.is_file():
        return JSONResponse({"error": "custom-alert.html not found"}, status_code=404)
    return FileResponse(str(html_file), media_type="text/html; charset=utf-8")


@app.get("/health")
def health():
    return {
        "status": "ok",
        "company": settings.COMPANY_NAME,
        "ingest_mode": settings.ALERT_INGEST_MODE,
        "telegram_configured": telegram_notifier.is_configured,
        "grafana_token_configured": bool(settings.GRAFANA_API_TOKEN),
        "known_alerts_count": len(alert_poller.known_alerts),
        "time": datetime.now().isoformat(),
    }


@app.get("/api/alerts/active")
def list_active_alerts():
    active = [
        {
            "fingerprint": fp,
            "state": info["state"],
            "alertname": info["alert"].get("labels", {}).get("alertname"),
            "host": info["alert"].get("labels", {}).get("host"),
            "os": info["alert"].get("labels", {}).get("os"),
            "project": info["alert"].get("labels", {}).get("project"),
        }
        for fp, info in alert_poller.known_alerts.items()
        if info["state"] == "active"
    ]
    return {"count": len(active), "alerts": active}


@app.post("/api/webhook")
async def grafana_webhook(request: Request, background_tasks: BackgroundTasks):
    if settings.ALERT_INGEST_MODE.lower() not in ("webhook", "both"):
        return {"status": "ignored", "reason": f"ALERT_INGEST_MODE is '{settings.ALERT_INGEST_MODE}'"}

    try:
        payload = await request.json()
    except Exception as exc:
        logger.error(f"Invalid webhook JSON: {exc}")
        return JSONResponse({"error": "invalid json"}, status_code=400)

    overall_status = payload.get("status", "firing")
    alerts = payload.get("alerts") or [payload]
    for alert in alerts:
        background_tasks.add_task(alert_poller.handle_webhook_alert, alert, overall_status)

    return {"status": "accepted", "alerts_count": len(alerts)}


@app.get("/api/screenshot")
async def preview_screenshot(
    host: str = Query(..., description="Monitored VM hostname"),
    os_type: Optional[str] = Query(None, description="linux or windows (auto-detected if omitted)"),
    panel_id: int = Query(5, description="Grafana Panel ID (2=Status, 5=CPU/RAM, 6=Net, 9=Disk, 10=Proc)"),
):
    """Live endpoint to verify Playwright Grafana panel rendering without sending Telegram spam."""
    meta = await grafana_client.get_host_meta(host, label_os=os_type)
    img = await grafana_client.render_panel_image(panel_id=panel_id, host=host, os_type=meta["os"])
    if not img:
        return JSONResponse({"error": f"Failed to render panel {panel_id} for host '{host}'"}, status_code=502)
    return Response(content=img, media_type="image/png")


@app.post("/test-alert")
async def trigger_test_alert(
    background_tasks: BackgroundTasks,
    host: str = "linux-client-01",
    os_type: str = "linux",
    project: str = "CORE-APP",
    alert_name: str = "VM - High CPU Usage (TEST)",
    metric_value: float = 92.4,
    panel_id: int = 5,
):
    """Trigger a synthetic test alert with a real Grafana screenshot to verify Telegram end-to-end."""
    sample_alert = {
        "status": "firing",
        "labels": {
            "alertname": alert_name,
            "host": host,
            "os": os_type,
            "project": project,
            "severity": "critical",
        },
        "annotations": {
            "__panelId__": str(panel_id),
            "metric_type": "cpu",
            "summary": f"TEST ALERT: {alert_name} ({metric_value}%)",
            "description": f"Synthetic end-to-end alert test for {host} ({os_type}).",
        },
        "values": {"B": metric_value},
    }
    background_tasks.add_task(alert_poller.dispatch_alert, sample_alert, "active", True)
    return {
        "status": "queued",
        "host": host,
        "os": os_type,
        "project": project,
        "telegram_configured": telegram_notifier.is_configured,
    }


if __name__ == "__main__":
    uvicorn.run(
        "main:app",
        host=settings.ALERT_SERVICE_HOST,
        port=settings.ALERT_SERVICE_PORT,
        reload=False,
    )
