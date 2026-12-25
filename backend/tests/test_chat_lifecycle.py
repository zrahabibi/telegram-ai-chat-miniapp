from __future__ import annotations

import asyncio
import time

from tests.conftest import auth_headers, authenticate_user


def _poll_until_done(client, headers, conv_id: int, msg_id: int, timeout: float = 3.0) -> dict:
    deadline = time.time() + timeout
    while time.time() < deadline:
        resp = client.get(f"/api/conversations/{conv_id}/messages/{msg_id}/status", headers=headers)
        assert resp.status_code == 200
        body = resp.json()
        if body["message"]["status"] in ("completed", "failed"):
            return body
        time.sleep(0.02)
    raise AssertionError("Timed out waiting for generation to finish")


def test_create_conversation_persist_messages_and_ordering(app_and_client, mock_ai):
    _, client = app_and_client
    token, _ = authenticate_user(client, telegram_id=2001)
    headers = auth_headers(token)

    mock_ai.next_reply = "Hello from Gemma 4!"
    r1 = client.post("/api/conversations", json={"content": "First chat message"}, headers=headers)
    assert r1.status_code == 202
    data1 = r1.json()
    conv1_id = data1["conversation"]["id"]
    assert data1["conversation"]["title"] == "First chat message"
    done1 = _poll_until_done(client, headers, conv1_id, data1["assistant_message"]["id"])
    assert done1["message"]["status"] == "completed"
    assert done1["message"]["content"] == "Hello from Gemma 4!"

    time.sleep(0.02)
    r2 = client.post("/api/conversations", json={"content": "Second chat topic"}, headers=headers)
    assert r2.status_code == 202
    conv2_id = r2.json()["conversation"]["id"]
    _poll_until_done(client, headers, conv2_id, r2.json()["assistant_message"]["id"])

    # Conv2 should be on top initially
    list_before = client.get("/api/conversations", headers=headers).json()
    assert [c["id"] for c in list_before] == [conv2_id, conv1_id]

    # Sending a new message in conv1 moves conv1 back to the top
    time.sleep(0.02)
    r3 = client.post(
        f"/api/conversations/{conv1_id}/messages",
        json={"content": "Follow-up in first chat"},
        headers=headers,
    )
    assert r3.status_code == 202
    _poll_until_done(client, headers, conv1_id, r3.json()["assistant_message"]["id"])

    list_after = client.get("/api/conversations", headers=headers).json()
    assert [c["id"] for c in list_after] == [conv1_id, conv2_id]

    detail = client.get(f"/api/conversations/{conv1_id}", headers=headers).json()
    assert len(detail["messages"]) == 4


def test_user_isolation_prevents_cross_user_access(app_and_client):
    _, client = app_and_client
    token_a, _ = authenticate_user(client, telegram_id=3001, username="userA")
    token_b, _ = authenticate_user(client, telegram_id=3002, username="userB")

    created = client.post(
        "/api/conversations",
        json={"content": "Private message from A"},
        headers=auth_headers(token_a),
    ).json()
    conv_id = created["conversation"]["id"]
    asst_id = created["assistant_message"]["id"]

    # User B cannot see, fetch, modify, send to, or retry User A's conversation
    assert client.get("/api/conversations", headers=auth_headers(token_b)).json() == []
    assert client.get(f"/api/conversations/{conv_id}", headers=auth_headers(token_b)).status_code == 404
    assert (
        client.post(
            f"/api/conversations/{conv_id}/messages",
            json={"content": "hijack"},
            headers=auth_headers(token_b),
        ).status_code
        == 404
    )
    assert (
        client.patch(
            f"/api/conversations/{conv_id}/thinking-level",
            json={"thinking_level": "high"},
            headers=auth_headers(token_b),
        ).status_code
        == 404
    )
    assert (
        client.get(
            f"/api/conversations/{conv_id}/messages/{asst_id}/status",
            headers=auth_headers(token_b),
        ).status_code
        == 404
    )


def test_thinking_level_persistence_rules(app_and_client, mock_ai):
    _, client = app_and_client
    token, _ = authenticate_user(client, telegram_id=4001)
    headers = auth_headers(token)

    # Conv1 inherits initial user default ("normal")
    c1 = client.post("/api/conversations", json={"content": "Conv 1"}, headers=headers).json()
    conv1_id = c1["conversation"]["id"]
    assert c1["conversation"]["thinking_level"] == "normal"
    _poll_until_done(client, headers, conv1_id, c1["assistant_message"]["id"])

    # Conv2 also inherits "normal"
    c2 = client.post("/api/conversations", json={"content": "Conv 2"}, headers=headers).json()
    conv2_id = c2["conversation"]["id"]
    assert c2["conversation"]["thinking_level"] == "normal"
    _poll_until_done(client, headers, conv2_id, c2["assistant_message"]["id"])

    # Changing Conv2 to "high" updates Conv2 + user default, but NOT Conv1
    patch_resp = client.patch(
        f"/api/conversations/{conv2_id}/thinking-level",
        json={"thinking_level": "high"},
        headers=headers,
    )
    assert patch_resp.status_code == 200
    assert patch_resp.json()["conversation"]["thinking_level"] == "high"
    assert patch_resp.json()["default_thinking_level"] == "high"

    c1_detail = client.get(f"/api/conversations/{conv1_id}", headers=headers).json()
    assert c1_detail["conversation"]["thinking_level"] == "normal"

    # Conv3 (new conversation) uses the updated user default ("high")
    c3 = client.post("/api/conversations", json={"content": "Conv 3"}, headers=headers).json()
    assert c3["conversation"]["thinking_level"] == "high"
    _poll_until_done(client, headers, c3["conversation"]["id"], c3["assistant_message"]["id"])
    assert mock_ai.calls[-1]["thinking_level"] == "high"


def test_duplicate_generation_rejected_but_other_conversation_allowed(app_and_client, mock_ai):
    _, client = app_and_client
    token, _ = authenticate_user(client, telegram_id=5001)
    headers = auth_headers(token)

    # Slow down AI response to simulate an in-flight generation
    mock_ai.delay_seconds = 0.4
    c1 = client.post("/api/conversations", json={"content": "Slow question"}, headers=headers).json()
    conv1_id = c1["conversation"]["id"]
    asst1_id = c1["assistant_message"]["id"]

    # Second send in SAME conversation must return 409 Conflict
    dup = client.post(
        f"/api/conversations/{conv1_id}/messages",
        json={"content": "Another message too soon"},
        headers=headers,
    )
    assert dup.status_code == 409

    # Starting a DIFFERENT conversation must succeed independently
    c2 = client.post("/api/conversations", json={"content": "Parallel chat"}, headers=headers)
    assert c2.status_code == 202
    conv2_id = c2.json()["conversation"]["id"]
    asst2_id = c2.json()["assistant_message"]["id"]

    # Both generations complete cleanly
    res1 = _poll_until_done(client, headers, conv1_id, asst1_id, timeout=3.0)
    res2 = _poll_until_done(client, headers, conv2_id, asst2_id, timeout=3.0)
    assert res1["message"]["status"] == "completed"
    assert res2["message"]["status"] == "completed"
