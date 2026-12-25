from __future__ import annotations

from fastapi import Depends, HTTPException, Request, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.orm import Session

from app.core.config import Settings, get_settings
from app.core.rate_limit import SlidingWindowRateLimiter, extract_client_ip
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


def get_client_ip(
    request: Request,
    settings: Settings = Depends(get_app_settings),
) -> str:
    peer_host = request.client.host if request.client is not None else None
    return extract_client_ip(
        peer_host=peer_host,
        x_forwarded_for=request.headers.get("x-forwarded-for"),
        trust_proxy_headers=settings.effective_trust_proxy_headers,
        trusted_proxy_hops=settings.TRUSTED_PROXY_HOPS,
        trusted_proxy_cidrs=settings.trusted_proxy_cidrs_list,
    )


def _check_or_429(
    limiter: SlidingWindowRateLimiter,
    key: str,
    detail: str,
) -> None:
    allowed, retry_after = limiter.check(key)
    if not allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=detail,
            headers={"Retry-After": str(retry_after)},
        )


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


def enforce_auth_rate_limit(
    request: Request,
    client_ip: str = Depends(get_client_ip),
) -> None:
    _check_or_429(
        request.app.state.auth_rate_limiter,
        key=f"auth_ip:{client_ip}",
        detail="Too many authentication attempts. Please wait a moment and try again.",
    )


def enforce_rate_limit(
    request: Request,
    current_user: User = Depends(get_current_user),
    client_ip: str = Depends(get_client_ip),
    rate_limiter: SlidingWindowRateLimiter = Depends(get_rate_limiter),
) -> User:
    _check_or_429(
        rate_limiter,
        key=f"gen_user:{current_user.id}",
        detail="Too many AI requests. Please wait a moment before sending another message.",
    )
    _check_or_429(
        request.app.state.generation_ip_rate_limiter,
        key=f"gen_ip:{client_ip}",
        detail="Too many AI requests from this network. Please wait a moment and try again.",
    )
    return current_user


def enforce_write_rate_limit(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> User:
    _check_or_429(
        request.app.state.write_rate_limiter,
        key=f"write_user:{current_user.id}",
        detail="Too many setting updates. Please slow down.",
    )
    return current_user


def enforce_read_rate_limit(
    request: Request,
    current_user: User = Depends(get_current_user),
) -> User:
    _check_or_429(
        request.app.state.read_rate_limiter,
        key=f"read_user:{current_user.id}",
        detail="Too many requests. Please slow down.",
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
        daily_generation_limit_per_user=settings.DAILY_GENERATION_LIMIT_PER_USER,
        max_concurrent_generations_per_user=settings.MAX_CONCURRENT_GENERATIONS_PER_USER,
        max_concurrent_generations_global=settings.MAX_CONCURRENT_GENERATIONS_GLOBAL,
        max_manual_retries_per_message=settings.MAX_MANUAL_RETRIES_PER_MESSAGE,
    )
