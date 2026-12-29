from __future__ import annotations

import math

MAX_CONTEXT_TOKENS = 48_000
RESERVE_TOKENS = 4_096
MAX_MESSAGE_CHARS = 4_000
# Per-chat rolling summary: once a chat has this many messages beyond the
# last SUMMARY_KEEP_LAST_MESSAGES kept verbatim, the next batch is folded
# into the chat's summary (previous summary included, never discarded).
SUMMARY_KEEP_LAST_MESSAGES = 6
SUMMARY_EVERY_MESSAGES = 6
# Profile refresh: once any single chat has this many messages the profile
# hasn't seen yet, rebuild the profile from every chat's summary (plus the
# not-yet-summarized tail) instead of only the most recent messages.
PROFILE_UPDATE_EVERY_MESSAGES = 8


def estimate_tokens(text: str) -> int:
    """Conservative token estimate: ceil(len/3) + 4 per message handled by caller."""
    return math.ceil(len(text or "") / 3)


def estimate_message_tokens(message: dict) -> int:
    return estimate_tokens(str(message.get("content", ""))) + 4


def estimate_messages_tokens(messages: list[dict]) -> int:
    return sum(estimate_message_tokens(m) for m in messages)


def build_context(
    messages: list[dict],
    *,
    head_messages: list[dict] | None = None,
    budget_tokens: int = MAX_CONTEXT_TOKENS - RESERVE_TOKENS,
    start_index: int = 0,
) -> tuple[list[dict], int]:
    """Return (selected_messages, estimated_tokens), trimming oldest first.

    Head messages (system prompt / profile / summary) are always kept and
    counted against the budget. Conversation messages are taken newest-first
    until the budget would be exceeded.
    """
    head = list(head_messages or [])
    selected: list[dict] = []
    used = estimate_messages_tokens(head)
    for message in reversed(messages[start_index:]):
        cost = estimate_message_tokens(message)
        if selected and used + cost > budget_tokens:
            break
        selected.append(message)
        used += cost
    selected.reverse()
    return head + selected, used
