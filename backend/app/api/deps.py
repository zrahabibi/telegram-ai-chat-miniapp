from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.rate_limit import SlidingWindowRateLimiter
from app.core.security import AuthValidationError, decode_access_token
from app.database.session import get_db
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.services.chat_service import ChatService
from app.services.generation_manager import GenerationManager

bearer_scheme = HTTPBearer(auto_error=False)


def get_app_settings() -> Settings:
    return get_settings()


def get_generation_manager(request: Request) -> GenerationManager:
    return request.app.state.generation_manager


def get_rate_limiter(request: Request) -> SlidingWindowRateLimiter:
    return request.app.state.rate_limiter


def get_current_user(
    credentials: HTTPAuthorizationCredentials | None = Depends(bearer_scheme),
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> User:
    if credentials is None or credentials.scheme.lower() != "bearer":
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authentication required.",
        )

    try:
        payload = decode_access_token(credentials.credentials, settings.SECRET_KEY)
        user_id = int(payload["sub"])
        telegram_id = int(payload["tg_id"])
    except (AuthValidationError, ValueError, KeyError) as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc) if isinstance(exc, AuthValidationError) else "Invalid session token.",
        ) from exc

    user = UserRepository(db).get_by_id(user_id)
    if user is None or user.telegram_id != telegram_id:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Authenticated user not found.",
        )
    return user


def enforce_rate_limit(
    current_user: User = Depends(get_current_user),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> User:
    if not rate_limiter.allow(f"user:{current_user.id}"):
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="Too many requests. Please wait a moment before sending another message.",
        )
    return current_user


def get_chat_service(
    db: Session = Depends(get_db),
    generation_manager: GenerationManager = Depends(get_generation_manager),
    settings: Settings = Depends(get_app_settings),
) -> ChatService:
    return ChatService(
        db=db,
        generation_manager=generation_manager,
        stale_timeout_seconds=settings.GENERATION_STALE_TIMEOUT_SECONDS,
    )
