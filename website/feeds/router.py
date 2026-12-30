from __future__ import annotations

import os
from pathlib import Path
from typing import Any, Literal
from urllib.parse import quote

from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from fastapi.templating import Jinja2Templates

from fastapi import (
    APIRouter,
    Depends,
    File,
    Form,
    HTTPException,
    Request,
    UploadFile,
    status,
)

from ..account.csrf import validate_csrf
from .feed_db import (
    create_or_update_subscription,
    delete_subscription,
    export_opml,
    get_article_list,
    get_article_read_statuses,
    get_categories_with_counts,
    get_feed_admin_context,
    get_feed_reader_context,
    get_feed_settings_context,
    get_feed_stats,
    get_feed_stats_context,
    get_reader_live_sync,
    get_sidebar_feed_groups_for_reader,
    get_sidebar_meta_for_reader,
    get_subscription_source_metadata,
    import_opml,
    list_feed_admin_rows,
    mark_article_opened,
    mark_article_read,
    mark_article_saved,
    mark_article_unread,
    mark_article_unsaved,
    normalize_color_hex,
    normalize_feed_url,
    reorder_category_sort_order,
    set_category_color,
    set_category_muted,
    set_feed_updates_disabled,
    update_subscription_details,
    validate_feed_url,
)
from .models import (
    FeedAdminFeedListResponse,
    FeedAdminFeedRow,
    FeedAdminUpdatesDisabledRequest,
    FeedAdminUpdatesDisabledResponse,
    FeedArticleListResponse,
    FeedArticleStatusRequest,
    FeedArticleStatusResponse,
    FeedCategoryColorUpdateRequest,
    FeedCategoryListResponse,
    FeedCategoryOperationResponse,
    FeedCategoryReorderRequest,
    FeedOpmlImportOptions,
    FeedOpmlImportResult,
    FeedReaderSyncRequest,
    FeedReaderSyncResponse,
    FeedSidebarMetaResponse,
    FeedStatsResponse,
    FeedSubscriptionCreateRequest,
    FeedSubscriptionCreateResponse,
    FeedSubscriptionDeleteResponse,
    FeedSubscriptionUpdateRequest,
    FeedSubscriptionUpdateResponse,
)

TEMPLATES = Jinja2Templates("/app/templates")

feeds_router = APIRouter(prefix="/feeds")

WEBSITE_ROOT = Path(__file__).resolve().parents[1]
FEEDS_MANIFEST_PATH = WEBSITE_ROOT / "static" / "manifests" / "feeds" / "feeds.webmanifest"
FEEDS_SERVICE_WORKER_PATH = WEBSITE_ROOT / "static" / "feeds" / "sw.js"

try:
    _opml_import_max_bytes = int(os.getenv("FEEDS_OPML_IMPORT_MAX_BYTES", "1048576"))
except ValueError:
    _opml_import_max_bytes = 1048576

OPML_IMPORT_MAX_BYTES = max(1024, _opml_import_max_bytes)


def _request_username(request: Request) -> str | None:
    """Extract authenticated username from request state."""

    user = getattr(request.state, "user", None)
    if user is None:
        return None

    username = getattr(user, "username", None)
    if not isinstance(username, str) or username.strip() == "":
        return None

    return username


def _request_host(request: Request) -> str:
    """Extract lowercase request host without port."""

    raw_host = request.headers.get("x-forwarded-host") or request.headers.get("host") or ""
    host = raw_host.split(",")[0].strip().lower()
    return host.split(":")[0]


def _is_web_app_request(request: Request) -> bool:
    """Return True when request should render feeds in standalone web app mode."""

    web_app_header = request.headers.get("x-is-web-app", "").strip().lower()
    if web_app_header in {"1", "true", "yes", "on"}:
        return True

    return _request_host(request) == "feeds.schleising.net"


def _request_path_with_query(request: Request) -> str:
    """Return request path with query string preserved."""

    path = request.url.path if request.url.path != "" else "/"
    query = request.url.query
    if query == "":
        return path
    return f"{path}?{query}"


def _public_web_app_path(request: Request) -> str:
    """Return external feeds-subdomain path from internal proxied /feeds path."""

    internal_path = _request_path_with_query(request)
    if internal_path == "/feeds":
        return "/"
    if internal_path.startswith("/feeds/"):
        return internal_path[len("/feeds") :]
    return internal_path


def _feeds_template_context(
    request: Request,
    title: str,
    context: dict[str, object],
) -> dict[str, object]:
    """Build shared template context for feeds pages."""

    is_web_app = _is_web_app_request(request)
    feeds_base_path = "" if is_web_app else "/feeds"
    feeds_root_path = "/" if is_web_app else "/feeds/"

    return {
        "request": request,
        "title": title,
        "is_web_app": is_web_app,
        "render_left_sidebar": not is_web_app,
        "feeds_base_path": feeds_base_path,
        "feeds_root_path": feeds_root_path,
        **context,
    }


def _login_redirect_response(request: Request) -> RedirectResponse:
    """Build a login redirect response with return path."""

    if _is_web_app_request(request):
        scheme = request.headers.get("x-forwarded-proto") or request.url.scheme
        host = _request_host(request) or (request.url.hostname or "feeds.schleising.net")
        next_target = f"{scheme}://{host}{_public_web_app_path(request)}"
        login_url = f"https://www.schleising.net/account/login/?next={quote(next_target, safe=':/?=&%#')}"
    else:
        next_target = _request_path_with_query(request)
        login_url = f"/account/login/?next={quote(next_target, safe='/?=&')}"

    return RedirectResponse(
        login_url,
        status_code=status.HTTP_303_SEE_OTHER,
    )


def _require_logged_in_user(request: Request) -> str:
    """Return username for authenticated user or raise HTTP 401."""

    username = _request_username(request)
    if username is None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Login is required to access feeds.",
        )

    return username


def _request_can_use_tools(request: Request) -> bool:
    """Return True when the authenticated user can access admin tools."""

    user = getattr(request.state, "user", None)
    if user is None:
        return False

    return bool(getattr(user, "can_use_tools", False))


@feeds_router.get("/", response_class=HTMLResponse)
async def feed_reader_page(
    request: Request,
    category: str = "all",
    status_filter: Literal["unread", "read", "all"] = "unread",
    feed_id: str | None = None,
):
    """Render the main feed reader page."""

    username = _request_username(request)
    if username is None:
        return _login_redirect_response(request)

    context = await get_feed_reader_context(
        username,
        category,
        status_filter,
        feed_filter=feed_id,
    )
    template_context = _feeds_template_context(request, "Feeds", context)

    return TEMPLATES.TemplateResponse(
        request,
        "feeds/reader.html",
        template_context,
    )


@feeds_router.get("/search", response_class=HTMLResponse)
@feeds_router.get("/search/", response_class=HTMLResponse)
async def feed_search_page(
    request: Request,
    search: str = "",
    status_filter: Literal["unread", "read", "all"] = "all",
    feed_id: str | None = None,
):
    """Render the dedicated search page using reader-style cards."""

    username = _request_username(request)
    if username is None:
        return _login_redirect_response(request)

    context = await get_feed_reader_context(
        username,
        "all",
        status_filter,
        feed_filter=feed_id,
        search_query=search,
        require_search_query=True,
    )
    context["reader_page_mode"] = "search"
    template_context = _feeds_template_context(request, "Feed Search", context)

    return TEMPLATES.TemplateResponse(
        request,
        "feeds/reader.html",
        template_context,
    )


@feeds_router.get("/settings", response_class=HTMLResponse)
@feeds_router.get("/settings/", response_class=HTMLResponse)
async def feed_settings_page(request: Request):
    """Render the feed settings page."""

    username = _request_username(request)
    if username is None:
        return _login_redirect_response(request)

    context = await get_feed_settings_context(username)
    template_context = _feeds_template_context(request, "Feed Settings", context)

    return TEMPLATES.TemplateResponse(
        request,
        "feeds/settings.html",
        template_context,
    )


@feeds_router.get("/stats", response_class=HTMLResponse)
@feeds_router.get("/stats/", response_class=HTMLResponse)
async def feed_stats_page(request: Request):
    """Render the feed stats page."""

    username = _request_username(request)
    if username is None:
        return _login_redirect_response(request)

    context = await get_feed_stats_context(username)
    template_context = _feeds_template_context(request, "Feed Stats", context)

    return TEMPLATES.TemplateResponse(
        request,
        "feeds/stats.html",
        template_context,
    )


@feeds_router.get("/admin", response_class=HTMLResponse)
@feeds_router.get("/admin/", response_class=HTMLResponse)
async def feed_admin_page(request: Request):
    """Render the feeds admin page for users with tools permission."""

    username = _request_username(request)
    if username is None:
        return _login_redirect_response(request)

    if not _request_can_use_tools(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Feeds admin is only available to tool-enabled users.",
        )

    context = await get_feed_admin_context(username)
    template_context = _feeds_template_context(request, "Feed Admin", context)

    return TEMPLATES.TemplateResponse(
        request,
        "feeds/admin.html",
        template_context,
    )


@feeds_router.get("/manifest.webmanifest", response_class=Response)
@feeds_router.get("/manifest.webmanifest/", response_class=Response)
async def feed_manifest(request: Request) -> Response:
    """Return feeds web app manifest for the dedicated web app host."""

    if not _is_web_app_request(request):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    return FileResponse(
        FEEDS_MANIFEST_PATH,
        media_type="application/manifest+json",
    )


@feeds_router.get("/sw.js", response_class=Response)
@feeds_router.get("/sw.js/", response_class=Response)
async def feed_service_worker(request: Request) -> Response:
    """Return feeds service worker script for the dedicated web app host."""

    if not _is_web_app_request(request):
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")

    return FileResponse(
        FEEDS_SERVICE_WORKER_PATH,
        media_type="application/javascript",
        headers={"Cache-Control": "no-cache"},
    )


@feeds_router.get(
    "/api/categories",
    response_model=FeedCategoryListResponse,
)
@feeds_router.get(
    "/api/categories/",
    response_model=FeedCategoryListResponse,
)
async def get_categories(request: Request) -> FeedCategoryListResponse:
    """Return sidebar category counts for the authenticated user."""

    username = _require_logged_in_user(request)
    return await get_categories_with_counts(username)


@feeds_router.get(
    "/api/sidebar-feed-groups",
    response_model=dict[str, Any],
)
@feeds_router.get(
    "/api/sidebar-feed-groups/",
    response_model=dict[str, Any],
)
async def get_sidebar_feed_groups(request: Request) -> dict[str, Any]:
    """Return live sidebar feed groups for all category expanders."""

    username = _require_logged_in_user(request)
    return await get_sidebar_feed_groups_for_reader(username)


@feeds_router.get(
    "/api/sidebar",
    response_model=FeedSidebarMetaResponse,
)
@feeds_router.get(
    "/api/sidebar/",
    response_model=FeedSidebarMetaResponse,
)
async def get_sidebar_meta(request: Request) -> FeedSidebarMetaResponse:
    """Return merged sidebar counts and expandable feed groups."""

    username = _require_logged_in_user(request)
    return await get_sidebar_meta_for_reader(username)


@feeds_router.post(
    "/api/reader/sync",
    response_model=FeedReaderSyncResponse,
)
@feeds_router.post(
    "/api/reader/sync/",
    response_model=FeedReaderSyncResponse,
)
async def sync_reader_live_state(
    request: Request,
    payload: FeedReaderSyncRequest,
) -> FeedReaderSyncResponse:
    """Return consolidated reader live-state for polling synchronization."""

    username = _require_logged_in_user(request)
    return await get_reader_live_sync(username, payload)


@feeds_router.get(
    "/api/admin/feeds",
    response_model=FeedAdminFeedListResponse,
)
@feeds_router.get(
    "/api/admin/feeds/",
    response_model=FeedAdminFeedListResponse,
)
async def get_admin_feeds(request: Request) -> FeedAdminFeedListResponse:
    """Return subscribed feed refresh/status rows for admin users."""

    _require_logged_in_user(request)

    if not _request_can_use_tools(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Feeds admin API is only available to tool-enabled users.",
        )

    rows = await list_feed_admin_rows()
    return FeedAdminFeedListResponse(
        feeds=[FeedAdminFeedRow.model_validate(row) for row in rows]
    )


@feeds_router.post(
    "/api/admin/feeds/{feed_id}/updates",
    response_model=FeedAdminUpdatesDisabledResponse,
)
@feeds_router.post(
    "/api/admin/feeds/{feed_id}/updates/",
    response_model=FeedAdminUpdatesDisabledResponse,
)
async def set_admin_feed_updates(
    request: Request,
    feed_id: str,
    payload: FeedAdminUpdatesDisabledRequest,
    _: None = Depends(validate_csrf),
) -> FeedAdminUpdatesDisabledResponse:
    """Enable or disable automatic updates for a subscribed feed source."""

    _require_logged_in_user(request)

    if not _request_can_use_tools(request):
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Feeds admin API is only available to tool-enabled users.",
        )

    updated = await set_feed_updates_disabled(feed_id, payload.updates_disabled)
    if updated is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Feed source not found.",
        )

    return FeedAdminUpdatesDisabledResponse.model_validate(updated)


@feeds_router.get(
    "/api/articles",
    response_model=FeedArticleListResponse,
)
@feeds_router.get(
    "/api/articles/",
    response_model=FeedArticleListResponse,
)
async def get_articles(
    request: Request,
    category: str = "all",
    status_filter: Literal["unread", "read", "all"] = "unread",
    feed_id: str | None = None,
    search: str | None = None,
    offset: int = 0,
    limit: int = 10,
    ids_only: bool = False,
) -> FeedArticleListResponse:
    """Return feed article cards filtered by category and status."""

    username = _require_logged_in_user(request)
    effective_status_filter = status_filter
    if isinstance(search, str) and search.strip() != "" and "status_filter" not in request.query_params:
        effective_status_filter = "all"

    require_search_query = "search" in request.query_params

    return await get_article_list(
        username,
        category,
        effective_status_filter,
        feed_filter=feed_id,
        search_query=search,
        require_search_query=require_search_query,
        offset=max(0, int(offset)),
        limit=max(1, min(100, int(limit))),
        ids_only=ids_only,
    )


@feeds_router.post(
    "/api/articles/statuses",
    response_model=FeedArticleStatusResponse,
)
@feeds_router.post(
    "/api/articles/statuses/",
    response_model=FeedArticleStatusResponse,
)
async def get_article_statuses(
    request: Request,
    payload: FeedArticleStatusRequest,
) -> FeedArticleStatusResponse:
    """Return read/save-state for explicit article IDs visible to the authenticated user."""

    username = _require_logged_in_user(request)
    statuses = await get_article_read_statuses(username, payload.article_ids)
    return FeedArticleStatusResponse(statuses=statuses)


@feeds_router.get(
    "/api/stats",
    response_model=FeedStatsResponse,
)
@feeds_router.get(
    "/api/stats/",
    response_model=FeedStatsResponse,
)
async def get_feed_stats_api(
    request: Request,
    window_days: int = 30,
) -> FeedStatsResponse:
    """Return feed-reader stats for the authenticated user."""

    username = _require_logged_in_user(request)
    return await get_feed_stats(username, window_days=max(7, min(120, int(window_days))))


@feeds_router.post(
    "/api/subscriptions",
    response_model=FeedSubscriptionCreateResponse,
)
@feeds_router.post(
    "/api/subscriptions/",
    response_model=FeedSubscriptionCreateResponse,
)
async def create_subscription(
    request: Request,
    payload: FeedSubscriptionCreateRequest,
    _: None = Depends(validate_csrf),
) -> FeedSubscriptionCreateResponse:
    """Create a feed subscription for the authenticated user."""

    username = _require_logged_in_user(request)

    if payload.category_name.strip() == "":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Category name is required.",
        )

    try:
        normalized_url, source_title = await validate_feed_url(payload.feed_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    subscription_doc, created_subscription = await create_or_update_subscription(
        user_id=username,
        normalized_url=normalized_url,
        source_title=source_title,
        category_name=payload.category_name,
        duplicate_policy="skip",
    )

    return FeedSubscriptionCreateResponse(
        subscription_id=str(subscription_doc["_id"]),
        feed_id=str(subscription_doc["feed_id"]),
        category_id=str(subscription_doc["category_id"]),
        normalized_url=normalized_url,
        source_title=source_title,
        created_subscription=created_subscription,
    )


@feeds_router.post(
    "/api/subscriptions/{subscription_id}",
    response_model=FeedSubscriptionUpdateResponse,
)
@feeds_router.post(
    "/api/subscriptions/{subscription_id}/",
    response_model=FeedSubscriptionUpdateResponse,
)
async def update_subscription(
    request: Request,
    subscription_id: str,
    payload: FeedSubscriptionUpdateRequest,
    _: None = Depends(validate_csrf),
) -> FeedSubscriptionUpdateResponse:
    """Update subscription URL and category for the authenticated user."""

    username = _require_logged_in_user(request)

    if payload.category_id.strip() == "":
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Category is required.",
        )

    try:
        requested_normalized_url = normalize_feed_url(payload.feed_url)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    existing_source = await get_subscription_source_metadata(username, subscription_id)
    refresh_source = True
    if (
        existing_source is not None
        and existing_source["normalized_url"] == requested_normalized_url
    ):
        # Truncate/category toggles should not re-fetch an unchanged feed URL.
        normalized_url = requested_normalized_url
        source_title = str(existing_source["source_title"])
        refresh_source = False
    else:
        try:
            normalized_url, source_title = await validate_feed_url(payload.feed_url)
        except ValueError as exc:
            raise HTTPException(
                status_code=status.HTTP_400_BAD_REQUEST,
                detail=str(exc),
            ) from exc

    updated_doc = await update_subscription_details(
        user_id=username,
        subscription_id=subscription_id,
        normalized_url=normalized_url,
        source_title=source_title,
        category_id=payload.category_id,
        truncate_on_display=payload.truncate_on_display,
        refresh_source=refresh_source,
    )

    if updated_doc is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription or category not found.",
        )

    return FeedSubscriptionUpdateResponse(
        subscription_id=str(updated_doc["_id"]),
        feed_id=str(updated_doc["feed_id"]),
        category_id=str(updated_doc["category_id"]),
        normalized_url=normalized_url,
        source_title=source_title,
        truncate_on_display=bool(updated_doc.get("truncate_on_display")),
    )


@feeds_router.delete(
    "/api/subscriptions/{subscription_id}",
    response_model=FeedSubscriptionDeleteResponse,
)
@feeds_router.delete(
    "/api/subscriptions/{subscription_id}/",
    response_model=FeedSubscriptionDeleteResponse,
)
async def delete_subscription_route(
    request: Request,
    subscription_id: str,
    _: None = Depends(validate_csrf),
) -> FeedSubscriptionDeleteResponse:
    """Delete a subscription for the authenticated user."""

    username = _require_logged_in_user(request)
    deleted = await delete_subscription(username, subscription_id)

    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Subscription not found.",
        )

    return FeedSubscriptionDeleteResponse(subscription_id=subscription_id, deleted=True)


@feeds_router.post("/api/articles/{article_id}/read")
@feeds_router.post("/api/articles/{article_id}/read/")
async def mark_article_as_read(
    request: Request,
    article_id: str,
    _: None = Depends(validate_csrf),
) -> dict[str, str | bool]:
    """Mark an article as read for the authenticated user."""

    username = _require_logged_in_user(request)
    success = await mark_article_read(username, article_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid article ID.",
        )

    return {"article_id": article_id, "is_read": True}


@feeds_router.post("/api/articles/{article_id}/open")
@feeds_router.post("/api/articles/{article_id}/open/")
async def mark_article_as_opened(
    request: Request,
    article_id: str,
    _: None = Depends(validate_csrf),
) -> dict[str, str | bool]:
    """Mark an article as explicitly opened for the authenticated user."""

    username = _require_logged_in_user(request)
    success = await mark_article_opened(username, article_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid article ID.",
        )

    return {"article_id": article_id, "is_opened": True}


@feeds_router.post("/api/articles/{article_id}/unread")
@feeds_router.post("/api/articles/{article_id}/unread/")
async def mark_article_as_unread(
    request: Request,
    article_id: str,
    _: None = Depends(validate_csrf),
) -> dict[str, str | bool]:
    """Mark an article as unread for the authenticated user."""

    username = _require_logged_in_user(request)
    success = await mark_article_unread(username, article_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid article ID.",
        )

    return {"article_id": article_id, "is_read": False}


@feeds_router.post("/api/articles/{article_id}/save")
@feeds_router.post("/api/articles/{article_id}/save/")
async def mark_article_as_saved(
    request: Request,
    article_id: str,
    _: None = Depends(validate_csrf),
) -> dict[str, str | bool]:
    """Mark an article as saved for the authenticated user."""

    username = _require_logged_in_user(request)
    success = await mark_article_saved(username, article_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid article ID.",
        )

    return {"article_id": article_id, "is_saved": True}


@feeds_router.post("/api/articles/{article_id}/unsave")
@feeds_router.post("/api/articles/{article_id}/unsave/")
async def mark_article_as_unsaved(
    request: Request,
    article_id: str,
    _: None = Depends(validate_csrf),
) -> dict[str, str | bool]:
    """Mark an article as unsaved for the authenticated user."""

    username = _require_logged_in_user(request)
    success = await mark_article_unsaved(username, article_id)

    if not success:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Invalid article ID.",
        )

    return {"article_id": article_id, "is_saved": False}


@feeds_router.post(
    "/api/categories/{category_id}/mute",
    response_model=FeedCategoryOperationResponse,
)
@feeds_router.post(
    "/api/categories/{category_id}/mute/",
    response_model=FeedCategoryOperationResponse,
)
async def mute_category(
    request: Request,
    category_id: str,
    _: None = Depends(validate_csrf),
) -> FeedCategoryOperationResponse:
    """Mute a category for the authenticated user."""

    username = _require_logged_in_user(request)
    updated = await set_category_muted(username, category_id, True)

    if updated is None or updated.id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found.",
        )

    return FeedCategoryOperationResponse(
        category_id=str(updated.id),
        muted=updated.muted,
        color_hex=updated.color_hex,
    )


@feeds_router.post(
    "/api/categories/{category_id}/unmute",
    response_model=FeedCategoryOperationResponse,
)
@feeds_router.post(
    "/api/categories/{category_id}/unmute/",
    response_model=FeedCategoryOperationResponse,
)
async def unmute_category(
    request: Request,
    category_id: str,
    _: None = Depends(validate_csrf),
) -> FeedCategoryOperationResponse:
    """Unmute a category for the authenticated user."""

    username = _require_logged_in_user(request)
    updated = await set_category_muted(username, category_id, False)

    if updated is None or updated.id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found.",
        )

    return FeedCategoryOperationResponse(
        category_id=str(updated.id),
        muted=updated.muted,
        color_hex=updated.color_hex,
    )


@feeds_router.post(
    "/api/categories/{category_id}/color",
    response_model=FeedCategoryOperationResponse,
)
@feeds_router.post(
    "/api/categories/{category_id}/color/",
    response_model=FeedCategoryOperationResponse,
)
async def update_category_color(
    request: Request,
    category_id: str,
    payload: FeedCategoryColorUpdateRequest,
    _: None = Depends(validate_csrf),
) -> FeedCategoryOperationResponse:
    """Update category color for the authenticated user."""

    username = _require_logged_in_user(request)

    try:
        normalize_color_hex(payload.color_hex)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc

    updated = await set_category_color(username, category_id, payload.color_hex)
    if updated is None or updated.id is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Category not found.",
        )

    return FeedCategoryOperationResponse(
        category_id=str(updated.id),
        muted=updated.muted,
        color_hex=updated.color_hex,
    )


@feeds_router.post(
    "/api/categories/reorder",
    response_model=FeedCategoryListResponse,
)
@feeds_router.post(
    "/api/categories/reorder/",
    response_model=FeedCategoryListResponse,
)
async def reorder_categories(
    request: Request,
    payload: FeedCategoryReorderRequest,
    _: None = Depends(validate_csrf),
) -> FeedCategoryListResponse:
    """Persist category ordering for the authenticated user."""

    username = _require_logged_in_user(request)
    await reorder_category_sort_order(username, payload.category_ids)
    return await get_categories_with_counts(username)


@feeds_router.post(
    "/api/opml/import",
    response_model=FeedOpmlImportResult,
)
@feeds_router.post(
    "/api/opml/import/",
    response_model=FeedOpmlImportResult,
)
async def import_opml_data(
    request: Request,
    opml_file: UploadFile = File(...),
    duplicate_policy: Literal["skip", "refresh"] = Form("skip"),
    default_category_name: str = Form("Imported"),
    _: None = Depends(validate_csrf),
) -> FeedOpmlImportResult:
    """Import OPML subscriptions for the authenticated user."""

    username = _require_logged_in_user(request)

    file_bytes = await opml_file.read(OPML_IMPORT_MAX_BYTES + 1)
    if len(file_bytes) == 0:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Uploaded OPML file is empty.",
        )

    if len(file_bytes) > OPML_IMPORT_MAX_BYTES:
        max_size_kib = OPML_IMPORT_MAX_BYTES // 1024
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Uploaded OPML file exceeds the {max_size_kib} KiB size limit.",
        )

    options = FeedOpmlImportOptions(
        duplicate_policy=duplicate_policy,
        default_category_name=default_category_name,
    )

    try:
        return await import_opml(username, file_bytes, options)
    except ValueError as exc:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=str(exc),
        ) from exc


@feeds_router.get("/api/opml/export")
@feeds_router.get("/api/opml/export/")
async def export_opml_data(request: Request) -> Response:
    """Export OPML subscriptions for the authenticated user."""

    username = _require_logged_in_user(request)
    opml_xml = await export_opml(username)

    return Response(
        content=opml_xml,
        media_type="application/xml",
        headers={
            "Content-Disposition": "attachment; filename=feeds-export.opml",
        },
    )
