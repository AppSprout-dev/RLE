"""OpenAI-compatible chat/completions helpers for the OpenRouter model baseline.

Framework-free: httpx only. No Felix SDK, no XAI / grok binary, no MCP import.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Awaitable, Callable, Mapping
from dataclasses import dataclass
from typing import Any

import httpx

from rle.agents.json_repair import try_parse_json
from rle.harness.protocol import HarnessStepError
from rle.harness.raw_openrouter.auth import DEFAULT_REFERER, DEFAULT_TITLE

_RETRYABLE_STATUS_CODES: frozenset[int] = frozenset({429, 500, 502, 503, 504})
_DISCOUNT_ROUTE_RE = re.compile(r"/min\d+(?:/|$)")
_MAX_RETRY_DELAY_S = 30.0


class DiscountRouteUnavailableError(HarnessStepError):
    """HTTP 404 on a Surplus ``/min{N}`` discount route (signals skipped_tick)."""


@dataclass(frozen=True)
class ChatCompletionResult:
    """Completion payload paired with per-call routing and billing provenance."""

    payload: dict[str, Any]
    request_id: str | None = None
    buyer_cost_micro: int | None = None
    provider_pin: str | None = None
    model_id: str | None = None


def openrouter_headers(
    api_key: str,
    *,
    referer: str = DEFAULT_REFERER,
    title: str = DEFAULT_TITLE,
    min_discount_pct: int | None = None,
    extra_headers: dict[str, str] | None = None,
) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {api_key}",
        "Content-Type": "application/json",
        "HTTP-Referer": referer,
        "X-Title": title,
    }
    if min_discount_pct is not None:
        headers["X-Min-Discount"] = str(int(min_discount_pct))
    if extra_headers:
        headers.update(extra_headers)
    return headers


def build_provider_routing(
    *,
    provider: str | None = None,
    provider_order: list[str] | None = None,
    providers_blocked: list[str] | None = None,
) -> dict[str, Any] | None:
    """Build an OpenRouter/Surplus ``provider`` routing constraint object."""
    routing: dict[str, Any] = {}
    if provider and provider.strip():
        routing["only"] = [provider.strip()]
        routing["allow_fallbacks"] = False
    if provider_order:
        cleaned = [p.strip() for p in provider_order if p and p.strip()]
        if cleaned:
            routing["order"] = cleaned
    if providers_blocked:
        cleaned = [p.strip() for p in providers_blocked if p and p.strip()]
        if cleaned:
            routing["ignore"] = cleaned
    return routing or None


def is_discount_route_url(
    base_url: str,
    *,
    min_discount_pct: int | None = None,
    routing_mode: str = "direct",
) -> bool:
    """True when requests target a discount-gated route where 404 means skip tick."""
    if min_discount_pct is not None:
        return True
    if routing_mode == "surplus":
        return True
    return bool(_DISCOUNT_ROUTE_RE.search(base_url))


def extract_request_id(
    payload: dict[str, Any],
    headers: Mapping[str, str] | None = None,
) -> str | None:
    if headers is not None:
        for key in ("x-request-id", "x-si-request-id", "openrouter-request-id"):
            val = headers.get(key)
            if val:
                return str(val)
    return extract_generation_id(payload)


def extract_buyer_cost_micro(
    payload: dict[str, Any],
    headers: Mapping[str, str] | None = None,
) -> int | None:
    """Extract integer micro-USD buyer cost from usage JSON or Surplus headers."""
    usage = payload.get("usage")
    raw: Any = usage.get("buyer_cost_micro") if isinstance(usage, dict) else None
    if raw is None:
        raw = payload.get("buyer_cost_micro")
    if raw is None and headers is not None:
        raw = headers.get("x-si-buyer-cost-micro")
    if raw is None or isinstance(raw, bool):
        return None
    try:
        return int(raw)
    except (TypeError, ValueError):
        return None


def extract_provider_pin(
    payload: dict[str, Any],
    headers: Mapping[str, str] | None = None,
    *,
    fallback_provider: str | None = None,
) -> str | None:
    raw = payload.get("provider")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    if headers is not None:
        for key in ("x-si-provider", "x-openrouter-provider"):
            val = headers.get(key)
            if val and val.strip():
                return val.strip()
    if fallback_provider and fallback_provider.strip():
        return fallback_provider.strip()
    return None


def extract_generation_id(payload: dict[str, Any]) -> str | None:
    """OpenRouter chat-completion ``id`` (``gen-...``) for ``/generation`` billing."""
    gen_id = payload.get("id")
    return gen_id if isinstance(gen_id, str) and gen_id else None


def extract_usage(payload: dict[str, Any]) -> tuple[int, int, int]:
    """Return ``(prompt, completion, reasoning)`` tokens; never raises."""
    usage = payload.get("usage")
    if not isinstance(usage, dict):
        return 0, 0, 0
    prompt = _as_int(usage.get("prompt_tokens"))
    completion = _as_int(usage.get("completion_tokens"))
    details = usage.get("completion_tokens_details")
    reasoning = 0
    if isinstance(details, dict):
        reasoning = _as_int(details.get("reasoning_tokens"))
    if not reasoning:
        reasoning = _as_int(usage.get("reasoning_tokens"))
    return prompt, completion, reasoning


def extract_cost_usd(payload: dict[str, Any]) -> float | None:
    """Native USD from OpenRouter ``usage.cost`` when ``usage.include`` was set."""
    usage = payload.get("usage")
    raw: Any = usage.get("cost") if isinstance(usage, dict) else None
    if raw is None:
        raw = payload.get("cost")
    if raw is None:
        return None
    try:
        return float(raw)
    except (TypeError, ValueError):
        return None


def iter_mcp_tools(listed: Any) -> list[Any]:
    """Normalize ``Client.list_tools()`` (list or ``.tools`` container)."""
    if listed is None:
        return []
    if isinstance(listed, (list, tuple)):
        return list(listed)
    tools = getattr(listed, "tools", None)
    if tools is not None:
        return list(tools)
    return []


def mcp_tool_to_openai(tool: Any) -> dict[str, Any]:
    """Map one MCP tool descriptor to an OpenAI ``tools[]`` function entry."""
    name = _tool_attr(tool, "name")
    description = _tool_attr(tool, "description") or ""
    schema = _tool_attr(tool, "inputSchema")
    if schema is None:
        schema = _tool_attr(tool, "input_schema")
    if hasattr(schema, "model_dump"):
        schema = schema.model_dump()
    if not isinstance(schema, dict):
        schema = {"type": "object", "properties": {}}
    return {
        "type": "function",
        "function": {
            "name": str(name or ""),
            "description": str(description),
            "parameters": schema,
        },
    }


def openai_tools_from_mcp(listed: Any) -> list[dict[str, Any]]:
    return [mcp_tool_to_openai(tool) for tool in iter_mcp_tools(listed)]


def assistant_message(payload: dict[str, Any]) -> dict[str, Any]:
    choices = payload.get("choices")
    if not isinstance(choices, list) or not choices:
        raise HarnessStepError("OpenRouter completion had no choices")
    first = choices[0]
    if not isinstance(first, dict):
        raise HarnessStepError("OpenRouter choice was not an object")
    message = first.get("message")
    if not isinstance(message, dict):
        raise HarnessStepError("OpenRouter choice had no message")
    return message


def history_assistant_message(message: dict[str, Any]) -> dict[str, Any]:
    """Assistant turn as the API expects it on the next request."""
    out: dict[str, Any] = {"role": "assistant", "content": message.get("content")}
    tool_calls = message.get("tool_calls")
    if tool_calls:
        out["tool_calls"] = tool_calls
    return out


def parse_tool_call(tc: Any) -> tuple[str, dict[str, Any], str]:
    """Return ``(name, arguments, tool_call_id)`` from an OpenAI tool_call."""
    if not isinstance(tc, dict):
        return "", {}, ""
    fn = tc.get("function")
    if not isinstance(fn, dict):
        fn = {}
    name = str(fn.get("name") or "")
    args = _parse_arguments(fn.get("arguments"))
    tc_id = str(tc.get("id") or name)
    return name, args, tc_id


def mcp_result_text(result: Any) -> str:
    content = getattr(result, "content", None) or []
    parts: list[str] = []
    for item in content:
        text = getattr(item, "text", None)
        if text:
            parts.append(str(text))
        elif isinstance(item, dict) and item.get("text"):
            parts.append(str(item["text"]))
    if parts:
        return "\n".join(parts)
    if isinstance(result, str):
        return result
    return json.dumps(result, default=str) if result is not None else ""


def _retry_delay_s(resp: httpx.Response, attempt: int, base_backoff_s: float) -> float:
    retry_after = resp.headers.get("retry-after")
    if retry_after:
        try:
            return min(_MAX_RETRY_DELAY_S, max(0.0, float(retry_after)))
        except ValueError:
            pass
    return float(min(_MAX_RETRY_DELAY_S, base_backoff_s * (2 ** attempt)))


async def complete_chat_with_meta(
    client: httpx.AsyncClient,
    *,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    path: str = "/chat/completions",
    provider_routing: dict[str, Any] | None = None,
    is_discount_route: bool = False,
    fallback_provider: str | None = None,
    max_retries: int = 3,
    retry_backoff_s: float = 1.0,
    sleep_fn: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> ChatCompletionResult:
    """POST one OpenAI-compat chat completion with bounded retries and provenance."""
    body: dict[str, Any] = {
        "model": model,
        "messages": messages,
        "usage": {"include": True},
    }
    if tools:
        body["tools"] = tools
        body["tool_choice"] = "auto"
    if provider_routing:
        body["provider"] = provider_routing

    resp: httpx.Response | None = None
    attempts = max(0, max_retries) + 1
    for attempt in range(attempts):
        try:
            resp = await client.post(path, json=body)
        except httpx.HTTPError as exc:
            if attempt + 1 < attempts:
                await sleep_fn(min(_MAX_RETRY_DELAY_S, retry_backoff_s * (2 ** attempt)))
                continue
            raise HarnessStepError(f"OpenRouter request failed: {exc}") from exc

        if resp.status_code in _RETRYABLE_STATUS_CODES and attempt + 1 < attempts:
            await sleep_fn(_retry_delay_s(resp, attempt, retry_backoff_s))
            continue
        break

    assert resp is not None
    if resp.status_code == 404 and is_discount_route:
        raise DiscountRouteUnavailableError(
            f"Discount route unavailable (HTTP 404): {resp.text[:400]}",
        )
    if resp.status_code != 200:
        raise HarnessStepError(
            f"OpenRouter HTTP {resp.status_code}: {resp.text[:800]}",
        )
    try:
        data: Any = resp.json()
    except json.JSONDecodeError as exc:
        raise HarnessStepError(
            f"OpenRouter returned non-JSON: {resp.text[:400]}",
        ) from exc
    if not isinstance(data, dict):
        raise HarnessStepError("OpenRouter returned a non-object completion")
    error = data.get("error")
    if error:
        msg = error.get("message", error) if isinstance(error, dict) else error
        raise HarnessStepError(f"OpenRouter error: {msg}")
    if not data.get("choices"):
        raise HarnessStepError("OpenRouter completion had no choices")

    headers = {k.lower(): v for k, v in resp.headers.items()}
    model_id = str(data.get("model") or model)
    return ChatCompletionResult(
        payload=data,
        request_id=extract_request_id(data, headers),
        buyer_cost_micro=extract_buyer_cost_micro(data, headers),
        provider_pin=extract_provider_pin(
            data, headers, fallback_provider=fallback_provider,
        ),
        model_id=model_id,
    )


async def complete_chat(
    client: httpx.AsyncClient,
    *,
    model: str,
    messages: list[dict[str, Any]],
    tools: list[dict[str, Any]] | None = None,
    path: str = "/chat/completions",
    provider_routing: dict[str, Any] | None = None,
    is_discount_route: bool = False,
    fallback_provider: str | None = None,
    max_retries: int = 3,
    retry_backoff_s: float = 1.0,
    sleep_fn: Callable[[float], Awaitable[Any]] = asyncio.sleep,
) -> dict[str, Any]:
    """POST one OpenAI-compat chat completion. Raises ``HarnessStepError``."""
    result = await complete_chat_with_meta(
        client,
        model=model,
        messages=messages,
        tools=tools,
        path=path,
        provider_routing=provider_routing,
        is_discount_route=is_discount_route,
        fallback_provider=fallback_provider,
        max_retries=max_retries,
        retry_backoff_s=retry_backoff_s,
        sleep_fn=sleep_fn,
    )
    return result.payload


def _parse_arguments(raw: Any) -> dict[str, Any]:
    if raw is None or raw == "":
        return {}
    if isinstance(raw, dict):
        return raw
    if not isinstance(raw, str):
        return {}
    try:
        loaded: Any = json.loads(raw)
    except json.JSONDecodeError:
        parsed = try_parse_json(raw)
        return parsed if parsed is not None else {}
    return loaded if isinstance(loaded, dict) else {}


def _tool_attr(tool: Any, key: str) -> Any:
    if isinstance(tool, dict):
        return tool.get(key)
    return getattr(tool, key, None)


def _as_int(raw: Any) -> int:
    try:
        return int(raw or 0)
    except (TypeError, ValueError):
        return 0
