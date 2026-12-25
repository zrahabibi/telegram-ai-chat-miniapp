from __future__ import annotations

import asyncio

import pytest

from app.ai.exceptions import AIServiceError
from app.ai.gemma_service import ChatTurn, GemmaAIService


def test_gemma_retries_transient_503_with_exponential_backoff_and_succeeds():
    recorded_sleeps: list[float] = []
    recorded_calls: list[tuple[str, str]] = []

    async def fake_sleep(delay: float) -> None:
        recorded_sleeps.append(delay)

    service = GemmaAIService(
        api_key="test-key",
        model_name="gemma-4-26b-a4b-it",
        max_retries=3,
        retry_base_delay_seconds=1.0,
        retry_max_delay_seconds=8.0,
        retry_jitter_ratio=0.0,
        sleep_fn=fake_sleep,
    )

    def flaky_sync_generate(turns, thinking_level):
        recorded_calls.append((service.model_name, thinking_level))
        if len(recorded_calls) <= 2:
            raise AIServiceError(
                code="service_unavailable",
                user_message="The AI model is temporarily unavailable due to high demand. Please wait a moment and tap Retry.",
                retryable=True,
                status_code=503,
            )
        return "Recovered after transient 503"

    service._sync_generate = flaky_sync_generate  # type: ignore[method-assign]

    result = asyncio.run(
        service.generate_reply([ChatTurn(role="user", content="Solve this")], "high")
    )

    assert result == "Recovered after transient 503"
    assert len(recorded_calls) == 3
    # Configured model and thinking level are strictly preserved on every retry
    assert all(
        model == "gemma-4-26b-a4b-it" and level == "high"
        for model, level in recorded_calls
    )
    # Exponential backoff: 1.0s then 2.0s
    assert recorded_sleeps == [1.0, 2.0]


def test_gemma_exhausts_503_retries_and_returns_clear_temporary_unavailability_message():
    recorded_sleeps: list[float] = []
    attempts = 0

    async def fake_sleep(delay: float) -> None:
        recorded_sleeps.append(delay)

    service = GemmaAIService(
        api_key="test-key",
        model_name="gemma-4-26b-a4b-it",
        max_retries=3,
        retry_base_delay_seconds=1.0,
        retry_max_delay_seconds=8.0,
        retry_jitter_ratio=0.0,
        sleep_fn=fake_sleep,
    )

    def always_503(turns, thinking_level):
        nonlocal attempts
        attempts += 1
        raise service._map_api_error(type("FakeAPIError", (Exception,), {"code": 503, "status": "UNAVAILABLE"})())

    service._sync_generate = always_503  # type: ignore[method-assign]

    with pytest.raises(AIServiceError) as exc_info:
        asyncio.run(service.generate_reply([ChatTurn(role="user", content="Hi")], "high"))

    # 1 initial attempt + 3 retries = 4 total attempts
    assert attempts == 4
    assert recorded_sleeps == [1.0, 2.0, 4.0]
    assert exc_info.value.code == "service_unavailable"
    assert exc_info.value.status_code == 503
    assert exc_info.value.retryable is True
    assert "temporarily unavailable" in exc_info.value.user_message.lower()
    assert "high demand" in exc_info.value.user_message.lower()
    assert service.model_name == "gemma-4-26b-a4b-it"


@pytest.mark.parametrize("status_code", [429, 500, 502, 503, 504])
def test_gemma_retries_all_documented_transient_status_codes(status_code: int):
    recorded_sleeps: list[float] = []
    attempts = 0

    async def fake_sleep(delay: float) -> None:
        recorded_sleeps.append(delay)

    service = GemmaAIService(
        api_key="test-key",
        model_name="gemma-4-26b-a4b-it",
        max_retries=2,
        retry_base_delay_seconds=0.5,
        retry_max_delay_seconds=4.0,
        retry_jitter_ratio=0.0,
        sleep_fn=fake_sleep,
    )

    def always_transient(turns, thinking_level):
        nonlocal attempts
        attempts += 1
        raise service._map_api_error(
            type("FakeAPIError", (Exception,), {"code": status_code, "status": "TRANSIENT"})()
        )

    service._sync_generate = always_transient  # type: ignore[method-assign]

    with pytest.raises(AIServiceError) as exc_info:
        asyncio.run(service.generate_reply([ChatTurn(role="user", content="Ping")], "normal"))

    assert attempts == 3
    assert recorded_sleeps == [0.5, 1.0]
    assert exc_info.value.status_code == status_code
    assert "temporarily" in exc_info.value.user_message.lower()


@pytest.mark.parametrize("status_code", [400, 401, 403, 404])
def test_gemma_does_not_retry_non_transient_status_codes(status_code: int):
    recorded_sleeps: list[float] = []
    attempts = 0

    async def fake_sleep(delay: float) -> None:
        recorded_sleeps.append(delay)

    service = GemmaAIService(
        api_key="test-key",
        model_name="gemma-4-26b-a4b-it",
        max_retries=3,
        retry_base_delay_seconds=1.0,
        retry_max_delay_seconds=8.0,
        retry_jitter_ratio=0.0,
        sleep_fn=fake_sleep,
    )

    def non_transient(turns, thinking_level):
        nonlocal attempts
        attempts += 1
        raise service._map_api_error(
            type("FakeAPIError", (Exception,), {"code": status_code, "status": "CLIENT_ERR"})()
        )

    service._sync_generate = non_transient  # type: ignore[method-assign]

    with pytest.raises(AIServiceError) as exc_info:
        asyncio.run(service.generate_reply([ChatTurn(role="user", content="Ping")], "normal"))

    assert attempts == 1
    assert recorded_sleeps == []
    assert exc_info.value.status_code == status_code
