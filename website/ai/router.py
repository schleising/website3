from __future__ import annotations

import html
import logging
from pathlib import Path
from urllib.parse import quote

from fastapi import APIRouter, Request, status
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates
from starlette.responses import PlainTextResponse

from ..account.csrf import ensure_csrf_token, validate_csrf
from ..account.nginx_auth import user_can_use_ai
from ..account.user_model import User
from . import service, store
from .models import ChatDocument
from .render import render_assistant_markdown

logger = logging.getLogger(__name__)

TEMPLATES = Jinja2Templates("/app/templates")
ai_router = APIRouter(prefix="/ai")
AI_BASE_PATH = "/ai"
CHAT_ORIGIN = "https://chat.schleising.net"
CHAT_WEB_APP_HOST = "chat.schleising.net"
AI_CSS_VERSION = "v1.0.0"
AI_JS_VERSION = "v1.0.1"

# PWA endpoints are only served on the chat subdomain (football pattern):
# 404 everywhere else, including the embedded /ai/ paths on www.
_PWA_ONLY_PATHS = {"/ai/manifest.webmanifest", "/ai/sw.js"}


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
    """Public (prefix-stripped) path plus query string, for web-app URLs."""
    path = _to_public_ai_path(request.url.path)
    query = request.url.query
    return f"{path}?{query}" if query else path


def _ai_base_path(request: Request) -> str:
    return "" if _is_web_app_request(request) else AI_BASE_PATH


def _ai_mode_context(request: Request) -> dict[str, str | bool]:
    is_web_app = _is_web_app_request(request)
    return {
        "is_web_app": is_web_app,
        "render_left_sidebar": not is_web_app,
        "render_right_sidebar": not is_web_app,
        "ai_base_path": "" if is_web_app else AI_BASE_PATH,
        "ai_root_path": "/" if is_web_app else f"{AI_BASE_PATH}/",
    }


def require_web_app(request: Request) -> Response | None:
    """Bounce non-web-app requests to the chat subdomain (GET) or 404.

    The redirect drops the internal /ai prefix, mirroring football:
    www /ai/chat/<id>/ -> https://chat.schleising.net/chat/<id>/.
    """
    if _is_web_app_request(request):
        return None
    if request.url.path in _PWA_ONLY_PATHS:
        return PlainTextResponse("Not found", status_code=status.HTTP_404_NOT_FOUND)
    if request.method.upper() in {"GET", "HEAD"}:
        return RedirectResponse(f"{CHAT_ORIGIN}{_public_path_with_query(request)}", status_code=status.HTTP_302_FOUND)
    return PlainTextResponse("Not found", status_code=status.HTTP_404_NOT_FOUND)


def require_ai_user(request: Request) -> Response | None:
    user = getattr(request.state, "user", None)
    if not isinstance(user, User) or not user_can_use_ai(user):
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
    return getattr(request.state, "user")


def _base(request: Request, template: str, context: dict, status_code: int = 200) -> HTMLResponse:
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


def _prepared_messages(chat: ChatDocument) -> list[dict]:
    prepared = []
    for message in chat.messages:
        if message.role == "assistant":
            prepared.append({"role": "assistant", "content": render_assistant_markdown(message.content), "model": message.model, "created_at": message.created_at})
        elif message.role == "user":
            prepared.append({"role": "user", "content": html.escape(message.content), "model": "", "created_at": message.created_at})
    return prepared


def _chat_context(chat: ChatDocument, *, error: str | None = None) -> dict:
    return {
        "chat": chat,
        "messages": _prepared_messages(chat),
        "error": error or "",
        "ai_css_version": AI_CSS_VERSION,
        "ai_js_version": AI_JS_VERSION,
    }


@ai_router.get("/")
@ai_router.get("")
async def ai_home(request: Request):
    if guard := require_web_app(request):
        return guard
    if guard := require_ai_user(request):
        return guard
    chats = await store.list_chats_for_user(_current_user(request).username)
    return _base(request, "ai/chat-list.html", {"chats": chats, "ai_css_version": AI_CSS_VERSION, "ai_js_version": AI_JS_VERSION})


@ai_router.post("/chats")
async def create_chat_route(request: Request):
    if guard := require_web_app(request):
        return guard
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    chat = await store.create_chat(_current_user(request).username)
    return _redirect(request, f"/chat/{chat.chat_id}/")


@ai_router.get("/chat/{chat_id}/")
async def view_chat(request: Request, chat_id: str):
    if guard := require_web_app(request):
        return guard
    if guard := require_ai_user(request):
        return guard
    chat = await store.get_owned_chat(chat_id, _current_user(request).username)
    if chat is None:
        return PlainTextResponse("Not found", status_code=status.HTTP_404_NOT_FOUND)
    error = request.query_params.get("error", "")
    return _base(request, "ai/chat.html", _chat_context(chat, error=error))


@ai_router.post("/chat/{chat_id}/send")
async def send_message_route(request: Request, chat_id: str):
    if guard := require_web_app(request):
        return guard
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    # Parse manually instead of Form(...): a missing/empty body then reaches
    # service.send_message as "" and bounces back with ?error= rather than
    # surfacing a raw 422 validation page.
    form = await request.form()
    raw_content = form.get("content")
    content = raw_content if isinstance(raw_content, str) else ""
    try:
        await service.send_message(_current_user(request).username, chat_id, content)
    except service.ChatNotFoundError:
        return PlainTextResponse("Not found", status_code=status.HTTP_404_NOT_FOUND)
    except service.RateLimitError as exc:
        return _redirect(request, f"/chat/{chat_id}/?error={html.escape(str(exc))}")
    except service.InFlightError as exc:
        return _redirect(request, f"/chat/{chat_id}/?error={html.escape(str(exc))}")
    except service.ModelUnavailableError as exc:
        return _redirect(request, f"/chat/{chat_id}/?error={html.escape(str(exc))}")
    except service.ChatServiceError as exc:
        return _redirect(request, f"/chat/{chat_id}/?error={html.escape(str(exc))}")
    return _redirect(request, f"/chat/{chat_id}/")


@ai_router.post("/chat/{chat_id}/rename")
async def rename_chat_route(request: Request, chat_id: str):
    if guard := require_web_app(request):
        return guard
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
    if guard := require_web_app(request):
        return guard
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    await store.delete_chat(chat_id, _current_user(request).username)
    return _redirect(request, "/")


@ai_router.get("/profile/")
async def view_profile(request: Request):
    if guard := require_web_app(request):
        return guard
    if guard := require_ai_user(request):
        return guard
    profile = await store.get_profile(_current_user(request).username)
    return _base(request, "ai/profile.html", {"profile": profile, "ai_css_version": AI_CSS_VERSION, "ai_js_version": AI_JS_VERSION})


@ai_router.post("/profile/clear")
async def clear_profile_route(request: Request):
    if guard := require_web_app(request):
        return guard
    if guard := require_ai_user(request):
        return guard
    await validate_csrf(request)
    await store.upsert_profile(_current_user(request).username, profile_text="", message_count_seen=0)
    return _redirect(request, "/profile/")


@ai_router.get("/manifest.webmanifest")
async def ai_manifest(request: Request):
    if guard := require_web_app(request):
        return guard
    path = Path(__file__).resolve().parents[1] / "static" / "manifests" / "ai" / "ai.webmanifest"
    return FileResponse(path, media_type="application/manifest+json", headers={"Cache-Control": "public, max-age=86400"})


@ai_router.get("/sw.js")
async def ai_service_worker(request: Request):
    if guard := require_web_app(request):
        return guard
    path = Path(__file__).resolve().parents[1] / "static" / "ai" / "sw.js"
    return FileResponse(path, media_type="application/javascript", headers={"Cache-Control": "no-cache"})

