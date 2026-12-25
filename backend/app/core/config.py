from functools import lru_cache
from typing import List

from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "Telegram AI Chat Mini App"
    APP_ENV: str = "development"
    DEBUG: bool = False

    SECRET_KEY: str = "dev-insecure-change-me-in-production-min-32-bytes"
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 60 * 24 * 7  # 7 days

    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_BOT_USERNAME: str = ""
    TELEGRAM_WEBAPP_URL: str = ""
    TELEGRAM_INITDATA_MAX_AGE: int = 3600  # 1 hour

    GOOGLE_API_KEY: str = ""
    GEMMA_MODEL: str = "gemma-4-26b-a4b-it"
    AI_REQUEST_TIMEOUT_SECONDS: int = 90
    AI_MAX_RETRIES: int = 3
    AI_RETRY_BASE_DELAY_SECONDS: float = 1.0
    AI_RETRY_MAX_DELAY_SECONDS: float = 8.0

    DATABASE_URL: str = "mysql+pymysql://root:password@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4"
    TIDB_DATABASE_URL: str = ""
    TIDB_SSL_CA: str = ""

    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"

    MAX_CONTEXT_MESSAGES: int = 20
    MAX_CONTEXT_CHARS: int = 24000
    GENERATION_STALE_TIMEOUT_SECONDS: int = 180
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = 30

    @property
    def is_tidb_enabled(self) -> bool:
        return bool(self.TIDB_DATABASE_URL and self.TIDB_DATABASE_URL.strip())

    @property
    def active_database_url(self) -> str:
        if self.is_tidb_enabled:
            return self.TIDB_DATABASE_URL.strip()
        return self.DATABASE_URL.strip()

    @property
    def cors_origins_list(self) -> List[str]:
        origins = [o.strip().rstrip("/") for o in self.CORS_ORIGINS.split(",") if o.strip()]
        if self.TELEGRAM_WEBAPP_URL:
            webapp_origin = self.TELEGRAM_WEBAPP_URL.strip().rstrip("/")
            if webapp_origin and webapp_origin not in origins:
                origins.append(webapp_origin)
        return origins


@lru_cache
def get_settings() -> Settings:
    return Settings()
