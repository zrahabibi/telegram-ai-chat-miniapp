from logging.config import fileConfig

from alembic import context

from app.core.config import get_settings
from app.database.session import create_db_engine, prepare_database_url
from app.models.base import Base
import app.models  # noqa: F401 - ensure all models are registered on metadata

config = context.config
if config.config_file_name is not None:
    fileConfig(config.config_file_name)

settings = get_settings()
target_metadata = Base.metadata


def run_migrations_offline() -> None:
    url, _ = prepare_database_url(
        settings.active_database_url,
        is_tidb=settings.is_tidb_enabled,
    )
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        compare_type=True,
    )
    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    connectable = create_db_engine(
        database_url=settings.active_database_url,
        is_tidb=settings.is_tidb_enabled,
        ssl_ca=settings.TIDB_SSL_CA,
        use_null_pool=True,
    )
    try:
        with connectable.connect() as connection:
            context.configure(
                connection=connection,
                target_metadata=target_metadata,
                compare_type=True,
            )
            with context.begin_transaction():
                context.run_migrations()
    finally:
        connectable.dispose()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
