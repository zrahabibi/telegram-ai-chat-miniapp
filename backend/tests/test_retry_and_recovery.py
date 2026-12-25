from __future__ import annotations

import time
from datetime import timedelta

from app.ai.exceptions import AIServiceError
from app.models.base import utc_now
from app.models.message import Message, MessageStatus
from app.repositories.message_repository import MessageRepository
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
    raise AssertionError("Timed out waiting for generation")


def test_failed_generation_and_retry_reuses_user_message(app_and_client, mock_ai):
    _, client = app_and_client
    token, _ = authenticate_user(client, telegram_id=6001)
    headers = auth_headers(token)

    mock_ai.next_error = AIServiceError(
        code="rate_limited",
        user_message="The AI service is currently busy or quota-limited. Please retry shortly.",
        retryable=True,
    )

    created = client.post(
        "/api/conversations",
        json={"content": "Explain transformers"},
        headers=headers,
    ).json()
    conv_id = created["conversation"]["id"]
    asst_id = created["assistant_message"]["id"]

    failed = _poll_until_done(client, headers, conv_id, asst_id)
    assert failed["message"]["status"] == "failed"
    assert "busy or quota-limited" in failed["message"]["error_message"]
    assert failed["message"]["attempt_count"] == 1

    # Switch thinking level to high before retrying
    client.patch(
        f"/api/conversations/{conv_id}/thinking-level",
        json={"thinking_level": "high"},
        headers=headers,
    )

    # Now allow AI call to succeed
    mock_ai.next_error = None
    mock_ai.next_reply = "Transformers use self-attention."

    retry_resp = client.post(
        f"/api/conversations/{conv_id}/messages/{asst_id}/retry",
        headers=headers,
    )
    assert retry_resp.status_code == 202
    assert retry_resp.json()["message"]["attempt_count"] == 2

    retried = _poll_until_done(client, headers, conv_id, asst_id)
    assert retried["message"]["status"] == "completed"
    assert retried["message"]["content"] == "Transformers use self-attention."
    assert retried["message"]["thinking_level_used"] == "high"
    assert mock_ai.calls[-1]["thinking_level"] == "high"

    # Confirm no duplicate user message was created
    detail = client.get(f"/api/conversations/{conv_id}", headers=headers).json()
    user_msgs = [m for m in detail["messages"] if m["role"] == "user"]
    asst_msgs = [m for m in detail["messages"] if m["role"] == "assistant"]
    assert len(user_msgs) == 1
    assert len(asst_msgs) == 1


def test_stale_processing_message_recovery_and_retry(app_and_client, db_session_factory, mock_ai):
    _, client = app_and_client
    token, _ = authenticate_user(client, telegram_id=7001)
    headers = auth_headers(token)

    mock_ai.next_reply = "Initial ok"
    created = client.post("/api/conversations", json={"content": "Start"}, headers=headers).json()
    conv_id = created["conversation"]["id"]
    asst_id = created["assistant_message"]["id"]
    _poll_until_done(client, headers, conv_id, asst_id)

    # Simulate an interrupted/stale processing message left over from a crash
    db = db_session_factory()
    try:
        msg = db.get(Message, asst_id)
        msg.status = MessageStatus.PROCESSING
        msg.content = ""
        msg.processing_started_at = utc_now() - timedelta(seconds=300)
        db.commit()
    finally:
        db.close()

    # Fetching conversation automatically recovers stale processing message to failed
    detail = client.get(f"/api/conversations/{conv_id}", headers=headers).json()
    recovered_msg = next(m for m in detail["messages"] if m["id"] == asst_id)
    assert recovered_msg["status"] == "failed"
    assert "timed out" in recovered_msg["error_message"].lower()

    # User can now retry cleanly
    mock_ai.next_reply = "Recovered reply"
    retry_resp = client.post(f"/api/conversations/{conv_id}/messages/{asst_id}/retry", headers=headers)
    assert retry_resp.status_code == 202
    done = _poll_until_done(client, headers, conv_id, asst_id)
    assert done["message"]["status"] == "completed"
    assert done["message"]["content"] == "Recovered reply"


def test_startup_recovery_marks_all_inflight_failed(db_session_factory, app_and_client, mock_ai):
    _, client = app_and_client
    token, _ = authenticate_user(client, telegram_id=7002)
    headers = auth_headers(token)

    created = client.post("/api/conversations", json={"content": "Hello"}, headers=headers).json()
    asst_id = created["assistant_message"]["id"]
    _poll_until_done(client, headers, created["conversation"]["id"], asst_id)

    db = db_session_factory()
    try:
        msg = db.get(Message, asst_id)
        msg.status = MessageStatus.PROCESSING
        msg.processing_started_at = utc_now()
        db.commit()

        count = MessageRepository(db).recover_stale_messages(
            stale_timeout_seconds=180, mark_all_inflight=True
        )
        db.commit()
        assert count == 1
        db.refresh(msg)
        assert msg.status == MessageStatus.FAILED
        assert "restarted" in (msg.error_message or "").lower()
    finally:
        db.close()
def test_gemma_transient_503_backoff_retries_never_duplicate_db_messages(
    test_settings, db_session_factory
):
    from fastapi.testclient import TestClient

    from app.ai.gemma_service import GemmaAIService
    from app.api.deps import get_app_settings
    from app.database.session import get_db
    from app.main import create_app

    sleeps: list[float] = []
    call_count = 0
    should_fail = True

    async def fake_sleep(delay: float) -> None:
        sleeps.append(delay)

    ai_service = GemmaAIService(
        api_key="fake-key",
        model_name="gemma-4-26b-a4b-it",
        max_retries=3,
        retry_base_delay_seconds=0.1,
        retry_max_delay_seconds=1.0,
        retry_jitter_ratio=0.0,
        sleep_fn=fake_sleep,
    )

    def stub_sync_generate(turns, thinking_level):
        nonlocal call_count
        call_count += 1
        if should_fail:
            raise ai_service._map_api_error(
                type("FakeAPIError", (Exception,), {"code": 503, "status": "UNAVAILABLE"})()
            )
        return "Succeeded on manual retry"

    ai_service._sync_generate = stub_sync_generate  # type: ignore[method-assign]

    app = create_app(
        settings_override=test_settings,
        session_factory=db_session_factory,
        ai_service=ai_service,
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
        token, _ = authenticate_user(client, telegram_id=8001)
        headers = auth_headers(token)

        created = client.post(
            "/api/conversations",
            json={"content": "Hard reasoning prompt", "thinking_level": "high"},
            headers=headers,
        )
        assert created.status_code == 202
        body = created.json()
        conv_id = body["conversation"]["id"]
        asst_id = body["assistant_message"]["id"]

        failed = _poll_until_done(client, headers, conv_id, asst_id)
        assert failed["message"]["status"] == "failed"
        assert "temporarily unavailable" in failed["message"]["error_message"].lower()
        assert "high demand" in failed["message"]["error_message"].lower()
        assert call_count == 4  # 1 initial + 3 automatic backoff retries
        assert sleeps == [0.1, 0.2, 0.4]

        # Confirm zero duplicate user or assistant rows were created by automatic retries
        detail_after_fail = client.get(f"/api/conversations/{conv_id}", headers=headers).json()
        assert len([m for m in detail_after_fail["messages"] if m["role"] == "user"]) == 1
        assert len([m for m in detail_after_fail["messages"] if m["role"] == "assistant"]) == 1

        # Manual retry succeeds without duplicating user or assistant rows
        should_fail = False
        retry_resp = client.post(
            f"/api/conversations/{conv_id}/messages/{asst_id}/retry",
            headers=headers,
        )
        assert retry_resp.status_code == 202
        done = _poll_until_done(client, headers, conv_id, asst_id)
        assert done["message"]["status"] == "completed"
        assert done["message"]["content"] == "Succeeded on manual retry"
        assert done["message"]["attempt_count"] == 2

        detail_after_retry = client.get(f"/api/conversations/{conv_id}", headers=headers).json()
        assert len([m for m in detail_after_retry["messages"] if m["role"] == "user"]) == 1
        assert len([m for m in detail_after_retry["messages"] if m["role"] == "assistant"]) == 1
