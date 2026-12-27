import asyncio
import logging
from typing import Optional
import httpx

from config import settings

logger = logging.getLogger("TelegramNotifier")


class TelegramNotifier:
    def __init__(self) -> None:
        self.bot_token = settings.TELEGRAM_BOT_TOKEN
        self.chat_id = settings.TELEGRAM_CHAT_ID
        self.thread_id = settings.thread_id_int

    @property
    def api_url(self) -> str:
        return f"https://api.telegram.org/bot{self.bot_token}"

    @property
    def is_configured(self) -> bool:
        return bool(self.bot_token and self.chat_id)

    def configure(self, bot_token: Optional[str] = None, chat_id: Optional[str] = None, thread_id: Optional[str] = None) -> None:
        """Hot-reload Telegram credentials in memory without restarting the service."""
        if bot_token is not None:
            self.bot_token = bot_token.strip()
        if chat_id is not None:
            self.chat_id = str(chat_id).strip()
        if thread_id is not None:
            raw_t = str(thread_id).strip()
            if raw_t:
                try:
                    self.thread_id = int(raw_t)
                except ValueError:
                    self.thread_id = None
            else:
                self.thread_id = None
        logger.info(
            f"TelegramNotifier hot-reloaded (configured={self.is_configured}, chat_id={self.chat_id}, thread_id={self.thread_id})"
        )

    async def send_alert(
        self,
        caption: str,
        image_bytes: Optional[bytes] = None,
        chat_id_override: Optional[str] = None,
    ) -> bool:
        target_chat_id = (chat_id_override or "").strip() or self.chat_id
        if not self.bot_token or not target_chat_id:
            logger.warning("Telegram BOT_TOKEN or CHAT_ID is not configured in .env — skipping delivery.")
            return False

        # Telegram sendPhoto caption limit is 1024 chars
        safe_caption = caption if len(caption) <= 1020 else (caption[:1017] + "...")

        async with httpx.AsyncClient(timeout=25.0) as client:
            for attempt in range(1, 4):
                try:
                    if image_bytes:
                        url = f"{self.api_url}/sendPhoto"
                        data = {
                            "chat_id": target_chat_id,
                            "caption": safe_caption,
                            "parse_mode": "HTML",
                        }
                        if self.thread_id and not chat_id_override:
                            data["message_thread_id"] = str(self.thread_id)
                        files = {"photo": ("grafana_panel.png", image_bytes, "image/png")}
                        response = await client.post(url, data=data, files=files)
                    else:
                        url = f"{self.api_url}/sendMessage"
                        payload = {
                            "chat_id": target_chat_id,
                            "text": caption,
                            "parse_mode": "HTML",
                            "disable_web_page_preview": True,
                        }
                        if self.thread_id and not chat_id_override:
                            payload["message_thread_id"] = self.thread_id
                        response = await client.post(url, json=payload)

                    if response.status_code == 200:
                        logger.info("Telegram alert delivered successfully.")
                        return True

                    logger.error(
                        f"Telegram API error (attempt {attempt}/3, HTTP {response.status_code}): {response.text}"
                    )
                    # If photo upload failed (e.g. bad caption or image error), fallback to text message
                    if image_bytes and response.status_code == 400:
                        logger.warning("Falling back to text-only Telegram sendMessage...")
                        image_bytes = None
                        continue

                except Exception as exc:
                    logger.error(f"Telegram request failed (attempt {attempt}/3): {exc}")

                await asyncio.sleep(2 * attempt)

        return False


telegram_notifier = TelegramNotifier()
