"""Public browser-local counter page. No login and no server-side value."""

from __future__ import annotations

import logging

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from fastapi.templating import Jinja2Templates


TEMPLATES = Jinja2Templates("/app/templates")

counter_router = APIRouter(prefix="/counter")


@counter_router.get("/", response_class=HTMLResponse, response_model=None)
@counter_router.get("", response_class=HTMLResponse, response_model=None)
async def counter_page(request: Request) -> HTMLResponse:
    logging.info("Counter page requested")
    return TEMPLATES.TemplateResponse(
        request,
        "counter/counter.html",
        {"request": request},
    )
