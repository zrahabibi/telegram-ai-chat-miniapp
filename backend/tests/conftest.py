from __future__ import annotations

import asyncio
import hashlib
import hmac
import json
import time
from typing import Callable, Optional, Sequence
from urllib.parse import urlencode

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.ai.exceptions import AIServiceError
from app.ai.gemma_service import ChatTurn
from app.api.deps import get_app_settings
from app.core.config import Settings
from app.database.session import get_db
from app.main import create_app
from app.models.base import Base

TEST_BOT_TOKEN = "999888777:TEST_BOT_TOKEN_FOR_AUTOMATED_TESTS"
TEST_SECRET_KEY = "test-secret-key-at-least-32-characters-long-12345"


def build_signed_init_data(
    telegram_id: int,
    username: str = "testuser",
    first_name: str = "Test",
    bot_token: str = TEST_BOT_TOKEN,
    auth_date: Optional[int] = None,
) -> str:
    ts = int(time.time()) if auth_date is None else auth_date
    user_json = json.dumps(
        {"id": telegram_id, "username": username, "first_name": first_name},
        separators=(",", ":"),
    )
    fields = {
        "auth_date": str(ts),
        "query_id": "AAHdF6IQAAAAAN0XohDhrOrc",
        "user": user_json,
    }
    data_check_string = "\n".join(f"{k}={fields[k]}" for k in sorted(fields.keys()))
    secret_key = hmac.new(b"WebAppData", bot_token.encode("utf-8"), hashlib.sha256).digest()
    signature = hmac.new(secret_key, data_check_string.encode("utf-8"), hashlib.sha256).hexdigest()
    fields["hash"] = signature
    return urlencode(fields)


class MockAIService:
    def __init__(self) -> None:
        self.calls: list[dict] = []
        self.next_reply: str = "Mocked Gemma 4 reply"
        self.next_error: Optional[Exception] = None
        self.delay_seconds: float = 0.0
        self.gate_event: Optional[asyncio.Event] = None
        self.custom_handler: Optional[Callable[[Sequence[ChatTurn], str], str]] = None

    async def generate_reply(
        self,
        turns: Sequence[ChatTurn],
        thinking_level: str,
    ) -> str:
        self.calls.append({"turns": list(turns), "thinking_level": thinking_level})
        if self.gate_event is not None:
            await self.gate_event.wait()
        if self.delay_seconds > 0:
            await asyncio.sleep(self.delay_seconds)
        if self.next_error is not None:
            err = self.next_error
            raise err
        if self.custom_handler is not None:
            return self.custom_handler(turns, thinking_level)
        return self.next_reply


@pytest.fixture
def test_settings() -> Settings:
    return Settings(
        APP_ENV="test",
        SECRET_KEY=TEST_SECRET_KEY,
        TELEGRAM_BOT_TOKEN=TEST_BOT_TOKEN,
        TELEGRAM_INITDATA_MAX_AGE=600,
        ACCESS_TOKEN_EXPIRE_MINUTES=180,
        GOOGLE_API_KEY="fake-key-for-tests",
        GEMMA_MODEL="gemma-4-26b-a4b-it",
        DATABASE_URL="sqlite://",
        TIDB_DATABASE_URL="",
        TIDB_SSL_CA="",
        GENERATION_STALE_TIMEOUT_SECONDS=60,
        RATE_LIMIT_REQUESTS_PER_MINUTE=1000,
        GENERATION_IP_RATE_LIMIT_PER_MINUTE=1000,
        AUTH_RATE_LIMIT_PER_MINUTE=1000,
        WRITE_RATE_LIMIT_PER_MINUTE=1000,
        READ_RATE_LIMIT_PER_MINUTE=1000,
        DAILY_GENERATION_LIMIT_PER_USER=1000,
        MAX_CONCURRENT_GENERATIONS_PER_USER=10,
        MAX_CONCURRENT_GENERATIONS_GLOBAL=50,
        MAX_MANUAL_RETRIES_PER_MESSAGE=5,
        MAX_REQUEST_BODY_BYTES=102400,
    )


@pytest.fixture
def db_session_factory(tmp_path):
    db_file = tmp_path / "test_chat.db"
    engine = create_engine(
        f"sqlite:///{db_file}",
        connect_args={"check_same_thread": False, "timeout": 30},
    )
    Base.metadata.create_all(bind=engine)
    factory = sessionmaker(autocommit=False, autoflush=False, bind=engine)
    yield factory
    Base.metadata.drop_all(bind=engine)
    engine.dispose()


@pytest.fixture
def mock_ai() -> MockAIService:
    return MockAIService()


@pytest.fixture
def app_and_client(test_settings, db_session_factory, mock_ai):
    app = create_app(
        settings_override=test_settings,
        session_factory=db_session_factory,
        ai_service=mock_ai,
        recover_on_startup=False,
    )

    def override_get_db():
        db = db_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: test_settings

    with TestClient(app) as client:
        yield app, client


def authenticate_user(
    client: TestClient,
    telegram_id: int,
    username: str = "alice",
    first_name: str = "Alice",
) -> tuple[str, dict]:
    init_data = build_signed_init_data(
        telegram_id=telegram_id,
        username=username,
        first_name=first_name,
    )
    resp = client.post("/api/auth/telegram", json={"init_data": init_data})
    assert resp.status_code == 200, resp.text
    body = resp.json()
    return body["access_token"], body["user"]


def auth_headers(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}
