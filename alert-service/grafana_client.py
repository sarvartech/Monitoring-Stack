import asyncio
import logging
import shutil
import time
import urllib.parse
from typing import Dict, Optional, Tuple
import httpx
from playwright.async_api import async_playwright

from config import settings

logger = logging.getLogger("GrafanaClient")


class GrafanaClient:
    """
    Prometheus-aware Grafana client & Playwright panel screenshot renderer.
    - Uses GRAFANA_INTERNAL_URL for fast local rendering and API queries.
    - Uses GRAFANA_PUBLIC_URL for clickable links embedded in Telegram messages.
    - Discovers host OS (linux/windows) and project labels directly from Prometheus!
    """

    def __init__(self) -> None:
        self.internal_url = settings.GRAFANA_INTERNAL_URL.rstrip("/")
        self.public_url = settings.GRAFANA_PUBLIC_URL.rstrip("/")
        self.prometheus_url = settings.PROMETHEUS_URL.rstrip("/")
        self.api_token = settings.GRAFANA_API_TOKEN

        self.linux_dash = (settings.GRAFANA_LINUX_DASHBOARD_UID, settings.GRAFANA_LINUX_DASHBOARD_SLUG)
        self.windows_dash = (settings.GRAFANA_WINDOWS_DASHBOARD_UID, settings.GRAFANA_WINDOWS_DASHBOARD_SLUG)

        # Cache: host -> {"os": "linux"|"windows", "project": str, "env": str, "instance": str}
        self._host_meta_cache: Dict[str, Dict[str, str]] = {}
        self._cache_timestamp: float = 0.0
        self._cache_ttl: float = 300.0

        # Headless Chromium management
        self._playwright = None
        self._browser = None
        self._browser_lock = asyncio.Lock()
        self._render_semaphore = asyncio.Semaphore(2)

    def _get_headers(self) -> Dict[str, str]:
        headers: Dict[str, str] = {}
        if self.api_token:
            headers["Authorization"] = f"Bearer {self.api_token}"
        return headers

    async def refresh_host_metadata(self) -> None:
        """Fetch live host -> {os, project, env, instance} metadata from Prometheus."""
        query_url = f"{self.prometheus_url}/api/v1/query"
        try:
            async with httpx.AsyncClient(timeout=10.0) as client:
                resp = await client.get(query_url, params={"query": "vm:up"})
                if resp.status_code != 200:
                    logger.warning(f"Prometheus metadata query returned HTTP {resp.status_code}")
                    return
                payload = resp.json()
                results = payload.get("data", {}).get("result", [])
                new_cache: Dict[str, Dict[str, str]] = {}
                for item in results:
                    metric = item.get("metric", {})
                    host = metric.get("host") or metric.get("instance", "").split(":")[0]
                    if not host:
                        continue
                    meta = {
                        "os": (metric.get("os") or "linux").lower(),
                        "project": metric.get("project") or "",
                        "env": metric.get("env") or "",
                        "instance": metric.get("instance") or "",
                    }
                    new_cache[host] = meta
                    if metric.get("instance"):
                        new_cache[metric["instance"]] = meta
                self._host_meta_cache = new_cache
                self._cache_timestamp = time.time()
                logger.info(f"Refreshed Prometheus host metadata cache: {len(results)} targets.")
        except Exception as exc:
            logger.error(f"Error querying Prometheus metadata at {query_url}: {exc}")

    async def get_host_meta(self, host: str, label_os: Optional[str] = None, label_project: Optional[str] = None) -> Dict[str, str]:
        if not self._host_meta_cache or (time.time() - self._cache_timestamp) > self._cache_ttl:
            await self.refresh_host_metadata()

        cached = self._host_meta_cache.get(host, {})
        os_val = (label_os or cached.get("os") or "").lower()
        if os_val not in ("linux", "windows"):
            lower = host.lower()
            if any(k in lower for k in ("win", "windows", "ad-", "dc-", "mssql", "exchange")):
                os_val = "windows"
            else:
                os_val = "linux"

        return {
            "os": os_val,
            "project": label_project or cached.get("project") or "",
            "env": cached.get("env") or "",
            "instance": cached.get("instance") or "",
        }

    def get_dashboard_for_os(self, os_type: str) -> Tuple[str, str]:
        if (os_type or "").lower() == "windows":
            return self.windows_dash
        return self.linux_dash

    def build_public_dashboard_url(self, host: str, os_type: str, project: Optional[str] = None) -> str:
        uid, slug = self.get_dashboard_for_os(os_type)
        enc_host = urllib.parse.quote(str(host))
        url = f"{self.public_url}/d/{uid}/{slug}?var-project=All&var-host={enc_host}"
        return url

    async def _get_browser(self):
        async with self._browser_lock:
            if self._browser and self._browser.is_connected():
                return self._browser

            if self._playwright is None:
                self._playwright = await async_playwright().start()

            chrome_bin = (
                shutil.which("google-chrome")
                or shutil.which("chromium-browser")
                or shutil.which("chromium")
            )
            launch_args = {
                "headless": True,
                "args": ["--no-sandbox", "--disable-dev-shm-usage", "--disable-gpu"],
            }
            if chrome_bin and "snap" not in chrome_bin:
                launch_args["executable_path"] = chrome_bin

            self._browser = await self._playwright.chromium.launch(**launch_args)
            return self._browser

    async def close(self) -> None:
        async with self._browser_lock:
            if self._browser:
                try:
                    await self._browser.close()
                except Exception:
                    pass
                self._browser = None
            if self._playwright:
                try:
                    await self._playwright.stop()
                except Exception:
                    pass
                self._playwright = None

    async def render_panel_image(
        self,
        panel_id: int,
        host: str,
        os_type: str = "linux",
        from_time: str = "now-1h",
        to_time: str = "now",
        width: int = 1000,
        height: int = 500,
    ) -> Optional[bytes]:
        """
        Renders a Grafana solo panel as a crisp PNG using Playwright Headless Chromium.
        Waits for Prometheus datasource query completion + canvas paint, with blank-image retries.
        """
        uid, slug = self.get_dashboard_for_os(os_type)
        enc_host = urllib.parse.quote(str(host))
        url = (
            f"{self.internal_url}/d-solo/{uid}/{slug}"
            f"?panelId={panel_id}&width={width}&height={height}"
            f"&from={from_time}&to={to_time}&theme=dark"
            f"&var-project=All&var-host={enc_host}"
        )

        async with self._render_semaphore:
            browser = await self._get_browser()
            context = await browser.new_context(
                viewport={"width": width, "height": height},
                extra_http_headers=self._get_headers(),
            )
            page = await context.new_page()
            try:
                query_received = asyncio.Event()
                page.on(
                    "response",
                    lambda res: query_received.set()
                    if ("api/ds/query" in res.url and res.status == 200)
                    else None,
                )

                logger.info(f"Rendering Grafana panel {panel_id} ({os_type}) for host '{host}': {url}")
                await page.goto(url, wait_until="load", timeout=25000)

                try:
                    await asyncio.wait_for(query_received.wait(), timeout=12.0)
                except asyncio.TimeoutError:
                    logger.debug(f"api/ds/query wait timed out for host '{host}' (may be cached or stat panel)")

                try:
                    await page.locator(
                        "canvas, [data-testid*='canvas'], .uplot, [data-testid='data-testid Panel content'], [class*='panel-content']"
                    ).first.wait_for(state="visible", timeout=8000)
                except Exception:
                    pass

                # Allow React/uPlot paint cycle to complete
                await asyncio.sleep(1.5)
                screenshot = await page.screenshot(type="png")

                # Retry if image looks blank/skeleton (< 15 KB)
                retries = 0
                while len(screenshot) < 15000 and retries < 3:
                    retries += 1
                    logger.warning(
                        f"Screenshot for '{host}' (panel {panel_id}) is small ({len(screenshot)} bytes). "
                        f"Retrying ({retries}/3)..."
                    )
                    await asyncio.sleep(2.0)
                    screenshot = await page.screenshot(type="png")

                if len(screenshot) < 10000:
                    logger.error(f"Panel {panel_id} for '{host}' remained blank ({len(screenshot)} bytes).")
                    return None

                logger.info(f"Rendered panel {panel_id} for '{host}' ({len(screenshot)} bytes)")
                return screenshot
            except Exception as exc:
                logger.error(f"Playwright failed rendering panel {panel_id} for '{host}': {exc}")
                return None
            finally:
                await page.close()
                await context.close()


grafana_client = GrafanaClient()
