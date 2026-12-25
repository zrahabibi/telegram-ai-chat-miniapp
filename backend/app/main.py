from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager
from typing import Callable, Optional

from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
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
        max_retries=settings.AI_MAX_RETRIES,
        retry_base_delay_seconds=settings.AI_RETRY_BASE_DELAY_SECONDS,
        retry_max_delay_seconds=settings.AI_RETRY_MAX_DELAY_SECONDS,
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

    app = FastAPI(
        title=settings.APP_NAME,
        version="1.0.0",
        lifespan=lifespan,
    )

    app.state.generation_manager = GenerationManager(
        session_factory=session_factory,
        ai_service=resolved_ai_service,
        max_context_messages=settings.MAX_CONTEXT_MESSAGES,
        max_context_chars=settings.MAX_CONTEXT_CHARS,
    )
    app.state.rate_limiter = SlidingWindowRateLimiter(
        max_requests=settings.RATE_LIMIT_REQUESTS_PER_MINUTE,
        window_seconds=60,
    )

    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PATCH", "OPTIONS"],
        allow_headers=["Authorization", "Content-Type"],
    )

    app.include_router(auth.router, prefix="/api")
    app.include_router(conversations.router, prefix="/api")
    app.include_router(messages.router, prefix="/api")

    @app.get("/api/health", tags=["health"])
    def health_check() -> dict[str, str]:
        return {"status": "ok"}

    return app


app = create_app()
