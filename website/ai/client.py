from __future__ import annotations

import asyncio
import json
import logging
import os
from collections.abc import AsyncIterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import httpx

logger = logging.getLogger(__name__)

DEFAULT_BASE_URL = "https://ai.schleising.net"
DEFAULT_KEY_FILE = "/app/secrets/ai-api-key.txt"
REQUEST_TIMEOUT_SECONDS = 240.0
RETRYABLE_STATUS = {502, 503, 504}


class AiUnavailableError(Exception):
    """No model/config is available (fail closed, never guess)."""


class AiUpstreamError(Exception):
    """Upstream returned an error or a malformed/unusable payload."""

    def __init__(self, message: str, status_code: int | None = None) -> None:
        super().__init__(message)
        self.status_code = status_code


@dataclass
class AiConfig:
    base_url: str
    api_key: str | None
    model: str | None


_config: AiConfig | None = None
_config_loaded = False
_model_cache: str | None = None


def _read_key_file(path: str) -> str | None:
    try:
        value = Path(path).read_text(encoding="utf-8").strip()
    except OSError:
        return None
    return value or None


def get_ai_config() -> AiConfig:
    global _config, _config_loaded
    if _config_loaded:
        return _config  # type: ignore[return-value]
    base_url = (os.environ.get("AI_BASE_URL") or DEFAULT_BASE_URL).rstrip("/")
    api_key = (os.environ.get("AI_API_KEY") or "").strip() or None
    if api_key is None:
        key_file = (os.environ.get("AI_API_KEY_FILE") or DEFAULT_KEY_FILE).strip()
        if key_file:
            api_key = _read_key_file(key_file)
    model = (os.environ.get("AI_MODEL") or "").strip() or None
    _config = AiConfig(base_url=base_url, api_key=api_key, model=model)
    _config_loaded = True
    return _config


def reset_ai_config_cache() -> None:
    global _config, _config_loaded, _model_cache
    _config = None
    _config_loaded = False
    _model_cache = None


def _headers(config: AiConfig) -> dict[str, str]:
    headers = {"Content-Type": "application/json"}
    if config.api_key:
        headers["Authorization"] = f"Bearer {config.api_key}"
    return headers


async def resolve_model(config: AiConfig | None = None) -> str:
    """Use AI_MODEL when set, otherwise probe GET /v1/models (first id)."""
    global _model_cache
    config = config or get_ai_config()
    if config.model:
        return config.model
    if _model_cache:
        return _model_cache
    try:
        async with httpx.AsyncClient(timeout=30.0) as http:
            response = await http.get(f"{config.base_url}/v1/models", headers=_headers(config))
    except httpx.HTTPError as exc:
        logger.warning("GET %s/v1/models failed: %s", config.base_url, exc)
        raise AiUnavailableError("Model list unavailable") from exc
    if response.status_code != 200:
        logger.warning("GET %s/v1/models returned HTTP %s", config.base_url, response.status_code)
        raise AiUnavailableError(f"Model list returned HTTP {response.status_code}")
    try:
        data = response.json()["data"]
        model_id = str(data[0]["id"]).strip()
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise AiUnavailableError("Model list payload was unusable") from exc
    if not model_id:
        raise AiUnavailableError("Model list was empty")
    _model_cache = model_id
    return model_id


async def complete_chat_completion(
    messages: list[dict[str, Any]],
    *,
    max_tokens: int,
    model: str | None = None,
    temperature: float = 0.7,
    config: AiConfig | None = None,
) -> str:
    """POST /v1/chat/completions. ``max_tokens`` is always sent (required)."""
    if max_tokens <= 0:
        raise ValueError("max_tokens must be positive")
    config = config or get_ai_config()
    model_id = model or await resolve_model(config)
    payload = {
        "model": model_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    last_error: Exception | None = None
    for attempt in range(2):
        try:
            async with httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS) as http:
                response = await http.post(
                    f"{config.base_url}/v1/chat/completions",
                    headers=_headers(config),
                    json=payload,
                )
        except (httpx.ConnectError, httpx.TimeoutException) as exc:
            last_error = exc
            logger.warning("POST %s/v1/chat/completions attempt %d failed: %s", config.base_url, attempt + 1, exc)
            if attempt == 0:
                await asyncio.sleep(1)
                continue
            raise AiUpstreamError("Upstream request failed") from exc
        if response.status_code in RETRYABLE_STATUS and attempt == 0:
            await asyncio.sleep(1)
            continue
        if response.status_code != 200:
            logger.warning(
                "POST %s/v1/chat/completions returned HTTP %s", config.base_url, response.status_code
            )
            raise AiUpstreamError(
                f"Upstream returned HTTP {response.status_code}",
                status_code=response.status_code,
            )
        break
    else:  # pragma: no cover - loop always breaks/raises above
        raise AiUpstreamError("Upstream request failed") from last_error
    try:
        content = response.json()["choices"][0]["message"]["content"]
    except (KeyError, IndexError, TypeError, ValueError) as exc:
        raise AiUpstreamError("Upstream response was malformed") from exc
    if not isinstance(content, str) or not content.strip():
        raise AiUpstreamError("Upstream returned an empty response")
    return content


async def stream_chat_completion(
    messages: list[dict[str, Any]],
    *,
    max_tokens: int,
    model: str | None = None,
    temperature: float = 0.7,
    config: AiConfig | None = None,
) -> AsyncIterator[str]:
    """POST /v1/chat/completions with ``stream: true``; yield content deltas.

    OpenAI-compatible SSE: each ``data: {...}`` line carries
    ``choices[0].delta.content`` fragments, terminated by ``data: [DONE]``.
    Only the connection attempt is retried (before any chunk is yielded);
    a failure mid-stream surfaces as AiUpstreamError rather than silently
    restarting, which would duplicate already-shown text.
    """
    if max_tokens <= 0:
        raise ValueError("max_tokens must be positive")
    config = config or get_ai_config()
    model_id = model or await resolve_model(config)
    payload = {
        "model": model_id,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": True,
    }
    http = httpx.AsyncClient(timeout=REQUEST_TIMEOUT_SECONDS)
    try:
        for attempt in range(2):
            try:
                response_cm = http.stream(
                    "POST",
                    f"{config.base_url}/v1/chat/completions",
                    headers=_headers(config),
                    json=payload,
                )
                response = await response_cm.__aenter__()
            except (httpx.ConnectError, httpx.TimeoutException) as exc:
                logger.warning(
                    "POST %s/v1/chat/completions (stream) attempt %d failed: %s",
                    config.base_url,
                    attempt + 1,
                    exc,
                )
                if attempt == 0:
                    await asyncio.sleep(1)
                    continue
                raise AiUpstreamError("Upstream request failed") from exc
            if response.status_code in RETRYABLE_STATUS and attempt == 0:
                await response_cm.__aexit__(None, None, None)
                await asyncio.sleep(1)
                continue
            if response.status_code != 200:
                logger.warning(
                    "POST %s/v1/chat/completions (stream) returned HTTP %s",
                    config.base_url,
                    response.status_code,
                )
                await response_cm.__aexit__(None, None, None)
                raise AiUpstreamError(
                    f"Upstream returned HTTP {response.status_code}",
                    status_code=response.status_code,
                )
            break
        else:  # pragma: no cover - loop always breaks/raises above
            raise AiUpstreamError("Upstream request failed")
        saw_content = False
        try:
            async for line in response.aiter_lines():
                line = line.strip()
                if not line.startswith("data:"):
                    continue
                data = line[len("data:") :].strip()
                if data == "[DONE]":
                    break
                try:
                    chunk = json.loads(data)
                    delta = chunk["choices"][0]["delta"].get("content")
                except (KeyError, IndexError, TypeError, ValueError, json.JSONDecodeError):
                    continue
                if isinstance(delta, str) and delta:
                    saw_content = True
                    yield delta
        except httpx.HTTPError as exc:
            raise AiUpstreamError("Upstream stream failed") from exc
        finally:
            await response_cm.__aexit__(None, None, None)
        if not saw_content:
            raise AiUpstreamError("Upstream returned an empty response")
    finally:
        await http.aclose()
