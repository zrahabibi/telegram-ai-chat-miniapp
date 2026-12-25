from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.api.deps import (
    enforce_auth_rate_limit,
    enforce_read_rate_limit,
    enforce_write_rate_limit,
    get_app_settings,
    get_chat_service,
)
from app.core.config import Settings
from app.core.security import (
    AuthValidationError,
    create_access_token,
    validate_telegram_init_data,
)
from app.database.session import get_db
from app.models.user import User
from app.repositories.user_repository import UserRepository
from app.schemas.auth import (
    AuthResponse,
    TelegramAuthRequest,
    UpdateDefaultThinkingLevelRequest,
    UserProfileResponse,
)
from app.services.chat_service import ChatService

router = APIRouter(prefix="/auth", tags=["auth"])


@router.post(
    "/telegram",
    response_model=AuthResponse,
    dependencies=[Depends(enforce_auth_rate_limit)],
)
def authenticate_telegram(
    payload: TelegramAuthRequest,
    db: Session = Depends(get_db),
    settings: Settings = Depends(get_app_settings),
) -> AuthResponse:
    try:
        tg_user = validate_telegram_init_data(
            init_data=payload.init_data,
            bot_token=settings.TELEGRAM_BOT_TOKEN,
            max_age_seconds=settings.TELEGRAM_INITDATA_MAX_AGE,
        )
    except AuthValidationError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=str(exc),
        ) from exc

    repo = UserRepository(db)
    user, changed = repo.upsert_telegram_user_if_changed(
        telegram_id=tg_user.telegram_id,
        username=tg_user.username,
        first_name=tg_user.first_name,
    )
    if changed:
        db.commit()
        db.refresh(user)

    token = create_access_token(
        user_id=user.id,
        telegram_id=user.telegram_id,
        secret_key=settings.SECRET_KEY,
        expires_minutes=settings.ACCESS_TOKEN_EXPIRE_MINUTES,
    )
    return AuthResponse(
        access_token=token,
        user=UserProfileResponse.model_validate(user),
    )


@router.get("/me", response_model=UserProfileResponse)
def get_me(current_user: User = Depends(enforce_read_rate_limit)) -> UserProfileResponse:
    return UserProfileResponse.model_validate(current_user)


@router.patch("/me/thinking-level", response_model=UserProfileResponse)
def update_default_thinking_level(
    payload: UpdateDefaultThinkingLevelRequest,
    current_user: User = Depends(enforce_write_rate_limit),
    chat_service: ChatService = Depends(get_chat_service),
) -> UserProfileResponse:
    updated_user = chat_service.update_user_default_thinking_level(
        user=current_user,
        thinking_level=payload.thinking_level,
    )
    return UserProfileResponse.model_validate(updated_user)
