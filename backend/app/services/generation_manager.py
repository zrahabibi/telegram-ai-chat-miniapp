from __future__ import annotations

import asyncio
import logging
import threading
from contextlib import asynccontextmanager
from typing import Callable, Optional, Set

from sqlalchemy import update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.ai.exceptions import AIServiceError
from app.ai.gemma_service import AIClientProtocol, ChatTurn
from app.models.base import utc_now
from app.models.conversation import Conversation
from app.models.message import Message, MessageStatus
from app.repositories.message_repository import MessageRepository
from app.services.context_builder import build_model_context

logger = logging.getLogger(__name__)


class GenerationManager:
    """
    Executes AI response generations in independent asyncio tasks decoupled from
    HTTP request lifecycles so switching conversations never cancels active work.

    Supports scheduling both directly from async contexts (current running loop)
    and safely from synchronous FastAPI worker threads via the ASGI event loop
    captured during application lifespan startup.
    """

    def __init__(
        self,
        session_factory: Callable[[], Session],
        ai_service: AIClientProtocol,
        max_context_messages: int = 20,
        max_context_chars: int = 24000,
        max_concurrent_global: int = 10,
        persist_retry_attempts: int = 2,
        persist_retry_delay_seconds: float = 0.5,
        loop: Optional[asyncio.AbstractEventLoop] = None,
    ) -> None:
        self._session_factory = session_factory
        self._ai_service = ai_service
        self._max_context_messages = max_context_messages
        self._max_context_chars = max_context_chars
        self._max_concurrent_global = max(0, int(max_concurrent_global))
        self._persist_retry_attempts = max(1, int(persist_retry_attempts))
        self._persist_retry_delay_seconds = max(0.0, float(persist_retry_delay_seconds))
        self._loop: Optional[asyncio.AbstractEventLoop] = loop
        self._lock = threading.Lock()
        self._tasks: Set[asyncio.Task] = set()
        self._semaphore: Optional[asyncio.Semaphore] = None
        self._semaphore_loop: Optional[asyncio.AbstractEventLoop] = None

    def set_event_loop(self, loop: Optional[asyncio.AbstractEventLoop]) -> None:
        """Bind (or clear) the ASGI event loop used for cross-thread task scheduling."""
        with self._lock:
            self._loop = loop
            if loop is None:
                self._semaphore = None
                self._semaphore_loop = None

    @asynccontextmanager
    async def acquire_global_slot(self):
        if self._max_concurrent_global <= 0:
            yield
            return
        running_loop = asyncio.get_running_loop()
        if self._semaphore is None or self._semaphore_loop is not running_loop:
            self._semaphore = asyncio.Semaphore(self._max_concurrent_global)
            self._semaphore_loop = running_loop
        async with self._semaphore:
            yield

    # Backward-compatible internal alias
    _acquire_global_slot = acquire_global_slot

    def _resolve_target_loop(self) -> tuple[asyncio.AbstractEventLoop, bool]:
        """
        Resolve a valid running event loop BEFORE creating any coroutine object.
        Returns (loop, is_current_thread_loop).
        """
        try:
            running_loop = asyncio.get_running_loop()
            if not running_loop.is_closed():
                return running_loop, True
        except RuntimeError:
            pass

        with self._lock:
            loop = self._loop

        if loop is not None and loop.is_running() and not loop.is_closed():
            return loop, False

        raise RuntimeError(
            "No running event loop is available to schedule background generation."
        )

    def _handle_task_done(self, task: asyncio.Task) -> None:
        self._tasks.discard(task)
        if task.cancelled():
            return
        try:
            exc = task.exception()
        except asyncio.CancelledError:
            return
        if exc is not None:
            logger.error(
                "Unhandled exception in background generation task: %s",
                exc,
                exc_info=(type(exc), exc, exc.__traceback__),
            )

    def _create_task_on_loop(
        self,
        loop: asyncio.AbstractEventLoop,
        conversation_id: int,
        assistant_message_id: int,
        user_message_id: int,
        thinking_level: str,
        expected_attempt_count: Optional[int] = None,
    ) -> Optional[asyncio.Task]:
        """Must execute on `loop`'s thread. Creates the coroutine only after loop validation."""
        if loop.is_closed():
            logger.warning(
                "Event loop closed before task creation conversation=%s assistant_msg=%s",
                conversation_id,
                assistant_message_id,
            )
            self._mark_failed(
                conversation_id,
                assistant_message_id,
                "Generation could not start because the server is shutting down. Please retry.",
                expected_attempt_count=expected_attempt_count,
            )
            return None

        task = loop.create_task(
            self._run_generation(
                conversation_id=conversation_id,
                assistant_message_id=assistant_message_id,
                user_message_id=user_message_id,
                thinking_level=thinking_level,
                expected_attempt_count=expected_attempt_count,
            )
        )
        self._tasks.add(task)
        task.add_done_callback(self._handle_task_done)
        return task

    def schedule_generation(
        self,
        conversation_id: int,
        assistant_message_id: int,
        user_message_id: int,
        thinking_level: str,
        expected_attempt_count: Optional[int] = None,
    ) -> Optional[asyncio.Task]:
        """
        Schedule AI generation on a valid running event loop without blocking.
        Never constructs a coroutine object before confirming scheduling can succeed.
        """
        target_loop, is_current_loop = self._resolve_target_loop()

        if is_current_loop:
            return self._create_task_on_loop(
                loop=target_loop,
                conversation_id=conversation_id,
                assistant_message_id=assistant_message_id,
                user_message_id=user_message_id,
                thinking_level=thinking_level,
                expected_attempt_count=expected_attempt_count,
            )

        # Called from a synchronous worker thread (e.g. FastAPI `def` route):
        # safely hand off coroutine + task creation to the ASGI event loop thread.
        target_loop.call_soon_threadsafe(
            self._create_task_on_loop,
            target_loop,
            conversation_id,
            assistant_message_id,
            user_message_id,
            thinking_level,
            expected_attempt_count,
        )
        return None

    async def wait_all(self) -> None:
        """Wait for all currently tracked background generation tasks to finish."""
        await asyncio.sleep(0)
        if self._tasks:
            await asyncio.gather(*list(self._tasks), return_exceptions=True)

    async def shutdown(self, timeout: float = 5.0) -> None:
        """Gracefully wait for active tasks on app shutdown, cancelling any stragglers."""
        # Allow any pending call_soon_threadsafe callbacks to register their tasks first
        await asyncio.sleep(0)
        if self._tasks:
            _, pending = await asyncio.wait(list(self._tasks), timeout=timeout)
            for task in pending:
                task.cancel()
            if pending:
                await asyncio.gather(*pending, return_exceptions=True)
        self.set_event_loop(None)

    def _load_context_turns(
        self,
        conversation_id: int,
        user_message_id: int,
    ) -> list[ChatTurn]:
        db = self._session_factory()
        try:
            msg_repo = MessageRepository(db)
            if hasattr(msg_repo, "list_recent_for_context"):
                recent_messages = msg_repo.list_recent_for_context(
                    conversation_id=conversation_id,
                    up_to_message_id=user_message_id,
                    limit=self._max_context_messages + 5,
                )
            else:
                recent_messages = msg_repo.list_for_conversation(conversation_id)
            return build_model_context(
                messages=recent_messages,
                up_to_user_message_id=user_message_id,
                max_messages=self._max_context_messages,
                max_chars=self._max_context_chars,
            )
        finally:
            db.close()

    def _mark_completed(
        self,
        conversation_id: int,
        assistant_message_id: int,
        reply_text: str,
        expected_attempt_count: Optional[int] = None,
    ) -> bool:
        """
        Persist completed reply using an atomic conditional UPDATE so a stale or
        superseded generation task can never overwrite a newer retry attempt.
        Returns True if persisted, False if skipped as stale/superseded.
        """
        db = self._session_factory()
        try:
            now = utc_now()
            stmt = (
                update(Message)
                .where(
                    Message.id == assistant_message_id,
                    Message.conversation_id == conversation_id,
                    Message.status.in_(MessageStatus.ACTIVE_STATUSES),
                )
                .values(
                    content=reply_text,
                    status=MessageStatus.COMPLETED,
                    error_message=None,
                    processing_started_at=None,
                    updated_at=now,
                )
            )
            if expected_attempt_count is not None:
                stmt = stmt.where(Message.attempt_count == expected_attempt_count)

            result = db.execute(stmt)
            if (result.rowcount or 0) == 0:
                db.rollback()
                logger.warning(
                    "Skipped stale completion write conversation=%s assistant_msg=%s expected_attempt=%s",
                    conversation_id,
                    assistant_message_id,
                    expected_attempt_count,
                )
                return False

            db.execute(
                update(Conversation)
                .where(Conversation.id == conversation_id)
                .values(updated_at=now)
            )
            db.commit()
            return True
        except Exception:
            db.rollback()
            raise
        finally:
            db.close()

    def _mark_failed(
        self,
        conversation_id: int,
        assistant_message_id: int,
        error_message: str,
        expected_attempt_count: Optional[int] = None,
    ) -> bool:
        """
        Persist failed status only if the target message is still active for this
        attempt, preventing stale/cancelled tasks from overwriting newer retries.
        """
        db = self._session_factory()
        try:
            now = utc_now()
            stmt = (
                update(Message)
                .where(
                    Message.id == assistant_message_id,
                    Message.conversation_id == conversation_id,
                    Message.status.in_(MessageStatus.ACTIVE_STATUSES),
                )
                .values(
                    status=MessageStatus.FAILED,
                    error_message=error_message[:500],
                    processing_started_at=None,
                    updated_at=now,
                )
            )
            if expected_attempt_count is not None:
                stmt = stmt.where(Message.attempt_count == expected_attempt_count)

            result = db.execute(stmt)
            if (result.rowcount or 0) == 0:
                db.rollback()
                logger.warning(
                    "Skipped stale failure write conversation=%s assistant_msg=%s expected_attempt=%s",
                    conversation_id,
                    assistant_message_id,
                    expected_attempt_count,
                )
                return False

            db.execute(
                update(Conversation)
                .where(Conversation.id == conversation_id)
                .values(updated_at=now)
            )
            db.commit()
            return True
        except Exception:
            db.rollback()
            logger.exception(
                "Failed to persist failed status conversation=%s assistant_msg=%s",
                conversation_id,
                assistant_message_id,
            )
            return False
        finally:
            db.close()

    async def _mark_failed_on_cancel(
        self,
        conversation_id: int,
        assistant_message_id: int,
        error_message: str,
        expected_attempt_count: Optional[int],
    ) -> None:
        """Run cancellation DB cleanup off the event loop with a strict 2s timeout."""
        try:
            await asyncio.wait_for(
                asyncio.to_thread(
                    self._mark_failed,
                    conversation_id,
                    assistant_message_id,
                    error_message,
                    expected_attempt_count,
                ),
                timeout=2.0,
            )
        except BaseException:
            logger.warning(
                "Cancellation status cleanup timed out or interrupted conversation=%s assistant_msg=%s",
                conversation_id,
                assistant_message_id,
            )

    async def _run_generation(
        self,
        conversation_id: int,
        assistant_message_id: int,
        user_message_id: int,
        thinking_level: str,
        expected_attempt_count: Optional[int] = None,
    ) -> None:
        # Phase 1: Load bounded conversation context off the event loop and release DB session
        try:
            turns = await asyncio.to_thread(
                self._load_context_turns, conversation_id, user_message_id
            )
        except asyncio.CancelledError:
            await self._mark_failed_on_cancel(
                conversation_id,
                assistant_message_id,
                "Generation was interrupted because the server stopped. Please retry.",
                expected_attempt_count,
            )
            raise
        except Exception:
            logger.exception(
                "Failed to load context for conversation=%s assistant_msg=%s",
                conversation_id,
                assistant_message_id,
            )
            await asyncio.to_thread(
                self._mark_failed,
                conversation_id,
                assistant_message_id,
                "Failed to prepare conversation context. Please retry.",
                expected_attempt_count,
            )
            return

        if not turns:
            await asyncio.to_thread(
                self._mark_failed,
                conversation_id,
                assistant_message_id,
                "Originating user message could not be found. Please retry.",
                expected_attempt_count,
            )
            return

        # Phase 2: Call Gemma 4 asynchronously.
        # If the AI service manages per-attempt slots (releasing during retry backoff sleep),
        # let it acquire slots per attempt; otherwise guard the full call here.
        try:
            if getattr(self._ai_service, "manages_attempt_slots", False):
                reply_text = await self._ai_service.generate_reply(
                    turns=turns,
                    thinking_level=thinking_level,
                )
            else:
                async with self.acquire_global_slot():
                    reply_text = await self._ai_service.generate_reply(
                        turns=turns,
                        thinking_level=thinking_level,
                    )
        except asyncio.CancelledError:
            await self._mark_failed_on_cancel(
                conversation_id,
                assistant_message_id,
                "Generation was interrupted because the server stopped. Please retry.",
                expected_attempt_count,
            )
            raise
        except AIServiceError as exc:
            await asyncio.to_thread(
                self._mark_failed,
                conversation_id,
                assistant_message_id,
                exc.user_message,
                expected_attempt_count,
            )
            return
        except Exception:
            logger.exception(
                "Unhandled exception during generation conversation=%s assistant_msg=%s",
                conversation_id,
                assistant_message_id,
            )
            await asyncio.to_thread(
                self._mark_failed,
                conversation_id,
                assistant_message_id,
                "An unexpected error occurred while generating the response. Please retry.",
                expected_attempt_count,
            )
            return

        # Phase 3: Persist completed response with bounded retry for transient DB errors
        for attempt in range(self._persist_retry_attempts):
            try:
                await asyncio.to_thread(
                    self._mark_completed,
                    conversation_id,
                    assistant_message_id,
                    reply_text,
                    expected_attempt_count,
                )
                return
            except asyncio.CancelledError:
                await self._mark_failed_on_cancel(
                    conversation_id,
                    assistant_message_id,
                    "Generation was interrupted before saving the response. Please retry.",
                    expected_attempt_count,
                )
                raise
            except SQLAlchemyError:
                has_more = attempt < (self._persist_retry_attempts - 1)
                if has_more:
                    logger.warning(
                        "Transient DB error saving response conversation=%s assistant_msg=%s; "
                        "retrying (%s/%s)",
                        conversation_id,
                        assistant_message_id,
                        attempt + 2,
                        self._persist_retry_attempts,
                    )
                    if self._persist_retry_delay_seconds > 0:
                        await asyncio.sleep(self._persist_retry_delay_seconds)
                    continue
                logger.exception(
                    "Failed to persist completed response after retries conversation=%s assistant_msg=%s",
                    conversation_id,
                    assistant_message_id,
                )
                await asyncio.to_thread(
                    self._mark_failed,
                    conversation_id,
                    assistant_message_id,
                    "Response could not be saved due to a temporary database issue. Please retry.",
                    expected_attempt_count,
                )
                return
            except Exception:
                logger.exception(
                    "Failed to persist completed response conversation=%s assistant_msg=%s",
                    conversation_id,
                    assistant_message_id,
                )
                await asyncio.to_thread(
                    self._mark_failed,
                    conversation_id,
                    assistant_message_id,
                    "Response could not be saved. Please retry.",
                    expected_attempt_count,
                )
                return
