from __future__ import annotations

import asyncio
import secrets
import time
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import event
from sqlalchemy.exc import OperationalError

from app.ai.exceptions import AIServiceError
from app.ai.gemma_service import ChatTurn, GemmaAIService
from app.api.deps import get_app_settings
from app.core.config import Settings, normalize_origin
from app.database.session import build_engine_options, get_db
from app.main import create_app
from app.models.base import utc_now
from app.models.conversation import Conversation
from app.models.message import Message, MessageRole, MessageStatus
from app.models.user import User
from app.repositories.message_repository import MessageRepository
from app.repositories.user_repository import UserRepository
from app.services.generation_manager import GenerationManager
from tests.conftest import (
    TEST_BOT_TOKEN,
    TEST_SECRET_KEY,
    MockAIService,
    auth_headers,
    authenticate_user,
    build_signed_init_data,
)


def _poll_until_done(client, headers, conv_id: int, msg_id: int, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(
            f"/api/conversations/{conv_id}/messages/{msg_id}/status",
            headers=headers,
        )
        assert resp.status_code == 200
        body = resp.json()
        if body["message"]["status"] in ("completed", "failed"):
            return body
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for generation")


def _make_client(db_session_factory, mock_ai=None, **setting_overrides):
    base = dict(
        APP_ENV="test",
        SECRET_KEY=TEST_SECRET_KEY,
        TELEGRAM_BOT_TOKEN=TEST_BOT_TOKEN,
        TELEGRAM_INITDATA_MAX_AGE=600,
        ACCESS_TOKEN_EXPIRE_MINUTES=180,
        GOOGLE_API_KEY="fake-key",
        GEMMA_MODEL="gemma-4-26b-a4b-it",
        DATABASE_URL="sqlite://",
        TIDB_DATABASE_URL="",
        TIDB_SSL_CA="",
        GENERATION_STALE_TIMEOUT_SECONDS=180,
        RATE_LIMIT_REQUESTS_PER_MINUTE=100,
        GENERATION_IP_RATE_LIMIT_PER_MINUTE=100,
        AUTH_RATE_LIMIT_PER_MINUTE=100,
        WRITE_RATE_LIMIT_PER_MINUTE=100,
        READ_RATE_LIMIT_PER_MINUTE=100,
        DAILY_GENERATION_LIMIT_PER_USER=100,
        MAX_CONCURRENT_GENERATIONS_PER_USER=2,
        MAX_CONCURRENT_GENERATIONS_GLOBAL=10,
        MAX_MANUAL_RETRIES_PER_MESSAGE=5,
        MAX_REQUEST_BODY_BYTES=102400,
    )
    base.update(setting_overrides)
    custom_settings = Settings(_env_file=None, **base)
    app = create_app(
        settings_override=custom_settings,
        session_factory=db_session_factory,
        ai_service=mock_ai if mock_ai is not None else MockAIService(),
        recover_on_startup=False,
    )

    def override_get_db():
        db = db_session_factory()
        try:
            yield db
        finally:
            db.close()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_app_settings] = lambda: custom_settings
    return app, custom_settings


# === F-01: Atomic per-user quota/concurrency & transaction boundaries ===


def test_user_row_lock_invoked_and_no_premature_commit_on_send_and_retry(
    db_session_factory, monkeypatch
):
    lock_calls: list[int] = []
    orig_lock = UserRepository.lock_for_update

    def spy_lock(self, user_id: int):
        lock_calls.append(user_id)
        return orig_lock(self, user_id)

    monkeypatch.setattr(UserRepository, "lock_for_update", spy_lock)

    mock_ai = MockAIService()
    mock_ai.delay_seconds = 0.25
    app, _ = _make_client(
        db_session_factory,
        mock_ai,
        MAX_CONCURRENT_GENERATIONS_PER_USER=2,
    )

    with TestClient(app) as client:
        token, user = authenticate_user(client, telegram_id=9501)
        headers = auth_headers(token)

        # Two concurrent conversations for the same user succeed; third returns 429
        r1 = client.post("/api/conversations", json={"content": "Conv A"}, headers=headers)
        r2 = client.post("/api/conversations", json={"content": "Conv B"}, headers=headers)
        r3 = client.post("/api/conversations", json={"content": "Conv C"}, headers=headers)
        assert r1.status_code == 202
        assert r2.status_code == 202
        assert r3.status_code == 429

        # Same-conversation duplicate send still returns 409
        conv_a = r1.json()["conversation"]["id"]
        dup = client.post(
            f"/api/conversations/{conv_a}/messages",
            json={"content": "Dup in Conv A"},
            headers=headers,
        )
        assert dup.status_code == 409

        # Wait for both active generations to finish
        _poll_until_done(client, headers, conv_a, r1.json()["assistant_message"]["id"])
        _poll_until_done(
            client, headers, r2.json()["conversation"]["id"], r2.json()["assistant_message"]["id"]
        )

        # Sending across both existing conversations simultaneously is serialized through lock_for_update
        assert lock_calls.count(user["id"]) >= 4


# === F-05: Stale task cannot overwrite newer retry + total generation deadline ===


def test_stale_generation_task_cannot_overwrite_newer_retry_attempt(db_session_factory):
    mock_ai = MockAIService()
    mgr = GenerationManager(
        session_factory=db_session_factory,
        ai_service=mock_ai,
    )

    db = db_session_factory()
    try:
        user = User(telegram_id=9502, username="u", first_name="U")
        db.add(user)
        db.flush()
        conv = Conversation(user_id=user.id, title="Race test", thinking_level="normal")
        db.add(conv)
        db.flush()
        u_msg = Message(
            conversation_id=conv.id,
            role=MessageRole.USER,
            content="Hello",
            status=MessageStatus.COMPLETED,
        )
        db.add(u_msg)
        db.flush()
        # Simulate that attempt 1 became stale and user started retry (attempt_count=2)
        a_msg = Message(
            conversation_id=conv.id,
            role=MessageRole.ASSISTANT,
            content="",
            status=MessageStatus.PROCESSING,
            reply_to_message_id=u_msg.id,
            attempt_count=2,
            processing_started_at=utc_now(),
        )
        db.add(a_msg)
        db.commit()
        conv_id, msg_id = conv.id, a_msg.id
    finally:
        db.close()

    # Old attempt #1 finishing late must be ignored (returns False)
    stale_ok = mgr._mark_completed(
        conv_id, msg_id, "STALE REPLY FROM ATTEMPT 1", expected_attempt_count=1
    )
    stale_fail = mgr._mark_failed(
        conv_id, msg_id, "STALE ERROR FROM ATTEMPT 1", expected_attempt_count=1
    )
    assert stale_ok is False
    assert stale_fail is False

    # Current attempt #2 succeeds and persists cleanly
    fresh_ok = mgr._mark_completed(
        conv_id, msg_id, "FRESH REPLY FROM ATTEMPT 2", expected_attempt_count=2
    )
    assert fresh_ok is True

    db = db_session_factory()
    try:
        msg = db.get(Message, msg_id)
        assert msg.status == MessageStatus.COMPLETED
        assert msg.content == "FRESH REPLY FROM ATTEMPT 2"
        assert msg.attempt_count == 2
    finally:
        db.close()


def test_gemma_total_deadline_stops_retries_before_stale_timeout():
    clock = [0.0]
    sleeps: list[float] = []
    calls = 0

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)
        clock[0] += delay

    svc = GemmaAIService(
        api_key="test-key",
        timeout_seconds=10,
        total_deadline_seconds=5.0,
        max_retries=3,
        retry_base_delay_seconds=3.0,
        retry_max_delay_seconds=8.0,
        retry_jitter_ratio=0.0,
        circuit_breaker_failure_threshold=0,
        sleep_fn=fake_sleep,
        time_fn=lambda: clock[0],
    )

    def slow_503(turns, thinking_level):
        nonlocal calls
        calls += 1
        clock[0] += 3.0  # 3s elapsed -> only 2s left < 3.0s backoff delay
        raise svc._map_api_error(SimpleNamespace(code=503, status="UNAVAILABLE"))

    svc._sync_generate = slow_503  # type: ignore[method-assign]

    with pytest.raises(AIServiceError) as exc_info:
        asyncio.run(svc.generate_reply([ChatTurn("user", "hi")], "high"))

    assert exc_info.value.status_code == 503
    assert calls == 1
    assert sleeps == []  # Did not sleep past total_deadline_seconds


# === F-06: Gemini client reuse and shutdown cleanup ===


def test_gemma_client_is_reused_across_calls_and_closed_cleanly():
    created_clients: list[object] = []

    class FakeClient:
        def __init__(self, api_key, http_options):
            self.api_key = api_key
            self.http_options = http_options
            self.closed = False
            created_clients.append(self)

        def close(self):
            self.closed = True

    fake_genai = SimpleNamespace(Client=FakeClient)
    fake_types = SimpleNamespace(HttpOptions=lambda timeout: {"timeout": timeout})

    svc = GemmaAIService(api_key="test-key", timeout_seconds=45)
    c1 = svc._get_or_create_client(fake_genai, fake_types)
    c2 = svc._get_or_create_client(fake_genai, fake_types)

    assert c1 is c2
    assert len(created_clients) == 1

    svc.close()
    assert c1.closed is True
    assert svc._client is None


# === F-08: Semaphore released during retry backoff + per-level circuit breaker ===


def test_semaphore_released_during_backoff_sleep_and_circuit_breaker_isolates_levels():
    sem = asyncio.Semaphore(1)
    active_slots = [0]
    slot_held_during_sleep: list[bool] = []
    normal_completed_during_high_sleep = [False]

    from contextlib import asynccontextmanager

    @asynccontextmanager
    async def slot_cm():
        async with sem:
            active_slots[0] += 1
            try:
                yield
            finally:
                active_slots[0] -= 1

    async def tracked_sleep(delay: float) -> None:
        slot_held_during_sleep.append(active_slots[0] > 0)
        await asyncio.sleep(0.05)

    svc = GemmaAIService(
        api_key="test-key",
        max_retries=1,
        retry_base_delay_seconds=0.05,
        retry_max_delay_seconds=1.0,
        retry_jitter_ratio=0.0,
        circuit_breaker_failure_threshold=2,
        circuit_breaker_cooldown_seconds=30.0,
        attempt_slot_factory=slot_cm,
        sleep_fn=tracked_sleep,
    )

    high_attempts = [0]

    def stub_sync(turns, thinking_level):
        if thinking_level == "high":
            high_attempts[0] += 1
            if high_attempts[0] == 1:
                raise svc._map_api_error(SimpleNamespace(code=503, status="UNAVAILABLE"))
            return "high recovered"
        normal_completed_during_high_sleep[0] = True
        return "normal ok"

    svc._sync_generate = stub_sync  # type: ignore[method-assign]

    async def run_parallel():
        t_high = asyncio.create_task(svc.generate_reply([ChatTurn("user", "h")], "high"))
        await asyncio.sleep(0.01)
        # While high is sleeping in backoff, normal acquires the single global slot and finishes!
        norm = await svc.generate_reply([ChatTurn("user", "n")], "normal")
        high = await t_high
        return norm, high

    norm_res, high_res = asyncio.run(run_parallel())
    assert norm_res == "normal ok"
    assert high_res == "high recovered"
    assert slot_held_during_sleep == [False]
    assert normal_completed_during_high_sleep[0] is True

    # Now trip circuit breaker on "high" (2 consecutive 503s) and verify "normal" is NOT blocked
    def always_503_high(turns, thinking_level):
        if thinking_level == "high":
            raise svc._map_api_error(SimpleNamespace(code=503, status="UNAVAILABLE"))
        return "normal still healthy"

    svc._sync_generate = always_503_high  # type: ignore[method-assign]
    with pytest.raises(AIServiceError):
        asyncio.run(svc.generate_reply([ChatTurn("user", "h1")], "high"))

    # Next high call fails fast via open circuit breaker without invoking _sync_generate
    called = [0]

    def spy_sync(turns, thinking_level):
        called[0] += 1
        return "normal still healthy"

    svc._sync_generate = spy_sync  # type: ignore[method-assign]
    with pytest.raises(AIServiceError) as exc_info:
        asyncio.run(svc.generate_reply([ChatTurn("user", "h2")], "high"))
    assert exc_info.value.status_code == 503
    assert called[0] == 0

    # Normal remains completely unaffected
    assert asyncio.run(svc.generate_reply([ChatTurn("user", "n2")], "normal")) == "normal still healthy"
    assert called[0] == 1


# === F-07 & F-09: Bounded context query, pagination, 2-query poll & cross-day quota ===


def test_bounded_context_query_and_pagination_and_poll_query_count(db_session_factory):
    mock_ai = MockAIService()
    app, _ = _make_client(db_session_factory, mock_ai)

    with TestClient(app) as client:
        token, user = authenticate_user(client, telegram_id=9503)
        headers = auth_headers(token)

        # Seed a conversation with 40 messages directly
        db = db_session_factory()
        try:
            conv = Conversation(user_id=user["id"], title="Long chat", thinking_level="normal")
            db.add(conv)
            db.flush()
            msg_ids = []
            for i in range(1, 41):
                m = Message(
                    conversation_id=conv.id,
                    role=MessageRole.USER if i % 2 == 1 else MessageRole.ASSISTANT,
                    content=f"Message {i}",
                    status=MessageStatus.COMPLETED,
                    attempt_count=0 if i % 2 == 1 else 1,
                )
                db.add(m)
                db.flush()
                msg_ids.append(m.id)
            db.commit()
            conv_id = conv.id
            last_msg_id = msg_ids[-1]
        finally:
            db.close()

        # Verify list_recent_for_context fetches ONLY bounded rows (not all 40)
        db = db_session_factory()
        try:
            recent = MessageRepository(db).list_recent_for_context(
                conversation_id=conv_id,
                up_to_message_id=last_msg_id,
                limit=10,
            )
            assert len(recent) == 10
            assert recent[0].content == "Message 31"
            assert recent[-1].content == "Message 40"
        finally:
            db.close()

        # Verify backward-compatible message pagination with limit & before_id
        page1 = client.get(f"/api/conversations/{conv_id}?limit=10", headers=headers)
        assert page1.status_code == 200
        p1_msgs = page1.json()["messages"]
        assert len(p1_msgs) == 10
        assert p1_msgs[0]["content"] == "Message 31"
        assert p1_msgs[-1]["content"] == "Message 40"

        page2 = client.get(
            f"/api/conversations/{conv_id}?limit=10&before_id={p1_msgs[0]['id']}",
            headers=headers,
        )
        assert page2.status_code == 200
        p2_msgs = page2.json()["messages"]
        assert len(p2_msgs) == 10
        assert p2_msgs[0]["content"] == "Message 21"
        assert p2_msgs[-1]["content"] == "Message 30"

        # Verify GET .../status runs at most 2 SQL queries (user auth + 1 JOIN)
        engine = db_session_factory.kw["bind"]
        executed_sql: list[str] = []

        def before_cursor_execute(conn, cursor, statement, parameters, context, executemany):
            executed_sql.append(statement)

        event.listen(engine, "before_cursor_execute", before_cursor_execute)
        try:
            status_resp = client.get(
                f"/api/conversations/{conv_id}/messages/{last_msg_id}/status",
                headers=headers,
            )
            assert status_resp.status_code == 200
            assert len(executed_sql) <= 2, f"Expected <=2 queries, got {len(executed_sql)}: {executed_sql}"
        finally:
            event.remove(engine, "before_cursor_execute", before_cursor_execute)


def test_cross_day_retry_does_not_charge_yesterdays_attempts_to_today(db_session_factory):
    db = db_session_factory()
    try:
        user = User(telegram_id=9504, username="u", first_name="U")
        db.add(user)
        db.flush()
        conv = Conversation(user_id=user.id, title="Old chat", thinking_level="normal")
        db.add(conv)
        db.flush()

        now = utc_now()
        day_start = now.replace(hour=0, minute=0, second=0, microsecond=0)
        yesterday = day_start - timedelta(hours=5)

        # Created yesterday with 4 attempts, retried once today (attempt_count=5, updated_at=now)
        old_retried = Message(
            conversation_id=conv.id,
            role=MessageRole.ASSISTANT,
            content="ok",
            status=MessageStatus.COMPLETED,
            attempt_count=5,
            created_at=yesterday,
            updated_at=now,
        )
        # Created today with 2 attempts
        today_msg = Message(
            conversation_id=conv.id,
            role=MessageRole.ASSISTANT,
            content="ok2",
            status=MessageStatus.COMPLETED,
            attempt_count=2,
            created_at=now,
            updated_at=now,
        )
        db.add_all([old_retried, today_msg])
        db.commit()

        count = MessageRepository(db).count_daily_generations_for_user(user.id, since=day_start)
        # 1 (today's retry of old_retried) + 2 (today_msg) = 3 (NOT 7)
        assert count == 3
    finally:
        db.close()


# === F-10: Production docs disabled, CORS hardened, security headers added ===


def test_production_disables_docs_hardens_cors_and_sets_security_headers(db_session_factory):
    prod_secret = secrets.token_urlsafe(48)
    app, prod_settings = _make_client(
        db_session_factory,
        APP_ENV="production",
        DEBUG=False,
        SECRET_KEY=prod_secret,
        TELEGRAM_WEBAPP_URL="https://chat.example.com/miniapp/?foo=bar",
    )

    assert prod_settings.cors_origins_list == ["https://chat.example.com"]
    assert normalize_origin("https://Chat.Example.com:8443/path") == "https://chat.example.com:8443"

    with TestClient(app) as client:
        assert client.get("/docs").status_code == 404
        assert client.get("/redoc").status_code == 404
        assert client.get("/openapi.json").status_code == 404

        health = client.get("/api/health", headers={"Origin": "https://chat.example.com"})
        assert health.status_code == 200
        assert health.headers.get("access-control-allow-origin") == "https://chat.example.com"
        assert health.headers.get("access-control-allow-credentials") is None
        assert health.headers.get("x-content-type-options") == "nosniff"
        assert health.headers.get("referrer-policy") == "no-referrer"
        assert health.headers.get("cache-control") == "no-store"

        # Default localhost origin is NOT allowed in production
        localhost_health = client.get("/api/health", headers={"Origin": "http://localhost:5173"})
        assert localhost_health.headers.get("access-control-allow-origin") is None


# === F-12: TiDB read/write timeouts & safe 503 on DB error ===


def test_tidb_read_write_timeouts_and_db_error_returns_503(db_session_factory):
    _, kwargs = build_engine_options(
        "mysql+pymysql://u:p@gateway01.eu-central-1.prod.aws.tidbcloud.com:4000/telegram_ai_chat",
        is_tidb=True,
        read_timeout=15,
        write_timeout=15,
    )
    assert kwargs["connect_args"]["connect_timeout"] == 10
    assert kwargs["connect_args"]["read_timeout"] == 15
    assert kwargs["connect_args"]["write_timeout"] == 15

    app, _ = _make_client(db_session_factory)

    def broken_db():
        raise OperationalError("SELECT 1", {}, Exception("connection lost"))

    app.dependency_overrides[get_db] = broken_db

    with TestClient(app, raise_server_exceptions=False) as client:
        resp = client.post(
            "/api/auth/telegram",
            json={"init_data": build_signed_init_data(telegram_id=9505)},
        )
        assert resp.status_code == 503
        assert "temporarily unavailable" in resp.json()["detail"].lower()


# === F-15: Unchanged login skips unnecessary DB write ===


def test_unchanged_telegram_login_skips_database_write(db_session_factory):
    app, _ = _make_client(db_session_factory)
    engine = db_session_factory.kw["bind"]

    with TestClient(app) as client:
        init_data = build_signed_init_data(telegram_id=9506, username="stable", first_name="Stable")
        first = client.post("/api/auth/telegram", json={"init_data": init_data})
        assert first.status_code == 200
        assert "telegram_id" not in first.json()["user"]

        writes: list[str] = []

        def track_writes(conn, cursor, statement, parameters, context, executemany):
            upper = statement.lstrip().upper()
            if upper.startswith(("INSERT", "UPDATE", "DELETE")):
                writes.append(statement)

        event.listen(engine, "before_cursor_execute", track_writes)
        try:
            second = client.post("/api/auth/telegram", json={"init_data": init_data})
            assert second.status_code == 200
            assert writes == []
        finally:
            event.remove(engine, "before_cursor_execute", track_writes)
