from typing import List, Optional

from fastapi import APIRouter, Depends, Query, status

from app.api.deps import (
    enforce_rate_limit,
    enforce_read_rate_limit,
    enforce_write_rate_limit,
    get_chat_service,
)
from app.models.user import User
from app.schemas.conversation import (
    ConversationDetailResponse,
    ConversationSummaryResponse,
    MessageSubmissionResponse,
    UpdateThinkingLevelRequest,
    UpdateThinkingLevelResponse,
)
from app.schemas.message import CreateConversationAndMessageRequest, MessageResponse
from app.services.chat_service import ChatService

router = APIRouter(prefix="/conversations", tags=["conversations"])


def _to_summary(conv, has_active: bool) -> ConversationSummaryResponse:
    return ConversationSummaryResponse(
        id=conv.id,
        title=conv.title,
        thinking_level=conv.thinking_level,
        has_active_generation=has_active,
        created_at=conv.created_at,
        updated_at=conv.updated_at,
    )


@router.get("", response_model=List[ConversationSummaryResponse])
def list_conversations(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: User = Depends(enforce_read_rate_limit),
    chat_service: ChatService = Depends(get_chat_service),
) -> List[ConversationSummaryResponse]:
    items = chat_service.list_conversations(
        current_user,
        limit=limit,
        offset=offset,
    )
    return [_to_summary(conv, has_active) for conv, has_active in items]


@router.post(
    "",
    response_model=MessageSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def create_conversation_with_first_message(
    payload: CreateConversationAndMessageRequest,
    current_user: User = Depends(enforce_rate_limit),
    chat_service: ChatService = Depends(get_chat_service),
) -> MessageSubmissionResponse:
    conv, user_msg, assistant_msg = chat_service.create_conversation_and_send(
        user=current_user,
        content=payload.content,
        thinking_level=payload.thinking_level,
    )
    return MessageSubmissionResponse(
        conversation=_to_summary(conv, has_active=True),
        user_message=MessageResponse.model_validate(user_msg),
        assistant_message=MessageResponse.model_validate(assistant_msg),
    )


@router.get("/{conversation_id}", response_model=ConversationDetailResponse)
def get_conversation(
    conversation_id: int,
    limit: int = Query(default=100, ge=1, le=500),
    before_id: Optional[int] = Query(default=None, ge=1),
    current_user: User = Depends(enforce_read_rate_limit),
    chat_service: ChatService = Depends(get_chat_service),
) -> ConversationDetailResponse:
    conv, messages, has_active = chat_service.get_conversation_detail(
        user=current_user,
        conversation_id=conversation_id,
        limit=limit,
        before_id=before_id,
    )
    return ConversationDetailResponse(
        conversation=_to_summary(conv, has_active=has_active),
        messages=[MessageResponse.model_validate(m) for m in messages],
    )


@router.patch("/{conversation_id}/thinking-level", response_model=UpdateThinkingLevelResponse)
def update_conversation_thinking_level(
    conversation_id: int,
    payload: UpdateThinkingLevelRequest,
    current_user: User = Depends(enforce_write_rate_limit),
    chat_service: ChatService = Depends(get_chat_service),
) -> UpdateThinkingLevelResponse:
    conv, has_active = chat_service.update_conversation_thinking_level(
        user=current_user,
        conversation_id=conversation_id,
        thinking_level=payload.thinking_level,
    )
    return UpdateThinkingLevelResponse(
        conversation=_to_summary(conv, has_active=has_active),
        default_thinking_level=current_user.default_thinking_level,
    )
