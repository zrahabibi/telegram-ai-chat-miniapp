from functools import lru_cache
from typing import List, Optional
from urllib.parse import urlsplit

from pydantic import model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

DEFAULT_DEV_SECRET_KEY = "dev-insecure-change-me-in-production-min-32-bytes"
DEFAULT_DEV_CORS_ORIGINS = "http://localhost:5173,http://127.0.0.1:5173"
MIN_PRODUCTION_SECRET_KEY_LENGTH = 32
_INSECURE_SECRET_MARKERS = (
    "replace-with",
    "change-me",
    "changeme",
    "dev-insecure",
    "your-secret",
    "placeholder",
)


def normalize_origin(raw_url: str) -> str:
    """Extract a pure lowercase CORS origin ('scheme://host[:port]') from a URL or origin string."""
    cleaned = (raw_url or "").strip()
    if not cleaned:
        return ""
    parsed = urlsplit(cleaned)
    if parsed.scheme.lower() in ("http", "https") and parsed.netloc:
        return f"{parsed.scheme.lower()}://{parsed.netloc.lower()}"
    return ""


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
    # Aligned with GENERATION_STALE_TIMEOUT_SECONDS (180s):
    # Per-attempt timeout (45s) + up to 2 retries bounded by total deadline (120s)
    AI_REQUEST_TIMEOUT_SECONDS: int = 45
    AI_TOTAL_DEADLINE_SECONDS: int = 120
    AI_MAX_RETRIES: int = 2
    AI_RETRY_BASE_DELAY_SECONDS: float = 1.0
    AI_RETRY_MAX_DELAY_SECONDS: float = 8.0
    AI_CIRCUIT_BREAKER_FAILURE_THRESHOLD: int = 5
    AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS: float = 20.0
    AI_MAX_OUTPUT_TOKENS_NORMAL: int = 2048
    AI_MAX_OUTPUT_TOKENS_HIGH: int = 4096

    DATABASE_URL: str = "mysql+pymysql://root:password@127.0.0.1:3306/telegram_ai_chat?charset=utf8mb4"
    TIDB_DATABASE_URL: str = ""
    TIDB_SSL_CA: str = ""
    DB_READ_TIMEOUT_SECONDS: int = 15
    DB_WRITE_TIMEOUT_SECONDS: int = 15

    CORS_ORIGINS: str = DEFAULT_DEV_CORS_ORIGINS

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
        if self.is_production:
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
        if self.AI_REQUEST_TIMEOUT_SECONDS <= 0:
            raise ValueError("AI_REQUEST_TIMEOUT_SECONDS must be positive.")
        if self.AI_TOTAL_DEADLINE_SECONDS <= 0:
            raise ValueError("AI_TOTAL_DEADLINE_SECONDS must be positive.")
        if self.AI_CIRCUIT_BREAKER_FAILURE_THRESHOLD < 0:
            raise ValueError("AI_CIRCUIT_BREAKER_FAILURE_THRESHOLD must be >= 0.")
        if self.AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS <= 0:
            raise ValueError("AI_CIRCUIT_BREAKER_COOLDOWN_SECONDS must be positive.")
        if self.AI_MAX_OUTPUT_TOKENS_NORMAL <= 0 or self.AI_MAX_OUTPUT_TOKENS_HIGH <= 0:
            raise ValueError("AI_MAX_OUTPUT_TOKENS_NORMAL and AI_MAX_OUTPUT_TOKENS_HIGH must be positive.")
        if self.DB_READ_TIMEOUT_SECONDS <= 0 or self.DB_WRITE_TIMEOUT_SECONDS <= 0:
            raise ValueError("DB_READ_TIMEOUT_SECONDS and DB_WRITE_TIMEOUT_SECONDS must be positive.")
        if self.GENERATION_STALE_TIMEOUT_SECONDS <= 0:
            raise ValueError("GENERATION_STALE_TIMEOUT_SECONDS must be positive.")
        if self.MAX_REQUEST_BODY_BYTES <= 0:
            raise ValueError("MAX_REQUEST_BODY_BYTES must be positive.")
        if self.TRUSTED_PROXY_HOPS <= 0:
            raise ValueError("TRUSTED_PROXY_HOPS must be a positive integer.")

        return self

    @property
    def is_production(self) -> bool:
        return (self.APP_ENV or "").strip().lower() in ("production", "prod")

    @property
    def effective_ai_total_deadline_seconds(self) -> float:
        """
        Guarantee total AI generation deadline always finishes strictly before
        GENERATION_STALE_TIMEOUT_SECONDS so stale recovery cannot race live tasks.
        """
        if self.GENERATION_STALE_TIMEOUT_SECONDS > 20:
            safe_upper = float(self.GENERATION_STALE_TIMEOUT_SECONDS - 15)
            return min(float(self.AI_TOTAL_DEADLINE_SECONDS), safe_upper)
        return min(float(self.AI_TOTAL_DEADLINE_SECONDS), float(self.GENERATION_STALE_TIMEOUT_SECONDS))

    @property
    def effective_trust_proxy_headers(self) -> bool:
        if self.TRUST_PROXY_HEADERS is not None:
            return self.TRUST_PROXY_HEADERS
        return self.is_production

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
        origins: List[str] = []
        raw_cors = (self.CORS_ORIGINS or "").strip()

        # In production, ignore the built-in localhost development default unless explicitly overridden.
        if not (self.is_production and raw_cors == DEFAULT_DEV_CORS_ORIGINS):
            for item in raw_cors.split(","):
                origin = normalize_origin(item)
                if origin and origin not in origins:
                    origins.append(origin)

        if self.TELEGRAM_WEBAPP_URL:
            webapp_origin = normalize_origin(self.TELEGRAM_WEBAPP_URL)
            if webapp_origin and webapp_origin not in origins:
                origins.append(webapp_origin)
        return origins


@lru_cache
def get_settings() -> Settings:
    return Settings()
