from __future__ import annotations

import asyncio
import logging
import re
from collections import defaultdict, deque
from collections.abc import AsyncIterator, Callable, Coroutine
from datetime import UTC, datetime, timedelta
from typing import Any

from . import client as ai_client
from . import store
from .context import (
    MAX_MESSAGE_CHARS,
    PROFILE_MAX_TOKENS,
    PROFILE_MAX_WORDS,
    PROFILE_UPDATE_EVERY_MESSAGES,
    RESERVE_TOKENS,
    SUMMARY_EVERY_MESSAGES,
    SUMMARY_KEEP_LAST_MESSAGES,
    build_context,
    estimate_messages_tokens,
)
from .models import ChatDocument, ChatMessage

logger = logging.getLogger(__name__)

RATE_LIMIT_WINDOW_SECONDS = 60
RATE_LIMIT_MAX_REQUESTS = 10
_SYSTEM_PROMPT = (
    "You are a helpful assistant in Steve's Website AI Chat. Answer directly and "
    "use markdown formatting where it helps. Do not claim to browse the web or "
    "run tools unless the conversation shows that happened."
)
_background_semaphore = asyncio.Semaphore(1)
_background_tasks: set[asyncio.Task[None]] = set()
# chat_id -> asyncio.Task running send_message for it. Held so the
# /cancel endpoint can cancel an in-flight generation from another request.
_in_flight_tasks: dict[str, asyncio.Task[Any]] = {}
_request_log: dict[str, deque[datetime]] = defaultdict(deque)


class ChatServiceError(Exception):
    pass


class ChatNotFoundError(ChatServiceError):
    pass


class RateLimitError(ChatServiceError):
    pass


class InFlightError(ChatServiceError):
    pass


class ModelUnavailableError(ChatServiceError):
    pass


def reset_service_state() -> None:
    _in_flight_tasks.clear()
    _request_log.clear()


def is_generation_in_flight(chat_id: str) -> bool:
    """True while a send_message task for this chat is still running.

    Lets a reloaded chat page restore the spinner/pending state instead
    of rendering an idle composer while the reply is still generating.
    """
    task = _in_flight_tasks.get(chat_id)
    return task is not None and not task.done()


def cancel_generation(chat_id: str) -> bool:
    """Cancel the in-flight generation for a chat, if any.

    Cancelling the task propagates CancelledError into the upstream
    httpx await, so the model call stops instead of finishing in the
    background. The user message already appended stays persisted.
    Returns True when a task was actually cancelled.
    """
    task = _in_flight_tasks.get(chat_id)
    if task is None or task.done() or task is asyncio.current_task():
        return False
    task.cancel()
    return True


def _check_rate_limit(username: str) -> None:
    now = datetime.now(tz=UTC)
    window_start = now - timedelta(seconds=RATE_LIMIT_WINDOW_SECONDS)
    entries = _request_log[username]
    while entries and entries[0] <= window_start:
        entries.popleft()
    if len(entries) >= RATE_LIMIT_MAX_REQUESTS:
        raise RateLimitError("Too many requests — please wait a moment and try again.")
    entries.append(now)


def _schedule_background(coro: Coroutine[Any, Any, None]) -> None:
    task = asyncio.create_task(coro)
    _background_tasks.add(task)
    task.add_done_callback(_background_tasks.discard)


async def await_ai_background_tasks() -> None:
    while _background_tasks:
        await asyncio.gather(*list(_background_tasks), return_exceptions=True)


async def _complete(
    messages: list[dict[str, Any]], *, max_tokens: int, temperature: float = 0.7
) -> str:
    try:
        return await ai_client.complete_chat_completion(
            messages, max_tokens=max_tokens, temperature=temperature
        )
    except ai_client.AiUnavailableError as exc:
        raise ModelUnavailableError("The model is not available right now.") from exc
    except ai_client.AiUpstreamError as exc:
        raise ModelUnavailableError("The model is currently unavailable. Please try again.") from exc


async def _stream_complete(
    messages: list[dict[str, Any]], *, max_tokens: int, temperature: float = 0.7
) -> AsyncIterator[str]:
    """Yield content deltas from the streaming upstream call.

    Same error mapping as _complete; a cancellation propagates as
    CancelledError so the caller can discard the partial reply.
    """
    try:
        async for delta in ai_client.stream_chat_completion(
            messages, max_tokens=max_tokens, temperature=temperature
        ):
            yield delta
    except ai_client.AiUnavailableError as exc:
        raise ModelUnavailableError("The model is not available right now.") from exc
    except ai_client.AiUpstreamError as exc:
        raise ModelUnavailableError("The model is currently unavailable. Please try again.") from exc


async def _generate_title(chat: ChatDocument) -> None:
    async with _background_semaphore:
        if chat.title != "New chat" or len(chat.messages) < 2:
            return
        first_user = next((m for m in chat.messages if m.role == "user"), None)
        first_assistant = next((m for m in chat.messages if m.role == "assistant"), None)
        if not first_user or not first_assistant:
            return
        try:
            raw = await _complete(
                [
                    {
                        "role": "system",
                        "content": "Reply with a short chat title (max 8 words). No quotes, no punctuation at the end.",
                    },
                    {
                        "role": "user",
                        "content": f"User: {first_user.content}\nAssistant: {first_assistant.content[:1000]}",
                    },
                ],
                max_tokens=32,
                temperature=0.3,
            )
        except Exception:
            return
        first_line = raw.strip().splitlines()[0] if raw.strip() else ""
        title = re.sub(r'["\u201c\u201d]+', "", first_line)[:60].strip()
        if title:
            await store.update_chat(chat.chat_id, chat.owner, {"title": title})


async def _maybe_summarize_chat(chat: ChatDocument) -> None:
    """Roll the chat's summary forward, folding in the previous summary.

    The last SUMMARY_KEEP_LAST_MESSAGES stay verbatim; once at least
    SUMMARY_EVERY_MESSAGES messages beyond them have not yet been folded
    in, summarise that batch together with the existing summary so older
    context is carried forward instead of being replaced. The coverage
    marker advances only on success, so a failed call retries next time.
    """
    async with _background_semaphore:
        target = len(chat.messages) - SUMMARY_KEEP_LAST_MESSAGES
        if target <= chat.summarized_until_message_count:
            return
        if target - chat.summarized_until_message_count < SUMMARY_EVERY_MESSAGES:
            return
        segment = chat.messages[chat.summarized_until_message_count:target]
        if not segment:
            return
        parts: list[str] = []
        if chat.summary:
            parts.append(f"Existing summary of earlier conversation:\n{chat.summary}")
        parts.append(
            "New messages since that summary:\n"
            + "\n\n".join(f"{m.role}: {m.content}" for m in segment)
        )
        try:
            summary = await _complete(
                [
                    {
                        "role": "system",
                        "content": (
                            "Merge the existing summary (if any) with the new "
                            "messages into one concise summary of this whole "
                            "conversation so far. Preserve key facts, "
                            "decisions and open questions; drop resolved "
                            "detail. Plain text."
                        ),
                    },
                    {"role": "user", "content": "\n\n".join(parts)[:12000]},
                ],
                max_tokens=1024,
                temperature=0.3,
            )
        except Exception:
            return
        summary = summary.strip()
        if not summary:
            return
        await store.update_chat(
            chat.chat_id,
            chat.owner,
            {
                "summary": summary,
                "summarized_until_message_count": target,
                "summary_updated_at": datetime.now(tz=UTC),
            },
        )


async def _maybe_update_profile(chat: ChatDocument) -> None:
    """Rebuild the user's profile from every chat's summary + tail.

    Fires when any one chat (including a brand-new one, whose high-water
    mark defaults to 0) has PROFILE_UPDATE_EVERY_MESSAGES unseen
    messages — currently just one — so the profile stays current without
    waiting for a chat to grow by a fixed batch. When no chat has grown
    since the last rebuild, the high-water marks already match every
    chat's length and this returns before any model call. Evidence is
    each grown chat's rolling summary plus the messages not yet folded
    into a summary (its tail since the profile last saw it), merged into
    the existing profile text so older context is retained. A chat whose
    summary just advanced contributes its new summary.
    """
    async with _background_semaphore:
        chats = await store.list_chats_for_user(chat.owner)
        if not chats:
            return
        profile = await store.get_profile(chat.owner)
        seen: dict[str, int] = dict(profile.chat_message_counts) if profile else {}
        grown = [c for c in chats if len(c.messages) > seen.get(c.chat_id, 0)]
        if not any(
            len(c.messages) - seen.get(c.chat_id, 0) >= PROFILE_UPDATE_EVERY_MESSAGES
            for c in grown
        ):
            return
        evidence: list[str] = []
        for c in grown:
            block = f"Chat: {c.title or 'New chat'}"
            if c.summary:
                block += f"\nSummary of earlier conversation:\n{c.summary}"
            tail_start = max(seen.get(c.chat_id, 0), c.summarized_until_message_count)
            tail = c.messages[tail_start:]
            if tail:
                block += "\nRecent messages not yet in the summary:\n" + "\n\n".join(
                    f"{m.role}: {m.content}" for m in tail[-12:]
                )
            evidence.append(block)
        prompt = "\n\n".join(evidence)[:24000]
        try:
            text = await _complete(
                [
                    {
                        "role": "system",
                        "content": (
                            "Update the durable profile of this user from the "
                            "chat evidence below. Merge into the existing "
                            "profile (if any): keep facts that are still "
                            "true, add new durable facts (identity, "
                            "preferences, interests, projects, work and "
                            "routines, communication style, timezone), and "
                            "drop facts the evidence contradicts. Omit "
                            f"anything sensitive. Write up to {PROFILE_MAX_WORDS} words in "
                            "Markdown, formatted for easy reading: open with a "
                            "short paragraph, then use '##' headings (such as "
                            "About, Preferences, Interests and projects, "
                            "Work and routines, Communication style) and "
                            "bullet lists for individual facts. Only include "
                            "a section when the evidence supports it; do not "
                            "invent facts to fill a section."
                        ),
                    },
                    {
                        "role": "user",
                        "content": (
                            f"Existing profile:\n"
                            f"{profile.profile_text if profile and profile.profile_text else '(none yet)'}\n\n"
                            f"New evidence:\n{prompt}"
                        ),
                    },
                ],
                max_tokens=1024,
                temperature=0.3,
            )
        except Exception:
            return
        text = text.strip()
        if not text or estimate_messages_tokens([{"role": "user", "content": text}]) > PROFILE_MAX_TOKENS:
            return
        new_seen = dict(seen)
        for c in grown:
            new_seen[c.chat_id] = len(c.messages)
        await store.upsert_profile(chat.owner, profile_text=text, chat_message_counts=new_seen)


async def _prepare_send(
    username: str, chat_id: str, content: str
) -> tuple[ChatDocument, list[dict[str, Any]]]:
    """Validate, persist the user message, and build the upstream context.

    Registers the current task in _in_flight_tasks; callers must release
    it via _release_in_flight in a finally block.
    """
    text = (content or "").strip()
    if not text:
        raise ChatServiceError("Message is empty.")
    if len(text) > MAX_MESSAGE_CHARS:
        raise ChatServiceError("Message is too long.")
    _check_rate_limit(username)
    if chat_id in _in_flight_tasks:
        raise InFlightError("A reply is already being generated for this chat.")
    chat = await store.get_owned_chat(chat_id, username)
    if chat is None:
        raise ChatNotFoundError("Chat not found.")
    current_task = asyncio.current_task()
    if current_task is not None:
        _in_flight_tasks[chat_id] = current_task
    user_message = ChatMessage(role="user", content=text, created_at=datetime.now(tz=UTC))
    try:
        appended = await store.append_message(chat_id, username, user_message)
    except Exception:
        _release_in_flight(chat_id, current_task)
        raise
    if not appended:
        _release_in_flight(chat_id, current_task)
        raise ChatNotFoundError("Chat not found.")
    chat.messages.append(user_message)
    profile = await store.get_profile(username)
    head: list[dict[str, Any]] = [{"role": "system", "content": _SYSTEM_PROMPT}]
    if profile and profile.profile_text:
        head.append({"role": "system", "content": f"Known information about the user:\n{profile.profile_text}"})
    if chat.summary:
        head.append({"role": "system", "content": f"Earlier conversation summary:\n{chat.summary}"})
    context_messages, _ = build_context(
        chat.message_dicts(), head_messages=head, start_index=chat.summarized_until_message_count
    )
    return chat, context_messages


def _release_in_flight(chat_id: str, current_task: Any) -> None:
    # CancelledError (via cancel_generation) also lands here: the user
    # message stays, no assistant message is appended, and the slot
    # frees up so the composer is not locked out.
    if _in_flight_tasks.get(chat_id) is current_task:
        _in_flight_tasks.pop(chat_id, None)


async def _finish_generation(username: str, chat: ChatDocument, reply: str) -> ChatDocument:
    try:
        model_name = await ai_client.resolve_model()
    except Exception:
        model_name = ""
    assistant_message = ChatMessage(
        role="assistant", content=reply, created_at=datetime.now(tz=UTC), model=model_name
    )
    await store.append_message(chat.chat_id, username, assistant_message)
    chat.messages.append(assistant_message)
    _schedule_background(_generate_title(chat))
    _schedule_background(_maybe_summarize_chat(chat))
    _schedule_background(_maybe_update_profile(chat))
    return chat


async def send_message(username: str, chat_id: str, content: str) -> ChatDocument:
    chat, context_messages = await _prepare_send(username, chat_id, content)
    current_task = asyncio.current_task()
    try:
        reply = await _complete(context_messages, max_tokens=RESERVE_TOKENS)
        return await _finish_generation(username, chat, reply)
    finally:
        _release_in_flight(chat_id, current_task)


async def stream_message(
    username: str, chat_id: str, content: str, *, on_delta: Callable[[str], None]
) -> ChatDocument:
    """Streaming variant of send_message: call on_delta(text) per chunk.

    The assistant message is persisted only once the stream completes;
    cancellation or an upstream error discards the partial reply (the
    user message stays), matching send_message's cancel semantics.
    """
    chat, context_messages = await _prepare_send(username, chat_id, content)
    current_task = asyncio.current_task()
    try:
        parts: list[str] = []
        async for delta in _stream_complete(context_messages, max_tokens=RESERVE_TOKENS):
            parts.append(delta)
            on_delta(delta)
        reply = "".join(parts)
        if not reply.strip():
            raise ModelUnavailableError("The model returned an empty response.")
        return await _finish_generation(username, chat, reply)
    finally:
        _release_in_flight(chat_id, current_task)

