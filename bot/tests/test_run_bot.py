from __future__ import annotations

import asyncio
import logging
import os
import sys
import unittest
from pathlib import Path
from unittest.mock import patch

BOT_DIR = Path(__file__).resolve().parent.parent
if str(BOT_DIR) not in sys.path:
    sys.path.insert(0, str(BOT_DIR))

import run_bot  # noqa: E402

FRONTEND_URL = "https://telegram-ai-chat-miniapp-1.onrender.com"
FAKE_TOKEN = "123456789:FAKE_TEST_BOT_TOKEN_DO_NOT_LOG"
FAKE_API_BASE = f"https://api.telegram.org/bot{FAKE_TOKEN}"


class FakeResponse:
    def __init__(self, status_code: int = 200, payload: dict | None = None) -> None:
        self.status_code = status_code
        self._payload = payload if payload is not None else {"ok": True, "result": {}}

    def json(self) -> dict:
        return self._payload


class FakeAsyncClient:
    def __init__(self, response: FakeResponse | None = None) -> None:
        self.calls: list[dict] = []
        self._response = response or FakeResponse()

    async def post(self, url: str, json: dict) -> FakeResponse:
        self.calls.append({"method": "POST", "url": url, "json": json})
        return self._response


class TestTelegramBotLauncher(unittest.TestCase):
    def test_start_command_detection(self) -> None:
        self.assertTrue(run_bot.is_start_command("/start"))
        self.assertTrue(run_bot.is_start_command("  /START  "))
        self.assertTrue(run_bot.is_start_command("/start@NexoAi_chatbot"))
        self.assertTrue(run_bot.is_start_command("/start payload123"))
        self.assertTrue(run_bot.is_start_command("/start@NexoAi_chatbot payload123"))

        self.assertFalse(run_bot.is_start_command(""))
        self.assertFalse(run_bot.is_start_command("/starter"))
        self.assertFalse(run_bot.is_start_command("/help"))
        self.assertFalse(run_bot.is_start_command("hello /start"))

    def test_start_message_payload_has_persian_welcome_and_openai_chat_webapp_button(self) -> None:
        payload = run_bot.build_start_message_payload(chat_id=55501, webapp_url=FRONTEND_URL)

        self.assertEqual(payload["chat_id"], 55501)
        self.assertEqual(payload["text"], run_bot.WELCOME_MESSAGE)
        self.assertIn("سلام! به Nexo AI خوش آمدید", payload["text"])
        self.assertIn("روی دکمه زیر کلیک کنید", payload["text"])

        keyboard = payload["reply_markup"]["inline_keyboard"]
        self.assertEqual(len(keyboard), 1)
        self.assertEqual(len(keyboard[0]), 1)

        button = keyboard[0][0]
        self.assertEqual(button["text"], "OpenAI Chat")
        self.assertEqual(button["web_app"], {"url": FRONTEND_URL})
        # Must use Telegram Web App launch mechanism (web_app), not a plain browser url button
        self.assertNotIn("url", button)

    def test_handle_update_sends_welcome_and_supports_repeated_start_commands(self) -> None:
        client = FakeAsyncClient()
        update_1 = {
            "update_id": 100,
            "message": {
                "chat": {"id": 4242, "type": "private"},
                "text": "/start",
            },
        }
        update_2 = {
            "update_id": 101,
            "message": {
                "chat": {"id": 4242, "type": "private"},
                "text": "/start@NexoAi_chatbot",
            },
        }
        non_start_update = {
            "update_id": 102,
            "message": {
                "chat": {"id": 4242, "type": "private"},
                "text": "سلام",
            },
        }
        group_update = {
            "update_id": 103,
            "message": {
                "chat": {"id": -100999, "type": "supergroup"},
                "text": "/start@NexoAi_chatbot",
            },
        }

        sent_1 = asyncio.run(run_bot.handle_update(client, FAKE_API_BASE, update_1, FRONTEND_URL))
        sent_2 = asyncio.run(run_bot.handle_update(client, FAKE_API_BASE, update_2, FRONTEND_URL))
        sent_3 = asyncio.run(run_bot.handle_update(client, FAKE_API_BASE, non_start_update, FRONTEND_URL))
        sent_4 = asyncio.run(run_bot.handle_update(client, FAKE_API_BASE, group_update, FRONTEND_URL))

        self.assertTrue(sent_1)
        self.assertTrue(sent_2)
        self.assertFalse(sent_3)
        self.assertFalse(sent_4)
        self.assertEqual(len(client.calls), 2)

        for call in client.calls:
            self.assertTrue(call["url"].endswith("/sendMessage"))
            self.assertEqual(call["json"]["chat_id"], 4242)
            self.assertEqual(call["json"]["text"], run_bot.WELCOME_MESSAGE)
            btn = call["json"]["reply_markup"]["inline_keyboard"][0][0]
            self.assertEqual(btn["text"], "OpenAI Chat")
            self.assertEqual(btn["web_app"], {"url": FRONTEND_URL})

    def test_configure_menu_button_preserves_existing_webapp_menu_button(self) -> None:
        client = FakeAsyncClient()
        asyncio.run(run_bot.configure_menu_button(client, FAKE_API_BASE, FRONTEND_URL))

        self.assertEqual(len(client.calls), 1)
        call = client.calls[0]
        self.assertTrue(call["url"].endswith("/setChatMenuButton"))
        self.assertEqual(
            call["json"],
            {
                "menu_button": {
                    "type": "web_app",
                    "text": "Open AI Chat",
                    "web_app": {"url": FRONTEND_URL},
                }
            },
        )

    def test_errors_and_loggers_never_expose_bot_token(self) -> None:
        self.assertGreaterEqual(logging.getLogger("httpx").level, logging.WARNING)
        self.assertGreaterEqual(logging.getLogger("httpcore").level, logging.WARNING)

        http_err_client = FakeAsyncClient(response=FakeResponse(status_code=500))
        with self.assertRaises(RuntimeError) as exc_ctx:
            asyncio.run(run_bot.send_start_message(http_err_client, FAKE_API_BASE, 10, FRONTEND_URL))
        self.assertNotIn(FAKE_TOKEN, str(exc_ctx.exception))

        api_err_client = FakeAsyncClient(
            response=FakeResponse(status_code=200, payload={"ok": False, "description": "Bad Request"})
        )
        with self.assertRaises(RuntimeError) as api_ctx:
            asyncio.run(run_bot.send_start_message(api_err_client, FAKE_API_BASE, 10, FRONTEND_URL))
        self.assertNotIn(FAKE_TOKEN, str(api_ctx.exception))

    def test_load_config_validates_https_url_and_token(self) -> None:
        with patch.object(run_bot, "load_dotenv", lambda *a, **kw: None):
            with patch.dict(
                os.environ,
                {
                    "TELEGRAM_BOT_TOKEN": FAKE_TOKEN,
                    "TELEGRAM_WEBAPP_URL": FRONTEND_URL,
                },
                clear=True,
            ):
                token, url = run_bot.load_config()
                self.assertEqual(token, FAKE_TOKEN)
                self.assertEqual(url, FRONTEND_URL)

            with patch.dict(
                os.environ,
                {
                    "TELEGRAM_BOT_TOKEN": FAKE_TOKEN,
                    "TELEGRAM_WEBAPP_URL": "http://insecure.example.com",
                },
                clear=True,
            ):
                with self.assertRaises(RuntimeError):
                    run_bot.load_config()


if __name__ == "__main__":
    unittest.main()
