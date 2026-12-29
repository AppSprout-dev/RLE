"""Options for the OpenRouter model-only baseline."""

from __future__ import annotations

from typing import Any, Literal

from pydantic import Field, field_validator

from rle.harness.cli_base import HeadlessCliOptions
from rle.harness.raw_openrouter.auth import DEFAULT_REFERER, DEFAULT_TITLE

RoutingMode = Literal["direct", "routed", "surplus"]


class RawOpenRouterOptions(HeadlessCliOptions):
    """OpenRouter / OpenAI-compatible routing + inherited MCP / turn knobs.

    ``turn_timeout_s`` defaults to 180 (``HeadlessCliOptions``). Comparisons
    against slower coding-agent harnesses should pass ``turn_timeout_s=300``.
    ``base_url`` defaults to OpenRouter; set it for a proxy or Surplus endpoint
    (e.g. ``https://.../min80/v1``).
    """

    api_key: str | None = Field(
        default=None,
        description=(
            "API key for this destination. Explicit value always wins. "
            "Surplus routing then uses SURPLUS_API_KEY. OpenRouter hosts "
            "fall back to OPENROUTER_API_KEY / RLEConfig.openrouter_api_key "
            "(OPENAI_API_KEY last). Other hosts never inherit those fallbacks."
        ),
    )
    base_url: str | None = Field(
        default=None,
        description=(
            "OpenAI-compat base URL. Default https://openrouter.ai/api/v1. "
            "RLE --base-url is honored only when it already points at OpenRouter."
        ),
    )
    max_rounds: int = Field(
        default=16,
        ge=1,
        le=64,
        description="Max model↔tool rounds in one tick (safety cap).",
    )
    http_referer: str = Field(
        default=DEFAULT_REFERER,
        description="OpenRouter HTTP-Referer attribution header.",
    )
    x_title: str = Field(
        default=DEFAULT_TITLE,
        description="OpenRouter X-Title attribution header.",
    )
    routing_mode: RoutingMode = Field(
        default="direct",
        description="Routing provenance tag: 'direct', 'routed', or 'surplus'.",
    )
    provider: str | None = Field(
        default=None,
        description="Pin requests to a single upstream provider slug (allow_fallbacks=false).",
    )
    provider_order: list[str] | None = Field(
        default=None,
        description="Preferred upstream provider order (list or comma-separated string).",
    )
    providers_blocked: list[str] | None = Field(
        default=None,
        description="Upstream providers to exclude (list or comma-separated string).",
    )
    min_discount_pct: int | None = Field(
        default=None,
        ge=0,
        le=99,
        description="Minimum discount threshold sent via X-Min-Discount header (Surplus).",
    )
    max_retries: int = Field(
        default=3,
        ge=0,
        le=10,
        description="Max bounded retries for transient HTTP 429/5xx responses.",
    )
    retry_backoff_s: float = Field(
        default=1.0,
        ge=0.0,
        le=30.0,
        description="Base exponential backoff delay (seconds) for transient 429/5xx retries.",
    )

    @field_validator("provider_order", "providers_blocked", mode="before")
    @classmethod
    def _parse_provider_list(cls, value: Any) -> list[str] | None:
        if value is None or value == "":
            return None
        if isinstance(value, str):
            items = [part.strip() for part in value.split(",") if part.strip()]
            return items or None
        if isinstance(value, (list, tuple)):
            items = [str(part).strip() for part in value if str(part).strip()]
            return items or None
        raise ValueError("Expected a list of provider names or a comma-separated string")
