from __future__ import annotations

import asyncio
import logging
import random
from dataclasses import dataclass
from typing import Any, Awaitable, Callable, Protocol, Sequence

from app.ai.exceptions import AIServiceError

logger = logging.getLogger(__name__)

# Gemma 4 thinking_level mapping documented for the Gemini API:
# Normal -> minimal (ThinkingLevel.MINIMAL), High -> high (ThinkingLevel.HIGH)
THINKING_LEVEL_MAP: dict[str, str] = {
    "normal": "minimal",
    "high": "high",
}

# Transient HTTP status codes eligible for limited automatic retry with exponential backoff
RETRYABLE_HTTP_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})

SYSTEM_INSTRUCTION = (
    "You are a helpful, concise, and knowledgeable AI assistant inside a Telegram chat app. "
    "Always reply in the same language as the user's latest message unless the user asks for another language. "
    "Format responses clearly using standard Markdown and fenced code blocks with language tags when helpful."
)


@dataclass(frozen=True)
class ChatTurn:
    role: str  # "user" or "assistant"
    content: str


class AIClientProtocol(Protocol):
    async def generate_reply(
        self,
        turns: Sequence[ChatTurn],
        thinking_level: str,
    ) -> str: ...


class GemmaAIService:
    """Google Gen AI SDK wrapper for Gemma 4 models."""

    def __init__(
        self,
        api_key: str,
        model_name: str = "gemma-4-26b-a4b-it",
        timeout_seconds: int = 90,
        max_retries: int = 3,
        retry_base_delay_seconds: float = 1.0,
        retry_max_delay_seconds: float = 8.0,
        retry_jitter_ratio: float = 0.2,
        max_output_tokens_normal: int = 2048,
        max_output_tokens_high: int = 4096,
        sleep_fn: Callable[[float], Awaitable[None]] = asyncio.sleep,
        random_fn: Callable[[], float] = random.random,
    ) -> None:
        self._api_key = api_key
        self.model_name = model_name
        self.timeout_seconds = timeout_seconds
        self.max_retries = max(0, int(max_retries))
        self.retry_base_delay_seconds = max(0.0, float(retry_base_delay_seconds))
        self.retry_max_delay_seconds = max(
            self.retry_base_delay_seconds, float(retry_max_delay_seconds)
        )
        self.retry_jitter_ratio = max(0.0, float(retry_jitter_ratio))
        self.max_output_tokens_normal = max(1, int(max_output_tokens_normal))
        self.max_output_tokens_high = max(1, int(max_output_tokens_high))
        self._sleep_fn = sleep_fn
        self._random_fn = random_fn

    @staticmethod
    def map_thinking_level(thinking_level: str) -> str:
        mapped = THINKING_LEVEL_MAP.get(thinking_level)
        if mapped is None:
            raise AIServiceError(
                code="invalid_thinking_level",
                user_message="Unsupported thinking level selected.",
                retryable=False,
            )
        return mapped

    def get_max_output_tokens(self, thinking_level: str) -> int:
        # Validate thinking_level first via the canonical map
        self.map_thinking_level(thinking_level)
        if thinking_level == "high":
            return self.max_output_tokens_high
        return self.max_output_tokens_normal

    @classmethod
    def _build_thinking_config(cls, types_mod: Any, thinking_level: str) -> Any:
        """
        Build types.ThinkingConfig using the verified SDK schema without assuming
        types.ThinkingLevel exists on older SDK versions.
        - Maps Normal -> minimal (ThinkingLevel.MINIMAL) and High -> high (ThinkingLevel.HIGH).
        - Fails explicitly if the installed SDK's ThinkingConfig does not support thinking_level.
        """
        mapped_level = cls.map_thinking_level(thinking_level)

        thinking_config_cls = getattr(types_mod, "ThinkingConfig", None)
        if thinking_config_cls is None:
            logger.error("Installed google-genai SDK does not expose types.ThinkingConfig.")
            raise AIServiceError(
                code="sdk_outdated",
                user_message="Server AI SDK is outdated and does not support thinking configuration.",
                retryable=False,
            )

        model_fields = getattr(thinking_config_cls, "model_fields", None)
        if isinstance(model_fields, dict) and "thinking_level" not in model_fields:
            logger.error(
                "Installed google-genai SDK's ThinkingConfig lacks 'thinking_level'. "
                "Upgrade google-genai to >=3.12.0."
            )
            raise AIServiceError(
                code="sdk_outdated",
                user_message="Server AI SDK is outdated and does not support Gemma 4 thinking levels.",
                retryable=False,
            )

        # Prefer the SDK's ThinkingLevel enum (MINIMAL / HIGH) when available to avoid
        # Pydantic serialization warnings on generate_content; fall back to the lowercase
        # documented string ("minimal" / "high") if the enum class is not exposed.
        thinking_level_enum_cls = getattr(types_mod, "ThinkingLevel", None)
        if thinking_level_enum_cls is not None:
            enum_member = getattr(thinking_level_enum_cls, mapped_level.upper(), None)
            level_value: Any = enum_member if enum_member is not None else mapped_level
        else:
            level_value = mapped_level

        try:
            return thinking_config_cls(thinking_level=level_value)
        except Exception as exc:
            logger.error(
                "Failed to construct ThinkingConfig(thinking_level=%r): %s",
                level_value,
                exc,
            )
            raise AIServiceError(
                code="sdk_outdated",
                user_message="Server AI SDK could not configure Gemma 4 thinking level.",
                retryable=False,
            ) from exc

    def _build_generate_config(self, types_mod: Any, thinking_level: str) -> Any:
        thinking_config = self._build_thinking_config(types_mod, thinking_level)
        max_output_tokens = self.get_max_output_tokens(thinking_level)
        return types_mod.GenerateContentConfig(
            system_instruction=SYSTEM_INSTRUCTION,
            thinking_config=thinking_config,
            max_output_tokens=max_output_tokens,
        )

    def _compute_backoff_delay(self, retry_index: int) -> float:
        """Compute capped exponential backoff delay (retry_index starts at 0)."""
        raw_delay = self.retry_base_delay_seconds * (2 ** retry_index)
        capped = min(raw_delay, self.retry_max_delay_seconds)
        if self.retry_jitter_ratio > 0 and capped > 0:
            jitter = capped * self.retry_jitter_ratio * self._random_fn()
            return min(capped + jitter, self.retry_max_delay_seconds)
        return capped

    def _build_contents(self, types_mod: Any, turns: Sequence[ChatTurn]) -> list:
        contents = []
        for turn in turns:
            api_role = "user" if turn.role == "user" else "model"
            contents.append(
                types_mod.Content(
                    role=api_role,
                    parts=[types_mod.Part.from_text(text=turn.content)],
                )
            )
        return contents

    @staticmethod
    def _extract_response_text(response: Any) -> str:
        # Prefer explicit non-thought parts so internal reasoning text is never leaked.
        candidates = getattr(response, "candidates", None) or []
        if candidates:
            content = getattr(candidates[0], "content", None)
            parts = getattr(content, "parts", None) or []
            answer_chunks: list[str] = []
            for part in parts:
                if getattr(part, "thought", False):
                    continue
                text = getattr(part, "text", None)
                if text:
                    answer_chunks.append(text)
            if answer_chunks:
                joined = "".join(answer_chunks).strip()
                if joined:
                    return joined

        fallback_text = getattr(response, "text", None)
        if isinstance(fallback_text, str) and fallback_text.strip():
            return fallback_text.strip()

        raise AIServiceError(
            code="empty_response",
            user_message="The AI model returned an empty response. Please retry.",
            retryable=True,
        )

    @staticmethod
    def _is_timeout_exception(exc: Exception) -> bool:
        if isinstance(exc, (TimeoutError, asyncio.TimeoutError)):
            return True
        cls_names = {c.__name__ for c in type(exc).__mro__}
        return bool(cls_names & {"TimeoutException", "ReadTimeout", "ConnectTimeout", "WriteTimeout", "PoolTimeout"})

    @staticmethod
    def _is_network_exception(exc: Exception) -> bool:
        if isinstance(exc, (ConnectionError, OSError)):
            return True
        cls_names = {c.__name__ for c in type(exc).__mro__}
        return bool(cls_names & {"ConnectError", "NetworkError", "TransportError", "RemoteProtocolError"})

    def _map_api_error(self, exc: Exception) -> AIServiceError:
        status_code = getattr(exc, "code", None)
        logger.warning(
            "Gemini APIError for model=%s status_code=%s status=%s",
            self.model_name,
            status_code,
            getattr(exc, "status", None),
        )
        if status_code in (401, 403):
            return AIServiceError(
                code="invalid_api_key",
                user_message="AI service authentication failed. Please contact the administrator.",
                retryable=False,
                status_code=status_code,
            )
        if status_code == 404:
            return AIServiceError(
                code="model_not_found",
                user_message="The configured AI model is currently unavailable.",
                retryable=False,
                status_code=status_code,
            )
        if status_code == 429:
            return AIServiceError(
                code="rate_limited",
                user_message="The AI service is temporarily busy or rate-limited. Please wait a moment and tap Retry.",
                retryable=True,
                status_code=status_code,
            )
        if status_code == 503:
            return AIServiceError(
                code="service_unavailable",
                user_message="The AI model is temporarily unavailable due to high demand. Please wait a moment and tap Retry.",
                retryable=True,
                status_code=status_code,
            )
        if status_code in (500, 502, 504):
            return AIServiceError(
                code="temporary_api_error",
                user_message="The AI service is temporarily unavailable due to a server error. Please wait a moment and tap Retry.",
                retryable=True,
                status_code=status_code,
            )
        return AIServiceError(
            code="api_error",
            user_message="The AI service could not process this request. Please retry.",
            retryable=True,
            status_code=status_code if isinstance(status_code, int) else None,
        )

    def _sync_generate(self, turns: Sequence[ChatTurn], thinking_level: str) -> str:
        if not self._api_key or not self._api_key.strip():
            raise AIServiceError(
                code="missing_api_key",
                user_message="AI service is not configured yet. Please contact the administrator.",
                retryable=False,
            )

        try:
            from google import genai
            from google.genai import errors as genai_errors
            from google.genai import types
        except ImportError as exc:
            logger.error("google-genai package is not installed.")
            raise AIServiceError(
                code="sdk_missing",
                user_message="AI service dependency is unavailable on the server.",
                retryable=False,
            ) from exc

        config = self._build_generate_config(types, thinking_level)

        client = genai.Client(
            api_key=self._api_key,
            http_options=types.HttpOptions(timeout=int(self.timeout_seconds * 1000)),
        )

        contents = self._build_contents(types, turns)

        try:
            response = client.models.generate_content(
                model=self.model_name,
                contents=contents,
                config=config,
            )
        except genai_errors.APIError as exc:
            raise self._map_api_error(exc) from exc
        except AIServiceError:
            raise
        except Exception as exc:
            if self._is_timeout_exception(exc):
                logger.warning("AI request timed out for model=%s", self.model_name)
                raise AIServiceError(
                    code="timeout",
                    user_message="The AI response timed out. Please retry.",
                    retryable=True,
                ) from exc
            if self._is_network_exception(exc):
                logger.warning("Network error contacting Gemini API: %s", type(exc).__name__)
                raise AIServiceError(
                    code="network_error",
                    user_message="A network error occurred while contacting the AI service. Please retry.",
                    retryable=True,
                ) from exc
            logger.exception("Unexpected error during AI generation: %s", type(exc).__name__)
            raise AIServiceError(
                code="unexpected_error",
                user_message="An unexpected error occurred while generating the response. Please retry.",
                retryable=True,
            ) from exc

        return self._extract_response_text(response)

    async def generate_reply(
        self,
        turns: Sequence[ChatTurn],
        thinking_level: str,
    ) -> str:
        """
        Execute Gemma 4 generation with limited exponential-backoff retries for
        temporary HTTP 429, 500, 502, 503, and 504 errors.
        Never switches models and never mutates database records during retries.
        """
        total_attempts = 1 + self.max_retries

        for attempt in range(total_attempts):
            try:
                return await asyncio.wait_for(
                    asyncio.to_thread(self._sync_generate, turns, thinking_level),
                    timeout=self.timeout_seconds + 5,
                )
            except asyncio.TimeoutError as exc:
                logger.warning("Async timeout waiting for model=%s", self.model_name)
                raise AIServiceError(
                    code="timeout",
                    user_message="The AI response timed out. Please retry.",
                    retryable=True,
                ) from exc
            except AIServiceError as exc:
                is_transient_http = exc.status_code in RETRYABLE_HTTP_STATUS_CODES
                has_retries_left = attempt < (total_attempts - 1)
                if is_transient_http and has_retries_left:
                    delay = self._compute_backoff_delay(attempt)
                    logger.warning(
                        "Transient HTTP %s from model=%s (thinking_level=%s); "
                        "retrying attempt %s/%s in %.2fs",
                        exc.status_code,
                        self.model_name,
                        thinking_level,
                        attempt + 2,
                        total_attempts,
                        delay,
                    )
                    await self._sleep_fn(delay)
                    continue

                if is_transient_http:
                    logger.warning(
                        "Exhausted all %s attempts for model=%s (thinking_level=%s) "
                        "after HTTP %s",
                        total_attempts,
                        self.model_name,
                        thinking_level,
                        exc.status_code,
                    )
                raise

        # Unreachable because the loop either returns or raises on the final attempt
        raise AIServiceError(
            code="service_unavailable",
            user_message="The AI model is temporarily unavailable. Please wait a moment and tap Retry.",
            retryable=True,
        )
