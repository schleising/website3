from __future__ import annotations

import math
from typing import Any

MAX_CONTEXT_TOKENS = 48_000
RESERVE_TOKENS = 4_096
MAX_MESSAGE_CHARS = 4_000
# Per-chat rolling summary: once a chat has this many messages beyond the
# last SUMMARY_KEEP_LAST_MESSAGES kept verbatim, the next batch is folded
# into the chat's summary (previous summary included, never discarded).
# Small batches keep the summary current without a model call per message.
SUMMARY_KEEP_LAST_MESSAGES = 4
SUMMARY_EVERY_MESSAGES = 2
# Profile refresh: rebuild whenever any chat (including a brand-new one)
# has at least one message the profile hasn't seen yet. The per-chat
# high-water marks in service._maybe_update_profile are what stop this
# from re-running when nothing new has arrived.
PROFILE_UPDATE_EVERY_MESSAGES = 1
# Profile size: long enough to be useful, still small against the
# 48,000-token context cap. The service rejects a returned profile above
# PROFILE_MAX_TOKENS so a runaway generation is never stored.
PROFILE_MAX_WORDS = 400
PROFILE_MAX_TOKENS = 3000


def estimate_tokens(text: str) -> int:
    """Conservative token estimate: ceil(len/3) + 4 per message handled by caller."""
    return math.ceil(len(text or "") / 3)


def estimate_message_tokens(message: dict[str, Any]) -> int:
    return estimate_tokens(str(message.get("content", ""))) + 4


def estimate_messages_tokens(messages: list[dict[str, Any]]) -> int:
    return sum(estimate_message_tokens(m) for m in messages)


def build_context(
    messages: list[dict[str, Any]],
    *,
    head_messages: list[dict[str, Any]] | None = None,
    budget_tokens: int = MAX_CONTEXT_TOKENS - RESERVE_TOKENS,
    start_index: int = 0,
) -> tuple[list[dict[str, Any]], int]:
    """Return (selected_messages, estimated_tokens), trimming oldest first.

    Head messages (system prompt / profile / summary) are always kept and
    counted against the budget. Conversation messages are taken newest-first
    until the budget would be exceeded.
    """
    head = list(head_messages or [])
    selected: list[dict[str, Any]] = []
    used = estimate_messages_tokens(head)
    for message in reversed(messages[start_index:]):
        cost = estimate_message_tokens(message)
        if selected and used + cost > budget_tokens:
            break
        selected.append(message)
        used += cost
    selected.reverse()
    return head + selected, used
