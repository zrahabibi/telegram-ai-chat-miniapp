from __future__ import annotations

import re

MAX_TITLE_LENGTH = 60
_WHITESPACE_RE = re.compile(r"\s+")


def generate_conversation_title(first_message: str, max_length: int = MAX_TITLE_LENGTH) -> str:
    """
    Deterministically generate a concise, readable title from the first user message
    without making any external AI call.
    """
    normalized = _WHITESPACE_RE.sub(" ", (first_message or "").strip())
    if not normalized:
        return "New Chat"

    if len(normalized) <= max_length:
        return normalized

    truncated = normalized[: max_length - 1].rstrip()
    # Prefer cutting on a word boundary when reasonable
    last_space = truncated.rfind(" ")
    if last_space >= int(max_length * 0.5):
        truncated = truncated[:last_space].rstrip(" ,;:-")

    return f"{truncated}…"
