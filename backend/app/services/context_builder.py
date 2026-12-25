from __future__ import annotations

from typing import List, Protocol, Sequence

from app.ai.gemma_service import ChatTurn


class MessageLike(Protocol):
    id: int
    role: str
    content: str
    status: str


def build_model_context(
    messages: Sequence[MessageLike],
    up_to_user_message_id: int,
    max_messages: int = 20,
    max_chars: int = 24000,
) -> List[ChatTurn]:
    """
    Select recent completed messages up to and including `up_to_user_message_id`,
    bounded by both message count and character budget.
    Always includes the target user message (truncated only if it alone exceeds max_chars).
    """
    eligible: List[MessageLike] = []
    target_msg = None

    for msg in messages:
        if msg.id > up_to_user_message_id:
            break
        if msg.id == up_to_user_message_id:
            target_msg = msg
            break
        if msg.status == "completed" and (msg.content or "").strip():
            eligible.append(msg)

    if target_msg is None:
        return []

    target_text = (target_msg.content or "").strip()
    if len(target_text) > max_chars:
        target_text = target_text[:max_chars]

    selected_reversed: List[ChatTurn] = [ChatTurn(role=target_msg.role, content=target_text)]
    used_chars = len(target_text)

    # Walk backwards through prior completed messages
    for msg in reversed(eligible):
        if len(selected_reversed) >= max_messages:
            break
        text = (msg.content or "").strip()
        if not text:
            continue
        if used_chars + len(text) > max_chars:
            break
        selected_reversed.append(ChatTurn(role=msg.role, content=text))
        used_chars += len(text)

    selected_reversed.reverse()
    return selected_reversed
