import os
from pathlib import Path
from typing import Optional
from pydantic_settings import BaseSettings, SettingsConfigDict


def _find_env_file() -> str:
    """Locate .env either in current dir or parent project root."""
    candidates = [
        Path(os.getenv("ENV_FILE", "")) if os.getenv("ENV_FILE") else None,
        Path.cwd() / ".env",
        Path(__file__).resolve().parent / ".env",
        Path(__file__).resolve().parent.parent / ".env",
        Path("/opt/enterprise-vm-monitor/.env"),
    ]
    for c in candidates:
        if c and c.is_file():
            return str(c)
    return ".env"


ENV_FILE_PATH = _find_env_file()


class Settings(BaseSettings):
    # Branding & Localization
    COMPANY_NAME: str = "Enterprise Infrastructure"
    ALERT_LANGUAGE: str = "uz"  # uz | en | ru
    DISPLAY_TIMEZONE: str = "Asia/Tashkent"

    # Grafana URLs & Auth
    GRAFANA_PUBLIC_URL: str = "http://127.0.0.1:3000"
    GRAFANA_INTERNAL_URL: str = "http://127.0.0.1:3000"
    GRAFANA_API_TOKEN: str = ""
    GRAFANA_ADMIN_USER: str = "admin"
    GRAFANA_ADMIN_PASSWORD: str = ""

    # Prometheus URL & Enrollment/Grouping API
    PROMETHEUS_URL: str = "http://127.0.0.1:9090"
    PROMETHEUS_ENROLL_URL: str = ""
    ENROLL_PORT: int = 9095
    AGENT_JOIN_TOKEN: str = ""

    # Dashboards
    GRAFANA_OVERVIEW_DASHBOARD_UID: str = "enterprise-fleet-overview"
    GRAFANA_LINUX_DASHBOARD_UID: str = "enterprise-linux-vm"
    GRAFANA_LINUX_DASHBOARD_SLUG: str = "linux-vm-monitoring"
    GRAFANA_WINDOWS_DASHBOARD_UID: str = "enterprise-windows-vm"
    GRAFANA_WINDOWS_DASHBOARD_SLUG: str = "windows-vm-monitoring"

    # Standardized Panel IDs across both Linux & Windows dashboards
    PANEL_ID_STATUS: int = 2
    PANEL_ID_CPU: int = 7
    PANEL_ID_RAM: int = 8
    PANEL_ID_PROCESS: int = 10
    PANEL_ID_PERFORMANCE: int = 5
    PANEL_ID_NETWORK: int = 6
    PANEL_ID_DISK: int = 9

    # Telegram Bot
    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_CHAT_ID: str = ""
    TELEGRAM_MESSAGE_THREAD_ID: Optional[str] = None

    # Service & Poller settings
    ALERT_SERVICE_HOST: str = "0.0.0.0"
    ALERT_SERVICE_PORT: int = 8088
    ALERT_INGEST_MODE: str = "poller"  # poller | webhook | both
    ALERT_POLL_INTERVAL_SECONDS: int = 15
    ALERT_REPEAT_INTERVAL_SECONDS: int = 7200
    GROUPS_CONFIG_PATH: str = "/opt/enterprise-vm-monitor/config/groups.yml"

    model_config = SettingsConfigDict(
        env_file=ENV_FILE_PATH,
        env_file_encoding="utf-8",
        extra="ignore",
    )

    @property
    def enroll_api_url(self) -> str:
        if self.PROMETHEUS_ENROLL_URL and self.PROMETHEUS_ENROLL_URL.strip():
            return self.PROMETHEUS_ENROLL_URL.strip().rstrip("/")
        # Derive from PROMETHEUS_URL host + ENROLL_PORT
        import urllib.parse
        p = urllib.parse.urlparse(self.PROMETHEUS_URL)
        host = p.hostname or "127.0.0.1"
        scheme = p.scheme or "http"
        return f"{scheme}://{host}:{self.ENROLL_PORT}"

    @property
    def thread_id_int(self) -> Optional[int]:
        if self.TELEGRAM_MESSAGE_THREAD_ID and str(self.TELEGRAM_MESSAGE_THREAD_ID).strip():
            try:
                return int(str(self.TELEGRAM_MESSAGE_THREAD_ID).strip())
            except ValueError:
                return None
        return None


settings = Settings()
