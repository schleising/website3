from __future__ import annotations

import copy
import json as _json
import sys
import types
import unittest
from datetime import UTC, datetime
from pathlib import Path
from typing import Any

import httpx
from fastapi.templating import Jinja2Templates
from starlette.testclient import TestClient

from fastapi import Depends, FastAPI, Request

ROOT = Path(__file__).resolve().parents[2]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))


def _install_database_stub() -> None:
    """Allow importing website.account locally without /app/database/db_server.txt."""
    if "website.database.database" in sys.modules:
        return
    module = types.ModuleType("website.database.database")

    class _DummyDatabase:
        def set_database(self, _name: str) -> dict[str, Any]:
            return {}

        def get_database(self, _name: str) -> dict[str, Any]:
            return {}

        def get_collection(self, _name: str, **_kwargs: Any) -> None:
            return None

    module.__dict__["Database"] = _DummyDatabase
    sys.modules["website.database.database"] = module


_install_database_stub()

import website.ai.client as ai_client  # noqa: E402
import website.ai.context as ai_context  # noqa: E402
import website.ai.models as ai_models  # noqa: E402
import website.ai.router as ai_router_module  # noqa: E402
import website.ai.service as ai_service  # noqa: E402
import website.ai.store as ai_store  # noqa: E402
from website.account.nginx_auth import user_can_use_ai  # noqa: E402
from website.account.user_model import User  # noqa: E402
from website.ai.render import render_assistant_markdown  # noqa: E402


def _make_user(ai_available: bool) -> User:
    return User(username="alice", first_name="Alice", last_name="Test", disabled=False, ai_available=ai_available)


def _build_client(user: User | None) -> TestClient:
    ai_router_module.TEMPLATES = Jinja2Templates(str(Path(__file__).resolve().parents[1] / "templates"))

    def _set_user(request: Request) -> None:
        request.state.user = user

    app = FastAPI(dependencies=[Depends(_set_user)])
    app.include_router(ai_router_module.ai_router)
    return TestClient(app, base_url="https://chat.schleising.net")


async def _noop_validate_csrf(request: Request) -> None:
    return None


class _FakeStore:
    def __init__(self) -> None:
        now = datetime.now(tz=UTC)
        self.chat = ai_models.ChatDocument(
            _id="chat-1", owner="alice", title="New chat", messages=[], created_at=now, updated_at=now
        )
        self.profiles: dict[str, ai_models.UserProfile] = {}
        # Extra chats owned by alice, keyed by chat_id, for multi-chat tests.
        self.extra_chats: dict[str, ai_models.ChatDocument] = {}

    def _lookup(self, chat_id: str, owner: str) -> ai_models.ChatDocument | None:
        if owner != "alice":
            return None
        if chat_id == "chat-1":
            return None if self.chat.deleted_at is not None else self.chat
        chat = self.extra_chats.get(chat_id)
        return None if chat is None or chat.deleted_at is not None else chat

    async def list_chats_for_user(self, owner: str) -> list[ai_models.ChatDocument]:
        if owner != "alice":
            return []
        return [
            copy.deepcopy(c) for c in [self.chat, *self.extra_chats.values()] if c.deleted_at is None
        ]

    async def get_owned_chat(self, chat_id: str, owner: str) -> ai_models.ChatDocument | None:
        chat = self._lookup(chat_id, owner)
        return copy.deepcopy(chat) if chat is not None else None

    async def create_chat(self, owner: str) -> ai_models.ChatDocument:
        return copy.deepcopy(self.chat)

    async def append_message(self, chat_id: str, owner: str, message: ai_models.ChatMessage) -> bool:
        chat = self._lookup(chat_id, owner)
        if chat is None:
            return False
        chat.messages.append(message)
        return True

    async def update_chat(self, chat_id: str, owner: str, fields: dict[str, Any]) -> bool:
        chat = self._lookup(chat_id, owner)
        if chat is None:
            return False
        for key, value in fields.items():
            setattr(chat, key, value)
        return True

    async def trash_chat(self, chat_id: str, owner: str) -> bool:
        if chat_id == "chat-1" and owner == "alice" and self.chat.deleted_at is None:
            self.chat.deleted_at = datetime.now(tz=UTC)
            return True
        return False

    async def list_deleted_chats_for_user(self, owner: str) -> list[ai_models.ChatDocument]:
        if owner == "alice" and self.chat.deleted_at is not None:
            return [copy.deepcopy(self.chat)]
        return []

    async def restore_chat(self, chat_id: str, owner: str) -> bool:
        if chat_id == "chat-1" and owner == "alice" and self.chat.deleted_at is not None:
            self.chat.deleted_at = None
            return True
        return False

    async def delete_chat(self, chat_id: str, owner: str) -> bool:
        # Permanent delete only works from the bin.
        if chat_id == "chat-1" and owner == "alice" and self.chat.deleted_at is not None:
            self.chat = ai_models.ChatDocument(_id="chat-1", owner="alice", title="New chat", messages=[])
            return True
        return False

    async def purge_expired_deleted_chats(self, owner: str) -> int:
        return 0

    async def get_profile(self, owner: str) -> ai_models.UserProfile | None:
        return self.profiles.get(owner)

    async def upsert_profile(self, owner: str, *, profile_text: str, chat_message_counts: dict[str, int]) -> bool:
        self.profiles[owner] = ai_models.UserProfile(
            _id=owner,
            profile_text=profile_text,
            chat_message_counts=chat_message_counts,
            updated_at=datetime.now(tz=UTC),
        )
        return True


class AiAccessTests(unittest.TestCase):
    def test_user_can_use_ai_defaults_and_missing_attr(self) -> None:
        self.assertFalse(user_can_use_ai(None))
        self.assertFalse(user_can_use_ai(types.SimpleNamespace()))
        self.assertFalse(user_can_use_ai(_make_user(False)))
        self.assertTrue(user_can_use_ai(_make_user(True)))
        self.assertFalse(_make_user(False).ai_available)

    def test_served_on_www_without_redirect(self) -> None:
        # Football pattern: pages render on www under /ai/ (no host bounce);
        # only the PWA endpoints are web-app only.
        originals = _stub_store(_FakeStore())
        csrf = ai_router_module.validate_csrf
        ai_router_module.validate_csrf = _noop_validate_csrf
        try:
            client = TestClient(_build_client(_make_user(True)).app, base_url="https://www.schleising.net")
            self.assertEqual(client.get("/ai/", follow_redirects=False).status_code, 200)
            chat = client.get("/ai/chat/chat-1/?error=boom", follow_redirects=False)
            self.assertEqual(chat.status_code, 200)
            self.assertIn('action="/ai/chat/chat-1/send"', chat.text)
            created = client.post("/ai/chats", follow_redirects=False)
            self.assertEqual(created.status_code, 303)
            self.assertEqual(created.headers["location"], "/ai/chat/chat-1/")
            self.assertEqual(client.get("/ai/manifest.webmanifest").status_code, 404)
            self.assertEqual(client.get("/ai/sw.js").status_code, 404)
        finally:
            _restore_store(originals)
            ai_router_module.validate_csrf = csrf

    def test_denied_user_redirects_to_login(self) -> None:
        response = _build_client(_make_user(False)).get("/ai/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/login/", response.headers["location"])
        # Return path is the absolute public web-app URL, prefix stripped.
        self.assertIn("next=https://chat.schleising.net/", response.headers["location"])

    def test_denied_user_on_www_keeps_ai_prefix_in_next(self) -> None:
        client = TestClient(_build_client(_make_user(False)).app, base_url="https://www.schleising.net")
        response = client.get("/ai/chat/chat-1/", follow_redirects=False)
        self.assertEqual(response.status_code, 302)
        self.assertIn("/account/login/", response.headers["location"])
        self.assertIn("next=/ai/chat/chat-1/", response.headers["location"])


class AiContextTests(unittest.TestCase):
    def test_estimator_and_budget_trimming(self) -> None:
        self.assertEqual(ai_context.estimate_tokens("abc"), 1)
        messages, used = ai_context.build_context(
            [{"role": "user", "content": "x" * 300}, {"role": "assistant", "content": "y" * 300}],
            budget_tokens=110,
        )
        self.assertEqual(used, 104)
        self.assertEqual(len(messages), 1)
        self.assertEqual(messages[0]["content"], "y" * 300)
        self.assertEqual(ai_context.MAX_CONTEXT_TOKENS, 48_000)


_STORE_METHODS = (
    "list_chats_for_user", "get_owned_chat", "create_chat", "append_message",
    "update_chat", "trash_chat", "list_deleted_chats_for_user", "restore_chat",
    "delete_chat", "purge_expired_deleted_chats", "get_profile", "upsert_profile",
)


def _stub_store(fake: _FakeStore) -> dict[str, Any]:
    originals = {name: getattr(ai_store, name) for name in _STORE_METHODS}
    for name in _STORE_METHODS:
        setattr(ai_store, name, getattr(fake, name))
    return originals


def _restore_store(originals: dict[str, Any]) -> None:
    for name, value in originals.items():
        setattr(ai_store, name, value)


class AiServiceTests(unittest.IsolatedAsyncioTestCase):
    async def asyncSetUp(self) -> None:
        ai_service.reset_service_state()
        self.fake = _FakeStore()
        self._originals = _stub_store(self.fake)
        self.seen: dict[str, Any] = {}

        async def fake_complete(
            messages: list[dict[str, Any]],
            *,
            max_tokens: int,
            model: str | None = None,
            temperature: float = 0.7,
            config: Any = None,
        ) -> str:
            self.assertTrue(max_tokens > 0)
            self.seen["max_tokens"] = max_tokens
            self.seen["messages"] = messages
            self.seen["call_count"] = self.seen.get("call_count", 0) + 1
            return "**hello** world"

        async def fake_resolve_model(*_args: Any, **_kwargs: Any) -> str:
            return "test-model"

        async def fake_stream(*_args: Any, **_kwargs: Any):
            for chunk in ("**hello** ", "world"):
                yield chunk

        self._client_originals = (
            ai_client.complete_chat_completion,
            ai_client.resolve_model,
            ai_client.stream_chat_completion,
        )
        ai_client.complete_chat_completion = fake_complete
        ai_client.resolve_model = fake_resolve_model
        ai_client.stream_chat_completion = fake_stream

    async def asyncTearDown(self) -> None:
        _restore_store(self._originals)
        (
            ai_client.complete_chat_completion,
            ai_client.resolve_model,
            ai_client.stream_chat_completion,
        ) = self._client_originals
        ai_service.reset_service_state()

    async def test_send_message_round_trip(self) -> None:
        chat = await ai_service.send_message("alice", "chat-1", "Hi there")
        self.assertEqual([m.role for m in chat.messages], ["user", "assistant"])
        self.assertEqual(chat.messages[1].content, "**hello** world")
        self.assertEqual(chat.messages[1].model, "test-model")
        self.assertEqual(self.seen["max_tokens"], ai_context.RESERVE_TOKENS)
        await ai_service.await_ai_background_tasks()

    async def test_stream_message_yields_deltas_and_persists_joined_reply(self) -> None:
        deltas: list[str] = []
        chat = await ai_service.stream_message(
            "alice", "chat-1", "Hi there", on_delta=deltas.append
        )
        self.assertEqual(deltas, ["**hello** ", "world"])
        self.assertEqual([m.role for m in chat.messages], ["user", "assistant"])
        self.assertEqual(chat.messages[1].content, "**hello** world")
        self.assertEqual(chat.messages[1].model, "test-model")
        self.assertEqual([m.role for m in self.fake.chat.messages], ["user", "assistant"])
        self.assertFalse(ai_service.is_generation_in_flight("chat-1"))
        await ai_service.await_ai_background_tasks()

    async def test_stream_message_upstream_error_discards_partial_reply(self) -> None:
        async def failing_stream(*_args: Any, **_kwargs: Any):
            yield "partial"
            raise ai_client.AiUpstreamError("Upstream returned HTTP 500")

        ai_client.stream_chat_completion = failing_stream
        deltas: list[str] = []
        with self.assertRaises(ai_service.ModelUnavailableError):
            await ai_service.stream_message(
                "alice", "chat-1", "Hi", on_delta=deltas.append
            )
        self.assertEqual(deltas, ["partial"])
        # User message persisted, partial reply discarded.
        self.assertEqual([m.role for m in self.fake.chat.messages], ["user"])
        self.assertFalse(ai_service.is_generation_in_flight("chat-1"))

    async def test_send_message_ownership_miss_is_not_found(self) -> None:
        with self.assertRaises(ai_service.ChatNotFoundError):
            await ai_service.send_message("bob", "chat-1", "hello")

    async def test_send_message_empty_rejected(self) -> None:
        with self.assertRaises(ai_service.ChatServiceError):
            await ai_service.send_message("alice", "chat-1", "   ")

    async def test_cancel_generation_stops_reply_but_keeps_user_message(self) -> None:
        import asyncio

        started = asyncio.Event()

        async def slow_complete(messages: list[dict[str, Any]], **_kwargs: Any) -> str:
            started.set()
            await asyncio.Event().wait()  # hangs until the task is cancelled
            return "never"

        ai_client.complete_chat_completion = slow_complete
        task = asyncio.create_task(ai_service.send_message("alice", "chat-1", "Hi"))
        await asyncio.wait_for(started.wait(), timeout=2)
        # While generating, the chat reports in-flight (drives the restored
        # spinner on a reloaded page); afterwards the slot frees.
        self.assertTrue(ai_service.is_generation_in_flight("chat-1"))
        self.assertTrue(ai_service.cancel_generation("chat-1"))
        with self.assertRaises(asyncio.CancelledError):
            await task
        self.assertFalse(ai_service.is_generation_in_flight("chat-1"))
        # User message persisted, no assistant reply, slot freed.
        self.assertEqual([m.role for m in self.fake.chat.messages], ["user"])
        self.assertFalse(ai_service.cancel_generation("chat-1"))

        async def quick_complete(messages: list[dict[str, Any]], **_kwargs: Any) -> str:
            return "reply"

        ai_client.complete_chat_completion = quick_complete
        chat = await ai_service.send_message("alice", "chat-1", "Again")
        self.assertEqual([m.role for m in chat.messages], ["user", "user", "assistant"])



    @staticmethod
    def _seed_messages(chat: ai_models.ChatDocument, count: int, prefix: str = "msg") -> None:
        chat.messages = [
            ai_models.ChatMessage(role="user" if i % 2 == 0 else "assistant", content=f"{prefix}{i}")
            for i in range(count)
        ]

    async def test_summarize_chat_folds_previous_summary(self) -> None:
        self._seed_messages(self.fake.chat, 18)
        self.fake.chat.summary = "PREVIOUS SUMMARY"
        self.fake.chat.summarized_until_message_count = 6
        await ai_service._maybe_summarize_chat(copy.deepcopy(self.fake.chat))  # pyright: ignore[reportPrivateUsage]
        prompt = self.seen["messages"][-1]["content"]
        # Previous summary is merged in, only the unsummarized batch is sent.
        self.assertIn("PREVIOUS SUMMARY", prompt)
        self.assertIn("msg6", prompt)
        self.assertNotIn("msg17", prompt)  # last 4 stay verbatim
        self.assertEqual(self.fake.chat.summary, "**hello** world")
        self.assertEqual(self.fake.chat.summarized_until_message_count, 14)
        self.assertIsNotNone(self.fake.chat.summary_updated_at)

    async def test_summarize_chat_below_threshold_is_noop(self) -> None:
        # 5 messages: only 1 beyond the 4 kept verbatim, below the batch of 2.
        self._seed_messages(self.fake.chat, 5)
        await ai_service._maybe_summarize_chat(copy.deepcopy(self.fake.chat))  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(self.seen.get("call_count", 0), 0)
        self.assertEqual(self.fake.chat.summary, "")
        self.assertEqual(self.fake.chat.summarized_until_message_count, 0)

    async def test_summarize_chat_folds_on_first_batch(self) -> None:
        # 6 messages: the first 2 beyond the verbatim tail are folded in.
        self._seed_messages(self.fake.chat, 6)
        await ai_service._maybe_summarize_chat(copy.deepcopy(self.fake.chat))  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(self.fake.chat.summarized_until_message_count, 2)
        prompt = self.seen["messages"][-1]["content"]
        self.assertIn("msg0", prompt)
        self.assertNotIn("msg5", prompt)  # last 4 stay verbatim

    async def test_profile_built_from_multiple_chats_summaries(self) -> None:
        self._seed_messages(self.fake.chat, 10)
        self.fake.chat.title = "Python chat"
        self.fake.chat.summary = "CHAT ONE SUMMARY"
        self.fake.chat.summarized_until_message_count = 8
        other = ai_models.ChatDocument(_id="chat-2", owner="alice", title="Garden chat")
        self._seed_messages(other, 8)
        other.summary = "CHAT TWO SUMMARY"
        other.summarized_until_message_count = 8
        self.fake.extra_chats["chat-2"] = other
        self.fake.profiles["alice"] = ai_models.UserProfile(
            _id="alice", profile_text="OLD PROFILE TEXT", chat_message_counts={"chat-1": 2}
        )
        await ai_service._maybe_update_profile(copy.deepcopy(self.fake.chat))  # pyright: ignore[reportPrivateUsage]
        prompt = self.seen["messages"][-1]["content"]
        self.assertIn("OLD PROFILE TEXT", prompt)
        self.assertIn("CHAT ONE SUMMARY", prompt)
        self.assertIn("CHAT TWO SUMMARY", prompt)
        profile = self.fake.profiles["alice"]
        self.assertEqual(profile.profile_text, "**hello** world")
        self.assertEqual(profile.chat_message_counts, {"chat-1": 10, "chat-2": 8})

    async def test_profile_noop_when_no_chat_grew(self) -> None:
        # High-water mark already matches the chat length: nothing new.
        self._seed_messages(self.fake.chat, 4)
        self.fake.profiles["alice"] = ai_models.UserProfile(
            _id="alice", profile_text="OLD PROFILE TEXT", chat_message_counts={"chat-1": 4}
        )
        await ai_service._maybe_update_profile(copy.deepcopy(self.fake.chat))  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(self.seen.get("call_count", 0), 0)
        self.assertEqual(self.fake.profiles["alice"].profile_text, "OLD PROFILE TEXT")

    async def test_profile_updates_on_single_new_message(self) -> None:
        self._seed_messages(self.fake.chat, 5)
        self.fake.profiles["alice"] = ai_models.UserProfile(
            _id="alice", profile_text="OLD PROFILE TEXT", chat_message_counts={"chat-1": 4}
        )
        await ai_service._maybe_update_profile(copy.deepcopy(self.fake.chat))  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(self.seen.get("call_count", 0), 1)
        # The prompt asks for a longer, Markdown-formatted profile.
        system_prompt = self.seen["messages"][0]["content"]
        self.assertIn("Markdown", system_prompt)
        self.assertIn(str(ai_context.PROFILE_MAX_WORDS), system_prompt)
        profile = self.fake.profiles["alice"]
        self.assertEqual(profile.profile_text, "**hello** world")
        self.assertEqual(profile.chat_message_counts, {"chat-1": 5})
        self.assertIsNotNone(profile.updated_at)

    async def test_profile_updates_for_brand_new_chat(self) -> None:
        other = ai_models.ChatDocument(_id="chat-2", owner="alice", title="Garden chat")
        self._seed_messages(other, 2)
        self.fake.extra_chats["chat-2"] = other
        await ai_service._maybe_update_profile(copy.deepcopy(other))  # pyright: ignore[reportPrivateUsage]
        self.assertEqual(self.seen.get("call_count", 0), 1)
        self.assertEqual(self.fake.profiles["alice"].chat_message_counts, {"chat-2": 2})



class AiRouterTests(unittest.TestCase):
    def setUp(self) -> None:
        self.fake = _FakeStore()
        self._originals = _stub_store(self.fake)
        self._csrf = ai_router_module.validate_csrf
        ai_router_module.validate_csrf = _noop_validate_csrf
        ai_service.reset_service_state()

        async def fake_complete(
            messages: list[dict[str, Any]],
            *,
            max_tokens: int,
            model: str | None = None,
            temperature: float = 0.7,
            config: Any = None,
        ) -> str:
            return "stubbed reply"

        async def fake_resolve_model(*_args: Any, **_kwargs: Any) -> str:
            return "test-model"

        async def fake_stream(*_args: Any, **_kwargs: Any):
            for chunk in ("Hello", ", ", "world"):
                yield chunk

        self._client_originals = (
            ai_client.complete_chat_completion,
            ai_client.resolve_model,
            ai_client.stream_chat_completion,
        )
        ai_client.complete_chat_completion = fake_complete
        ai_client.resolve_model = fake_resolve_model
        ai_client.stream_chat_completion = fake_stream
        self.client = _build_client(_make_user(True))

    def tearDown(self) -> None:
        _restore_store(self._originals)
        ai_router_module.validate_csrf = self._csrf
        (
            ai_client.complete_chat_completion,
            ai_client.resolve_model,
            ai_client.stream_chat_completion,
        ) = self._client_originals
        ai_service.reset_service_state()

    def _collect_sse_events(self, response: httpx.Response) -> list[tuple[str, dict[str, Any]]]:
        events: list[tuple[str, dict[str, Any]]] = []
        event_name = ""
        for line in response.iter_lines():
            if line.startswith("event:"):
                event_name = line[len("event:") :].strip()
            elif line.startswith("data:"):
                events.append((event_name, _json.loads(line[len("data:") :].strip())))
        return events

    def test_chat_list_and_chat_page(self) -> None:
        self.assertEqual(self.client.get("/ai/").status_code, 200)
        response = self.client.get("/ai/chat/chat-1/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('action="/chat/chat-1/send"', response.text)

    def test_chat_list_cards_show_summary_meta_and_pinned_first(self) -> None:
        self.fake.chat.title = "Summarised chat"
        self.fake.chat.summary = "A rolling summary of the whole conversation."
        self.fake.chat.last_model = "test-model"
        self.fake.chat.pinned = True
        self.fake.chat.updated_at = datetime(2026, 12, 29, 10, 30, tzinfo=UTC)
        self.fake.chat.messages = [
            ai_models.ChatMessage(role="user", content=f"msg{i}") for i in range(3)
        ]
        self.fake.extra_chats["chat-2"] = ai_models.ChatDocument(
            _id="chat-2",
            owner="alice",
            title="Unpinned chat",
            messages=[ai_models.ChatMessage(role="user", content="The last message preview")],
            created_at=datetime(2026, 12, 28, 9, 0, tzinfo=UTC),
            updated_at=datetime(2026, 12, 30, 9, 0, tzinfo=UTC),
        )

        response = self.client.get("/ai/")
        self.assertEqual(response.status_code, 200)
        text = response.text
        self.assertIn('class="ai-chat-card"', text)
        self.assertIn("A rolling summary of the whole conversation.", text)
        self.assertIn("The last message preview", text)
        self.assertIn("3 messages", text)
        self.assertIn("1 message", text)
        self.assertIn("test-model", text)
        self.assertIn("29 Dec 2026, 10:30", text)
        self.assertIn("Pinned", text)
        # Pinned chat-1 leads even though chat-2 is more recently updated.
        self.assertLess(text.index("Summarised chat"), text.index("Unpinned chat"))

    def test_fenced_code_blocks_are_syntax_highlighted(self) -> None:
        # Regression: without Pygments installed, pymdownx.highlight
        # silently degrades to plain <code> with no token spans.
        rendered = render_assistant_markdown(
            "```python\ndef foo(x):\n    return 'hi' + str(x)\n```"
        )
        self.assertIn('<div class="highlight">', rendered)
        self.assertIn('<span class="k">def</span>', rendered)
        self.assertIn('<span class="s1">\'hi\'</span>', rendered)

    def test_foreign_chat_is_404(self) -> None:
        self.assertEqual(self.client.get("/ai/chat/nope/").status_code, 404)

    def test_send_redirects_and_renders(self) -> None:
        response = self.client.post("/ai/chat/chat-1/send", data={"content": "Hi"}, follow_redirects=False)
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/chat/chat-1/")
        self.assertEqual(self.client.get("/ai/chat/chat-1/").status_code, 200)

    def test_json_send_returns_assistant_without_redirect(self) -> None:
        response = self.client.post(
            "/ai/chat/chat-1/send",
            data={"content": "Hi"},
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 200)
        payload = response.json()
        self.assertTrue(payload["ok"])
        self.assertEqual(payload["assistant"]["model"], "test-model")
        self.assertIn("stubbed reply", payload["assistant"]["content_html"])
        self.assertEqual([m.role for m in self.fake.chat.messages], ["user", "assistant"])

    def test_json_send_error_reports_user_not_persisted(self) -> None:
        response = self.client.post(
            "/ai/chat/chat-1/send",
            data={"content": "   "},
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 400)
        payload = response.json()
        self.assertFalse(payload["ok"])
        self.assertFalse(payload["user_persisted"])
        self.assertEqual(self.fake.chat.messages, [])

    def test_streaming_send_emits_delta_and_done_events(self) -> None:
        with self.client.stream(
            "POST",
            "/ai/chat/chat-1/send",
            data={"content": "Hi"},
            headers={"Accept": "text/event-stream"},
        ) as response:
            self.assertEqual(response.status_code, 200)
            self.assertIn("text/event-stream", response.headers["content-type"])
            self.assertEqual(response.headers["x-accel-buffering"], "no")
            events = self._collect_sse_events(response)
        deltas = [payload["text"] for name, payload in events if name == "delta"]
        self.assertEqual(deltas, ["Hello", ", ", "world"])
        done = [payload for name, payload in events if name == "done"]
        self.assertEqual(len(done), 1)
        self.assertTrue(done[0]["ok"])
        self.assertEqual(done[0]["assistant"]["model"], "test-model")
        self.assertIn("Hello, world", done[0]["assistant"]["content_html"])
        self.assertEqual([m.role for m in self.fake.chat.messages], ["user", "assistant"])
        self.assertEqual(self.fake.chat.messages[1].content, "Hello, world")

    def test_streaming_send_upstream_error_emits_error_event(self) -> None:
        async def failing_stream(*_args: Any, **_kwargs: Any):
            yield "partial"
            raise ai_client.AiUpstreamError("Upstream returned HTTP 500")

        ai_client.stream_chat_completion = failing_stream
        with self.client.stream(
            "POST",
            "/ai/chat/chat-1/send",
            data={"content": "Hi"},
            headers={"Accept": "text/event-stream"},
        ) as response:
            events = self._collect_sse_events(response)
        self.assertEqual([payload["text"] for name, payload in events if name == "delta"], ["partial"])
        errors = [payload for name, payload in events if name == "error"]
        self.assertEqual(len(errors), 1)
        self.assertFalse(errors[0]["ok"])
        self.assertTrue(errors[0]["user_persisted"])
        # Partial reply discarded; user message kept.
        self.assertEqual([m.role for m in self.fake.chat.messages], ["user"])

    def test_cancel_endpoint_json_and_404_for_foreign_chat(self) -> None:
        response = self.client.post(
            "/ai/chat/chat-1/cancel",
            headers={"Accept": "application/json"},
            follow_redirects=False,
        )
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.json(), {"ok": True, "cancelled": False})
        self.assertEqual(
            self.client.post("/ai/chat/nope/cancel", follow_redirects=False).status_code, 404
        )

    def test_chat_page_has_fetch_send_controls(self) -> None:
        response = self.client.get("/ai/chat/chat-1/")
        self.assertIn('id="ai-cancel-btn"', response.text)
        self.assertIn('id="ai-send-spinner"', response.text)
        self.assertIn('data-send-url="/chat/chat-1/send"', response.text)
        self.assertIn('data-cancel-url="/chat/chat-1/cancel"', response.text)
        self.assertIn('id="ai-send-error"', response.text)

    def test_status_endpoint_reports_idle_and_404_for_foreign_chat(self) -> None:
        response = self.client.get("/ai/chat/chat-1/status")
        self.assertEqual(response.status_code, 200)
        # updated_at/title let a second device spot any server-side change
        # (new messages, auto-title, summary), not just new messages.
        updated_at = self.fake.chat.updated_at
        assert updated_at is not None  # _FakeStore always sets it
        self.assertEqual(
            response.json(),
            {
                "ok": True,
                "in_flight": False,
                "message_count": 0,
                "title": "New chat",
                "updated_at": updated_at.isoformat(),
            },
        )
        self.assertEqual(self.client.get("/ai/chat/nope/status").status_code, 404)

    def test_chat_page_restores_pending_state_when_generation_in_flight(self) -> None:
        original = ai_service.is_generation_in_flight
        ai_service.is_generation_in_flight = lambda _chat_id: True  # type: ignore[assignment]
        try:
            response = self.client.get("/ai/chat/chat-1/")
        finally:
            ai_service.is_generation_in_flight = original  # type: ignore[assignment]
        self.assertEqual(response.status_code, 200)
        self.assertIn('data-generation-in-flight="true"', response.text)
        self.assertIn('data-status-url="/chat/chat-1/status"', response.text)
        # Server-rendered pending bubble, matching the JS one.
        self.assertIn('class="ai-message ai-message-assistant ai-message-pending"', response.text)

    def test_send_missing_content_bounces_with_error_not_422(self) -> None:
        for kwargs in ({}, {"data": {"other": "x"}}, {"data": {"content": "   "}}):
            response = self.client.post("/ai/chat/chat-1/send", follow_redirects=False, **kwargs)
            self.assertEqual(response.status_code, 303, kwargs)
            self.assertIn("?error=", response.headers["location"])
        self.assertEqual(self.fake.chat.messages, [])

    def test_chat_page_has_icon_toolbar_and_rename_dialog(self) -> None:
        response = self.client.get("/ai/chat/chat-1/")
        self.assertEqual(response.status_code, 200)
        self.assertIn('class="ai-toolbar"', response.text)
        self.assertIn('data-tooltip="New chat"', response.text)
        self.assertIn('data-tooltip="Rename chat"', response.text)
        self.assertIn('data-tooltip="Move to bin"', response.text)
        self.assertIn('id="ai-rename-dialog"', response.text)
        self.assertIn('action="/chat/chat-1/rename"', response.text)
        # Save precedes Cancel in the DOM: Enter (implicit submission)
        # fires the first submit button, so Cancel must not lead.
        self.assertLess(response.text.index("Save title"), response.text.index("data-rename-cancel"))
        # New chat is no longer a right-sidebar form.
        self.assertNotIn('ai-sidebar-new-chat', response.text)
        self.assertNotIn('+ New chat', response.text)
        # The old bottom rename/delete block is gone.
        self.assertNotIn('ai-chat-actions', response.text)

    def test_delete_moves_to_bin_then_restore(self) -> None:
        binned = self.client.post("/ai/chat/chat-1/delete", follow_redirects=False)
        self.assertEqual(binned.status_code, 303)
        self.assertEqual(binned.headers["location"], "/")
        self.assertIsNotNone(self.fake.chat.deleted_at)
        # Binned chats are no longer viewable or listed live.
        self.assertEqual(self.client.get("/ai/chat/chat-1/").status_code, 404)
        home = self.client.get("/ai/")
        self.assertIn('href="/bin/"', home.text)
        bin_page = self.client.get("/ai/bin/")
        self.assertEqual(bin_page.status_code, 200)
        self.assertIn('action="/bin/chat-1/restore"', bin_page.text)
        self.assertIn('action="/bin/chat-1/delete"', bin_page.text)
        self.assertIn("Auto-deletes in 30 days", bin_page.text)
        # Restore brings it back.
        restored = self.client.post("/ai/bin/chat-1/restore", follow_redirects=False)
        self.assertEqual(restored.status_code, 303)
        self.assertEqual(restored.headers["location"], "/bin/")
        self.assertIsNone(self.fake.chat.deleted_at)
        self.assertEqual(self.client.get("/ai/chat/chat-1/").status_code, 200)

    def test_permanent_delete_only_from_bin(self) -> None:
        # Live chat: permanent delete is a no-op and the chat survives.
        self.client.post("/ai/bin/chat-1/delete", follow_redirects=False)
        self.assertEqual(self.client.get("/ai/chat/chat-1/").status_code, 200)
        self.client.post("/ai/chat/chat-1/delete", follow_redirects=False)
        self.client.post("/ai/bin/chat-1/delete", follow_redirects=False)
        self.assertEqual(self.client.get("/ai/bin/").status_code, 200)
        self.assertNotIn('action="/bin/chat-1/delete"', self.client.get("/ai/bin/").text)

    def test_rename_via_dialog_form(self) -> None:
        response = self.client.post(
            "/ai/chat/chat-1/rename", data={"title": "  My   chat "}, follow_redirects=False
        )
        self.assertEqual(response.status_code, 303)
        self.assertEqual(response.headers["location"], "/chat/chat-1/")
        self.assertEqual(self.fake.chat.title, "My chat")

    def test_profile_page_and_clear(self) -> None:
        self.assertEqual(self.client.get("/ai/profile/").status_code, 200)
        self.assertEqual(self.client.post("/ai/profile/clear", follow_redirects=False).status_code, 303)

    def test_profile_page_shows_formatted_profile_and_update_time(self) -> None:
        self.fake.profiles["alice"] = ai_models.UserProfile(
            _id="alice",
            profile_text="Intro line.\n\n## Preferences\n- Likes tea.\n- <script>alert(1)</script>",
            updated_at=datetime(2026, 12, 30, 9, 15, tzinfo=UTC),
        )
        response = self.client.get("/ai/profile/")
        self.assertEqual(response.status_code, 200)
        # Markdown rendered to HTML, update time shown, raw markup escaped.
        self.assertIn("<h2>Preferences</h2>", response.text)
        self.assertIn("<li>Likes tea.</li>", response.text)
        self.assertIn("Last updated 30 Dec 2026, 09:15 UTC", response.text)
        self.assertNotIn("<script>alert(1)</script>", response.text)

    def test_manifest_and_service_worker(self) -> None:
        manifest = self.client.get("/ai/manifest.webmanifest")
        self.assertEqual(manifest.status_code, 200)
        self.assertIn("ai-icon-192.png", manifest.text)
        sw = self.client.get("/ai/sw.js")
        self.assertEqual(sw.status_code, 200)
        self.assertIn("ai-shell-v2", sw.text)


if __name__ == "__main__":
    unittest.main()

