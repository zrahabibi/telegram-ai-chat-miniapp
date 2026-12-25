from __future__ import annotations

import asyncio
import threading
import warnings

import pytest

from app.services.generation_manager import GenerationManager
from tests.conftest import MockAIService


def test_schedule_without_running_loop_raises_without_unawaited_coroutine_warning(
    db_session_factory,
):
    manager = GenerationManager(
        session_factory=db_session_factory,
        ai_service=MockAIService(),
    )
    with warnings.catch_warnings(record=True) as caught:
        warnings.simplefilter("always")
        with pytest.raises(RuntimeError, match="No running event loop"):
            manager.schedule_generation(
                conversation_id=1,
                assistant_message_id=2,
                user_message_id=1,
                thinking_level="normal",
            )

    runtime_warnings = [w for w in caught if issubclass(w.category, RuntimeWarning)]
    assert runtime_warnings == []


def test_schedule_from_worker_thread_runs_on_bound_event_loop(db_session_factory):
    mock_ai = MockAIService()
    manager = GenerationManager(
        session_factory=db_session_factory,
        ai_service=mock_ai,
    )

    loop_ready = threading.Event()
    stop_event = threading.Event()
    loop_holder: list[asyncio.AbstractEventLoop] = []

    def run_bg_loop():
        loop = asyncio.new_event_loop()
        asyncio.set_event_loop(loop)
        loop_holder.append(loop)
        manager.set_event_loop(loop)
        loop_ready.set()
        try:
            loop.run_forever()
        finally:
            loop.run_until_complete(manager.shutdown(timeout=2.0))
            loop.close()

    t = threading.Thread(target=run_bg_loop, daemon=True)
    t.start()
    assert loop_ready.wait(timeout=2.0)

    try:
        # Calling from a non-loop thread must succeed without blocking
        result = manager.schedule_generation(
            conversation_id=999,
            assistant_message_id=1000,
            user_message_id=999,
            thinking_level="normal",
        )
        assert result is None
    finally:
        loop_holder[0].call_soon_threadsafe(loop_holder[0].stop)
        t.join(timeout=3.0)
        stop_event.set()
