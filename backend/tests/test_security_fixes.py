from __future__ import annotations

import logging
import secrets
import time
from datetime import timedelta

import pytest
from pydantic import ValidationError

from app.core.config import DEFAULT_DEV_SECRET_KEY, Settings
from app.core.security import (
    AuthValidationError,
    create_access_token,
    decode_access_token,
    validate_telegram_init_data,
)
from app.models.base import utc_now
from app.models.message import Message, MessageStatus
from app.repositories.message_repository import MessageRepository
from tests.conftest import auth_headers, authenticate_user, build_signed_init_data


# --- 1. httpx / httpcore logger level hardening ---


def test_backend_suppresses_httpx_and_httpcore_info_logs():
    import app.main  # noqa: F401

    assert logging.getLogger("httpx").level >= logging.WARNING
    assert logging.getLogger("httpcore").level >= logging.WARNING


# --- 2. Production SECRET_KEY enforcement ---


@pytest.mark.parametrize(
    "bad_secret",
    [
        "",
        "   ",
        DEFAULT_DEV_SECRET_KEY,
        "replace-with-a-long-random-secret-key-at-least-32-chars",
        "short-secret-123",
        "a" * 64,
    ],
)
def test_production_rejects_default_or_insecure_secret_key(bad_secret: str):
    with pytest.raises(ValidationError, match="SECRET_KEY"):
        Settings(_env_file=None, APP_ENV="production", SECRET_KEY=bad_secret)


def test_production_accepts_strong_random_secret_key():
    strong_key = secrets.token_urlsafe(48)
    s = Settings(_env_file=None, APP_ENV="production", SECRET_KEY=strong_key)
    assert s.SECRET_KEY == strong_key


def test_development_and_test_allow_default_secret_key():
    s_dev = Settings(_env_file=None, APP_ENV="development")
    s_test = Settings(_env_file=None, APP_ENV="test")
    assert s_dev.SECRET_KEY == DEFAULT_DEV_SECRET_KEY
    assert s_test.SECRET_KEY == DEFAULT_DEV_SECRET_KEY


# --- 3. Tenant-scoped recover_stale_messages ---


def test_recover_stale_messages_requires_scope_unless_mark_all_inflight(db_session_factory):
    db = db_session_factory()
    try:
        with pytest.raises(ValueError, match="conversation_id or user_id"):
            MessageRepository(db).recover_stale_messages(stale_timeout_seconds=60)
    finally:
        db.close()


def test_list_conversations_only_recovers_stale_messages_for_calling_user(
    app_and_client, db_session_factory, mock_ai
):
    _, client = app_and_client
    token_a, _ = authenticate_user(client, telegram_id=9101, username="userA", first_name="A")
    token_b, _ = authenticate_user(client, telegram_id=9102, username="userB", first_name="B")

    mock_ai.next_reply = "Done"
    created_a = client.post(
        "/api/conversations",
        json={"content": "User A chat"},
        headers=auth_headers(token_a),
    ).json()
    created_b = client.post(
        "/api/conversations",
        json={"content": "User B chat"},
        headers=auth_headers(token_b),
    ).json()

    asst_a_id = created_a["assistant_message"]["id"]
    asst_b_id = created_b["assistant_message"]["id"]

    # Wait briefly for initial mocked generations to settle, then mark both as stale processing
    deadline = time.time() + 3.0
    while time.time() < deadline:
        sa = client.get(
            f"/api/conversations/{created_a['conversation']['id']}/messages/{asst_a_id}/status",
            headers=auth_headers(token_a),
        ).json()["message"]["status"]
        sb = client.get(
            f"/api/conversations/{created_b['conversation']['id']}/messages/{asst_b_id}/status",
            headers=auth_headers(token_b),
        ).json()["message"]["status"]
        if sa == "completed" and sb == "completed":
            break
        time.sleep(0.02)

    db = db_session_factory()
    try:
        stale_ts = utc_now() - timedelta(seconds=300)
        for msg_id in (asst_a_id, asst_b_id):
            msg = db.get(Message, msg_id)
            msg.status = MessageStatus.PROCESSING
            msg.content = ""
            msg.processing_started_at = stale_ts
        db.commit()
    finally:
        db.close()

    # User A listing conversations must recover ONLY User A's stale message, not User B's
    resp_a = client.get("/api/conversations", headers=auth_headers(token_a))
    assert resp_a.status_code == 200

    db = db_session_factory()
    try:
        msg_a = db.get(Message, asst_a_id)
        msg_b = db.get(Message, asst_b_id)
        assert msg_a.status == MessageStatus.FAILED
        assert msg_b.status == MessageStatus.PROCESSING
    finally:
        db.close()


# --- 4. Non-ASCII safety in hmac.compare_digest (Persian & emojis) ---


@pytest.mark.parametrize("bad_hash", ["سلام", "🔥🚀", "abcسلام123"])
def test_validate_telegram_init_data_handles_non_ascii_hash_without_500(
    app_and_client, bad_hash: str
):
    _, client = app_and_client
    now = int(time.time())
    init_data = f"auth_date={now}&user=%7B%22id%22%3A1%7D&hash={bad_hash}"

    with pytest.raises(AuthValidationError, match="signature"):
        validate_telegram_init_data(init_data, bot_token="123:TEST", now_ts=now)

    resp = client.post("/api/auth/telegram", json={"init_data": init_data})
    assert resp.status_code == 401


@pytest.mark.parametrize(
    "bad_token",
    [
        "a.b.سلام",
        "a.b.🔥🚀",
        "سلام.b.c",
        "a.🔥.c",
    ],
)
def test_decode_access_token_handles_non_ascii_without_500(app_and_client, bad_token: str):
    _, client = app_and_client
    secret = "test-secret-key-at-least-32-characters-long-12345"

    with pytest.raises(AuthValidationError):
        decode_access_token(bad_token, secret_key=secret)

    # Also verify valid token with non-ASCII signature tampered returns 401 cleanly
    valid_tok = create_access_token(user_id=1, telegram_id=100, secret_key=secret)
    parts = valid_tok.split(".")
    with pytest.raises(AuthValidationError):
        decode_access_token(f"{parts[0]}.{parts[1]}.سلام🔥", secret_key=secret)

    # Note: HTTP headers only allow latin-1, so test direct endpoint via valid ASCII header + Persian init_data
    resp = client.post(
        "/api/auth/telegram",
        json={"init_data": build_signed_init_data(telegram_id=9201, first_name="زهرا 😊")},
    )
    assert resp.status_code == 200
    assert resp.json()["user"]["first_name"] == "زهرا 😊"
