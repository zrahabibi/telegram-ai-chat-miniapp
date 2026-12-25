"""
Minimal Telegram Bot launcher for the Nexo AI Chat Mini App.
Configures the bot's Menu Button to launch the Mini App and responds to /start
with a Persian welcome message and an inline Web App launch button.
Reads configuration from ../backend/.env or environment variables.
"""
from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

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

MENU_BUTTON_TEXT = "Open AI Chat"
START_BUTTON_TEXT = "OpenAI Chat"
WELCOME_MESSAGE = (
    "سلام! به Nexo AI خوش آمدید 👋\n"
    "به دستیار هوشمند ما خوش آمدید.\n"
    "برای شروع گفتگو با هوش مصنوعی، روی دکمه زیر کلیک کنید."
)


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
            "TELEGRAM_WEBAPP_URL must be a valid HTTPS URL "
            "(e.g. https://telegram-ai-chat-miniapp-1.onrender.com)."
        )
    return bot_token, webapp_url


def is_start_command(text: str) -> bool:
    """Return True when text is a /start command (optionally with @botusername or payload)."""
    cleaned = (text or "").strip()
    if not cleaned:
        return False
    first_token = cleaned.split(maxsplit=1)[0]
    base_command = first_token.split("@", maxsplit=1)[0].lower()
    return base_command == "/start"


def build_menu_button_payload(webapp_url: str) -> dict[str, Any]:
    if not webapp_url or not webapp_url.startswith("https://"):
        raise ValueError("Mini App URL must be a valid HTTPS URL.")
    return {
        "menu_button": {
            "type": "web_app",
            "text": MENU_BUTTON_TEXT,
            "web_app": {"url": webapp_url},
        }
    }


def build_start_message_payload(chat_id: int, webapp_url: str) -> dict[str, Any]:
    if not webapp_url or not webapp_url.startswith("https://"):
        raise ValueError("Mini App URL must be a valid HTTPS URL.")
    return {
        "chat_id": chat_id,
        "text": WELCOME_MESSAGE,
        "reply_markup": {
            "inline_keyboard": [
                [
                    {
                        "text": START_BUTTON_TEXT,
                        "web_app": {"url": webapp_url},
                    }
                ]
            ]
        },
    }


async def configure_menu_button(client: httpx.AsyncClient, api_base: str, webapp_url: str) -> None:
    resp = await client.post(
        f"{api_base}/setChatMenuButton",
        json=build_menu_button_payload(webapp_url),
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
        json=build_start_message_payload(chat_id, webapp_url),
    )
    if resp.status_code >= 400:
        raise RuntimeError(f"Failed to send start message (HTTP {resp.status_code}).")
    data = resp.json()
    if not data.get("ok"):
        raise RuntimeError(f"Failed to send start message: {data.get('description', 'unknown error')}")


async def handle_update(
    client: httpx.AsyncClient,
    api_base: str,
    update: dict[str, Any],
    webapp_url: str,
) -> bool:
    """
    Process a single Telegram update.
    Returns True if a /start welcome message was sent, False otherwise.
    """
    message = update.get("message") or {}
    text = (message.get("text") or "").strip()
    chat = message.get("chat") or {}
    chat_id = chat.get("id")
    chat_type = chat.get("type")

    if not chat_id or not is_start_command(text):
        return False
    # Inline web_app buttons are only supported by Telegram in private chats
    if chat_type is not None and chat_type != "private":
        return False

    await send_start_message(client, api_base, chat_id, webapp_url)
    return True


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
                    try:
                        await handle_update(client, api_base, update, webapp_url)
                    except Exception as exc:
                        logger.warning(
                            "Failed to handle update_id=%s (%s).",
                            update.get("update_id"),
                            type(exc).__name__,
                        )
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
