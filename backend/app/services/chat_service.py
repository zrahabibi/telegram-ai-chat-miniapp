from __future__ import annotations

import logging
from typing import List, Optional, Tuple

from fastapi import HTTPException, status
from sqlalchemy.orm import Session

from app.models.base import utc_now
from app.models.conversation import Conversation
from app.models.message import Message, MessageRole, MessageStatus
from app.models.user import User
from app.repositories.conversation_repository import ConversationRepository
from app.repositories.message_repository import MessageRepository
from app.services.generation_manager import GenerationManager
from app.services.title_service import generate_conversation_title

logger = logging.getLogger(__name__)


class ChatService:
    def __init__(
        self,
        db: Session,
        generation_manager: GenerationManager,
        stale_timeout_seconds: int = 180,
        daily_generation_limit_per_user: int = 100,
        max_concurrent_generations_per_user: int = 2,
        max_concurrent_generations_global: int = 10,
        max_manual_retries_per_message: int = 5,
    ) -> None:
        self.db = db
        self.conv_repo = ConversationRepository(db)
        self.msg_repo = MessageRepository(db)
        self.generation_manager = generation_manager
        self.stale_timeout_seconds = stale_timeout_seconds
        self.daily_generation_limit_per_user = daily_generation_limit_per_user
        self.max_concurrent_generations_per_user = max_concurrent_generations_per_user
        self.max_concurrent_generations_global = max_concurrent_generations_global
        self.max_manual_retries_per_message = max_manual_retries_per_message

    def _enforce_generation_quotas(self, user: User) -> None:
        """
        Enforce per-user concurrency, global concurrency, and DB-backed daily quota
        before admitting a new AI generation or manual retry.
        """
        recovered = self.msg_repo.recover_stale_messages(
            self.stale_timeout_seconds,
            user_id=user.id,
        )
        if recovered:
            self.db.commit()

        if self.max_concurrent_generations_per_user > 0:
            user_active = self.msg_repo.count_active_generations_for_user(user.id)
            if user_active >= self.max_concurrent_generations_per_user:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=(
                        "You already have the maximum number of simultaneous responses "
                        "generating. Please wait for one to finish."
                    ),
                )

        if self.max_concurrent_generations_global > 0:
            global_active = self.msg_repo.count_active_generations_global()
            if global_active >= self.max_concurrent_generations_global:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail=(
                        "The AI service is currently handling too many simultaneous requests. "
                        "Please try again shortly."
                    ),
                )

        if self.daily_generation_limit_per_user > 0:
            day_start = utc_now().replace(hour=0, minute=0, second=0, microsecond=0)
            daily_used = self.msg_repo.count_daily_generations_for_user(
                user_id=user.id,
                since=day_start,
            )
            if daily_used >= self.daily_generation_limit_per_user:
                raise HTTPException(
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                    detail="Daily AI message limit reached. Please try again tomorrow.",
                )

    def _schedule_generation_or_fail(
        self,
        conv: Conversation,
        assistant_msg: Message,
        user_message_id: int,
        thinking_level: str,
    ) -> None:
        try:
            self.generation_manager.schedule_generation(
                conversation_id=conv.id,
                assistant_message_id=assistant_msg.id,
                user_message_id=user_message_id,
                thinking_level=thinking_level,
            )
        except Exception as exc:
            logger.exception(
                "Failed to schedule background generation conversation=%s assistant_msg=%s",
                conv.id,
                assistant_msg.id,
            )
            now = utc_now()
            assistant_msg.status = MessageStatus.FAILED
            assistant_msg.error_message = (
                "Failed to start response generation. Please retry."
            )
            assistant_msg.processing_started_at = None
            assistant_msg.updated_at = now
            conv.updated_at = now
            self.db.commit()
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Failed to start response generation. Please retry.",
            ) from exc

    def list_conversations(self, user: User) -> List[Tuple[Conversation, bool]]:
        # Recover stale tasks strictly within this user's own conversations
        recovered = self.msg_repo.recover_stale_messages(
            self.stale_timeout_seconds,
            user_id=user.id,
        )
        if recovered:
            self.db.commit()

        conversations = self.conv_repo.list_for_user(user.id)
        active_ids = self.conv_repo.get_active_conversation_ids([c.id for c in conversations])
        return [(conv, conv.id in active_ids) for conv in conversations]

    def get_conversation_detail(
        self,
        user: User,
        conversation_id: int,
    ) -> Tuple[Conversation, List[Message], bool]:
        conv = self.conv_repo.get_for_user(conversation_id, user.id)
        if conv is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found.",
            )

        recovered = self.msg_repo.recover_stale_messages(
            self.stale_timeout_seconds,
            conversation_id=conv.id,
            user_id=user.id,
        )
        if recovered:
            self.db.commit()

        messages = self.msg_repo.list_for_conversation(conv.id)
        has_active = any(m.status in MessageStatus.ACTIVE_STATUSES for m in messages)
        return conv, messages, has_active

    def update_user_default_thinking_level(self, user: User, thinking_level: str) -> User:
        user.default_thinking_level = thinking_level
        user.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(user)
        return user

    def update_conversation_thinking_level(
        self,
        user: User,
        conversation_id: int,
        thinking_level: str,
    ) -> Tuple[Conversation, bool]:
        conv = self.conv_repo.get_for_user(conversation_id, user.id, for_update=True)
        if conv is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found.",
            )

        # Update both this conversation and the user's default preference;
        # other existing conversations retain their own settings.
        conv.thinking_level = thinking_level
        user.default_thinking_level = thinking_level
        user.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(conv)
        has_active = self.msg_repo.get_active_generation(conv.id) is not None
        return conv, has_active

    def create_conversation_and_send(
        self,
        user: User,
        content: str,
        thinking_level: Optional[str] = None,
    ) -> Tuple[Conversation, Message, Message]:
        self._enforce_generation_quotas(user)

        effective_level = thinking_level or user.default_thinking_level
        title = generate_conversation_title(content)

        if thinking_level is not None and thinking_level != user.default_thinking_level:
            user.default_thinking_level = thinking_level
            user.updated_at = utc_now()

        conv = self.conv_repo.create(
            user_id=user.id,
            title=title,
            thinking_level=effective_level,
        )
        user_msg = self.msg_repo.create_user_message(conv.id, content)
        assistant_msg = self.msg_repo.create_assistant_message(
            conversation_id=conv.id,
            reply_to_message_id=user_msg.id,
            thinking_level=effective_level,
            status=MessageStatus.PROCESSING,
        )
        conv.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(conv)
        self.db.refresh(user_msg)
        self.db.refresh(assistant_msg)

        self._schedule_generation_or_fail(
            conv=conv,
            assistant_msg=assistant_msg,
            user_message_id=user_msg.id,
            thinking_level=effective_level,
        )
        return conv, user_msg, assistant_msg

    def send_message(
        self,
        user: User,
        conversation_id: int,
        content: str,
    ) -> Tuple[Conversation, Message, Message]:
        conv = self.conv_repo.get_for_user(conversation_id, user.id, for_update=True)
        if conv is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found.",
            )

        # Recover any stale in-flight message before checking concurrency lock
        self.msg_repo.recover_stale_messages(
            self.stale_timeout_seconds,
            conversation_id=conv.id,
            user_id=user.id,
        )

        active = self.msg_repo.get_active_generation(conv.id)
        if active is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="A response is already being generated for this conversation.",
            )

        self._enforce_generation_quotas(user)

        user_msg = self.msg_repo.create_user_message(conv.id, content)
        assistant_msg = self.msg_repo.create_assistant_message(
            conversation_id=conv.id,
            reply_to_message_id=user_msg.id,
            thinking_level=conv.thinking_level,
            status=MessageStatus.PROCESSING,
        )
        conv.updated_at = utc_now()
        self.db.commit()
        self.db.refresh(conv)
        self.db.refresh(user_msg)
        self.db.refresh(assistant_msg)

        self._schedule_generation_or_fail(
            conv=conv,
            assistant_msg=assistant_msg,
            user_message_id=user_msg.id,
            thinking_level=conv.thinking_level,
        )
        return conv, user_msg, assistant_msg

    def get_message_status(
        self,
        user: User,
        conversation_id: int,
        message_id: int,
    ) -> Tuple[Message, Conversation]:
        conv = self.conv_repo.get_for_user(conversation_id, user.id)
        if conv is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found.",
            )

        recovered = self.msg_repo.recover_stale_messages(
            self.stale_timeout_seconds,
            conversation_id=conv.id,
            user_id=user.id,
        )
        if recovered:
            self.db.commit()

        msg = self.msg_repo.get_by_id(message_id, conv.id)
        if msg is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Message not found.",
            )
        return msg, conv

    def retry_message(
        self,
        user: User,
        conversation_id: int,
        message_id: int,
    ) -> Tuple[Message, Conversation]:
        conv = self.conv_repo.get_for_user(conversation_id, user.id, for_update=True)
        if conv is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Conversation not found.",
            )

        self.msg_repo.recover_stale_messages(
            self.stale_timeout_seconds,
            conversation_id=conv.id,
            user_id=user.id,
        )

        msg = self.msg_repo.get_by_id(message_id, conv.id)
        if msg is None:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="Message not found.",
            )
        if msg.role != MessageRole.ASSISTANT:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only failed assistant responses can be retried.",
            )
        if msg.status in MessageStatus.ACTIVE_STATUSES:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="This response is already being generated.",
            )
        if msg.status != MessageStatus.FAILED:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Only failed responses can be retried.",
            )

        active = self.msg_repo.get_active_generation(conv.id)
        if active is not None:
            raise HTTPException(
                status_code=status.HTTP_409_CONFLICT,
                detail="Another response is currently being generated for this conversation.",
            )

        if msg.reply_to_message_id is None:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail="Cannot retry message without an originating user message.",
            )

        # attempt_count starts at 1 for the initial generation; manual retries start from 2
        manual_retries_used = max(0, (msg.attempt_count or 1) - 1)
        if (
            self.max_manual_retries_per_message > 0
            and manual_retries_used >= self.max_manual_retries_per_message
        ):
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Maximum retry attempts reached for this response. Please send a new message.",
            )

        self._enforce_generation_quotas(user)

        now = utc_now()
        msg.status = MessageStatus.PROCESSING
        msg.content = ""
        msg.error_message = None
        msg.attempt_count = (msg.attempt_count or 0) + 1
        msg.thinking_level_used = conv.thinking_level
        msg.processing_started_at = now
        msg.updated_at = now
        conv.updated_at = now

        self.db.commit()
        self.db.refresh(msg)
        self.db.refresh(conv)

        self._schedule_generation_or_fail(
            conv=conv,
            assistant_msg=msg,
            user_message_id=msg.reply_to_message_id,
            thinking_level=conv.thinking_level,
        )
        return msg, conv
