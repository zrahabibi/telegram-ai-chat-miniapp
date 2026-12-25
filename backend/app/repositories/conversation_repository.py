from __future__ import annotations

from typing import List, Optional, Set

from sqlalchemy import desc, select
from sqlalchemy.orm import Session

from app.models.base import utc_now
from app.models.conversation import Conversation
from app.models.message import Message, MessageStatus


class ConversationRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def list_for_user(
        self,
        user_id: int,
        limit: int = 100,
        offset: int = 0,
    ) -> List[Conversation]:
        stmt = (
            select(Conversation)
            .where(Conversation.user_id == user_id)
            .order_by(desc(Conversation.updated_at), desc(Conversation.id))
            .offset(max(0, int(offset)))
            .limit(max(1, int(limit)))
        )
        return list(self.db.execute(stmt).scalars().all())

    def get_active_conversation_ids(self, conversation_ids: List[int]) -> Set[int]:
        if not conversation_ids:
            return set()
        stmt = (
            select(Message.conversation_id)
            .where(
                Message.conversation_id.in_(conversation_ids),
                Message.status.in_(MessageStatus.ACTIVE_STATUSES),
            )
            .distinct()
        )
        return set(self.db.execute(stmt).scalars().all())

    def get_for_user(
        self,
        conversation_id: int,
        user_id: int,
        for_update: bool = False,
    ) -> Optional[Conversation]:
        stmt = select(Conversation).where(
            Conversation.id == conversation_id,
            Conversation.user_id == user_id,
        )
        if for_update and self.db.bind is not None and self.db.bind.dialect.name != "sqlite":
            stmt = stmt.with_for_update()
        return self.db.execute(stmt).scalar_one_or_none()

    def create(self, user_id: int, title: str, thinking_level: str) -> Conversation:
        now = utc_now()
        conv = Conversation(
            user_id=user_id,
            title=title,
            thinking_level=thinking_level,
            created_at=now,
            updated_at=now,
        )
        self.db.add(conv)
        self.db.flush()
        return conv
