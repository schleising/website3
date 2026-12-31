"""Games index and the Super Sprint top-down racing game.

Every logged-in user has access (no per-user flag): anonymous requests are
redirected to the login page with a ``next`` back to the requested page.
The sprint game itself is entirely client-side (canvas + keyboard); these
routes only serve the pages.
"""

from __future__ import annotations

import logging
from urllib.parse import quote

from fastapi.responses import HTMLResponse, RedirectResponse
from fastapi.templating import Jinja2Templates
from starlette import status

from fastapi import APIRouter, Request

TEMPLATES = Jinja2Templates("/app/templates")

games_router = APIRouter(prefix="/games")

# "race": the user drives one car against three computer racers.
# "demo": all four cars are computer controlled.
VALID_MODES = ("race", "demo")


def _login_redirect(request: Request) -> RedirectResponse:
    next_path = request.url.path
    if request.url.query:
        next_path = f"{next_path}?{request.url.query}"
    location = f"/account/login/?next={quote(next_path, safe='/?=&')}"
    return RedirectResponse(location, status_code=status.HTTP_302_FOUND)


def _require_logged_in(request: Request) -> RedirectResponse | None:
    if getattr(request.state, "user", None) is None:
        return _login_redirect(request)
    return None


@games_router.get("/", response_class=HTMLResponse, response_model=None)
@games_router.get("", response_class=HTMLResponse, response_model=None)
async def games_index(request: Request) -> HTMLResponse | RedirectResponse:
    redirect = _require_logged_in(request)
    if redirect is not None:
        return redirect
    logging.info("Games index requested")
    return TEMPLATES.TemplateResponse(
        request,
        "games/index.html",
        {"request": request},
    )


@games_router.get("/sprint/", response_class=HTMLResponse, response_model=None)
@games_router.get("/sprint", response_class=HTMLResponse, response_model=None)
async def super_sprint(request: Request) -> HTMLResponse | RedirectResponse:
    redirect = _require_logged_in(request)
    if redirect is not None:
        return redirect
    mode = request.query_params.get("mode", "race")
    if mode not in VALID_MODES:
        mode = "race"
    username: str = getattr(getattr(request.state, "user", None), "username", "")
    if not username.strip():
        username = ""
    logging.info("Super Sprint requested (mode=%s)", mode)
    return TEMPLATES.TemplateResponse(
        request,
        "games/sprint.html",
        {"request": request, "game_mode": mode, "username": username.strip()},
    )
