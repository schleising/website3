"""Games index and the Super Sprint top-down racing game.

Open to everyone, signed in or not (no per-user flag). A logged-in
user's username is passed through for the player car name; anonymous
visitors get an empty name and the game falls back to "You".
The sprint game itself is entirely client-side (canvas + keyboard);
these routes only serve the pages.
"""

from __future__ import annotations

import logging

from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates

from fastapi import APIRouter, Request

TEMPLATES = Jinja2Templates("/app/templates")

games_router = APIRouter(prefix="/games")

# "race": the user drives one car against three computer racers.
# "demo": all four cars are computer controlled.
VALID_MODES = ("race", "demo")


@games_router.get("/", response_class=HTMLResponse, response_model=None)
@games_router.get("", response_class=HTMLResponse, response_model=None)
async def games_index(request: Request) -> HTMLResponse:
    logging.info("Games index requested")
    return TEMPLATES.TemplateResponse(
        request,
        "games/index.html",
        {"request": request},
    )


@games_router.get("/sprint/", response_class=HTMLResponse, response_model=None)
@games_router.get("/sprint", response_class=HTMLResponse, response_model=None)
async def super_sprint(request: Request) -> HTMLResponse:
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
