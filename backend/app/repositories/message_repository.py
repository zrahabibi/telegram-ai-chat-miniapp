from __future__ import annotations

from datetime import datetime, timedelta
from typing import List, Optional, Tuple

from sqlalchemy import case, func, or_, select
from sqlalchemy.orm import Session

from app.models.base import utc_now
from app.models.conversation import Conversation
from app.models.message import Message, MessageRole, MessageStatus


class MessageRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_for_conversation(
        self,
        conversation_id: int,
        limit: Optional[int] = None,
        before_id: Optional[int] = None,
    ) -> List[Message]:
        """
        List messages for a conversation in chronological (id ASC) order.
        When `limit` is provided, loads only the most recent `limit` messages
        (optionally strictly older than `before_id`) to bound memory and DB I/O.
        """
        if limit is None and before_id is None:
            stmt = (
                select(Message)
                .where(Message.conversation_id == conversation_id)
                .order_by(Message.id.asc())
            )
            return list(self.db.execute(stmt).scalars().all())

        stmt = select(Message).where(Message.conversation_id == conversation_id)
        if before_id is not None:
            stmt = stmt.where(Message.id < before_id)
        stmt = stmt.order_by(Message.id.desc())
        if limit is not None:
            stmt = stmt.limit(max(1, int(limit)))

        rows = list(self.db.execute(stmt).scalars().all())
        rows.reverse()
        return rows

    def list_recent_for_context(
        self,
        conversation_id: int,
        up_to_message_id: int,
        limit: int,
    ) -> List[Message]:
        """
        Load only the bounded tail of completed messages up to and including
        `up_to_message_id` in chronological order, avoiding loading full chat histories.
        """
        stmt = (
            select(Message)
            .where(
                Message.conversation_id == conversation_id,
                Message.id <= up_to_message_id,
                or_(
                    Message.id == up_to_message_id,
                    Message.status == MessageStatus.COMPLETED,
                ),
            )
            .order_by(Message.id.desc())
            .limit(max(1, int(limit)))
        )
        rows = list(self.db.execute(stmt).scalars().all())
        rows.reverse()
        return rows

    def get_by_id(self, message_id: int, conversation_id: int) -> Optional[Message]:
        stmt = select(Message).where(
            Message.id == message_id,
            Message.conversation_id == conversation_id,
        )
        return self.db.execute(stmt).scalar_one_or_none()

    def get_with_conversation_for_user(
        self,
        message_id: int,
        conversation_id: int,
        user_id: int,
    ) -> Optional[Tuple[Message, Conversation]]:
        """Fetch a message and its parent conversation in a single ownership-scoped JOIN."""
        stmt = (
            select(Message, Conversation)
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(
                Message.id == message_id,
                Message.conversation_id == conversation_id,
                Conversation.user_id == user_id,
            )
        )
        row = self.db.execute(stmt).first()
        if row is None:
            return None
        return row[0], row[1]

    def get_active_generation(self, conversation_id: int) -> Optional[Message]:
        stmt = select(Message).where(
            Message.conversation_id == conversation_id,
            Message.status.in_(MessageStatus.ACTIVE_STATUSES),
        )
        return self.db.execute(stmt).scalars().first()

    def count_active_generations_for_user(self, user_id: int) -> int:
        stmt = (
            select(func.count(Message.id))
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(
                Conversation.user_id == user_id,
                Message.role == MessageRole.ASSISTANT,
                Message.status.in_(MessageStatus.ACTIVE_STATUSES),
            )
        )
        return int(self.db.execute(stmt).scalar_one() or 0)

    def count_active_generations_global(self) -> int:
        stmt = select(func.count(Message.id)).where(
            Message.role == MessageRole.ASSISTANT,
            Message.status.in_(MessageStatus.ACTIVE_STATUSES),
        )
        return int(self.db.execute(stmt).scalar_one() or 0)

    def count_daily_generations_for_user(self, user_id: int, since: datetime) -> int:
        """
        Count persistent user-initiated generation attempts since `since` (UTC day start)
        without requiring an extra migration/table:
        - Messages created today contribute their full `attempt_count`.
        - Prior-day messages retried today (`created_at < since` and `updated_at >= since`)
          contribute 1 instead of pulling all prior-day failed attempts into today's quota.
        """
        daily_contribution = case(
            (Message.created_at >= since, Message.attempt_count),
            else_=1,
        )
        stmt = (
            select(func.coalesce(func.sum(daily_contribution), 0))
            .join(Conversation, Message.conversation_id == Conversation.id)
            .where(
                Conversation.user_id == user_id,
                Message.role == MessageRole.ASSISTANT,
                Message.updated_at >= since,
            )
        )
        return int(self.db.execute(stmt).scalar_one() or 0)

    def create_user_message(self, conversation_id: int, content: str) -> Message:
        now = utc_now()
        msg = Message(
            conversation_id=conversation_id,
            role=MessageRole.USER,
            content=content,
            status=MessageStatus.COMPLETED,
            attempt_count=0,
            created_at=now,
            updated_at=now,
        )
        self.db.add(msg)
        self.db.flush()
        return msg

    def create_assistant_message(
        self,
        conversation_id: int,
        reply_to_message_id: int,
        thinking_level: str,
        status: str = MessageStatus.PROCESSING,
    ) -> Message:
        now = utc_now()
        msg = Message(
            conversation_id=conversation_id,
            role=MessageRole.ASSISTANT,
            content="",
            status=status,
            error_message=None,
            reply_to_message_id=reply_to_message_id,
            attempt_count=1,
            thinking_level_used=thinking_level,
            processing_started_at=now if status == MessageStatus.PROCESSING else None,
            created_at=now,
            updated_at=now,
        )
        self.db.add(msg)
        self.db.flush()
        return msg

    def recover_stale_messages(
        self,
        stale_timeout_seconds: int,
        conversation_id: Optional[int] = None,
        user_id: Optional[int] = None,
        mark_all_inflight: bool = False,
        reason: Optional[str] = None,
    ) -> int:
        if not mark_all_inflight and conversation_id is None and user_id is None:
            raise ValueError(
                "recover_stale_messages requires conversation_id or user_id unless mark_all_inflight=True."
            )

        now = utc_now()
        stmt = select(Message).where(Message.status.in_(MessageStatus.ACTIVE_STATUSES))
        if conversation_id is not None:
            stmt = stmt.where(Message.conversation_id == conversation_id)
        if user_id is not None:
            user_conv_ids = select(Conversation.id).where(Conversation.user_id == user_id)
            stmt = stmt.where(Message.conversation_id.in_(user_conv_ids))

        if not mark_all_inflight:
            cutoff: datetime = now - timedelta(seconds=stale_timeout_seconds)
            stmt = stmt.where(
                (Message.processing_started_at <= cutoff)
                | (
                    Message.processing_started_at.is_(None)
                    & (Message.updated_at <= cutoff)
                )
            )

        stale_messages = list(self.db.execute(stmt).scalars().all())
        if not stale_messages:
            return 0

        error_text = reason or (
            "Generation was interrupted because the server restarted. Please retry."
            if mark_all_inflight
            else "Response generation timed out. Please retry."
        )
        for msg in stale_messages:
            msg.status = MessageStatus.FAILED
            msg.error_message = error_text
            msg.processing_started_at = None
            msg.updated_at = now

        self.db.flush()
        return len(stale_messages)
