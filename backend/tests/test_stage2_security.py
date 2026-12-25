from __future__ import annotations

import asyncio
import enum
import json
import time
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from pydantic import BaseModel, ValidationError

from app.ai.exceptions import AIServiceError
from app.ai.gemma_service import GemmaAIService
from app.api.deps import get_app_settings
from app.core.config import Settings
from app.core.rate_limit import SlidingWindowRateLimiter, extract_client_ip
from app.core.security import (
    AuthValidationError,
    create_access_token,
    decode_access_token,
    validate_telegram_init_data,
)
from app.database.session import get_db
from app.main import create_app
from tests.conftest import (
    TEST_BOT_TOKEN,
    TEST_SECRET_KEY,
    MockAIService,
    auth_headers,
    authenticate_user,
    build_signed_init_data,
)


def _make_custom_client(db_session_factory, mock_ai: MockAIService, **setting_overrides):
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
        GENERATION_STALE_TIMEOUT_SECONDS=60,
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
    app.dependency_overrides[get_app_settings] = lambda: custom_settings
    return app, custom_settings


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


async def _run_raw_asgi_streamed_request(
    app,
    method: str,
    path: str,
    headers: list[tuple[bytes, bytes]],
    chunks: list[bytes],
) -> tuple[int, dict[bytes, bytes], dict, int]:
    """
    Invoke the real ASGI app directly with a true multi-chunk `more_body=True` stream
    and no Content-Length header, returning (status, headers, json_body, chunks_consumed).
    """
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": method,
        "scheme": "http",
        "path": path,
        "raw_path": path.encode("ascii"),
        "query_string": b"",
        "headers": headers,
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    chunks_consumed = 0
    sent_messages: list[dict] = []

    async def receive():
        nonlocal chunks_consumed
        if chunks_consumed < len(chunks):
            chunk = chunks[chunks_consumed]
            chunks_consumed += 1
            return {
                "type": "http.request",
                "body": chunk,
                "more_body": chunks_consumed < len(chunks),
            }
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(message):
        sent_messages.append(message)

    await app(scope, receive, send)

    start_msg = next(m for m in sent_messages if m["type"] == "http.response.start")
    resp_headers = {k.lower(): v for k, v in start_msg.get("headers", [])}
    raw_body = b"".join(
        m.get("body", b"") for m in sent_messages if m["type"] == "http.response.body"
    )
    parsed_body = json.loads(raw_body.decode("utf-8")) if raw_body else {}
    return start_msg["status"], resp_headers, parsed_body, chunks_consumed


# === 1. Gemini API Usage Controls ===


def test_gemma_max_output_tokens_matches_thinking_level():
    class FakeThinkingLevel(str, enum.Enum):
        MINIMAL = "MINIMAL"
        HIGH = "HIGH"

    class FakeThinkingConfig(BaseModel):
        thinking_level: FakeThinkingLevel | str | None = None

    class FakeGenerateContentConfig(BaseModel):
        system_instruction: str | None = None
        thinking_config: FakeThinkingConfig | None = None
        max_output_tokens: int | None = None

    fake_types = SimpleNamespace(
        ThinkingLevel=FakeThinkingLevel,
        ThinkingConfig=FakeThinkingConfig,
        GenerateContentConfig=FakeGenerateContentConfig,
    )

    svc = GemmaAIService(
        api_key="test",
        max_output_tokens_normal=2048,
        max_output_tokens_high=4096,
    )
    cfg_normal = svc._build_generate_config(fake_types, "normal")
    cfg_high = svc._build_generate_config(fake_types, "high")

    assert cfg_normal.max_output_tokens == 2048
    assert cfg_normal.thinking_config.thinking_level == FakeThinkingLevel.MINIMAL
    assert cfg_high.max_output_tokens == 4096
    assert cfg_high.thinking_config.thinking_level == FakeThinkingLevel.HIGH


def test_daily_generation_quota_persists_in_db_and_enforces_429(db_session_factory):
    mock_ai = MockAIService()
    app, _ = _make_custom_client(
        db_session_factory,
        mock_ai,
        DAILY_GENERATION_LIMIT_PER_USER=2,
    )
    with TestClient(app) as client:
        token, _ = authenticate_user(client, telegram_id=8101)
        headers = auth_headers(token)

        r1 = client.post("/api/conversations", json={"content": "Msg 1"}, headers=headers)
        assert r1.status_code == 202
        _poll_until_done(
            client, headers, r1.json()["conversation"]["id"], r1.json()["assistant_message"]["id"]
        )

        r2 = client.post("/api/conversations", json={"content": "Msg 2"}, headers=headers)
        assert r2.status_code == 202
        _poll_until_done(
            client, headers, r2.json()["conversation"]["id"], r2.json()["assistant_message"]["id"]
        )

        # 3rd generation on same UTC day must be blocked with HTTP 429
        r3 = client.post("/api/conversations", json={"content": "Msg 3"}, headers=headers)
        assert r3.status_code == 429
        assert "daily" in r3.json()["detail"].lower()

    # Simulate server restart with a brand new app instance on the same DB:
    # daily quota must STILL be enforced because it lives in DB, not RAM!
    app2, _ = _make_custom_client(
        db_session_factory,
        MockAIService(),
        DAILY_GENERATION_LIMIT_PER_USER=2,
    )
    with TestClient(app2) as client2:
        token_after_restart, _ = authenticate_user(client2, telegram_id=8101)
        r4 = client2.post(
            "/api/conversations",
            json={"content": "After restart"},
            headers=auth_headers(token_after_restart),
        )
        assert r4.status_code == 429


def test_per_user_and_global_concurrent_generation_limits(db_session_factory):
    mock_ai = MockAIService()
    mock_ai.delay_seconds = 0.35
    app, _ = _make_custom_client(
        db_session_factory,
        mock_ai,
        MAX_CONCURRENT_GENERATIONS_PER_USER=2,
        MAX_CONCURRENT_GENERATIONS_GLOBAL=3,
    )
    with TestClient(app) as client:
        token_a, _ = authenticate_user(client, telegram_id=8201, username="uA")
        token_b, _ = authenticate_user(client, telegram_id=8202, username="uB")
        headers_a = auth_headers(token_a)
        headers_b = auth_headers(token_b)

        # User A starts 2 concurrent conversations -> allowed
        a1 = client.post("/api/conversations", json={"content": "A1"}, headers=headers_a)
        a2 = client.post("/api/conversations", json={"content": "A2"}, headers=headers_a)
        assert a1.status_code == 202
        assert a2.status_code == 202

        # User A starts 3rd concurrent conversation -> 429 per-user concurrency limit
        a3 = client.post("/api/conversations", json={"content": "A3"}, headers=headers_a)
        assert a3.status_code == 429

        # User B starts 1st conversation -> allowed (global active becomes 3)
        b1 = client.post("/api/conversations", json={"content": "B1"}, headers=headers_b)
        assert b1.status_code == 202

        # User B starts 2nd conversation -> 429 global concurrency limit (3 active globally)
        b2 = client.post("/api/conversations", json={"content": "B2"}, headers=headers_b)
        assert b2.status_code == 429

        # Wait for all 3 active tasks to complete cleanly
        for hdr, resp in ((headers_a, a1), (headers_a, a2), (headers_b, b1)):
            body = resp.json()
            done = _poll_until_done(
                client, hdr, body["conversation"]["id"], body["assistant_message"]["id"]
            )
            assert done["message"]["status"] == "completed"


def test_manual_retry_limit_blocks_excessive_retries(db_session_factory):
    mock_ai = MockAIService()
    mock_ai.next_error = AIServiceError(
        code="service_unavailable",
        user_message="Temporarily unavailable",
        retryable=True,
        status_code=503,
    )
    app, _ = _make_custom_client(
        db_session_factory,
        mock_ai,
        MAX_MANUAL_RETRIES_PER_MESSAGE=2,
    )
    with TestClient(app) as client:
        token, _ = authenticate_user(client, telegram_id=8301)
        headers = auth_headers(token)

        c = client.post("/api/conversations", json={"content": "Will fail"}, headers=headers).json()
        conv_id = c["conversation"]["id"]
        asst_id = c["assistant_message"]["id"]
        _poll_until_done(client, headers, conv_id, asst_id)

        # Manual retry #1 and #2 allowed
        for expected_attempt in (2, 3):
            r = client.post(f"/api/conversations/{conv_id}/messages/{asst_id}/retry", headers=headers)
            assert r.status_code == 202
            assert r.json()["message"]["attempt_count"] == expected_attempt
            _poll_until_done(client, headers, conv_id, asst_id)

        # Manual retry #3 exceeds MAX_MANUAL_RETRIES_PER_MESSAGE=2 -> 429
        r_blocked = client.post(
            f"/api/conversations/{conv_id}/messages/{asst_id}/retry", headers=headers
        )
        assert r_blocked.status_code == 429
        assert "maximum retry" in r_blocked.json()["detail"].lower()


# === 2. API Rate Limiting & Safe Reverse Proxy IP Extraction ===


def test_extract_client_ip_prevents_xff_spoofing():
    # Local / untrusted mode ignores X-Forwarded-For completely
    assert (
        extract_client_ip(
            peer_host="127.0.0.1",
            x_forwarded_for="1.2.3.4",
            trust_proxy_headers=False,
        )
        == "127.0.0.1"
    )

    # Untrusted public peer cannot spoof X-Forwarded-For even when trust_proxy_headers=True
    assert (
        extract_client_ip(
            peer_host="198.51.100.20",
            x_forwarded_for="203.0.113.9",
            trust_proxy_headers=True,
        )
        == "198.51.100.20"
    )

    # Behind trusted Render proxy (10.x / 100.64.x), rightmost IP is selected (spoofed left IP ignored)
    assert (
        extract_client_ip(
            peer_host="100.64.0.12",
            x_forwarded_for="9.9.9.9, 203.0.113.42",
            trust_proxy_headers=True,
            trusted_proxy_hops=1,
        )
        == "203.0.113.42"
    )

    # Malformed X-Forwarded-For falls back safely to peer IP
    assert (
        extract_client_ip(
            peer_host="10.0.0.5",
            x_forwarded_for="not-an-ip",
            trust_proxy_headers=True,
            trusted_proxy_hops=1,
        )
        == "10.0.0.5"
    )


def test_auth_and_endpoint_rate_limits_return_429_with_retry_after(db_session_factory):
    mock_ai = MockAIService()
    app, _ = _make_custom_client(
        db_session_factory,
        mock_ai,
        AUTH_RATE_LIMIT_PER_MINUTE=2,
        WRITE_RATE_LIMIT_PER_MINUTE=2,
        READ_RATE_LIMIT_PER_MINUTE=3,
    )
    with TestClient(app) as client:
        valid_init = build_signed_init_data(telegram_id=8401)
        r1 = client.post("/api/auth/telegram", json={"init_data": valid_init})
        assert r1.status_code == 200
        token = r1.json()["access_token"]
        headers = auth_headers(token)

        r2 = client.post("/api/auth/telegram", json={"init_data": valid_init})
        assert r2.status_code == 200

        # 3rd auth call within 1 minute -> 429 + Retry-After header
        r3 = client.post("/api/auth/telegram", json={"init_data": valid_init})
        assert r3.status_code == 429
        assert "retry-after" in r3.headers

        # Write endpoint rate limit (2/min)
        for _ in range(2):
            rw = client.patch(
                "/api/auth/me/thinking-level",
                json={"thinking_level": "high"},
                headers=headers,
            )
            assert rw.status_code == 200
        rw3 = client.patch(
            "/api/auth/me/thinking-level",
            json={"thinking_level": "normal"},
            headers=headers,
        )
        assert rw3.status_code == 429

        # Read endpoint rate limit (3/min)
        for _ in range(3):
            rr = client.get("/api/auth/me", headers=headers)
            assert rr.status_code == 200
        rr4 = client.get("/api/auth/me", headers=headers)
        assert rr4.status_code == 429


# === 3. HTTP Request Body Size Limit (413) ===


def test_request_body_size_limit_returns_413_while_allowing_normal_and_persian_messages(
    db_session_factory,
):
    mock_ai = MockAIService()
    app, _ = _make_custom_client(
        db_session_factory,
        mock_ai,
        MAX_REQUEST_BODY_BYTES=102400,
    )
    with TestClient(app) as client:
        token, _ = authenticate_user(client, telegram_id=8501)
        headers = auth_headers(token)

        # 1. Full 16,000-character Persian message (~32 KB UTF-8) must succeed (not 413)
        persian_max = "س" * 16000
        ok_resp = client.post(
            "/api/conversations",
            json={"content": persian_max},
            headers=headers,
        )
        assert ok_resp.status_code == 202
        _poll_until_done(
            client,
            headers,
            ok_resp.json()["conversation"]["id"],
            ok_resp.json()["assistant_message"]["id"],
        )

        # 2. Oversized body with Content-Length (> 100 KB) must be rejected with HTTP 413
        oversized_payload = json.dumps({"content": "a" * 110000}).encode("utf-8")
        too_big = client.post(
            "/api/conversations",
            content=oversized_payload,
            headers={**headers, "Content-Type": "application/json"},
        )
        assert too_big.status_code == 413
        assert "too large" in too_big.json()["detail"].lower()

        # 3. Chunked request via HTTPX/TestClient (no Content-Length) must return HTTP 413
        def chunk_gen():
            yield b'{"content":"'
            for _ in range(110):
                yield b"b" * 1024
            yield b'"}'

        chunked_resp = client.post(
            "/api/conversations",
            content=chunk_gen(),
            headers={
                **headers,
                "Content-Type": "application/json",
                "Origin": "http://localhost:5173",
            },
        )
        assert chunked_resp.status_code == 413
        assert "too large" in chunked_resp.json()["detail"].lower()
        assert chunked_resp.headers.get("access-control-allow-origin") == "http://localhost:5173"

    # 4. True multi-chunk ASGI streaming (more_body=True, NO Content-Length) directly against app:
    #    - Must abort immediately once 102,400 bytes are exceeded (not consume all 20 chunks).
    #    - Must return HTTP 413 with JSON detail and preserve CORS headers.
    oversized_chunks = [b'{"content":"'] + [b"x" * 16384 for _ in range(20)] + [b'"}']
    asgi_headers = [
        (b"host", b"testserver"),
        (b"content-type", b"application/json"),
        (b"transfer-encoding", b"chunked"),
        (b"origin", b"http://localhost:5173"),
        (b"authorization", f"Bearer {token}".encode("ascii")),
    ]
    status_413, headers_413, body_413, consumed = asyncio.run(
        _run_raw_asgi_streamed_request(
            app=app,
            method="POST",
            path="/api/conversations",
            headers=asgi_headers,
            chunks=oversized_chunks,
        )
    )
    assert status_413 == 413
    assert "too large" in body_413["detail"].lower()
    assert headers_413.get(b"access-control-allow-origin") == b"http://localhost:5173"
    # 12 + 6*16384 = 98,316 <= 102,400; 7th data chunk (8th chunk total) pushes to 114,700 -> stops early!
    assert consumed == 8

    # 5. Valid multi-chunk ASGI streamed request (more_body=True, NO Content-Length) must be replayed intact
    valid_stream_chunks = [b'{"think', b'ing_level":', b'"high"}']
    status_ok, _, body_ok, consumed_ok = asyncio.run(
        _run_raw_asgi_streamed_request(
            app=app,
            method="PATCH",
            path="/api/auth/me/thinking-level",
            headers=asgi_headers,
            chunks=valid_stream_chunks,
        )
    )
    assert status_ok == 200
    assert consumed_ok == 3
    assert body_ok["default_thinking_level"] == "high"


# === 4. Shortened JWT & Telegram initData Lifetimes + Time Edge Cases ===


def test_default_jwt_and_initdata_lifetimes_and_time_edge_cases():
    defaults = Settings(_env_file=None)
    assert 120 <= defaults.ACCESS_TOKEN_EXPIRE_MINUTES <= 240  # 3 hours (180 min)
    assert 300 <= defaults.TELEGRAM_INITDATA_MAX_AGE <= 600   # 10 minutes (600 sec)

    # Zero or negative settings are rejected
    with pytest.raises(ValidationError):
        Settings(_env_file=None, TELEGRAM_INITDATA_MAX_AGE=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, TELEGRAM_INITDATA_MAX_AGE=-10)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ACCESS_TOKEN_EXPIRE_MINUTES=0)
    with pytest.raises(ValidationError):
        Settings(_env_file=None, ACCESS_TOKEN_EXPIRE_MINUTES=-5)

    now = 1_750_000_000
    bot_token = TEST_BOT_TOKEN

    # Zero, negative, future, and >600s expired auth_date are rejected
    for bad_ts in (0, -50, now + 120, now - 601):
        bad_init = build_signed_init_data(telegram_id=8601, bot_token=bot_token, auth_date=bad_ts)
        with pytest.raises(AuthValidationError):
            validate_telegram_init_data(bad_init, bot_token=bot_token, max_age_seconds=600, now_ts=now)

    # Zero or negative max_age_seconds is rejected (cannot disable expiration!)
    fresh_init = build_signed_init_data(telegram_id=8601, bot_token=bot_token, auth_date=now)
    for bad_max_age in (0, -60):
        with pytest.raises(AuthValidationError):
            validate_telegram_init_data(
                fresh_init, bot_token=bot_token, max_age_seconds=bad_max_age, now_ts=now
            )

    # JWT expires after 180 minutes and rejects non-positive expires_minutes
    with pytest.raises(ValueError):
        create_access_token(1, 8601, TEST_SECRET_KEY, expires_minutes=0, now_ts=now)

    tok = create_access_token(1, 8601, TEST_SECRET_KEY, expires_minutes=180, now_ts=now)
    assert decode_access_token(tok, TEST_SECRET_KEY, now_ts=now + 179 * 60)["sub"] == "1"
    with pytest.raises(AuthValidationError, match="expired"):
        decode_access_token(tok, TEST_SECRET_KEY, now_ts=now + 180 * 60)

    # Future iat token rejected
    future_tok = create_access_token(1, 8601, TEST_SECRET_KEY, expires_minutes=180, now_ts=now + 600)
    with pytest.raises(AuthValidationError, match="timestamp"):
        decode_access_token(future_tok, TEST_SECRET_KEY, now_ts=now)


def test_rate_limiter_evicts_expired_keys():
    clock = [0.0]
    limiter = SlidingWindowRateLimiter(
        max_requests=2, window_seconds=10, time_fn=lambda: clock[0], max_keys=100
    )
    for i in range(150):
        assert limiter.allow(f"ip:{i}") is True
    assert len(limiter._hits) <= 100
    clock[0] = 20.0
    assert limiter.allow("ip:fresh") is True
    # After window expiry + next cleanup cycle, stale keys do not grow unbounded
    for _ in range(260):
        limiter.check("ip:fresh")
    assert len(limiter._hits) == 1
