from __future__ import annotations

import enum
import hashlib
import hmac
import json
from types import SimpleNamespace
from urllib.parse import urlencode

import pytest
from pydantic import BaseModel

from app.ai.exceptions import AIServiceError
from app.ai.gemma_service import GemmaAIService
from app.core.rate_limit import SlidingWindowRateLimiter
from app.core.security import (
    AuthValidationError,
    create_access_token,
    decode_access_token,
    validate_telegram_init_data,
)
from app.schemas.auth import TelegramAuthRequest
from app.schemas.message import SendMessageRequest
from app.services.context_builder import build_model_context
from app.services.title_service import generate_conversation_title


def _sign(fields: dict[str, str], bot_token: str) -> str:
    dcs = "\n".join(f"{k}={fields[k]}" for k in sorted(fields.keys()))
    secret = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    sig = hmac.new(secret, dcs.encode("utf-8"), hashlib.sha256).hexdigest()
    payload = dict(fields)
    payload["hash"] = sig
    return urlencode(payload)


def test_validate_telegram_init_data_success():
    bot_token = "123456:ABC-DEF"
    now = 1_750_000_000
    init_data = _sign(
        {
            "auth_date": str(now - 30),
            "user": json.dumps({"id": 4242, "username": "zahra", "first_name": "Zahra"}),
        },
        bot_token,
    )
    tg_user = validate_telegram_init_data(init_data, bot_token, max_age_seconds=3600, now_ts=now)
    assert tg_user.telegram_id == 4242
    assert tg_user.username == "zahra"
    assert tg_user.first_name == "Zahra"


def test_validate_telegram_init_data_rejects_expired_and_tampered():
    bot_token = "123456:ABC-DEF"
    now = 1_750_000_000
    expired = _sign(
        {"auth_date": str(now - 7200), "user": json.dumps({"id": 1})},
        bot_token,
    )
    with pytest.raises(AuthValidationError, match="expired"):
        validate_telegram_init_data(expired, bot_token, max_age_seconds=3600, now_ts=now)

    tampered = _sign(
        {"auth_date": str(now), "user": json.dumps({"id": 1})},
        bot_token,
    ) + "x"
    with pytest.raises(AuthValidationError, match="signature"):
        validate_telegram_init_data(tampered, bot_token, max_age_seconds=3600, now_ts=now)


def test_jwt_create_verify_and_expire():
    secret = "super-secret-signing-key-for-unit-tests"
    now = 1_750_000_000
    token = create_access_token(user_id=7, telegram_id=999, secret_key=secret, expires_minutes=10, now_ts=now)
    payload = decode_access_token(token, secret, now_ts=now + 60)
    assert payload["sub"] == "7"
    assert payload["tg_id"] == 999

    with pytest.raises(AuthValidationError, match="expired"):
        decode_access_token(token, secret, now_ts=now + 601)

    with pytest.raises(AuthValidationError, match="signature"):
        decode_access_token(token, "wrong-secret", now_ts=now + 60)


def test_title_generation_and_truncation():
    assert generate_conversation_title("  Hello\n   world!  ") == "Hello world!"
    assert generate_conversation_title("سلام، چطور می‌تونم پایتون یاد بگیرم؟") == "سلام، چطور می‌تونم پایتون یاد بگیرم؟"
    long_msg = "Explain the differences between asynchronous Python tasks and multithreading in web servers in detail"
    title = generate_conversation_title(long_msg, max_length=50)
    assert len(title) <= 50
    assert title.endswith("…")


def test_context_builder_filters_failed_and_enforces_limits():
    msgs = [
        SimpleNamespace(id=1, role="user", content="First question", status="completed"),
        SimpleNamespace(id=2, role="assistant", content="", status="failed"),
        SimpleNamespace(id=3, role="user", content="Second question", status="completed"),
        SimpleNamespace(id=4, role="assistant", content="Second answer", status="completed"),
        SimpleNamespace(id=5, role="user", content="Latest question", status="completed"),
        SimpleNamespace(id=6, role="assistant", content="", status="processing"),
    ]
    turns = build_model_context(msgs, up_to_user_message_id=5, max_messages=3, max_chars=500)
    assert [(t.role, t.content) for t in turns] == [
        ("user", "Second question"),
        ("assistant", "Second answer"),
        ("user", "Latest question"),
    ]


def test_gemma_thinking_level_mapping_and_thought_filtering():
    assert GemmaAIService.map_thinking_level("normal") == "minimal"
    assert GemmaAIService.map_thinking_level("high") == "high"
    with pytest.raises(AIServiceError):
        GemmaAIService.map_thinking_level("medium")

    fake_response = SimpleNamespace(
        candidates=[
            SimpleNamespace(
                content=SimpleNamespace(
                    parts=[
                        SimpleNamespace(text="internal reasoning", thought=True),
                        SimpleNamespace(text="Final clean answer.", thought=False),
                    ]
                )
            )
        ],
        text="Final clean answer.",
    )
    assert GemmaAIService._extract_response_text(fake_response) == "Final clean answer."


def test_gemma_build_thinking_config_handles_modern_and_outdated_sdks():
    # Case 1: Modern google-genai (>=3.12.0) with ThinkingLevel enum + ThinkingConfig.thinking_level
    class FakeThinkingLevel(str, enum.Enum):
        MINIMAL = "MINIMAL"
        HIGH = "HIGH"

    class ModernThinkingConfig(BaseModel):
        thinking_level: FakeThinkingLevel | str | None = None

    modern_types = SimpleNamespace(
        ThinkingConfig=ModernThinkingConfig,
        ThinkingLevel=FakeThinkingLevel,
    )
    cfg_normal = GemmaAIService._build_thinking_config(modern_types, "normal")
    cfg_high = GemmaAIService._build_thinking_config(modern_types, "high")
    assert cfg_normal.thinking_level == FakeThinkingLevel.MINIMAL
    assert cfg_high.thinking_level == FakeThinkingLevel.HIGH

    # Case 2: SDK with ThinkingConfig.thinking_level but no ThinkingLevel enum
    string_only_types = SimpleNamespace(ThinkingConfig=ModernThinkingConfig)
    cfg_str = GemmaAIService._build_thinking_config(string_only_types, "normal")
    assert cfg_str.thinking_level == "minimal"

    # Case 3: Outdated SDK (like 1.11.0) where ThinkingConfig lacks thinking_level
    class LegacyThinkingConfig(BaseModel):
        include_thoughts: bool | None = None
        thinking_budget: int | None = None

    legacy_types = SimpleNamespace(ThinkingConfig=LegacyThinkingConfig)
    with pytest.raises(AIServiceError) as exc_info:
        GemmaAIService._build_thinking_config(legacy_types, "normal")
    assert exc_info.value.code == "sdk_outdated"


def test_rate_limiter_sliding_window():
    clock = [100.0]
    limiter = SlidingWindowRateLimiter(max_requests=2, window_seconds=10, time_fn=lambda: clock[0])
    assert limiter.allow("u1") is True
    assert limiter.allow("u1") is True
    assert limiter.allow("u1") is False
    clock[0] = 111.0
    assert limiter.allow("u1") is True


def test_schemas_strip_whitespace_and_reject_empty():
    req = SendMessageRequest(content="   Hi Gemma   ")
    assert req.content == "Hi Gemma"
    with pytest.raises(Exception):
        SendMessageRequest(content="    ")
    assert TelegramAuthRequest(init_data="a=1").init_data == "a=1"
