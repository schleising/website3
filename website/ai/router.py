from __future__ import annotations

import asyncio
import html
import json
import logging
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from urllib.parse import quote

from fastapi.responses import (
    FileResponse,
    HTMLResponse,
    JSONResponse,
    RedirectResponse,
    Response,
    StreamingResponse,
)
from fastapi.templating import Jinja2Templates
from starlette.responses import PlainTextResponse

from fastapi import APIRouter, HTTPException, Request, status

from ..account.access_tokens import session_scope_allowed
from ..account.csrf import ensure_csrf_token, validate_csrf
from ..account.user_model import User
from . import service, store
from .models import ChatDocument
from .render import render_assistant_markdown

logger = logging.getLogger(__name__)

TEMPLATES = Jinja2Templates("/app/templates")
ai_router = APIRouter(prefix="/ai")
AI_BASE_PATH = "/ai"
CHAT_WEB_APP_HOST = "chat.schleising.net"
AI_CSS_VERSION = "1.8.0"
AI_JS_VERSION = "1.9.0"

def _request_host(request: Request) -> str:
    """Extract lowercase request host without port (forwarded host wins)."""
    raw_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    host = raw_host.split(",", maxsplit=1)[0].strip().lower()
    return host.split(":", maxsplit=1)[0]


def _request_scheme(request: Request) -> str:
    forwarded_scheme = request.headers.get("x-forwarded-proto", "").split(",", maxsplit=1)[0].strip()
    if forwarded_scheme != "":
        return forwarded_scheme
    return request.url.scheme or "https"


def _is_web_app_request(request: Request) -> bool:
    """True when the request is for the chat.schleising.net web app."""
    web_app_header = request.headers.get("x-is-web-app", "").strip().lower()
    if web_app_header in {"1", "true", "yes", "on"}:
        return True
    return _request_host(request) == CHAT_WEB_APP_HOST


def _to_public_ai_path(path: str) -> str:
    """Strip the internal /ai prefix: the public web-app root is /."""
    if path == "/ai" or path == "/ai/":
        return "/"
    if path.startswith("/ai/"):
        return path[len("/ai") :]
    return path


def _public_path_with_query(request: Request) -> str:
    """Public path plus query string: prefix-stripped on the web app, as-is elsewhere.

    Mirrors football's _request_public_path_with_query: on www the internal
    /ai prefix is the real public path, so login `next` must keep it.
    """
    path = _to_public_ai_path(request.url.path) if _is_web_app_request(request) else request.url.path
    query = request.url.query
    return f"{path}?{query}" if query else path


def _ai_base_path(request: Request) -> str:
    return "" if _is_web_app_request(request) else AI_BASE_PATH


def _ai_mode_context(request: Request) -> dict[str, str | bool]:
    is_web_app = _is_web_app_request(request)
    return {
        "is_web_app": is_web_app,
        "render_left_sidebar": not is_web_app,
        # The right sidebar is the chat list, so it stays on the web app too.
        "render_right_sidebar": True,
        "ai_base_path": "" if is_web_app else AI_BASE_PATH,
        "ai_root_path": "/" if is_web_app else f"{AI_BASE_PATH}/",
    }


def require_ai_user(request: Request) -> Response | None:
    user = getattr(request.state, "user", None)
    if not isinstance(user, User) or not session_scope_allowed(request, "ai"):
        if _is_web_app_request(request):
            scheme = _request_scheme(request)
            host = _request_host(request) or CHAT_WEB_APP_HOST
            next_target = f"{scheme}://{host}{_public_path_with_query(request)}"
            location = f"https://www.schleising.net/account/login/?next={quote(next_target, safe=':/?=&%#')}"
        else:
            location = f"/account/login/?next={quote(_public_path_with_query(request), safe='/?=&')}"
        return RedirectResponse(location, status_code=status.HTTP_302_FOUND)
    return None


def _current_user(request: Request) -> User:
    return request.state.user


def _base(
    request: Request, template: str, context: dict[str, Any], status_code: int = 200
) -> HTMLResponse:
    ensure_csrf_token(request)
    return TEMPLATES.TemplateResponse(
        request,
        template,
        {
            "request": request,
            **_ai_mode_context(request),
            **context,
        },
        status_code=status_code,
    )


def _redirect(request: Request, suffix: str) -> RedirectResponse:
    """303 to a public path, rooted at / on the web app and /ai/ elsewhere."""
    return RedirectResponse(f"{_ai_base_path(request)}{suffix}", status_code=status.HTTP_303_SEE_OTHER)


def _prepared_messages(chat: ChatDocument) -> list[dict[str, Any]]:
    prepared: list[dict[str, Any]] = []
    for message in chat.messages:
        if message.role == "assistant":
            prepared.append(
                {
                    "role": "assistant",
                    "content": render_assistant_markdown(message.content),
                    "model": message.model,
                    "created_at": message.created_at,
                }
            )
        elif message.role == "user":
            prepared.append(
                {
                    "role": "user",
                    "content": html.escape(message.content),
                    "model": "",
                    "created_at": message.created_at,
                }
            )
    return prepared


async def _sidebar_context(
    request: Request,
    *,
    current_chat_id: str | None = None,
    chats: list[ChatDocument] | None = None,
) -> dict[str, Any]:
    """Chat-list context for templates/ai/sidebar.html (right sidebar)."""
    owner = _current_user(request).username
    return {
        "sidebar_chats": chats if chats is not None else await store.list_chats_for_user(owner),
        "current_chat_id": current_chat_id,
        # Drives the Bin link (sidebar + chat list): only show it when the
        # bin actually holds something, and purges anything expired.
        "has_deleted_chats": bool(await store.list_deleted_chats_for_user(owner)),
    }


def _chat_context(
    chat: ChatDocument, *, error: str | None = None, generation_in_flight: bool = False
) -> dict[str, Any]:
    return {
        "chat": chat,
        "messages": _prepared_messages(chat),
        "error": error or "",
        "generation_in_flight": generation_in_flight,
        "ai_css_version": AI_CSS_VERSION,
        "ai_js_version": AI_JS_VERSION,
    }


@ai_router.get("/")
@ai_router.get("")
async def ai_home(request: Request):
    if guard := require_ai_user(request):
        return guard
    chats = await store.list_chats_for_user(_current_user(request).username)
    # Most recently updated first, with pinned chats floated to the top
    # (stable sort keeps the recency order within each group).
    chats.sort(key=lambda c: c.updated_at or datetime.min.replace(tzinfo=UTC), reverse=True)
    chats.sort(key=lambda c: c.pinned, reverse=True)
    return _base(
        request,
        "ai/chat-list.html",
        {
            "chats": chats,
            "ai_css_version": AI_CSS_VERSION,
            "ai_js_version": AI_JS_VERSION,
            **await _sidebar_context(request, chats=chats),
        },
    )


@ai_router.post("/chats")
async def create_chat_route(request: Request):
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    chat = await store.create_chat(_current_user(request).username)
    return _redirect(request, f"/chat/{chat.chat_id}/")


@ai_router.get("/chat/{chat_id}/")
async def view_chat(request: Request, chat_id: str):
    if guard := require_ai_user(request):
        return guard
    chat = await store.get_owned_chat(chat_id, _current_user(request).username)
    if chat is None:
        return PlainTextResponse("Not found", status_code=status.HTTP_404_NOT_FOUND)
    error = request.query_params.get("error", "")
    return _base(
        request,
        "ai/chat.html",
        {
            **_chat_context(
                chat, error=error, generation_in_flight=service.is_generation_in_flight(chat_id)
            ),
            **await _sidebar_context(request, current_chat_id=chat.chat_id),
        },
    )


@ai_router.get("/chat/{chat_id}/status")
async def chat_status(request: Request, chat_id: str):
    """Polling target for cross-device sync of an open chat page.

    The generation is detached from its original request, so a page that
    was navigated away from (or restored from bfcache) can ask whether it
    is still running and reload once it finishes. `updated_at` doubles as
    a change signature: appends and background updates (title, summary)
    all bump it, so a second device viewing the same chat can spot any
    change — not just new messages — and reload to match.
    """
    if guard := require_ai_user(request):
        return guard
    chat = await store.get_owned_chat(chat_id, _current_user(request).username)
    if chat is None:
        return PlainTextResponse("Not found", status_code=status.HTTP_404_NOT_FOUND)
    return JSONResponse(
        {
            "ok": True,
            "in_flight": service.is_generation_in_flight(chat_id),
            "message_count": len(chat.messages),
            "title": chat.title,
            "updated_at": chat.updated_at.isoformat() if chat.updated_at else None,
        }
    )


def _wants_json(request: Request) -> bool:
    """Fetch send/cancel requests ask for JSON; plain form posts redirect."""
    return "application/json" in request.headers.get("accept", "").lower()


def _wants_stream(request: Request) -> bool:
    """The chat composer asks for SSE deltas; other clients keep JSON."""
    return "text/event-stream" in request.headers.get("accept", "").lower()


def _sse_event(event: str, payload: dict[str, Any]) -> str:
    return f"event: {event}\ndata: {json.dumps(payload)}\n\n"


def _stream_error_payload(exc: Exception) -> dict[str, Any]:
    # Mirrors _send_error_response's user_persisted mapping: only an
    # upstream failure happens after the user message was appended.
    return {
        "ok": False,
        "error": str(exc),
        "user_persisted": isinstance(exc, service.ModelUnavailableError),
    }


async def _stream_generation(request: Request, chat_id: str, content: str):
    """Yield SSE delta/done/error events for one generation.

    The generation runs as its own detached task (like the JSON path);
    the queue only bridges its deltas to this response. If the client
    disconnects, this generator stops consuming but the task keeps
    running and /status + /cancel still apply.
    """
    queue: asyncio.Queue[tuple[str, Any]] = asyncio.Queue()

    async def _run() -> None:
        try:
            chat = await service.stream_message(
                _current_user(request).username,
                chat_id,
                content,
                on_delta=lambda delta: queue.put_nowait(("delta", delta)),
            )
        except asyncio.CancelledError:
            await queue.put(("cancelled", None))
            raise
        except Exception as exc:  # noqa: BLE001 - reported as an SSE error event
            await queue.put(("error", exc))
        else:
            await queue.put(("done", chat))

    generation: asyncio.Task[None] = asyncio.create_task(_run())

    def _consume_detached_exception(task: asyncio.Task[None]) -> None:
        # _run catches service errors itself; only an unexpected escape
        # (e.g. a cancelled queue.put) can leave an exception here.
        if not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.warning("Detached streaming generation for %s failed: %s", chat_id, exc)

    generation.add_done_callback(_consume_detached_exception)
    while True:
        kind, payload = await queue.get()
        if kind == "delta":
            yield _sse_event("delta", {"text": payload})
        elif kind == "done":
            assistant = payload.messages[-1]
            yield _sse_event(
                "done",
                {
                    "ok": True,
                    "assistant": {
                        "content_html": render_assistant_markdown(assistant.content),
                        "model": assistant.model,
                    },
                },
            )
            return
        elif kind == "cancelled":
            yield _sse_event("cancelled", {"ok": False, "cancelled": True, "user_persisted": True})
            return
        else:  # error
            yield _sse_event("error", _stream_error_payload(payload))
            return


def _send_error_response(
    request: Request, chat_id: str, exc: Exception, *, status_code: int, user_persisted: bool
) -> Response:
    if _wants_json(request):
        return JSONResponse(
            {"ok": False, "error": str(exc), "user_persisted": user_persisted},
            status_code=status_code,
        )
    return _redirect(request, f"/chat/{chat_id}/?error={html.escape(str(exc))}")


@ai_router.post("/chat/{chat_id}/send")
async def send_message_route(request: Request, chat_id: str):
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    # Parse manually instead of Form(...): a missing/empty body then reaches
    # service.send_message as "" and bounces back with ?error= rather than
    # surfacing a raw 422 validation page.
    form = await request.form()
    raw_content = form.get("content")
    content = raw_content if isinstance(raw_content, str) else ""
    if _wants_stream(request):
        return StreamingResponse(
            _stream_generation(request, chat_id, content),
            media_type="text/event-stream",
            headers={
                "Cache-Control": "no-cache",
                # Tell nginx not to buffer the SSE stream on the host.
                "X-Accel-Buffering": "no",
            },
        )
    # Run generation as its own task and shield it: if the browser navigates
    # away (aborting the fetch), the server still cancels this request's
    # handler task, but the generation must keep running so returning to the
    # chat shows the spinner and the eventual reply. The task registers
    # itself in service._in_flight_tasks, which /cancel and /status use.
    generation: asyncio.Task[ChatDocument] = asyncio.create_task(
        service.send_message(_current_user(request).username, chat_id, content)
    )
    detached = False

    def _consume_detached_exception(task: asyncio.Task[ChatDocument]) -> None:
        if detached and not task.cancelled():
            exc = task.exception()
            if exc is not None:
                logger.warning("Detached generation for %s failed: %s", chat_id, exc)

    generation.add_done_callback(_consume_detached_exception)
    try:
        chat = await asyncio.shield(generation)
    except asyncio.CancelledError:
        if not (generation.done() and generation.cancelled()):
            # Client disconnected; the shielded task keeps running.
            detached = True
            raise
        # Cancelled via /cancel: the user message is persisted, no reply.
        if _wants_json(request):
            return JSONResponse(
                {"ok": False, "cancelled": True, "user_persisted": True},
                status_code=499,
            )
        return _redirect(request, f"/chat/{chat_id}/?error={html.escape('Generation cancelled.')}")
    except service.ChatNotFoundError:
        return PlainTextResponse("Not found", status_code=status.HTTP_404_NOT_FOUND)
    except service.RateLimitError as exc:
        return _send_error_response(request, chat_id, exc, status_code=429, user_persisted=False)
    except service.InFlightError as exc:
        return _send_error_response(request, chat_id, exc, status_code=409, user_persisted=False)
    except service.ModelUnavailableError as exc:
        # The user message was appended before the model call failed.
        return _send_error_response(request, chat_id, exc, status_code=502, user_persisted=True)
    except service.ChatServiceError as exc:
        return _send_error_response(request, chat_id, exc, status_code=400, user_persisted=False)
    if _wants_json(request):
        assistant = chat.messages[-1]
        return JSONResponse(
            {
                "ok": True,
                "assistant": {
                    "content_html": render_assistant_markdown(assistant.content),
                    "model": assistant.model,
                },
            }
        )
    return _redirect(request, f"/chat/{chat_id}/")


@ai_router.post("/chat/{chat_id}/cancel")
async def cancel_generation_route(request: Request, chat_id: str):
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    # Only the owner may cancel this chat's generation.
    if await store.get_owned_chat(chat_id, _current_user(request).username) is None:
        return PlainTextResponse("Not found", status_code=status.HTTP_404_NOT_FOUND)
    cancelled = service.cancel_generation(chat_id)
    if _wants_json(request):
        return JSONResponse({"ok": True, "cancelled": cancelled})
    return _redirect(request, f"/chat/{chat_id}/")


@ai_router.post("/chat/{chat_id}/rename")
async def rename_chat_route(request: Request, chat_id: str):
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    # Manual parse, as in send_message_route: missing field -> no rename.
    form = await request.form()
    raw_title = form.get("title")
    title = raw_title if isinstance(raw_title, str) else ""
    cleaned = " ".join(title.split())[:80]
    if cleaned:
        await store.update_chat(chat_id, _current_user(request).username, {"title": cleaned})
    return _redirect(request, f"/chat/{chat_id}/")


@ai_router.post("/chat/{chat_id}/delete")
async def delete_chat_route(request: Request, chat_id: str):
    # Soft delete: the chat goes to the bin for 30 days (see /bin/).
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    await store.trash_chat(chat_id, _current_user(request).username)
    return _redirect(request, "/")


@ai_router.get("/bin/")
async def view_bin(request: Request):
    if guard := require_ai_user(request):
        return guard
    deleted = await store.list_deleted_chats_for_user(_current_user(request).username)
    return _base(
        request,
        "ai/bin.html",
        {
            "bin_chats": [
                {"chat": chat, "days_remaining": store.days_until_auto_purge(chat.deleted_at)} for chat in deleted
            ],
            "ai_css_version": AI_CSS_VERSION,
            "ai_js_version": AI_JS_VERSION,
            **await _sidebar_context(request),
        },
    )


@ai_router.post("/bin/{chat_id}/restore")
async def restore_chat_route(request: Request, chat_id: str):
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    await store.restore_chat(chat_id, _current_user(request).username)
    return _redirect(request, "/bin/")


@ai_router.post("/bin/{chat_id}/delete")
async def delete_chat_permanently_route(request: Request, chat_id: str):
    # Permanent delete: store.delete_chat only matches binned chats.
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    await store.delete_chat(chat_id, _current_user(request).username)
    return _redirect(request, "/bin/")


@ai_router.get("/profile/")
async def view_profile(request: Request):
    if guard := require_ai_user(request):
        return guard
    profile = await store.get_profile(_current_user(request).username)
    # Rendered through the same sanitised Markdown pipeline as assistant
    # messages, so the structured (headed, bulleted) profile stays
    # readable; legacy plain-text profiles render as plain paragraphs.
    profile_html = (
        render_assistant_markdown(profile.profile_text)
        if profile and profile.profile_text
        else ""
    )
    return _base(
        request,
        "ai/profile.html",
        {
            "profile": profile,
            "profile_html": profile_html,
            "ai_css_version": AI_CSS_VERSION,
            "ai_js_version": AI_JS_VERSION,
            **await _sidebar_context(request),
        },
    )


@ai_router.post("/profile/clear")
async def clear_profile_route(request: Request):
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    # Resetting the high-water marks means the next profile rebuild
    # re-reads every chat's summary instead of treating them as seen.
    await store.upsert_profile(
        _current_user(request).username, profile_text="", chat_message_counts={}
    )
    return _redirect(request, "/profile/")


@ai_router.get("/manifest.webmanifest")
async def ai_manifest(request: Request):
    # PWA endpoints are web-app only (football pattern): 404 off-host.
    if not _is_web_app_request(request):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    path = Path(__file__).resolve().parents[1] / "static" / "manifests" / "ai" / "ai.webmanifest"
    return FileResponse(
        path, media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=86400"}
    )


@ai_router.get("/sw.js")
async def ai_service_worker(request: Request):
    # PWA endpoints are web-app only (football pattern): 404 off-host.
    if not _is_web_app_request(request):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND)
    path = Path(__file__).resolve().parents[1] / "static" / "ai" / "sw.js"
    return FileResponse(path, media_type="application/javascript", headers={"Cache-Control": "no-cache"})

