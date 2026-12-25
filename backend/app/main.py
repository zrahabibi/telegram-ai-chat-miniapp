from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Callable, Optional

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.ai.gemma_service import AIClientProtocol, GemmaAIService
from app.api.routes import auth, conversations, messages
from app.core.config import Settings, get_settings
from app.core.rate_limit import SlidingWindowRateLimiter
from app.database.session import SessionLocal
from app.repositories.message_repository import MessageRepository
from app.services.generation_manager import GenerationManager

logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
)
# Prevent HTTP client libraries from logging full request URLs at INFO level
logging.getLogger("httpx").setLevel(logging.WARNING)
logging.getLogger("httpcore").setLevel(logging.WARNING)

logger = logging.getLogger(__name__)


class SecurityHeadersMiddleware:
    """
    Pure-ASGI middleware adding conservative HTTP security headers without
    interfering with Telegram Mini App framing or CORS headers.
    """

    def __init__(self, app) -> None:
        self.app = app

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        path = scope.get("path") or ""

        async def send_with_headers(message):
            if message["type"] == "http.response.start":
                headers = list(message.get("headers") or ())
                existing = {k.lower() for k, _ in headers}
                if b"x-content-type-options" not in existing:
                    headers.append((b"x-content-type-options", b"nosniff"))
                if b"referrer-policy" not in existing:
                    headers.append((b"referrer-policy", b"no-referrer"))
                if path.startswith("/api/") and b"cache-control" not in existing:
                    headers.append((b"cache-control", b"no-store"))
                message = {**message, "headers": headers}
            await send(message)

        await self.app(scope, receive, send_with_headers)


class RequestSizeLimitMiddleware:
    """
    Pure-ASGI middleware enforcing a hard upper bound on HTTP request body size.
    Handles both Content-Length headers and chunked/streamed bodies before the
    request reaches FastAPI's body parser, returning HTTP 413 cleanly.
    """

    def __init__(self, app, max_body_bytes: int = 102400) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes

    async def _send_error(
        self, scope, receive, send, status_code: int, detail: str
    ) -> None:
        response = JSONResponse(
            status_code=status_code,
            content={"detail": detail},
        )
        await response(scope, receive, send)

    async def _send_payload_too_large(self, scope, receive, send) -> None:
        await self._send_error(
            scope,
            receive,
            send,
            status_code=413,
            detail=(
                f"Request payload is too large. Maximum allowed size is "
                f"{self.max_body_bytes} bytes."
            ),
        )

    async def __call__(self, scope, receive, send) -> None:
        if scope["type"] != "http" or self.max_body_bytes <= 0:
            await self.app(scope, receive, send)
            return

        content_length: Optional[int] = None
        has_transfer_encoding = False

        for name, value in scope.get("headers") or ():
            lower_name = name.lower()
            if lower_name == b"content-length":
                try:
                    parsed_length = int(value.decode("ascii").strip())
                except (UnicodeDecodeError, ValueError):
                    await self._send_error(
                        scope, receive, send, 400, "Invalid Content-Length header."
                    )
                    return
                if parsed_length < 0:
                    await self._send_error(
                        scope, receive, send, 400, "Invalid Content-Length header."
                    )
                    return
                if content_length is not None and content_length != parsed_length:
                    await self._send_error(
                        scope, receive, send, 400, "Conflicting Content-Length headers."
                    )
                    return
                content_length = parsed_length
            elif lower_name == b"transfer-encoding":
                has_transfer_encoding = True

        # Fast-path reject via Content-Length before reading any body bytes
        if content_length is not None and content_length > self.max_body_bytes:
            await self._send_payload_too_large(scope, receive, send)
            return

        method = (scope.get("method") or "").upper()
        # Bodyless methods without Content-Length (>0) or Transfer-Encoding pass straight through
        if (
            method in ("GET", "HEAD", "OPTIONS")
            and not has_transfer_encoding
            and (content_length is None or content_length == 0)
        ):
            await self.app(scope, receive, send)
            return

        # Read and enforce body size BEFORE invoking the downstream ASGI app so
        # FastAPI's body parser (`except Exception -> 400`) never masks HTTP 413.
        buffered_chunks: list[bytes] = []
        bytes_received = 0
        disconnected = False

        while True:
            message = await receive()
            msg_type = message.get("type")
            if msg_type == "http.disconnect":
                disconnected = True
                break
            if msg_type != "http.request":
                continue

            chunk = message.get("body", b"")
            if chunk:
                bytes_received += len(chunk)
                if bytes_received > self.max_body_bytes:
                    await self._send_payload_too_large(scope, receive, send)
                    return
                buffered_chunks.append(chunk)

            if not message.get("more_body", False):
                break

        if disconnected:
            async def disconnected_receive():
                return {"type": "http.disconnect"}

            await self.app(scope, disconnected_receive, send)
            return

        full_body = b"".join(buffered_chunks)
        body_replayed = False

        async def replay_receive():
            nonlocal body_replayed
            if not body_replayed:
                body_replayed = True
                return {
                    "type": "http.request",
                    "body": full_body,
                    "more_body": False,
                }
            return await receive()

        await self.app(scope, replay_receive, send)


def create_app(
    settings_override: Optional[Settings] = None,
    session_factory: Callable[[], Session] = SessionLocal,
    ai_service: Optional[AIClientProtocol] = None,
    recover_on_startup: bool = True,
) -> FastAPI:
    settings = settings_override or get_settings()
    resolved_ai_service = ai_service or GemmaAIService(
        api_key=settings.GOOGLE_API_KEY,
        model_name=settings.GEMMA_MODEL,
        timeout_seconds=settings.AI_REQUEST_TIMEOUT_SECONDS,
        total_deadline_seconds=settings.effective_ai_total_deadline_seconds,
        max_retries=settings.AI_MAX_RETRIES,
        retry_base_delay_seconds=settings.AI_RETRY_BASE_DELAY_SECONDS,
        retry_max_delay_seconds=settings.AI_RETRY_MAX_DELAY_SECONDS,
        max_output_tokens_normal=settings.AI_MAX_OUTPUT_TOKENS_NORMAL,
        max_output_tokens_high=settings.AI_MAX_OUTPUT_TOKENS_HIGH,
        circuit_breaker_failure_threshold=settings.AI_CIRCUIT_BREAKER_FAILURE_THRESHOLD,
        circuit_breaker_cooldown_seconds=settings.AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS,
    )

    @asynccontextmanager
    async def lifespan(app: FastAPI):
        app.state.generation_manager.set_event_loop(asyncio.get_running_loop())
        if recover_on_startup:
            db = session_factory()
            try:
                recovered = MessageRepository(db).recover_stale_messages(
                    stale_timeout_seconds=settings.GENERATION_STALE_TIMEOUT_SECONDS,
                    mark_all_inflight=True,
                )
                if recovered:
                    db.commit()
                    logger.info(
                        "Recovered %s interrupted generation(s) from previous server run.",
                        recovered,
                    )
            except Exception:
                db.rollback()
                logger.warning(
                    "Startup stale-message recovery skipped (database may not be migrated yet)."
                )
            finally:
                db.close()
        try:
            yield
        finally:
            await app.state.generation_manager.shutdown(timeout=5.0)
            close_ai = getattr(resolved_ai_service, "close", None)
            if callable(close_ai):
                await asyncio.to_thread(close_ai)

    disable_docs = settings.is_production and not settings.DEBUG
    app = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
        lifespan=lifespan,
        docs_url=None if disable_docs else "/docs",
        redoc_url=None if disable_docs else "/redoc",
        openapi_url=None if disable_docs else "/openapi.json",
    )

    generation_manager = GenerationManager(
        session_factory=session_factory,
        ai_service=resolved_ai_service,
        max_context_messages=settings.MAX_CONTEXT_MESSAGES,
        max_context_chars=settings.MAX_CONTEXT_CHARS,
        max_concurrent_global=settings.MAX_CONCURRENT_GENERATIONS_GLOBAL,
    )
    # Wire per-attempt slot acquisition so global capacity is released during retry backoff sleep
    set_slot_factory = getattr(resolved_ai_service, "set_attempt_slot_factory", None)
    if callable(set_slot_factory):
        set_slot_factory(generation_manager.acquire_global_slot)

    app.state.generation_manager = generation_manager
    app.state.rate_limiter = SlidingWindowRateLimiter(
        max_requests=settings.RATE_LIMIT_REQUESTS_PER_MINUTE,
        window_seconds=60,
    )
    app.state.generation_ip_rate_limiter = SlidingWindowRateLimiter(
        max_requests=settings.GENERATION_IP_RATE_LIMIT_PER_MINUTE,
        window_seconds=60,
    )
    app.state.auth_rate_limiter = SlidingWindowRateLimiter(
        max_requests=settings.AUTH_RATE_LIMIT_PER_MINUTE,
        window_seconds=60,
    )
    app.state.write_rate_limiter = SlidingWindowRateLimiter(
        max_requests=settings.WRITE_RATE_LIMIT_PER_MINUTE,
        window_seconds=60,
    )
    app.state.read_rate_limiter = SlidingWindowRateLimiter(
        max_requests=settings.READ_RATE_LIMIT_PER_MINUTE,
        window_seconds=60,
    )

    @app.exception_handler(SQLAlchemyError)
    async def sqlalchemy_exception_handler(request: Request, exc: SQLAlchemyError):
        logger.error(
            "Database error on %s %s: %s",
            request.method,
            request.url.path,
            type(exc).__name__,
        )
        return JSONResponse(
            status_code=503,
            content={"detail": "Database service is temporarily unavailable. Please try again shortly."},
        )

    @app.exception_handler(Exception)
    async def unhandled_exception_handler(request: Request, exc: Exception):
        logger.exception(
            "Unhandled server error on %s %s: %s",
            request.method,
            request.url.path,
            type(exc).__name__,
        )
        return JSONResponse(
            status_code=500,
            content={"detail": "An internal server error occurred. Please try again later."},
        )

    # Middleware order (last added is outermost):
    # SecurityHeadersMiddleware -> CORSMiddleware -> RequestSizeLimitMiddleware -> FastAPI
    app.add_middleware(
        RequestSizeLimitMiddleware,
        max_body_bytes=settings.MAX_REQUEST_BODY_BYTES,
    )
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=False,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )
    app.add_middleware(SecurityHeadersMiddleware)

    app.include_router(auth.router, prefix="/api")
    app.include_router(conversations.router, prefix="/api")
    app.include_router(messages.router, prefix="/api")

    @app.get("/api/health", tags=["health"])
    def health_check() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
