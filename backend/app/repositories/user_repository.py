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

    def lock_for_update(self, user_id: int) -> Optional[User]:
        """
        Acquire a row-level lock on the user record to serialize per-user quota
        and concurrency checks across simultaneous requests on MySQL/TiDB.
        (SQLite ignores FOR UPDATE; concurrency guarantees require MySQL/TiDB.)
        """
        stmt = select(User).where(User.id == user_id)
        if self.db.bind is not None and self.db.bind.dialect.name != "sqlite":
            stmt = stmt.with_for_update()
        return self.db.execute(stmt).scalar_one_or_none()

    def get_by_telegram_id(self, telegram_id: int) -> Optional[User]:
        stmt = select(User).where(User.telegram_id == telegram_id)
        return self.db.execute(stmt).scalar_one_or_none()

    def upsert_telegram_user_if_changed(
        self,
        telegram_id: int,
        username: Optional[str],
        first_name: Optional[str],
    ) -> tuple[User, bool]:
        """
        Create a new user or update profile fields only when they actually changed,
        avoiding unnecessary database writes during unchanged Telegram logins.
        Returns (user, changed).
        """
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
            return user, True

        if user.username == username and user.first_name == first_name:
            return user, False

        user.username = username
        user.first_name = first_name
        user.updated_at = now
        self.db.flush()
        return user, True

    def upsert_telegram_user(
        self,
        telegram_id: int,
        username: Optional[str],
        first_name: Optional[str],
    ) -> User:
        user, _ = self.upsert_telegram_user_if_changed(
            telegram_id=telegram_id,
            username=username,
            first_name=first_name,
        )
        return user
