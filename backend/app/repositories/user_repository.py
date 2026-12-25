from __future__ import annotations

from typing import Optional

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.models.base import utc_now
from app.models.user import User


class UserRepository:
    def __init__(self, db: Session) -> None:
        self.db = db

    def get_by_id(self, user_id: int) -> Optional[User]:
        return self.db.get(User, user_id)

    def get_by_telegram_id(self, telegram_id: int) -> Optional[User]:
        stmt = select(User).where(User.telegram_id == telegram_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def upsert_telegram_user(
        self,
        telegram_id: int,
        username: Optional[str],
        first_name: Optional[str],
    ) -> User:
        user = self.get_by_telegram_id(telegram_id)
        now = utc_now()
        if user is None:
            user = User(
                telegram_id=telegram_id,
                username=username,
                first_name=first_name,
                default_thinking_level="normal",
                created_at=now,
                updated_at=now,
            )
            self.db.add(user)
            self.db.flush()
            return user

        user.username = username
        user.first_name = first_name
        user.updated_at = now
        self.db.flush()
        return user
