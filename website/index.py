import logging
import os
from collections.abc import Awaitable, Callable, Mapping
from contextlib import asynccontextmanager
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlencode

from fastapi.exception_handlers import (
    http_exception_handler as fastapi_http_exception_handler,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette.exceptions import HTTPException as StarletteHTTPException
from starlette.responses import Response
from starlette.types import ASGIApp, Receive, Scope, Send

from fastapi import Depends, FastAPI, Request

from .account.access_tokens import ensure_access_token_indexes, session_scope_allowed
from .account.admin import (
    get_current_active_user,
    get_current_user,
    is_user_passkey_enrolled,
)
from .account.csrf import CSRF_COOKIE_NAME, ensure_csrf_token
from .account.router import account_router
from .account.system_push_db import ensure_system_push_subscription_indexes
from .ai import service as ai_service
from .ai.router import ai_router
from .ai.store import ensure_ai_indexes, init_ai_collections
from .aircraft_db.router import aircraft_router
from .blog.router import blog_router
from .counter.router import counter_router
from .cryptics.router import cryptics_router
from .database.database import Database
from .feeds.router import feeds_router
from .football.football_db import (
    ensure_push_subscription_indexes,
    initialise_teams_cache,
)
from .football.router import football_router, wc_versioned_asset_response
from .games.router import games_router
from .markdown.router import markdown_router
from .media.router import media_router
from .toaster.router import toaster_router
from .tools.router import tools_router
from .units.router import units_router
from .utils.client_ip import client_ip_for_request, resolve_client_ip
from .utils.cookie_policy import cookie_domain_for_request
from .utils.nginx_errors import nginx_5xx_page_context

WEBSITE_ROOT = Path(__file__).resolve().parents[1]
TOOLS_SERVICE_WORKER_PATH = WEBSITE_ROOT / "static" / "sw.js"


class RealIPMiddleware:
    """
    ASGI middleware to set request.client.host from X-Real-IP or X-Forwarded-For.
    Works over Unix sockets or TCP proxies.
    """

    def __init__(self, app: ASGIApp, trusted_proxies: list[str] | None = None):
        self.app = app
        # List of trusted proxy IPs/CIDRs allowed to set forwarded IP headers.
        self.trusted_proxies = trusted_proxies or []

    async def __call__(self, scope: Scope, receive: Receive, send: Send):
        if scope["type"] == "http":
            headers = {k.decode().lower(): v.decode() for k, v in scope["headers"]}
            peer_host = ""
            if scope.get("client"):
                peer_host = scope["client"][0]

            client_ip = resolve_client_ip(
                peer_host,
                x_real_ip=headers.get("x-real-ip", ""),
                x_forwarded_for=headers.get("x-forwarded-for", ""),
                trusted_proxies=self.trusted_proxies,
            )
            if client_ip != "unknown":
                scope["client"] = (client_ip, 0)

        await self.app(scope, receive, send)


# Initialise logging
logging.basicConfig(format="Website: %(asctime)s - %(levelname)s - %(message)s", level=logging.INFO)

# Set the base template location
TEMPLATES = Jinja2Templates("/app/templates")


def _ensure_request_state_defaults(request: Request) -> None:
    if not hasattr(request.state, "user"):
        request.state.user = None


def _should_render_html_error(request: Request) -> bool:
    if request.method.upper() not in {"GET", "HEAD"}:
        return False

    if request.headers.get("x-requested-with", "").lower() == "xmlhttprequest":
        return False

    accept = request.headers.get("accept", "")
    return "text/html" in accept or "application/xhtml+xml" in accept


def _error_template_response(
    request: Request,
    template_name: str,
    context: Mapping[str, object],
    status_code: int,
) -> HTMLResponse:
    _ensure_request_state_defaults(request)
    return TEMPLATES.TemplateResponse(
        request,
        template_name,
        {"request": request, **context},
        status_code=status_code,
    )


def _request_path_with_query(request: Request) -> str:
    path = request.url.path if request.url.path != "" else "/"
    query = request.url.query
    if query == "":
        return path
    return f"{path}?{query}"


def _webapp_image(filename: str) -> str:
    return f"/images/webapps/{filename}"


def _webapp(name: str, url: str, icon_svg: str) -> dict[str, str]:
    return {
        "name": name,
        "url": url,
        "icon_svg": icon_svg,
    }


WEBAPPS_PUBLIC: list[dict[str, str]] = [
    _webapp("Astronomy", "https://astronomy.schleising.net", _webapp_image("astronomy.svg")),
    _webapp("Football", "https://football.schleising.net", _webapp_image("football.svg")),
    _webapp("Units", "https://units.schleising.net", _webapp_image("units.svg")),
    _webapp("Cryptics", "https://cryptics.schleising.net", _webapp_image("cryptics.svg")),
]

WEBAPPS_AUTHENTICATED: list[dict[str, str]] = [
    _webapp("Feeds", "https://feeds.schleising.net", _webapp_image("feeds.svg")),
]

WEBAPPS_AI: list[dict[str, str]] = [
    _webapp("AI Chat", "https://chat.schleising.net/", _webapp_image("ai.svg")),
]

WEBAPPS_OVERSEERR: list[dict[str, str]] = [
    _webapp("Overseerr", "https://overseerr.schleising.net", _webapp_image("overseerr.svg")),
]

WEBAPPS_TOOLS_ONLY: list[dict[str, str]] = [
    _webapp("Converter", "https://converter.schleising.net", _webapp_image("converter-20260504.svg")),
    _webapp("Logger", "https://logger.schleising.net", _webapp_image("logger-20260504.svg")),
    _webapp("Monitor", "https://monitor.schleising.net", _webapp_image("monitor-20260504.svg")),
    _webapp("Transcoder", "https://transcoder.schleising.net", _webapp_image("transcoder-20260504.svg")),
    _webapp("Pi-hole", "https://pihole.schleising.net/admin/", _webapp_image("pihole.svg")),
    _webapp("Plex", "https://plex.schleising.net", _webapp_image("plex.svg")),
    _webapp("Portainer", "https://portainer.schleising.net", _webapp_image("portainer.svg")),
    _webapp("Prowlarr", "https://prowlarr.schleising.net", _webapp_image("prowlarr.svg")),
    _webapp("Radarr", "https://radarr.schleising.net", _webapp_image("radarr.svg")),
    _webapp("Sonarr", "https://sonarr.schleising.net", _webapp_image("sonarr.svg")),
    _webapp("Tautulli", "https://tautulli.schleising.net", _webapp_image("tautulli.svg")),
    _webapp("Transmission", "https://transmission.schleising.net", _webapp_image("transmission.svg")),
    _webapp("NAS", "https://nas.schleising.net", _webapp_image("nas.svg")),
    _webapp("Router", "https://router.schleising.net", _webapp_image("router.svg")),
]

# Get an instance of the Database class
MONGODB = Database()

# Set the database in use
MONGODB.set_database("item_database")

# Set the collection in use
COLLECTION = MONGODB.get_collection("item_collection")


# Close the connection when the app shuts down
@asynccontextmanager
async def lifespan(_app: FastAPI):
    await initialise_teams_cache()
    await ensure_push_subscription_indexes()
    await ensure_system_push_subscription_indexes()
    init_ai_collections()
    await ensure_ai_indexes()
    await ensure_access_token_indexes()
    yield
    await ai_service.await_ai_background_tasks()
    logging.debug("Closing DB Connection")
    MONGODB.client.close()
    logging.info("Closed DB Connection")


# Instantiate the application object, ensure every request sets the user into Request.state.user
app = FastAPI(
    dependencies=[
        Depends(get_current_active_user),
    ],
    lifespan=lifespan,
)

# Add the Real IP middleware
trusted_proxy_list = [proxy.strip() for proxy in os.getenv("TRUSTED_PROXY_IPS", "").split(",") if proxy.strip() != ""]
app.add_middleware(RealIPMiddleware, trusted_proxies=trusted_proxy_list)


def _is_passkey_migration_exempt_path(path: str) -> bool:
    exempt_prefixes = (
        "/account/migrate",
        "/account/recover",
        "/account/email/",
        "/account/webauthn/",
        "/account/logout",
        "/account/token",
        "/__nginx_",
    )

    return any(path.startswith(prefix) for prefix in exempt_prefixes)


def _build_migration_redirect_target(path: str, query: str) -> str:
    next_path = path if query == "" else f"{path}?{query}"
    return f"/account/migrate/?{urlencode({'result': 'migration_required', 'next': next_path})}"


class _CookieDomainKwargs(TypedDict, total=False):
    domain: str


@app.middleware("http")
async def csrf_cookie_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
    csrf_token = ensure_csrf_token(request)
    request.state.csrf_token = csrf_token

    response = await call_next(request)

    existing = request.cookies.get(CSRF_COOKIE_NAME)
    if existing != csrf_token:
        cookie_domain = cookie_domain_for_request(request)
        domain_kwargs: _CookieDomainKwargs = {}
        if cookie_domain is not None:
            domain_kwargs["domain"] = cookie_domain
        response.set_cookie(
            CSRF_COOKIE_NAME,
            csrf_token,
            secure=True,
            httponly=False,
            samesite="lax",
            path="/",
            **domain_kwargs,
        )

    return response


@app.middleware("http")
async def football_html_cache_control_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
    response = await call_next(request)

    if not request.url.path.startswith("/football"):
        return response

    content_type = response.headers.get("content-type", "")
    if "text/html" not in content_type:
        return response

    response.headers["Cache-Control"] = "no-cache, must-revalidate"
    response.headers["Pragma"] = "no-cache"
    response.headers["Expires"] = "0"
    return response


@app.middleware("http")
async def feeds_dynamic_cache_control_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
    response = await call_next(request)

    path = request.url.path
    if not path.startswith("/feeds"):
        return response

    content_type = response.headers.get("content-type", "")
    is_html = "text/html" in content_type
    is_api_json = path.startswith("/feeds/api/") and "application/json" in content_type
    if not is_html and not is_api_json:
        return response

    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@app.middleware("http")
async def ai_dynamic_cache_control_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
    response = await call_next(request)

    path = request.url.path
    # Exact-segment match only: /ai, /ai/... but not /aircraft etc.
    if not (path == "/ai" or path.startswith("/ai/")):
        return response
    if path in {"/ai/sw.js", "/ai/manifest.webmanifest"}:
        return response
    if "text/html" not in response.headers.get("content-type", ""):
        return response
    response.headers["Cache-Control"] = "no-store"
    response.headers["Pragma"] = "no-cache"
    return response


@app.middleware("http")
async def passkey_migration_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
    path = request.url.path
    if _is_passkey_migration_exempt_path(path):
        return await call_next(request)

    token = request.cookies.get("token")
    if token:
        current_user = await get_current_user(token)
        if current_user is not None and not is_user_passkey_enrolled(current_user):
            target = _build_migration_redirect_target(path, request.url.query)
            if request.method.upper() in {"GET", "HEAD"}:
                return RedirectResponse(target, status_code=303)

            return JSONResponse(
                {
                    "detail": "passkey migration required",
                    "migration_url": target,
                },
                status_code=428,
            )

    return await call_next(request)


@app.middleware("http")
async def access_log_middleware(request: Request, call_next: Callable[[Request], Awaitable[Response]]):
    response = await call_next(request)
    http_version = str(request.scope.get("http_version", "1.1"))
    user_agent = request.headers.get("user-agent", "").strip() or "-"
    logging.info(
        '%s - "%s %s HTTP/%s" %s "%s"',
        client_ip_for_request(request, trusted_proxies=trusted_proxy_list),
        request.method,
        _request_path_with_query(request),
        http_version,
        response.status_code,
        user_agent,
    )
    return response


# Include the account router
app.include_router(account_router)

# Include the IRCA database router
app.include_router(aircraft_router)

# Include the markdown router
app.include_router(markdown_router)

# Include the blog router
app.include_router(blog_router)

# Include the blog router
app.include_router(football_router)


@app.get("/wc-assets/{asset_path:path}")
async def get_webapp_wc_versioned_asset(asset_path: str) -> FileResponse:
    return wc_versioned_asset_response(asset_path)


# Include the feeds router
app.include_router(feeds_router)

# Include the media router
app.include_router(media_router)

# Include the tools router
app.include_router(tools_router)

# Include the units converter router (public)
app.include_router(units_router)

# Include the cryptics router (public)
app.include_router(cryptics_router)

# Include the counter router (public)
app.include_router(counter_router)

# Games (logged-in only; guarded inside the router)
app.include_router(games_router)

# Unlisted standalone example; not linked from site navigation.
app.include_router(toaster_router)

# AI Chat (chat.schleising.net subdomain only; guarded inside the router)
app.include_router(ai_router)


@app.get("/sw.js", response_class=FileResponse, response_model=None)
@app.get("/sw.js/", response_class=FileResponse, response_model=None)
async def tools_service_worker() -> FileResponse:
    """Serve the shared tools service worker with no-cache so updates install promptly."""
    return FileResponse(
        TOOLS_SERVICE_WORKER_PATH,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@app.exception_handler(RequestValidationError)
async def validation_exception_handler(request: Request, exc: RequestValidationError):
    return _error_template_response(
        request,
        "error.html",
        {"error_str": str(exc)},
        status_code=400,
    )


@app.exception_handler(StarletteHTTPException)
async def http_exception_handler(request: Request, exc: StarletteHTTPException):
    if _should_render_html_error(request):
        if exc.status_code == 403:
            return _error_template_response(
                request,
                "403.html",
                {},
                status_code=403,
            )

        if exc.status_code == 404:
            return _error_template_response(
                request,
                "404.html",
                {},
                status_code=404,
            )

    return await fastapi_http_exception_handler(request, exc)


@app.exception_handler(Exception)
async def unhandled_exception_handler(request: Request, exc: Exception):
    logging.exception("Unhandled application error", exc_info=exc)

    if _should_render_html_error(request):
        return _error_template_response(
            request,
            "500.html",
            {},
            status_code=500,
        )

    return JSONResponse(
        {"detail": "Internal Server Error"},
        status_code=500,
    )


# Gets the homepage
@app.get("/", response_class=HTMLResponse)
async def root(request: Request):
    return TEMPLATES.TemplateResponse(request, "index.html", {"request": request})


@app.get("/webapps", response_class=HTMLResponse)
@app.get("/webapps/", response_class=HTMLResponse)
async def webapps_page(request: Request):
    user = getattr(request.state, "user", None)
    is_logged_in = user is not None
    # Token sessions see only their effective (scope-intersected) rights.
    can_use_tools = session_scope_allowed(request, "tools")
    can_use_overseerr = session_scope_allowed(request, "overseerr")
    can_use_ai = session_scope_allowed(request, "ai")

    return TEMPLATES.TemplateResponse(
        request,
        "webapps.html",
        {
            "request": request,
            "public_webapps": WEBAPPS_PUBLIC,
            "authenticated_webapps": WEBAPPS_AUTHENTICATED,
            "overseerr_webapps": WEBAPPS_OVERSEERR,
            "tools_only_webapps": WEBAPPS_TOOLS_ONLY,
            "ai_webapps": WEBAPPS_AI,
            "is_logged_in": is_logged_in,
            "can_use_tools": can_use_tools,
            "can_use_overseerr": can_use_overseerr,
            "can_use_ai": can_use_ai,
        },
    )


@app.get("/__nginx_404__", response_class=HTMLResponse, include_in_schema=False)
async def nginx_404_page(request: Request):
    original_uri = request.headers.get("x-original-uri") or _request_path_with_query(request)

    return _error_template_response(
        request,
        "404.html",
        {"display_path": original_uri},
        status_code=404,
    )


@app.get("/__nginx_5xx__", response_class=HTMLResponse, include_in_schema=False)
async def nginx_5xx_page(request: Request):
    context = nginx_5xx_page_context(
        raw_status=request.headers.get("x-original-status"),
        raw_host=request.headers.get("x-original-host"),
        raw_uri=request.headers.get("x-original-uri"),
    )

    return _error_template_response(
        request,
        "500.html",
        context,
        status_code=context["error_code"],
    )
