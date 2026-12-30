"""Playwright access tokens: temporary, revocable, scopable browser credentials.

See ``design/Access-Tokens.md``. A token (``wst_<token_id>_<secret>``) is
exchanged once via ``POST /account/playwright/exchange/`` for a normal
``token`` JWT cookie; the JWT carries ``tid``/``amr``/``scopes`` claims and
``get_current_user`` re-validates the underlying token document on every
request, so revocation and expiry kill already-exchanged sessions.
"""

from __future__ import annotations

import asyncio
import logging
import re
import secrets
from collections import deque
from datetime import UTC, datetime
from time import time
from typing import Any

import bcrypt
from pydantic import BaseModel, Field
from pymongo import ASCENDING, DESCENDING

from fastapi import HTTPException, Request, status

from ..utils.client_ip import client_ip_for_request
from . import access_token_collection
from .nginx_auth import user_can_use_ai, user_can_use_overseerr, user_can_use_tools
from .user_model import User

logger = logging.getLogger(__name__)

ALL_SCOPES: tuple[str, ...] = ("tools", "overseerr", "ai")
ACCESS_TOKEN_PATTERN = re.compile(r"^wst_([A-Za-z0-9]{8})_([A-Za-z0-9_-]{24,})$")

MAX_TOKEN_LIFETIME_SECONDS = 24 * 3600
DURATION_PRESETS_SECONDS: dict[str, int] = {"1h": 3600, "24h": 24 * 3600}
DEFAULT_DURATION = "24h"
MAX_ACTIVE_TOKENS_PER_OWNER = 10
MAX_NAME_LENGTH = 80

EXCHANGE_WINDOW_SECONDS = 5 * 60
EXCHANGE_MAX_FAILURES_PER_WINDOW = 10

_access_token_indexes_ready = False
exchange_failures_by_ip: dict[str, deque[float]] = {}


def utc_now() -> datetime:
    return datetime.now(tz=UTC)


def _as_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value.astimezone(UTC)


class AccessToken(BaseModel):
    """Access token as stored in MongoDB (bcrypt hash only, never plaintext)."""

    token_id: str
    username: str
    issued_by: str
    name: str
    scopes: list[str] = Field(default_factory=list)
    secret_hash: str
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None = None
    use_count: int = 0
    revoked_at: datetime | None = None


class AccessTokenPublic(BaseModel):
    """Public view of a token: everything except the secret and its hash."""

    token_id: str
    username: str
    issued_by: str
    name: str
    scopes: list[str] = Field(default_factory=list)
    created_at: datetime
    expires_at: datetime
    last_used_at: datetime | None = None
    use_count: int = 0
    revoked: bool = False



def token_fingerprint(token_id: str) -> str:
    """Non-secret display form of a token, e.g. ``wst_9f2ac41d…``."""

    return f"wst_{token_id}…"


def generate_access_token() -> tuple[str, str, str]:
    """Return ``(full_token, token_id, secret)`` for a fresh token.

    The plaintext secret is returned only to the create handler so it can be
    shown exactly once; callers must hash it with :func:`hash_token_secret`
    before persisting anything.
    """

    token_id = secrets.token_hex(4)
    secret = secrets.token_urlsafe(32).rstrip("=")
    return f"wst_{token_id}_{secret}", token_id, secret


def hash_token_secret(secret: str) -> str:
    return bcrypt.hashpw(secret.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")


def parse_access_token(full_token: str) -> tuple[str, str] | None:
    """Split a presented token into ``(token_id, secret)`` or return None."""

    if not isinstance(full_token, str):
        return None
    match = ACCESS_TOKEN_PATTERN.match(full_token.strip())
    if match is None:
        return None
    return match.group(1), match.group(2)


def parse_duration(value: str) -> int:
    """Resolve a duration preset to seconds, enforcing the hard cap."""

    seconds = DURATION_PRESETS_SECONDS.get((value or "").strip())
    if seconds is None:
        raise ValueError("Duration must be one of: 1 hour, 24 hours.")
    if seconds > MAX_TOKEN_LIFETIME_SECONDS:
        raise ValueError("Duration exceeds the maximum token lifetime.")
    return seconds


def _user_has_scope_right(user: Any | None, scope: str) -> bool:
    if scope == "tools":
        return user_can_use_tools(user)
    if scope == "overseerr":
        return user_can_use_overseerr(user)
    if scope == "ai":
        return user_can_use_ai(user)
    return False


def check_scopes_against_user(scopes: list[str] | None, target_user: User) -> list[str]:
    """Return de-duplicated scopes, raising ValueError if any is invalid.

    Unknown values, an empty selection, and scopes the target user does not
    hold are all rejected (no silent dropping).
    """

    submitted = list(dict.fromkeys(scopes or []))
    if not submitted:
        raise ValueError("At least one scope is required.")
    unknown = [scope for scope in submitted if scope not in ALL_SCOPES]
    if unknown:
        raise ValueError(f"Unknown scope(s): {', '.join(unknown)}.")
    missing_rights = [
        scope for scope in submitted if not _user_has_scope_right(target_user, scope)
    ]
    if missing_rights:
        raise ValueError(
            f"Target user does not have access for scope(s): {', '.join(missing_rights)}."
        )
    return submitted


def effective_session_scopes(scopes: list[str] | None, user: Any | None) -> list[str]:
    """Intersect stored token scopes with the user's live rights."""

    stored = set(scopes or [])
    return [
        scope for scope in ALL_SCOPES if scope in stored and _user_has_scope_right(user, scope)
    ]


async def ensure_access_token_indexes() -> None:
    global _access_token_indexes_ready
    if _access_token_indexes_ready:
        return
    if access_token_collection is None:
        logger.error("Access token indexes not created: no database connection")
        return
    try:
        await access_token_collection.create_index(
            [("token_id", ASCENDING)], unique=True, name="access_tokens_token_id_unique"
        )
        await access_token_collection.create_index(
            [("username", ASCENDING), ("created_at", DESCENDING)],
            name="access_tokens_username_created",
        )
        await access_token_collection.create_index(
            [("expires_at", ASCENDING)], name="access_tokens_expires_at"
        )
        _access_token_indexes_ready = True
    except Exception:
        logger.exception("Failed to create access token indexes")


def _token_from_document(document: dict[str, Any] | None) -> AccessToken | None:
    if document is None:
        return None
    try:
        return AccessToken.model_validate(document)
    except Exception:
        logger.warning("Skipping invalid access token document", exc_info=True)
        return None


async def get_access_token_by_id(token_id: str) -> AccessToken | None:
    if access_token_collection is None:
        return None
    return _token_from_document(
        await access_token_collection.find_one({"token_id": token_id})
    )


async def verify_access_token(
    full_token: str, now: datetime | None = None
) -> AccessToken | None:
    """Return the token only if it is well-formed, unrevoked, unexpired and
    the presented secret matches the stored bcrypt hash."""

    parsed = parse_access_token(full_token)
    if parsed is None:
        return None
    token_id, secret = parsed

    if access_token_collection is None:
        return None
    document = await access_token_collection.find_one(
        {"token_id": token_id, "revoked_at": None}
    )
    token = _token_from_document(document)
    if token is None:
        return None
    if _as_utc(token.expires_at) <= _as_utc(now or utc_now()):
        return None

    # bcrypt is CPU-bound: keep it off the event loop.
    matches = await asyncio.to_thread(
        bcrypt.checkpw, secret.encode("utf-8"), token.secret_hash.encode("utf-8")
    )
    return token if matches else None


async def list_tokens_for_user(username: str, issued_by: str) -> list[AccessToken]:
    """Tokens the user owns or issued, newest first."""

    if access_token_collection is None:
        return []
    cursor = (
        access_token_collection.find(
            {"$or": [{"username": username}, {"issued_by": issued_by}]}
        )
        .sort("created_at", DESCENDING)
    )
    tokens: list[AccessToken] = []
    async for document in cursor:
        token = _token_from_document(document)
        if token is not None:
            tokens.append(token)
    return tokens


async def count_active_tokens(username: str, now: datetime | None = None) -> int:
    if access_token_collection is None:
        return 0
    return await access_token_collection.count_documents(
        {
            "username": username,
            "revoked_at": None,
            "expires_at": {"$gt": _as_utc(now or utc_now())},
        }
    )


async def create_access_token_document(token: AccessToken) -> AccessToken | None:
    if access_token_collection is None:
        return None
    await access_token_collection.insert_one(token.model_dump())
    return token


async def record_exchange_use(token_id: str, now: datetime | None = None) -> None:
    if access_token_collection is None:
        return
    await access_token_collection.update_one(
        {"token_id": token_id},
        {
            "$set": {"last_used_at": _as_utc(now or utc_now())},
            "$inc": {"use_count": 1},
        },
    )


async def revoke_access_token(token_id: str, now: datetime | None = None) -> None:
    if access_token_collection is None:
        return
    await access_token_collection.update_one(
        {"token_id": token_id, "revoked_at": None},
        {"$set": {"revoked_at": _as_utc(now or utc_now())}},
    )


async def delete_access_token(token_id: str) -> bool:
    """Permanently delete a token. Only revoked tokens may be deleted.

    Returns True when a document was removed.
    """
    if access_token_collection is None:
        return False
    result = await access_token_collection.delete_one(
        {"token_id": token_id, "revoked_at": {"$ne": None}}
    )
    return result.deleted_count > 0


def to_public(token: AccessToken) -> AccessTokenPublic:
    return AccessTokenPublic(
        token_id=token.token_id,
        username=token.username,
        issued_by=token.issued_by,
        name=token.name,
        scopes=list(token.scopes),
        created_at=token.created_at,
        expires_at=token.expires_at,
        last_used_at=token.last_used_at,
        use_count=token.use_count,
        revoked=token.revoked_at is not None,
    )


# --- Session helpers (consult request.state set by get_current_user) ---


def is_playwright_session(request: Request) -> bool:
    """True when the session was exchanged from a ``wst_`` token."""

    return getattr(request.state, "auth_method", None) == "playwright_token"


def require_cookie_session(request: Request) -> None:
    """Raise 404 for token sessions; management surfaces are passkey-only."""

    if is_playwright_session(request):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")


def session_scope_allowed(request: Request, scope: str) -> bool:
    """Effective scope check: token sessions use their per-request
    intersection, cookie sessions use their live user rights."""

    if scope not in ALL_SCOPES:
        return False
    if is_playwright_session(request):
        session_scopes = getattr(request.state, "session_scopes", None) or []
        return scope in session_scopes
    return _user_has_scope_right(getattr(request.state, "user", None), scope)


# --- Exchange rate limiting (failures only, keyed on the real client IP) ---


def _prune_exchange_failures(now_ts: float, attempts: deque[float]) -> None:
    cutoff = now_ts - EXCHANGE_WINDOW_SECONDS
    while len(attempts) > 0 and attempts[0] < cutoff:
        attempts.popleft()


def is_exchange_rate_limited(request: Request) -> bool:
    now_ts = time()
    attempts = exchange_failures_by_ip.setdefault(
        client_ip_for_request(request), deque()
    )
    _prune_exchange_failures(now_ts, attempts)
    return len(attempts) >= EXCHANGE_MAX_FAILURES_PER_WINDOW


def record_exchange_failure(request: Request) -> None:
    now_ts = time()
    attempts = exchange_failures_by_ip.setdefault(
        client_ip_for_request(request), deque()
    )
    _prune_exchange_failures(now_ts, attempts)
    attempts.append(now_ts)


def clear_exchange_failures(request: Request) -> None:
    exchange_failures_by_ip.pop(client_ip_for_request(request), None)
