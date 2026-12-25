from datetime import datetime
from typing import Literal, Optional

from pydantic import BaseModel, ConfigDict, Field, field_serializer, field_validator

from app.schemas.auth import ThinkingLevel, _serialize_utc

MessageRoleType = Literal["user", "assistant"]
MessageStatusType = Literal["pending", "processing", "completed", "failed"]


class SendMessageRequest(BaseModel):
    content: str = Field(..., min_length=1, max_length=16000)

    @field_validator("content")
    @classmethod
    def strip_and_validate_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Message content cannot be empty.")
        return cleaned


class CreateConversationAndMessageRequest(SendMessageRequest):
    thinking_level: Optional[ThinkingLevel] = None


class MessageResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    conversation_id: int
    role: MessageRoleType
    content: str
    status: MessageStatusType
    error_message: Optional[str] = None
    reply_to_message_id: Optional[int] = None
    attempt_count: int
    thinking_level_used: Optional[ThinkingLevel] = None
    created_at: datetime
    updated_at: datetime

    @field_serializer("created_at", "updated_at")
    def serialize_dt(self, dt: datetime) -> str:
        return _serialize_utc(dt)


class MessageStatusResponse(BaseModel):
    message: MessageResponse
    conversation_updated_at: datetime

    @field_serializer("conversation_updated_at")
    def serialize_dt(self, dt: datetime) -> str:
        return _serialize_utc(dt)
