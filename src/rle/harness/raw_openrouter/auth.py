"""Resolve OpenRouter credentials without importing the MCP extra."""

from __future__ import annotations

import os
from urllib.parse import urlparse

from rle.config import RLEConfig

DEFAULT_BASE_URL = "https://openrouter.ai/api/v1"
DEFAULT_REFERER = "https://github.com/AppSprout-dev/RLE"
DEFAULT_TITLE = "RLE raw-openrouter"
_OPENROUTER_HOST = "openrouter.ai"


def _first_nonempty(*candidates: str | None) -> str | None:
    for candidate in candidates:
        if candidate and candidate.strip():
            return candidate.strip()
    return None


def is_openrouter_base_url(base_url: str | None) -> bool:
    """True when ``base_url`` is unset or its host is OpenRouter."""
    if base_url is None or not str(base_url).strip():
        return True
    host = (urlparse(str(base_url).strip()).hostname or "").lower()
    return host == _OPENROUTER_HOST or host.endswith(f".{_OPENROUTER_HOST}")


def surplus_api_key() -> str | None:
    """``SURPLUS_API_KEY`` from the environment, ignoring blanks."""
    return _first_nonempty(os.environ.get("SURPLUS_API_KEY"))


def resolve_api_key(
    explicit: str | None = None,
    config_key: str | None = None,
    *,
    routing_mode: str = "direct",
    base_url: str | None = None,
) -> str | None:
    """Resolve the bearer token for this harness destination.

    An explicit ``api_key`` always wins. Surplus routing then reads
    ``SURPLUS_API_KEY`` only. OpenRouter / OpenAI fallbacks
    (``config_key``, ``OPENROUTER_API_KEY``, ``OPENAI_API_KEY``) apply
    solely when the destination host is OpenRouter and routing is not
    surplus. A non-OpenRouter, non-surplus ``base_url`` never silently
    inherits those fallbacks. Empty strings are ignored.
    """
    explicit_key = _first_nonempty(explicit)
    if explicit_key is not None:
        return explicit_key
    if routing_mode == "surplus":
        return surplus_api_key()
    if not is_openrouter_base_url(base_url):
        return None
    return _first_nonempty(
        config_key,
        os.environ.get("OPENROUTER_API_KEY"),
        os.environ.get("OPENAI_API_KEY"),
    )


def missing_api_key_message(
    *,
    routing_mode: str = "direct",
    base_url: str | None = None,
) -> str:
    """Human-readable reason when :func:`resolve_api_key` returns ``None``."""
    if routing_mode == "surplus":
        return (
            "SURPLUS_API_KEY is not set — export it or pass "
            "--harness-opt api_key=... "
            "(OPENROUTER_API_KEY / OPENAI_API_KEY are never sent to a surplus host)"
        )
    if not is_openrouter_base_url(base_url):
        host = urlparse((base_url or "").strip()).hostname or base_url or "unknown"
        return (
            f"No API key for non-OpenRouter host {host!r} — pass "
            "--harness-opt api_key=... "
            "(OPENROUTER_API_KEY / OPENAI_API_KEY are never sent to another host)"
        )
    return (
        "OPENROUTER_API_KEY is not set — export it or pass "
        "--harness-opt api_key=..."
    )


def resolve_base_url(
    explicit: str | None = None,
    config_url: str | None = None,
) -> str:
    """OpenRouter URL unless the caller overrode it.

    ``config.provider_base_url`` is used only when it already points at
    OpenRouter — a typical ``.env`` LM Studio URL must not steal this harness.
    """
    if explicit and explicit.strip():
        return explicit.strip().rstrip("/")
    cfg = (config_url or "").strip().rstrip("/")
    if cfg and "openrouter.ai" in cfg:
        return cfg
    return DEFAULT_BASE_URL


def config_openrouter_key() -> str | None:
    """Best-effort ``RLEConfig.openrouter_api_key`` (loads ``.env``)."""
    try:
        return RLEConfig().openrouter_api_key
    except Exception:
        return None
