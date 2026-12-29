"""Drive OpenRouter (OpenAI-compat) through the HeadlessCliHarness turn protocol.

Model-only baseline: one prompt per tick, the model acts through the in-process
RLE MCP tools (``get_brief`` / writes / ``end_turn``), ``TURN_RULES`` only.
No Felix roles, no coding-agent product, no XAI / grok binary.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any, ClassVar

import httpx
from mcp.client.client import Client

from rle.harness.cli_base import HeadlessCliHarness, TurnResult
from rle.harness.protocol import HarnessStepError
from rle.harness.raw_openrouter.auth import (
    missing_api_key_message,
    resolve_api_key,
    resolve_base_url,
)
from rle.harness.raw_openrouter.openai_compat import (
    ChatCompletionResult,
    DiscountRouteUnavailableError,
    assistant_message,
    build_provider_routing,
    complete_chat,
    complete_chat_with_meta,
    extract_buyer_cost_micro,
    extract_cost_usd,
    extract_generation_id,
    extract_provider_pin,
    extract_request_id,
    extract_usage,
    history_assistant_message,
    is_discount_route_url,
    mcp_result_text,
    openai_tools_from_mcp,
    openrouter_headers,
    parse_tool_call,
)
from rle.harness.raw_openrouter.options import RawOpenRouterOptions

logger = logging.getLogger(__name__)

_ORIG_COMPLETE_CHAT = complete_chat


class RawOpenRouterHarness(HeadlessCliHarness):
    name: ClassVar[str] = "raw-openrouter"

    def __init__(self, options: RawOpenRouterOptions) -> None:
        super().__init__(options)
        self.opts = options
        self._mcp_url: str | None = None
        self._http: httpx.AsyncClient | None = None
        self._inflight: asyncio.Task[ChatCompletionResult] | None = None

    def _api_key(self) -> str:
        base_url = self._base_url()
        key = resolve_api_key(
            self.opts.api_key,
            self.ctx.config.openrouter_api_key,
            routing_mode=self.opts.routing_mode,
            base_url=base_url,
        )
        if key is None:
            raise HarnessStepError(
                missing_api_key_message(
                    routing_mode=self.opts.routing_mode,
                    base_url=base_url,
                ),
            )
        return key

    def _base_url(self) -> str:
        return resolve_base_url(self.opts.base_url, self.ctx.config.provider_base_url)

    def _model(self) -> str:
        model = self.opts.model or self.ctx.config.model
        if not model:
            raise HarnessStepError(
                "raw-openrouter needs --model (OpenRouter slug, e.g. "
                "google/gemini-3.8-flash)",
            )
        return model

    async def start_agent(self, mcp_url: str) -> None:
        self._mcp_url = mcp_url
        self._http = httpx.AsyncClient(
            base_url=self._base_url(),
            headers=openrouter_headers(
                self._api_key(),
                referer=self.opts.http_referer,
                title=self.opts.x_title,
                min_discount_pct=self.opts.min_discount_pct,
            ),
            timeout=self.opts.turn_timeout_s,
        )
        logger.info(
            "raw-openrouter model=%s base=%s mode=%s MCP %s",
            self._model(), self._base_url(), self.opts.routing_mode, mcp_url,
        )

    async def send_turn(self, prompt: str) -> TurnResult:
        if self._mcp_url is None or self._http is None:
            raise HarnessStepError("raw-openrouter is not started")
        model = self._model()
        prompt_tokens = completion_tokens = reasoning_tokens = 0
        gen_ids: list[str] = []
        request_ids: list[str] = []
        cost_sum = 0.0
        has_cost = False
        buyer_cost_micro_sum = 0
        has_buyer_cost_micro = False
        resolved_provider_pin: str | None = self.opts.provider
        resolved_model_id: str = model
        last_text = ""
        discount_unavailable: DiscountRouteUnavailableError | None = None

        async with Client(self._mcp_url) as mcp:
            tools = openai_tools_from_mcp(await mcp.list_tools())
            messages: list[dict[str, Any]] = [{"role": "user", "content": prompt}]
            ended = False
            for round_idx in range(self.opts.max_rounds):
                try:
                    comp = await self._complete(messages, tools, model)
                except DiscountRouteUnavailableError as exc:
                    discount_unavailable = exc
                    if round_idx == 0:
                        logger.info(
                            "raw-openrouter discount route 404 on round 0 — "
                            "skipping tick: %s",
                            exc,
                        )
                        return TurnResult(
                            text="",
                            extras={
                                "skipped_tick": True,
                                "skip_reason": str(exc),
                                "model_id": model,
                                "routing_mode": self.opts.routing_mode,
                                "provider_pin": self.opts.provider,
                                "min_discount_pct": self.opts.min_discount_pct,
                                "kind": "model-baseline",
                                "provider": self.opts.provider or "openrouter",
                            },
                        )
                    logger.info(
                        "raw-openrouter discount route 404 after round %s — "
                        "keeping accumulated metering: %s",
                        round_idx, exc,
                    )
                    break
                payload = comp.payload
                p, c, r = extract_usage(payload)
                prompt_tokens += p
                completion_tokens += c
                reasoning_tokens += r
                gen_id = extract_generation_id(payload)
                if gen_id:
                    gen_ids.append(gen_id)
                if comp.request_id:
                    request_ids.append(comp.request_id)
                if comp.buyer_cost_micro is not None:
                    buyer_cost_micro_sum += comp.buyer_cost_micro
                    has_buyer_cost_micro = True
                if comp.provider_pin:
                    resolved_provider_pin = comp.provider_pin
                if comp.model_id:
                    resolved_model_id = comp.model_id
                cost = extract_cost_usd(payload)
                if cost is not None:
                    cost_sum += cost
                    has_cost = True
                message = assistant_message(payload)
                last_text = str(message.get("content") or last_text)
                tool_calls = message.get("tool_calls") or []
                messages.append(history_assistant_message(message))
                if not tool_calls:
                    break
                for tc in tool_calls:
                    name, args, tc_id = parse_tool_call(tc)
                    if not name:
                        continue
                    result = await mcp.call_tool(name, args)
                    messages.append({
                        "role": "tool",
                        "tool_call_id": tc_id,
                        "content": mcp_result_text(result),
                    })
                    if name == "end_turn":
                        ended = True
                if ended:
                    break
            else:
                logger.warning(
                    "raw-openrouter hit max_rounds=%s without end_turn",
                    self.opts.max_rounds,
                )

        extras: dict[str, Any] = {
            "generation_ids": gen_ids,
            "kind": "model-baseline",
            "provider": self.opts.provider or "openrouter",
            "model_id": resolved_model_id,
            "routing_mode": self.opts.routing_mode,
        }
        if request_ids:
            extras["request_id"] = request_ids[-1]
            extras["request_ids"] = request_ids
        if resolved_provider_pin:
            extras["provider_pin"] = resolved_provider_pin
        if has_buyer_cost_micro:
            extras["buyer_cost_micro"] = buyer_cost_micro_sum
        if has_cost:
            extras["cost_usd"] = round(cost_sum, 6)
            extras["cost_source"] = "billed"
        if discount_unavailable is not None:
            extras["discount_route_unavailable"] = True
            extras["skip_reason"] = str(discount_unavailable)
            extras["min_discount_pct"] = self.opts.min_discount_pct
        return TurnResult(
            text=last_text,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
            reasoning_tokens=reasoning_tokens,
            extras=extras,
        )

    async def _complete(
        self,
        messages: list[dict[str, Any]],
        tools: list[dict[str, Any]],
        model: str,
    ) -> ChatCompletionResult:
        assert self._http is not None
        provider_routing = build_provider_routing(
            provider=self.opts.provider,
            provider_order=self.opts.provider_order,
            providers_blocked=self.opts.providers_blocked,
        )
        base_url = str(self._http.base_url)
        discount_route = is_discount_route_url(
            base_url,
            min_discount_pct=self.opts.min_discount_pct,
            routing_mode=self.opts.routing_mode,
        )

        async def _call() -> ChatCompletionResult:
            assert self._http is not None
            # Preserve compatibility when tests monkeypatch harness.complete_chat directly.
            if complete_chat is not _ORIG_COMPLETE_CHAT:
                raw_payload = await complete_chat(
                    self._http, model=model, messages=messages, tools=tools,
                )
                return ChatCompletionResult(
                    payload=raw_payload,
                    request_id=extract_request_id(raw_payload),
                    buyer_cost_micro=extract_buyer_cost_micro(raw_payload),
                    provider_pin=extract_provider_pin(
                        raw_payload, fallback_provider=self.opts.provider,
                    ),
                    model_id=str(raw_payload.get("model") or model),
                )
            return await complete_chat_with_meta(
                self._http,
                model=model,
                messages=messages,
                tools=tools,
                provider_routing=provider_routing,
                is_discount_route=discount_route,
                fallback_provider=self.opts.provider,
                max_retries=self.opts.max_retries,
                retry_backoff_s=self.opts.retry_backoff_s,
            )

        task = asyncio.create_task(_call())
        self._inflight = task
        try:
            return await task
        finally:
            if self._inflight is task:
                self._inflight = None

    async def abort_turn(self) -> None:
        task = self._inflight
        if task is None or task.done():
            return
        task.cancel()
        try:
            await task
        except (asyncio.CancelledError, HarnessStepError):
            pass
        if self._inflight is task:
            self._inflight = None

    async def stop_agent(self) -> None:
        await self.abort_turn()
        if self._http is not None:
            await self._http.aclose()
            self._http = None
        self._mcp_url = None

    def agent_versions(self) -> dict[str, str]:
        return {"kind": "model-baseline", "provider": "openrouter"}
