from datetime import datetime, timezone

from sqlalchemy import BigInteger, Integer
from sqlalchemy.orm import DeclarativeBase


def utc_now() -> datetime:
    """Return naive UTC datetime for consistent MySQL and SQLite storage."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


# MySQL uses BIGINT AUTO_INCREMENT; SQLite tests require INTEGER for AUTOINCREMENT PKs.
BigIntPK = BigInteger().with_variant(Integer, "sqlite")


class Base(DeclarativeBase):
    pass
