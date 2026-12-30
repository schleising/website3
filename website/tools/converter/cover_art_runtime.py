"""Website3 runtime for media-cover-art (sync client + async display queue).

Uses a dedicated sync pymongo-backed :class:`CoverArtClient` so Motor stays
isolated to the rest of the FastAPI app. Websocket/list paths call
:func:`resolve_art_for_display_many` which returns immediately from cache and
enqueues hydrate/resolve on a background asyncio worker.

Mongo host comes from the same ``db_server.txt`` file used by Feeds/Football
(``website.database.Database``), not ``localhost``.
"""

from __future__ import annotations

import asyncio
import logging
import os
from pathlib import Path
from typing import Any

from media_cover_art import (
    PLACEHOLDER_ART_URL,
    ArtDisplayFields,
    CoverArtClient,
    CoverArtSettings,
    art_url_for_cache_key,
    cache_key_for_path,
)

logger = logging.getLogger("converter.cover_art")

_client: CoverArtClient | None = None
_queue: asyncio.Queue[str] | None = None
_worker_task: asyncio.Task[None] | None = None
_purge_task: asyncio.Task[None] | None = None
_pending_paths: set[str] = set()
_client_lock = asyncio.Lock()
_refresh_inflight: dict[str, asyncio.Task[ArtDisplayFields]] = {}

_PURGE_INTERVAL_SECONDS = 6 * 60 * 60

# Same path as website.database.Database (FastAPI mounts website at /app).
_DB_SERVER_CANDIDATES = (
    Path("/app/database/db_server.txt"),
    Path(__file__).resolve().parents[2] / "database" / "db_server.txt",
)


def _keys_file_candidates() -> list[Path]:
    return [
        Path("/run/secrets/arr-keys.txt"),
        Path("/app/secrets/arr-keys.txt"),
        Path(__file__).resolve().parents[2] / "secrets" / "arr-keys.txt",
    ]


def _first_existing_keys_file() -> Path | None:
    for candidate in _keys_file_candidates():
        if candidate.exists():
            return candidate
    return None


def _mongo_uri_from_db_server_file() -> str | None:
    """Build a Mongo URI from ``db_server.txt`` (hostname only, port 27017)."""
    for path in _DB_SERVER_CANDIDATES:
        if not path.is_file():
            continue
        try:
            host = path.read_text(encoding="utf-8").strip()
        except OSError as exc:
            logger.warning("Failed reading Mongo host from %s: %s", path, exc)
            continue
        if not host:
            continue
        if host.startswith("mongodb://") or host.startswith("mongodb+srv://"):
            logger.info("Cover art Mongo URI from %s", path)
            return host
        uri = f"mongodb://{host}:27017/"
        logger.info("Cover art Mongo host from %s: %s", path, host)
        return uri
    return None


def get_cover_art_client() -> CoverArtClient:
    """Return the process-wide sync cover-art client (lazy init)."""
    global _client
    if _client is not None:
        return _client

    keys_file = _first_existing_keys_file()
    settings = CoverArtSettings.from_env(keys_file=keys_file)

    overrides: dict[str, Any] = {}
    mongo_uri = _mongo_uri_from_db_server_file()
    if mongo_uri is not None:
        overrides["mongo_uri"] = mongo_uri
    elif settings.mongo_uri.rstrip("/").endswith("localhost:27017") or (
        "127.0.0.1:27017" in settings.mongo_uri
    ):
        logger.warning(
            "Cover art Mongo URI is %s; db_server.txt not found. "
            "Arr lookups may fail inside Docker.",
            settings.mongo_uri,
        )

    if settings.cache_dir is None:
        raw = os.getenv("CONVERTER_ART_CACHE_DIR") or os.getenv(
            "MEDIA_COVER_ART_CACHE_DIR"
        )
        overrides["cache_dir"] = Path(raw) if raw else Path("/var/cache/converter-art")

    if overrides:
        settings = CoverArtSettings(**{**settings.__dict__, **overrides})

    _client = CoverArtClient(settings)
    logger.info(
        "Cover art client ready: cache_dir=%s mongo_uri=%s",
        settings.cache_dir,
        settings.mongo_uri,
    )
    return _client


def art_cache_dir() -> Path:
    """Local poster cache directory used by the art HTTP endpoint."""
    client = get_cover_art_client()
    cache_dir = client.settings.cache_dir
    if cache_dir is None:
        return Path("/var/cache/converter-art")
    return cache_dir


async def resolve_art_for_display(source_path: str) -> ArtDisplayFields:
    return (await resolve_art_for_display_many([source_path]))[0]


async def resolve_art_for_display_many(
    source_paths: list[str],
) -> list[ArtDisplayFields]:
    """Peek cache for display fields; enqueue hydrate/resolve off the hot path."""
    await _ensure_runtime()
    client = get_cover_art_client()
    fields, needs_work = await asyncio.to_thread(
        client.peek_for_display_many, source_paths
    )
    for path in needs_work:
        _enqueue_resolve(path)
    return fields


def source_path_matching_cover_art(
    paths: list[str], cache_key: str, filename: str
) -> str | None:
    """Return the first path whose basename and cover-art key both match."""
    wanted_name = filename.strip()
    wanted_key = cache_key.strip()
    if wanted_name == "" or wanted_key == "":
        return None
    for path in paths:
        if Path(path).name != wanted_name:
            continue
        if cache_key_for_path(path) == wanted_key:
            return path
    return None


async def refresh_art_for_path(source_path: str) -> ArtDisplayFields:
    """Force a new Arr/TMDB lookup, ignoring the missing-art cache TTL."""
    await _ensure_runtime()
    client = get_cover_art_client()
    cache_key = await asyncio.to_thread(cache_key_for_path, source_path)
    existing = _refresh_inflight.get(cache_key)
    if existing is not None and not existing.done():
        return await asyncio.shield(existing)

    task = asyncio.create_task(asyncio.to_thread(client.refresh, source_path))
    _refresh_inflight[cache_key] = task
    try:
        return await task
    finally:
        if _refresh_inflight.get(cache_key) is task:
            _refresh_inflight.pop(cache_key, None)


def _enqueue_resolve(source_path: str) -> None:
    if source_path in _pending_paths or _queue is None:
        return
    _pending_paths.add(source_path)
    try:
        _queue.put_nowait(source_path)
    except Exception:  # noqa: BLE001
        _pending_paths.discard(source_path)


async def _ensure_runtime() -> None:
    global _queue, _worker_task, _purge_task
    async with _client_lock:
        _ = get_cover_art_client()
        if _queue is None:
            _queue = asyncio.Queue()
        if _worker_task is None or _worker_task.done():
            _worker_task = asyncio.create_task(
                _worker_loop(), name="converter-cover-art-worker"
            )
        if _purge_task is None or _purge_task.done():
            _purge_task = asyncio.create_task(
                _purge_loop(), name="converter-cover-art-purge"
            )


async def _worker_loop() -> None:
    assert _queue is not None
    client = get_cover_art_client()
    while True:
        source_path = await _queue.get()
        try:
            _ = await asyncio.to_thread(
                client.resolve_for_display, source_path
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cover art worker failed for %s: %s", source_path, exc)
        finally:
            _pending_paths.discard(source_path)
            _queue.task_done()


async def _purge_loop() -> None:
    client = get_cover_art_client()
    while True:
        try:
            await asyncio.to_thread(client.purge_expired)
        except Exception as exc:  # noqa: BLE001
            logger.warning("Cover art purge failed: %s", exc)
        await asyncio.sleep(_PURGE_INTERVAL_SECONDS)


async def serve_cached_poster(cache_key: str):
    """Return ``(path, content_type)`` for a ready local poster, or ``None``."""
    client = get_cover_art_client()

    def _lookup():
        record = client.cache.get_cache_record(cache_key)
        if record is None:
            return None
        path = client.cache.resolve_local_path(record)
        if path is None:
            return None
        try:
            path.resolve().relative_to(art_cache_dir().resolve())
        except ValueError:
            return None
        client.touch_access(cache_key)
        return path, record.content_type or "image/jpeg"

    return await asyncio.to_thread(_lookup)


__all__ = [
    "PLACEHOLDER_ART_URL",
    "ArtDisplayFields",
    "art_cache_dir",
    "art_url_for_cache_key",
    "get_cover_art_client",
    "refresh_art_for_path",
    "resolve_art_for_display",
    "resolve_art_for_display_many",
    "serve_cached_poster",
    "source_path_matching_cover_art",
]
