from functools import lru_cache
from typing import List, Optional

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DEV_SECRET_KEY = "dev-insecure-change-me-in-production-min-32-bytes"
MIN_PRODUCTION_SECRET_KEY_LENGTH = 32
_INSECURE_SECRET_MARKERS = (
    "replace-with",
    "change-me",
    "changeme",
    "dev-insecure",
    "your-secret",
    "placeholder",
)


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    APP_NAME: str = "Telegram AI Chat Mini App"
    APP_ENV: str = "development"
    DEBUG: bool = False

    SECRET_KEY: str = DEFAULT_DEV_SECRET_KEY
    # Short-lived session JWT (3 hours default; frontend re-authenticates smoothly via Telegram initData)
    ACCESS_TOKEN_EXPIRE_MINUTES: int = 180

    TELEGRAM_BOT_TOKEN: str = ""
    TELEGRAM_BOT_USERNAME: str = ""
    TELEGRAM_WEBAPP_URL: str = ""
    # Strict freshness window for Telegram initData (10 minutes default)
    TELEGRAM_INITDATA_MAX_AGE: int = 600

    GOOGLE_API_KEY: str = ""
    GEMMA_MODEL: str = "gemma-4-26b-a4b-it"
    AI_REQUEST_TIMEOUT_SECONDS: int = 90
    AI_MAX_RETRIES: int = 3
    AI_RETRY_BASE_DELAY_SECONDS: float = 1.0
    AI_RETRY_MAX_DELAY_SECONDS: float = 8.0
    AI_MAX_OUTPUT_TOKENS_NORMAL: int = 2048
    AI_MAX_OUTPUT_TOKENS_HIGH: int = 4096

    DATABASE_URL: str = "mysql+pymysql://root:password@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4"
    TIDB_DATABASE_URL: str = ""
    TIDB_SSL_CA: str = ""

    CORS_ORIGINS: str = "http://localhost:5173,http://127.0.0.1:5173"

    MAX_CONTEXT_MESSAGES: int = 20
    MAX_CONTEXT_CHARS: int = 24000
    GENERATION_STALE_TIMEOUT_SECONDS: int = 180

    # Gemini API usage & concurrency controls
    RATE_LIMIT_REQUESTS_PER_MINUTE: int = 10
    DAILY_GENERATION_LIMIT_PER_USER: int = 100
    MAX_CONCURRENT_GENERATIONS_PER_USER: int = 2
    MAX_CONCURRENT_GENERATIONS_GLOBAL: int = 10
    MAX_MANUAL_RETRIES_PER_MESSAGE: int = 5

    # Endpoint-specific API rate limits (per minute)
    AUTH_RATE_LIMIT_PER_MINUTE: int = 20
    GENERATION_IP_RATE_LIMIT_PER_MINUTE: int = 60
    WRITE_RATE_LIMIT_PER_MINUTE: int = 30
    READ_RATE_LIMIT_PER_MINUTE: int = 180

    # HTTP request body limit: 100 KB (102,400 bytes)
    # Fits 16,000-char messages in both raw UTF-8 (Persian ~32 KB, Emojis ~64 KB)
    # and ASCII-escaped JSON (\uXXXX Persian ~96 KB) while blocking oversized payloads.
    MAX_REQUEST_BODY_BYTES: int = 102400

    # Reverse proxy / Render IP extraction controls
    # None -> auto-enabled only in production when direct peer is a trusted proxy IP
    TRUST_PROXY_HEADERS: Optional[bool] = None
    TRUSTED_PROXY_HOPS: int = 1
    TRUSTED_PROXY_CIDRS: str = ""

    @model_validator(mode="after")
    def validate_security_and_limits(self) -> "Settings":
        env = (self.APP_ENV or "").strip().lower()
        if env in ("production", "prod"):
            secret = (self.SECRET_KEY or "").strip()
            lowered = secret.lower()
            if (
                not secret
                or secret == DEFAULT_DEV_SECRET_KEY
                or len(secret) < MIN_PRODUCTION_SECRET_KEY_LENGTH
                or len(set(secret)) < 8
                or any(marker in lowered for marker in _INSECURE_SECRET_MARKERS)
            ):
                raise ValueError(
                    "SECRET_KEY must be set to a strong random value (at least 32 characters) "
                    "when APP_ENV is production. Generate one with: "
                    'python -c "import secrets; print(secrets.token_urlsafe(48))"'
                )

        if self.TELEGRAM_INITDATA_MAX_AGE <= 0:
            raise ValueError("TELEGRAM_INITDATA_MAX_AGE must be a positive integer.")
        if self.ACCESS_TOKEN_EXPIRE_MINUTES <= 0:
            raise ValueError("ACCESS_TOKEN_EXPIRE_MINUTES must be a positive integer.")
        if self.AI_MAX_OUTPUT_TOKENS_NORMAL <= 0 or self.AI_MAX_OUTPUT_TOKENS_HIGH <= 0:
            raise ValueError("AI_MAX_OUTPUT_TOKENS_NORMAL and AI_MAX_OUTPUT_TOKENS_HIGH must be positive.")
        if self.MAX_REQUEST_BODY_BYTES <= 0:
            raise ValueError("MAX_REQUEST_BODY_BYTES must be positive.")
        if self.TRUSTED_PROXY_HOPS <= 0:
            raise ValueError("TRUSTED_PROXY_HOPS must be a positive integer.")

        return self

    @property
    def effective_trust_proxy_headers(self) -> bool:
        if self.TRUST_PROXY_HEADERS is not None:
            return self.TRUST_PROXY_HEADERS
        return (self.APP_ENV or "").strip().lower() in ("production", "prod")

    @property
    def trusted_proxy_cidrs_list(self) -> List[str]:
        return [c.strip() for c in self.TRUSTED_PROXY_CIDRS.split(",") if c.strip()]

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
