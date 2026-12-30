from __future__ import annotations

import asyncio
import json
import unittest
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace
from typing import Any, TypedDict, Unpack
from unittest.mock import AsyncMock, patch
from urllib.parse import unquote

import bcrypt
from fastapi.requests import Request
from jose import jwt
from starlette.responses import Response

from fastapi import HTTPException
from website.account import access_tokens, admin
from website.account import router as account_router
from website.account.access_tokens import (
    AccessToken,
    check_scopes_against_user,
    clear_exchange_failures,
    delete_access_token,
    effective_session_scopes,
    exchange_failures_by_ip,
    generate_access_token,
    hash_token_secret,
    is_exchange_rate_limited,
    is_playwright_session,
    parse_access_token,
    parse_duration,
    record_exchange_failure,
    require_cookie_session,
    session_scope_allowed,
    to_public,
    token_fingerprint,
    verify_access_token,
)
from website.account.csrf import is_same_origin_request
from website.account.user_model import User
from website.utils.system_notifications_access import (
    request_can_manage_system_notifications,
)
from website.utils.user_management_access import request_can_manage_users


class _UserFieldOverrides(TypedDict, total=False):
    first_name: str
    last_name: str
    disabled: bool
    can_use_tools: bool
    can_use_overseerr: bool
    ai_available: bool
    token_expiry: int | None
    user_handle_b64url: str | None


class _AccessTokenFieldOverrides(TypedDict, total=False):
    token_id: str
    username: str
    issued_by: str
    name: str
    scopes: list[str]
    secret_hash: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None
    use_count: int
    revoked_at: datetime | None


def _make_user(
    username: str = "alice", **overrides: Unpack[_UserFieldOverrides]
) -> User:
    values: dict[str, Any] = {
        "username": username,
        "first_name": "Alice",
        "last_name": "Test",
        "disabled": False,
        "can_use_tools": True,
        "can_use_overseerr": True,
        "ai_available": True,
        "token_expiry": 60 * 60 * 24 * 3,
    }
    values.update(overrides)
    return User(**values)


def _make_request(
    headers: Iterable[tuple[str, str]] | None = None,
    body: bytes = b"",
    method: str = "POST",
    client_host: str = "192.168.65.1",
) -> Request:
    encoded_headers = [
        ("host", "www.schleising.net"),
        *((name, value) for name, value in (headers or [])),
    ]
    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "http_version": "1.1",
        "method": method,
        "scheme": "https",
        "path": "/account/playwright/exchange/",
        "raw_path": b"/account/playwright/exchange/",
        "query_string": b"",
        "headers": [(n.encode("latin-1"), v.encode("latin-1")) for n, v in encoded_headers],
        "client": (client_host, 12345),
        "server": ("www.schleising.net", 443),
    }
    delivered = False

    async def receive():
        nonlocal delivered
        if delivered:
            return {"type": "http.request", "body": b"", "more_body": False}
        delivered = True
        return {"type": "http.request", "body": body, "more_body": False}

    return Request(scope, receive)


class _FakeFindCursor:
    def __init__(self, documents: list[dict[str, Any]]):
        self._documents = documents

    def sort(self, *args: Any, **kwargs: Any) -> _FakeFindCursor:
        return self

    async def to_list(self, length: int | None = None) -> list[dict[str, Any]]:
        return list(self._documents)

    def __aiter__(self):
        return self._iterate()

    async def _iterate(self):
        for document in self._documents:
            yield document


class _FakeCollection:
    """Minimal async collection honouring token_id / revoked_at filters."""

    def __init__(self, documents: list[dict[str, Any]] | None = None):
        self.documents = {doc["token_id"]: dict(doc) for doc in (documents or [])}
        self.inserted = []

    def find(self, query: dict[str, Any] | None = None) -> _FakeFindCursor:
        docs = list(self.documents.values())
        if query and "$or" in query:
            docs = [
                doc
                for doc in docs
                if any(doc.get(k) == v for clause in query["$or"] for k, v in clause.items())
            ]
        return _FakeFindCursor(docs)

    async def find_one(self, query: dict[str, Any]) -> dict[str, Any] | None:
        doc = self.documents.get(query.get("token_id"))
        if doc is None:
            return None
        if "revoked_at" in query and query["revoked_at"] is None and doc.get("revoked_at") is not None:
            return None
        return dict(doc)

    async def count_documents(self, query: dict[str, Any]) -> int:
        now = datetime.now(tz=UTC)
        count = 0
        for doc in self.documents.values():
            if doc.get("username") != query.get("username"):
                continue
            if doc.get("revoked_at") is not None:
                continue
            expires_at = doc.get("expires_at")
            if expires_at is not None and expires_at <= now:
                continue
            count += 1
        return count

    async def delete_one(self, query: dict[str, Any]) -> SimpleNamespace:
        doc = self.documents.get(query.get("token_id"))
        if doc is None:
            return SimpleNamespace(deleted_count=0)
        revoked_filter = query.get("revoked_at")
        if (
            isinstance(revoked_filter, dict)
            and "$ne" in revoked_filter
            and doc.get("revoked_at") == revoked_filter["$ne"]
        ):
            return SimpleNamespace(deleted_count=0)
        del self.documents[doc["token_id"]]
        return SimpleNamespace(deleted_count=1)

    async def insert_one(self, document: dict[str, Any]) -> SimpleNamespace:
        self.inserted.append(document)
        self.documents[document["token_id"]] = dict(document)
        return SimpleNamespace(inserted_id=document["token_id"])

    async def update_one(self, query: dict[str, Any], update: dict[str, Any]) -> SimpleNamespace:
        doc = self.documents.get(query.get("token_id"))
        if doc is None:
            return SimpleNamespace(matched_count=0)
        if "revoked_at" in query and query["revoked_at"] is None and doc.get("revoked_at") is not None:
            return SimpleNamespace(matched_count=0)
        for key, value in update.get("$set", {}).items():
            doc[key] = value
        for key, value in update.get("$inc", {}).items():
            doc[key] = doc.get(key, 0) + value
        return SimpleNamespace(matched_count=1)


def _stored_token_doc(
    token_id: str = "9f2ac41d", secret: str = "s" * 43, **overrides: Any
) -> dict[str, Any]:
    doc = {
        "token_id": token_id,
        "username": "alice",
        "issued_by": "steve",
        "name": "playwright",
        "scopes": ["tools", "ai"],
        "secret_hash": hash_token_secret(secret),
        "created_at": datetime.now(tz=UTC) - timedelta(minutes=1),
        "expires_at": datetime.now(tz=UTC) + timedelta(hours=1),
        "last_used_at": None,
        "use_count": 0,
        "revoked_at": None,
    }
    doc.update(overrides)
    return doc


class AccessTokenGenerationTests(unittest.TestCase):
    def test_generation_format(self) -> None:
        full_token, token_id, secret = generate_access_token()
        self.assertRegex(full_token, r"^wst_[A-Za-z0-9]{8}_[A-Za-z0-9_-]{24,}$")
        self.assertEqual(parse_access_token(full_token), (token_id, secret))
        self.assertEqual(token_fingerprint(token_id), f"wst_{token_id}…")

    def test_parse_rejects_malformed(self) -> None:
        self.assertIsNone(parse_access_token("wst_short_secret"))
        self.assertIsNone(parse_access_token("fha_9f2ac41d_" + "s" * 43))
        self.assertIsNone(parse_access_token(""))

    def test_stored_document_contains_only_hash(self) -> None:
        _, token_id, secret = generate_access_token()
        secret_hash = hash_token_secret(secret)
        self.assertNotEqual(secret_hash, secret)
        self.assertTrue(
            bcrypt.checkpw(secret.encode("utf-8"), secret_hash.encode("utf-8"))
        )
        public = to_public(
            AccessToken(
                token_id=token_id,
                username="alice",
                issued_by="steve",
                name="playwright",
                scopes=["tools"],
                secret_hash=secret_hash,
                created_at=datetime.now(tz=UTC),
                expires_at=datetime.now(tz=UTC) + timedelta(hours=1),
            )
        )
        self.assertNotIn("secret_hash", public.model_dump())
        self.assertFalse(public.revoked)


class ScopeValidationTests(unittest.TestCase):
    def test_missing_right_rejected(self) -> None:
        user = _make_user(can_use_overseerr=False)
        with self.assertRaises(ValueError):
            check_scopes_against_user(["tools", "overseerr"], user)

    def test_empty_and_unknown_rejected(self) -> None:
        user = _make_user()
        with self.assertRaises(ValueError):
            check_scopes_against_user([], user)
        with self.assertRaises(ValueError):
            check_scopes_against_user(["admin"], user)

    def test_valid_scopes_deduplicated(self) -> None:
        self.assertEqual(
            check_scopes_against_user(["ai", "tools", "ai"], _make_user()),
            ["ai", "tools"],
        )

    def test_duration_presets_and_cap(self) -> None:
        self.assertEqual(parse_duration("1h"), 3600)
        self.assertEqual(parse_duration("24h"), 24 * 3600)
        with self.assertRaises(ValueError):
            parse_duration("7d")

    def test_effective_session_scopes_intersects_live_rights(self) -> None:
        user = _make_user(can_use_tools=False)
        self.assertEqual(
            effective_session_scopes(["tools", "overseerr", "ai"], user),
            ["overseerr", "ai"],
        )



class VerifyAccessTokenTests(unittest.TestCase):
    def _verify(
        self, collection: _FakeCollection, full_token: str, now: datetime | None = None
    ) -> Any:
        with patch.object(access_tokens, "access_token_collection", collection):
            return asyncio.run(verify_access_token(full_token, now=now))

    def test_valid_token_verifies(self) -> None:
        collection = _FakeCollection([_stored_token_doc()])
        token = self._verify(collection, "wst_9f2ac41d_" + "s" * 43)
        self.assertIsNotNone(token)
        assert token is not None
        self.assertEqual(token.token_id, "9f2ac41d")

    def test_bad_secret_and_unknown_id_rejected(self) -> None:
        collection = _FakeCollection([_stored_token_doc()])
        self.assertIsNone(self._verify(collection, "wst_9f2ac41d_" + "x" * 43))
        self.assertIsNone(self._verify(collection, "wst_00000000_" + "s" * 43))

    def test_expired_boundary(self) -> None:
        now = datetime.now(tz=UTC)
        collection = _FakeCollection(
            [_stored_token_doc(expires_at=now + timedelta(seconds=1))]
        )
        self.assertIsNotNone(
            self._verify(collection, "wst_9f2ac41d_" + "s" * 43, now=now)
        )
        expired = _FakeCollection([_stored_token_doc(expires_at=now)])
        self.assertIsNone(self._verify(expired, "wst_9f2ac41d_" + "s" * 43, now=now))

    def test_revoked_rejected(self) -> None:
        collection = _FakeCollection(
            [_stored_token_doc(revoked_at=datetime.now(tz=UTC))]
        )
        self.assertIsNone(self._verify(collection, "wst_9f2ac41d_" + "s" * 43))


class SessionHelperTests(unittest.TestCase):
    def _request_with_state(self, **state: Any) -> Request:
        request = _make_request(method="GET")
        for key, value in state.items():
            setattr(request.state, key, value)
        return request

    def test_cookie_session_uses_rights(self) -> None:
        request = self._request_with_state(
            user=_make_user(can_use_tools=True),
            auth_method="cookie",
            session_scopes=None,
        )
        self.assertTrue(session_scope_allowed(request, "tools"))
        self.assertFalse(is_playwright_session(request))
        require_cookie_session(request)  # must not raise

    def test_playwright_session_uses_intersection(self) -> None:
        request = self._request_with_state(
            user=_make_user(), auth_method="playwright_token", session_scopes=["ai"]
        )
        self.assertFalse(session_scope_allowed(request, "tools"))
        self.assertTrue(session_scope_allowed(request, "ai"))
        self.assertTrue(is_playwright_session(request))
        with self.assertRaises(HTTPException) as raised:
            require_cookie_session(request)
        self.assertEqual(raised.exception.status_code, 404)

    def test_management_guards_block_playwright_sessions(self) -> None:
        request = self._request_with_state(
            user=_make_user(can_use_tools=True), auth_method="playwright_token"
        )
        self.assertFalse(request_can_manage_users(request))
        self.assertFalse(request_can_manage_system_notifications(request))
        cookie_request = self._request_with_state(
            user=_make_user(can_use_tools=True), auth_method="cookie"
        )
        self.assertTrue(request_can_manage_users(cookie_request))
        self.assertTrue(request_can_manage_system_notifications(cookie_request))


class SameOriginTests(unittest.TestCase):
    def test_sec_fetch_site_alone_accepted(self) -> None:
        request = _make_request(headers=[("sec-fetch-site", "same-origin")])
        self.assertTrue(is_same_origin_request(request))

    def test_same_origin_header_accepted(self) -> None:
        request = _make_request(headers=[("origin", "https://www.schleising.net")])
        self.assertTrue(is_same_origin_request(request))

    def test_cross_origin_rejected(self) -> None:
        request = _make_request(headers=[("origin", "https://evil.example")])
        self.assertFalse(is_same_origin_request(request))


class ExchangeRateLimiterTests(unittest.TestCase):
    def setUp(self) -> None:
        exchange_failures_by_ip.clear()

    def test_failures_trip_limit_keyed_on_forwarded_ip(self) -> None:
        headers = [("x-real-ip", "203.0.113.9")]
        for _ in range(10):
            record_exchange_failure(_make_request(headers=headers))
        self.assertTrue(is_exchange_rate_limited(_make_request(headers=headers)))
        self.assertFalse(
            is_exchange_rate_limited(
                _make_request(headers=[("x-real-ip", "203.0.113.10")])
            )
        )

    def test_success_clears_counter(self) -> None:
        headers = [("x-real-ip", "203.0.113.9")]
        record_exchange_failure(_make_request(headers=headers))
        clear_exchange_failures(_make_request(headers=headers))
        self.assertEqual(exchange_failures_by_ip, {})



class DeleteAccessTokenTests(unittest.TestCase):
    def _delete(self, collection: _FakeCollection, token_id: str = "9f2ac41d") -> bool:
        with patch.object(access_tokens, "access_token_collection", collection):
            return asyncio.run(delete_access_token(token_id))

    def test_revoked_token_is_deleted(self) -> None:
        collection = _FakeCollection(
            [_stored_token_doc(revoked_at=datetime.now(tz=UTC))]
        )
        self.assertTrue(self._delete(collection))
        self.assertNotIn("9f2ac41d", collection.documents)

    def test_active_token_is_not_deleted(self) -> None:
        collection = _FakeCollection([_stored_token_doc()])
        self.assertFalse(self._delete(collection))
        self.assertIn("9f2ac41d", collection.documents)

    def test_unknown_token_reports_no_deletion(self) -> None:
        collection = _FakeCollection()
        self.assertFalse(self._delete(collection))

    def test_no_collection_reports_no_deletion(self) -> None:
        with patch.object(access_tokens, "access_token_collection", None):
            self.assertFalse(asyncio.run(delete_access_token("9f2ac41d")))


def _exchange_body(token: str) -> bytes:
    return json.dumps({"token": token}).encode("utf-8")


def _cookie_jwt(response: Response) -> str:
    # _set_login_cookie first clears the old cookie (Max-Age=0, empty value),
    # then sets the real one — pick the non-empty one.
    for name, value in response.raw_headers:
        if name.lower() == b"set-cookie" and value.startswith(b"token="):
            raw = value.decode("latin-1").split(";", 1)[0][len("token=") :]
            if raw and raw != '""':
                return unquote(raw)
    raise AssertionError(f"no token cookie in {response.raw_headers!r}")


def _decode(payload_jwt: str) -> dict[str, Any]:
    return jwt.decode(payload_jwt, admin.SECRET_KEY, algorithms=[admin.ALGORITHM])


class PlaywrightExchangeTests(unittest.TestCase):
    def setUp(self) -> None:
        exchange_failures_by_ip.clear()

    def _call(
        self, request: Request, user: User = _make_user(), collection: _FakeCollection | None = None
    ) -> Any:
        collection = collection if collection is not None else _FakeCollection(
            [_stored_token_doc()]
        )
        with (
            patch.object(access_tokens, "access_token_collection", collection),
            patch.object(account_router, "access_token_collection", collection),
            patch.object(
                account_router, "get_user", AsyncMock(return_value=user)
            ),
        ):
            return asyncio.run(account_router.playwright_exchange(request))

    def test_valid_exchange_sets_scoped_cookie(self) -> None:
        response = self._call(
            _make_request(
                headers=[("sec-fetch-site", "same-origin")],
                body=_exchange_body("wst_9f2ac41d_" + "s" * 43),
            )
        )
        self.assertEqual(response.status_code, 204)
        self.assertEqual(response.headers.get("cache-control"), "no-store")
        payload = _decode(_cookie_jwt(response))
        self.assertEqual(payload["sub"], "alice")
        self.assertEqual(payload["tid"], "9f2ac41d")
        self.assertEqual(payload["amr"], ["playwright_token"])
        self.assertEqual(payload["scopes"], ["tools", "ai"])
        # exp capped at the 1-hour token expiry, not the 3-day user expiry.
        self.assertLessEqual(payload["exp"], int(datetime.now(tz=UTC).timestamp()) + 3600 + 5)

    def test_user_token_expiry_caps_jwt(self) -> None:
        user = _make_user(token_expiry=600)
        collection = _FakeCollection(
            [_stored_token_doc(expires_at=datetime.now(tz=UTC) + timedelta(hours=1))]
        )
        response = self._call(
            _make_request(
                headers=[("sec-fetch-site", "same-origin")],
                body=_exchange_body("wst_9f2ac41d_" + "s" * 43),
            ),
            user=user,
            collection=collection,
        )
        payload = _decode(_cookie_jwt(response))
        self.assertLessEqual(payload["exp"], int(datetime.now(tz=UTC).timestamp()) + 600 + 5)

    def test_invalid_tokens_uniform_401(self) -> None:
        for body in (
            _exchange_body("wst_00000000_" + "s" * 43),
            _exchange_body("wst_9f2ac41d_" + "x" * 43),
            _exchange_body("not-a-token"),
        ):
            response = self._call(
                _make_request(
                    headers=[("sec-fetch-site", "same-origin")], body=body
                )
            )
            self.assertEqual(response.status_code, 401)

    def test_expired_revoked_and_disabled_give_401(self) -> None:
        cases = [
            (
                _FakeCollection([_stored_token_doc(expires_at=datetime.now(tz=UTC) - timedelta(seconds=1))]),
                _make_user(),
            ),
            (_FakeCollection([_stored_token_doc(revoked_at=datetime.now(tz=UTC))]), _make_user()),
            (_FakeCollection([_stored_token_doc()]), _make_user(disabled=True)),
        ]
        for collection, user in cases:
            response = self._call(
                _make_request(
                    headers=[("sec-fetch-site", "same-origin")],
                    body=_exchange_body("wst_9f2ac41d_" + "s" * 43),
                ),
                user=user,
                collection=collection,
            )
            self.assertEqual(response.status_code, 401)

    def test_cross_origin_403_and_authenticated_409(self) -> None:
        response = self._call(
            _make_request(
                headers=[("origin", "https://evil.example")],
                body=_exchange_body("wst_9f2ac41d_" + "s" * 43),
            )
        )
        self.assertEqual(response.status_code, 403)

        request = _make_request(
            headers=[("sec-fetch-site", "same-origin")],
            body=_exchange_body("wst_9f2ac41d_" + "s" * 43),
        )
        request.state.user = _make_user()
        self.assertEqual(self._call(request).status_code, 409)

    def test_repeated_failures_give_429_then_success_clears(self) -> None:
        headers = [("x-real-ip", "203.0.113.9"), ("sec-fetch-site", "same-origin")]
        for _ in range(10):
            response = self._call(
                _make_request(
                    headers=headers, body=_exchange_body("wst_00000000_" + "s" * 43)
                )
            )
            self.assertEqual(response.status_code, 401)
        response = self._call(
            _make_request(
                headers=headers, body=_exchange_body("wst_00000000_" + "s" * 43)
            )
        )
        self.assertEqual(response.status_code, 429)
        # A different forwarded IP is not limited.
        response = self._call(
            _make_request(
                headers=[
                    ("x-real-ip", "203.0.113.10"),
                    ("sec-fetch-site", "same-origin"),
                ],
                body=_exchange_body("wst_9f2ac41d_" + "s" * 43),
            )
        )
        self.assertEqual(response.status_code, 204)
        # The limited IP's counter is untouched by another IP's success.
        self.assertIn("203.0.113.9", exchange_failures_by_ip)

    def test_success_clears_own_counter(self) -> None:
        headers = [("x-real-ip", "203.0.113.11"), ("sec-fetch-site", "same-origin")]
        response = self._call(
            _make_request(headers=headers, body=_exchange_body("wst_00000000_" + "s" * 43))
        )
        self.assertEqual(response.status_code, 401)
        self.assertIn("203.0.113.11", exchange_failures_by_ip)
        response = self._call(
            _make_request(
                headers=headers, body=_exchange_body("wst_9f2ac41d_" + "s" * 43)
            )
        )
        self.assertEqual(response.status_code, 204)


class PerRequestTokenEnforcementTests(unittest.TestCase):
    def _mint(self, **claims: Any) -> str:
        data = {"sub": "alice"}
        data.update(claims)
        return admin.create_access_token(data=data, expires_delta=timedelta(hours=1))

    def _token_model(
        self, **overrides: Unpack[_AccessTokenFieldOverrides]
    ) -> AccessToken:
        values: dict[str, Any] = {
            "token_id": "9f2ac41d",
            "username": "alice",
            "issued_by": "steve",
            "name": "playwright",
            "scopes": ["tools", "ai"],
            "secret_hash": "x",
            "created_at": datetime.now(tz=UTC),
            "expires_at": datetime.now(tz=UTC) + timedelta(hours=1),
        }
        values.update(overrides)
        return AccessToken(**values)

    def _current_user(
        self, token_jwt: str, stored_token: AccessToken | None
    ) -> tuple[User | None, Request]:
        request = _make_request(method="GET")
        with (
            patch.object(admin, "get_user", AsyncMock(return_value=_make_user())),
            patch.object(
                admin,
                "get_access_token_by_id",
                AsyncMock(return_value=stored_token),
            ),
        ):
            return asyncio.run(admin.get_current_user(token=token_jwt, request=request)), request

    def test_valid_tid_session_sets_state_and_intersects(self) -> None:
        user, request = self._current_user(
            self._mint(tid="9f2ac41d", amr=["playwright_token"]),
            self._token_model(),
        )
        self.assertIsNotNone(user)
        self.assertEqual(request.state.auth_method, "playwright_token")
        self.assertEqual(request.state.playwright_token_id, "9f2ac41d")
        self.assertEqual(request.state.session_scopes, ["tools", "ai"])

    def test_revoked_or_expired_tid_is_anonymous(self) -> None:
        user, _ = self._current_user(
            self._mint(tid="9f2ac41d"),
            self._token_model(revoked_at=datetime.now(tz=UTC)),
        )
        self.assertIsNone(user)
        user, _ = self._current_user(
            self._mint(tid="9f2ac41d"),
            self._token_model(
                expires_at=datetime.now(tz=UTC) - timedelta(seconds=1)
            ),
        )
        self.assertIsNone(user)

    def test_cookie_session_sets_cookie_state(self) -> None:
        user, request = self._current_user(self._mint(), None)
        self.assertIsNotNone(user)
        self.assertEqual(request.state.auth_method, "cookie")
        self.assertIsNone(request.state.session_scopes)

        self.assertNotIn("203.0.113.11", exchange_failures_by_ip)



class ManagementRouteTests(unittest.TestCase):
    def _cookie_request(self, user: User | None = None) -> Request:
        request = _make_request(method="GET")
        request.state.user = user or _make_user()
        request.state.auth_method = "cookie"
        request.state.csrf_token = "csrf"
        return request

    def _call_create(self, request: Request, **kwargs: Any) -> Any:
        kwargs.setdefault("username", "alice")
        kwargs.setdefault("name", "playwright")
        kwargs.setdefault("scopes", ["tools"])
        kwargs.setdefault("duration", "1h")
        return asyncio.run(account_router.access_token_create(request, **kwargs))

    def test_create_rejects_scope_target_lacks(self) -> None:
        request = self._cookie_request()
        with (
            patch.object(
                account_router,
                "get_user",
                AsyncMock(return_value=_make_user(can_use_overseerr=False)),
            ),
            patch.object(account_router, "access_token_collection", _FakeCollection()),
            self.assertRaises(HTTPException) as raised,
        ):
            self._call_create(request, scopes=["overseerr"])
        self.assertEqual(raised.exception.status_code, 422)

    def test_create_rejects_empty_unknown_and_bad_duration(self) -> None:
        request = self._cookie_request()
        with (
            patch.object(
                account_router, "get_user", AsyncMock(return_value=_make_user())
            ),
            patch.object(account_router, "access_token_collection", _FakeCollection()),
        ):
            for kwargs in ({"scopes": []}, {"scopes": ["admin"]}, {"duration": "7d"}):
                with self.assertRaises(HTTPException) as raised:
                    self._call_create(request, **kwargs)
                self.assertEqual(raised.exception.status_code, 422)

    def test_create_success_shows_secret_once_and_stores_hash(self) -> None:
        import re

        request = self._cookie_request()
        collection = _FakeCollection()
        with (
            patch.object(
                account_router, "get_user", AsyncMock(return_value=_make_user())
            ),
            patch.object(account_router, "access_token_collection", collection),
            patch.object(access_tokens, "access_token_collection", collection),
        ):
            response = self._call_create(request, scopes=["tools", "ai"])
        self.assertEqual(response.status_code, 200)
        self.assertEqual(response.headers.get("cache-control"), "no-store, private")
        body = bytes(response.body).decode("utf-8")
        self.assertEqual(len(collection.inserted), 1)
        stored = collection.inserted[0]
        match = re.search(r"wst_[A-Za-z0-9]{8}_[A-Za-z0-9_-]{24,}", body)
        self.assertIsNotNone(match)
        assert match is not None
        parsed = parse_access_token(match.group(0))
        self.assertIsNotNone(parsed)
        assert parsed is not None
        self.assertEqual(parsed[0], stored["token_id"])
        self.assertTrue(
            bcrypt.checkpw(
                parsed[1].encode("utf-8"), stored["secret_hash"].encode("utf-8")
            )
        )
        self.assertNotIn(stored["secret_hash"], body)

    def test_create_blocked_for_playwright_session(self) -> None:
        request = self._cookie_request()
        request.state.auth_method = "playwright_token"
        with self.assertRaises(HTTPException) as raised:
            self._call_create(request)
        self.assertEqual(raised.exception.status_code, 404)


if __name__ == "__main__":
    unittest.main()
