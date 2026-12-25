from datetime import datetime
from typing import List

from pydantic import BaseModel, ConfigDict, field_serializer

from app.schemas.auth import ThinkingLevel, _serialize_utc
from app.schemas.message import MessageResponse


class ConversationSummaryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    title: str
    thinking_level: ThinkingLevel
    has_active_generation: bool = False
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_dt(self, dt: datetime) -> str:
        return _serialize_utc(dt)


class ConversationDetailResponse(BaseModel):
    conversation: ConversationSummaryResponse
    messages: List[MessageResponse]


class UpdateThinkingLevelRequest(BaseModel):
    thinking_level: ThinkingLevel


class UpdateThinkingLevelResponse(BaseModel):
    conversation: ConversationSummaryResponse
    default_thinking_level: ThinkingLevel


class MessageSubmissionResponse(BaseModel):
    conversation: ConversationSummaryResponse
    user_message: MessageResponse
    assistant_message: MessageResponse
