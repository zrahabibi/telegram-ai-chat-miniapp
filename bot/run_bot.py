"""
Minimal Telegram Bot launcher for the AI Chat Mini App.
Configures the bot's Menu Button to launch the Mini App and responds to /start
with a Web App button. Reads configuration from ../backend/.env or environment variables.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path

import httpx
from dotenv import load_dotenv

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [bot] %(message)s",
)
# Prevent httpx/httpcore INFO logs from printing full Telegram Bot API URLs containing TELEGRAM_BOT_TOKEN
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


def load_config() -> tuple[str, str]:
    backend_env = Path(__file__).resolve().parent.parent / "backend" / ".env"
    if backend_env.exists():
        load_dotenv(backend_env)
    load_dotenv()

    bot_token = os.getenv("TELEGRAM_BOT_TOKEN", "").strip()
    webapp_url = os.getenv("TELEGRAM_WEBAPP_URL", "").strip()

    if not bot_token or "replace-with" in bot_token:
        raise RuntimeError("TELEGRAM_BOT_TOKEN is missing. Configure it in backend/.env.")
    if not webapp_url or not webapp_url.startswith("https://"):
        raise RuntimeError(
            "TELEGRAM_WEBAPP_URL must be a valid HTTPS URL (e.g. from cloudflared or ngrok)."
        )
    return bot_token, webapp_url


async def configure_menu_button(client: httpx.AsyncClient, api_base: str, webapp_url: str) -> None:
    resp = await client.post(
        f"{api_base}/setChatMenuButton",
        json={
            "menu_button": {
                "type": "web_app",
                "text": "Open AI Chat",
                "web_app": {"url": webapp_url},
            }
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Failed to set menu button (HTTP {resp.status_code}).")
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Failed to set menu button: {data.get('description', 'unknown error')}")
    logger.info("Configured Telegram menu button -> %s", webapp_url)


async def send_start_message(
    client: httpx.AsyncClient,
    api_base: str,
    chat_id: int,
    webapp_url: str,
) -> None:
    resp = await client.post(
        f"{api_base}/sendMessage",
        json={
            "chat_id": chat_id,
            "text": (
                "Welcome to AI Chat!\n\n"
                "Tap the button below to open the Mini App and start chatting."
            ),
            "reply_markup": {
                "inline_keyboard": [
                    [
                        {
                            "text": "Open AI Chat",
                            "web_app": {"url": webapp_url},
                        }
                    ]
                ]
            },
        },
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Failed to send start message (HTTP {resp.status_code}).")


async def run_polling() -> None:
    bot_token, webapp_url = load_config()
    api_base = f"https://api.telegram.org/bot{bot_token}"
    offset = 0

    async with httpx.AsyncClient(timeout=35.0) as client:
        await configure_menu_button(client, api_base, webapp_url)
        logger.info("Bot polling started. Send /start to your bot in Telegram.")

        while True:
            try:
                resp = await client.get(
                    f"{api_base}/getUpdates",
                    params={"timeout": 25, "offset": offset, "allowed_updates": '["message"]'},
                )
                if resp.status_code >= 400:
                    raise RuntimeError(f"Telegram getUpdates failed (HTTP {resp.status_code}).")
                payload = resp.json()
                for update in payload.get("result", []):
                    offset = update["update_id"] + 1
                    message = update.get("message") or {}
                    text = (message.get("text") or "").strip()
                    chat_id = (message.get("chat") or {}).get("id")
                    if chat_id and text.startswith("/start"):
                        await send_start_message(client, api_base, chat_id, webapp_url)
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.warning("Polling error (%s). Retrying in 3 seconds...", type(exc).__name__)
                await asyncio.sleep(3)


if __name__ == "__main__":
    try:
        asyncio.run(run_polling())
    except KeyboardInterrupt:
        logger.info("Bot stopped.")
