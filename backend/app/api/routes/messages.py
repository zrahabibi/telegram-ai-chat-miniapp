from fastapi import APIRouter, Depends, status

from app.api.deps import (
    enforce_rate_limit,
    enforce_read_rate_limit,
    get_chat_service,
)
from app.models.user import User
from app.schemas.conversation import ConversationSummaryResponse, MessageSubmissionResponse
from app.schemas.message import (
    MessageResponse,
    MessageStatusResponse,
    SendMessageRequest,
)
from app.services.chat_service import ChatService

router = APIRouter(prefix="/conversations/{conversation_id}/messages", tags=["messages"])


@router.post(
    "",
    response_model=MessageSubmissionResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def send_message(
    conversation_id: int,
    payload: SendMessageRequest,
    current_user: User = Depends(enforce_rate_limit),
    chat_service: ChatService = Depends(get_chat_service),
) -> MessageSubmissionResponse:
    conv, user_msg, assistant_msg = chat_service.send_message(
        user=current_user,
        conversation_id=conversation_id,
        content=payload.content,
    )
    return MessageSubmissionResponse(
        conversation=ConversationSummaryResponse(
            id=conv.id,
            title=conv.title,
            thinking_level=conv.thinking_level,
            has_active_generation=True,
            created_at=conv.created_at,
            updated_at=conv.updated_at,
        ),
        user_message=MessageResponse.model_validate(user_msg),
        assistant_message=MessageResponse.model_validate(assistant_msg),
    )


@router.get("/{message_id}/status", response_model=MessageStatusResponse)
def get_message_status(
    conversation_id: int,
    message_id: int,
    current_user: User = Depends(enforce_read_rate_limit),
    chat_service: ChatService = Depends(get_chat_service),
) -> MessageStatusResponse:
    msg, conv = chat_service.get_message_status(
        user=current_user,
        conversation_id=conversation_id,
        message_id=message_id,
    )
    return MessageStatusResponse(
        message=MessageResponse.model_validate(msg),
        conversation_updated_at=conv.updated_at,
    )


@router.post(
    "/{message_id}/retry",
    response_model=MessageStatusResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
def retry_message(
    conversation_id: int,
    message_id: int,
    current_user: User = Depends(enforce_rate_limit),
    chat_service: ChatService = Depends(get_chat_service),
) -> MessageStatusResponse:
    msg, conv = chat_service.retry_message(
        user=current_user,
        conversation_id=conversation_id,
        message_id=message_id,
    )
    return MessageStatusResponse(
        message=MessageResponse.model_validate(msg),
        conversation_updated_at=conv.updated_at,
    )
