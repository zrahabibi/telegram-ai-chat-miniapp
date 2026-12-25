from __future__ import annotations

import time

from tests.conftest import (
    auth_headers,
    authenticate_user,
    build_signed_init_data,
)


def test_telegram_auth_creates_and_retrieves_user(app_and_client):
    _, client = app_and_client
    token, user = authenticate_user(client, telegram_id=1001, username="alice", first_name="Alice")
    assert user["id"] > 0
    assert "telegram_id" not in user
    assert user["username"] == "alice"
    assert user["default_thinking_level"] == "normal"

    # Re-authenticating updates metadata without creating a duplicate user
    token2, user2 = authenticate_user(client, telegram_id=1001, username="alice_new", first_name="Alice Updated")
    assert user2["id"] == user["id"]
    assert user2["username"] == "alice_new"
    assert "telegram_id" not in user2

    me = client.get("/api/auth/me", headers=auth_headers(token2))
    assert me.status_code == 200
    assert me.json()["first_name"] == "Alice Updated"
    assert "telegram_id" not in me.json()


def test_telegram_auth_rejects_invalid_and_expired_init_data(app_and_client):
    _, client = app_and_client

    bad_sig = build_signed_init_data(telegram_id=1002, bot_token="wrong:token")
    resp = client.post("/api/auth/telegram", json={"init_data": bad_sig})
    assert resp.status_code == 401

    expired = build_signed_init_data(telegram_id=1002, auth_date=int(time.time()) - 7200)
    resp_exp = client.post("/api/auth/telegram", json={"init_data": expired})
    assert resp_exp.status_code == 401

    unauth = client.get("/api/conversations")
    assert unauth.status_code == 401
