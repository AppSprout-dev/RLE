"""Tests for Surplus-ready provider-pinned OpenAI-compat routing and cost provenance."""

from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace
from typing import Any
from unittest.mock import patch

import httpx
import pytest

from rle.config import RLEConfig
from rle.harness.protocol import HarnessContext, HarnessStepError
from rle.harness.raw_openrouter.harness import RawOpenRouterHarness
from rle.harness.raw_openrouter.openai_compat import (
    DiscountRouteUnavailableError,
    build_provider_routing,
    complete_chat_with_meta,
    extract_buyer_cost_micro,
    is_discount_route_url,
    openrouter_headers,
)
from rle.harness.raw_openrouter.options import RawOpenRouterOptions
from rle.orchestration.game_loop import RLEGameLoop
from rle.rimapi.client import RimAPIClient
from rle.scoring.composite import CompositeScorer
from rle.testing.mock_rimapi import MockRimAPI
from rle.tracking.cost_tracker import CostSource, CostTracker
from rle.tracking.event_log import EventLog, EventType

pytest.importorskip("mcp")


class TestRoutingAndHeaders:
    def test_provider_routing_payload(self) -> None:
        assert build_provider_routing() is None
        routing = build_provider_routing(
            provider="together",
            provider_order=["together", "fireworks"],
            providers_blocked=["deepinfra"],
        )
        assert routing == {
            "only": ["together"],
            "allow_fallbacks": False,
            "order": ["together", "fireworks"],
            "ignore": ["deepinfra"],
        }

    def test_options_parse_comma_separated_lists(self) -> None:
        opts = RawOpenRouterOptions(
            routing_mode="surplus",
            provider="fireworks",
            provider_order="fireworks, together",  # type: ignore[arg-type]
            providers_blocked="deepinfra, novita",  # type: ignore[arg-type]
            min_discount_pct=80,
        )
        assert opts.routing_mode == "surplus"
        assert opts.provider_order == ["fireworks", "together"]
        assert opts.providers_blocked == ["deepinfra", "novita"]
        assert opts.min_discount_pct == 80

    def test_headers_include_x_min_discount(self) -> None:
        hdrs = openrouter_headers("sk-test", min_discount_pct=80)
        assert hdrs["X-Min-Discount"] == "80"
        assert "X-Min-Discount" not in openrouter_headers("sk-test")

    def test_discount_route_detection(self) -> None:
        assert is_discount_route_url("https://surplus.example/min80/v1")
        assert is_discount_route_url("https://surplus.example/v1", min_discount_pct=50)
        assert is_discount_route_url("https://surplus.example/v1", routing_mode="surplus")
        assert not is_discount_route_url("https://openrouter.ai/api/v1")


class TestProvenanceAndRetries:
    def test_extract_buyer_cost_micro_usage_and_header_and_none(self) -> None:
        assert extract_buyer_cost_micro({"usage": {"buyer_cost_micro": 12500}}) == 12500
        assert (
            extract_buyer_cost_micro({}, headers={"x-si-buyer-cost-micro": "9800"}) == 9800
        )
        assert extract_buyer_cost_micro({}) is None

    def test_cost_tracker_openrouter_billed_precedence(self) -> None:
        tracker = CostTracker("deepseek/deepseek-v4")
        tracker.record_provenance(
            request_id="req-1",
            buyer_cost_micro=250_000,
            routing_mode="surplus",
            provider_pin="together",
        )
        tracker.record_raw(100, 50)
        snap = tracker.snapshot()
        assert snap.cost_source == CostSource.BILLED
        assert snap.buyer_cost_micro == 250_000
        assert snap.billed_cost_usd == pytest.approx(0.25)
        assert snap.routing_mode == "surplus"
        assert snap.provider_pin == "together"
        assert snap.request_ids == ("req-1",)

        # OpenRouter Activity/Analytics reconciliation overrides buyer_cost_micro USD.
        tracker.apply_billed(0.19)
        snap2 = tracker.snapshot()
        assert snap2.billed_cost_usd == pytest.approx(0.19)
        assert snap2.buyer_cost_micro == 250_000

    async def test_bounded_backoff_retries_429_and_503_then_succeeds(self) -> None:
        attempts = 0
        sleeps: list[float] = []

        def handler(request: httpx.Request) -> httpx.Response:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return httpx.Response(429, headers={"retry-after": "0.25"}, text="rate limited")
            if attempts == 2:
                return httpx.Response(503, text="upstream busy")
            return httpx.Response(
                200,
                headers={"x-si-buyer-cost-micro": "4200", "x-request-id": "si-req-99"},
                json={
                    "id": "gen-99",
                    "model": "deepseek/deepseek-v4-pro",
                    "provider": "fireworks",
                    "choices": [{"message": {"role": "assistant", "content": "ok"}}],
                    "usage": {"prompt_tokens": 10, "completion_tokens": 5},
                },
            )

        async def _fake_sleep(delay: float) -> None:
            sleeps.append(delay)

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://surplus.example/v1",
        ) as client:
            res = await complete_chat_with_meta(
                client,
                model="deepseek/deepseek-v4-pro",
                messages=[{"role": "user", "content": "hi"}],
                provider_routing={"only": ["fireworks"], "allow_fallbacks": False},
                max_retries=3,
                retry_backoff_s=0.5,
                sleep_fn=_fake_sleep,
            )

        assert attempts == 3
        assert sleeps == [0.25, 1.0]
        assert res.request_id == "si-req-99"
        assert res.buyer_cost_micro == 4200
        assert res.provider_pin == "fireworks"
        assert res.model_id == "deepseek/deepseek-v4-pro"

    async def test_retry_exhaustion_raises(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(502, text="bad gateway")

        async def _noop_sleep(_delay: float) -> None:
            return None

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://surplus.example/v1",
        ) as client:
            with pytest.raises(HarnessStepError, match="502"):
                await complete_chat_with_meta(
                    client,
                    model="x",
                    messages=[{"role": "user", "content": "hi"}],
                    max_retries=1,
                    sleep_fn=_noop_sleep,
                )

    async def test_discount_route_404_raises_typed_error(self) -> None:
        def handler(_request: httpx.Request) -> httpx.Response:
            return httpx.Response(404, text="no capacity at min80")

        async with httpx.AsyncClient(
            transport=httpx.MockTransport(handler),
            base_url="https://surplus.example/min80/v1",
        ) as client:
            with pytest.raises(DiscountRouteUnavailableError, match="404"):
                await complete_chat_with_meta(
                    client,
                    model="x",
                    messages=[{"role": "user", "content": "hi"}],
                    is_discount_route=True,
                )


class TestEndToEndSurplusLoop:
    async def test_surplus_min80_404_emits_skipped_tick(self, tmp_path: Path) -> None:
        seen_headers: list[dict[str, str]] = []

        def llm_handler(request: httpx.Request) -> httpx.Response:
            seen_headers.append(dict(request.headers))
            return httpx.Response(404, text="no min80 offers")

        opts = RawOpenRouterOptions(
            api_key="sk-surplus-test",
            base_url="https://surplus.example/min80/v1",
            model="deepseek/deepseek-v4-pro",
            routing_mode="surplus",
            provider="together",
            min_discount_pct=80,
            max_retries=0,
        )
        harness = RawOpenRouterHarness(opts)
        log = EventLog(tmp_path / "events.jsonl")
        tracker = CostTracker("deepseek/deepseek-v4-pro")
        mock = MockRimAPI(stateful=True, seed=42)

        async with RimAPIClient("http://mock") as client:
            mock.attach(client)
            cfg = RLEConfig(tick_interval=0.0)
            ctx = HarnessContext(
                config=cfg, client=client, event_log=log, cost_tracker=tracker,
            )
            loop = RLEGameLoop(
                cfg, client, harness=harness, harness_context=ctx,
                scorer=CompositeScorer(), event_log=log, cost_tracker=tracker,
            )
            await loop._ensure_setup()
            assert harness._http is not None
            await harness._http.aclose()
            harness._http = httpx.AsyncClient(
                base_url="https://surplus.example/min80/v1",
                headers=openrouter_headers("sk-surplus-test", min_discount_pct=80),
                transport=httpx.MockTransport(llm_handler),
            )
            results = await loop.run(max_ticks=1)
        log.close()

        assert len(results) == 1
        assert results[0].extras["status"] == "skipped_tick"
        assert results[0].execution.total == 0
        assert harness.parse_failures == 0
        assert seen_headers[0]["x-min-discount"] == "80"

        skipped = [e for e in log.events if e.event_type == EventType.SKIPPED_TICK]
        assert len(skipped) == 1
        assert skipped[0].data["routing_mode"] == "surplus"
        assert skipped[0].data["min_discount_pct"] == 80
        assert skipped[0].data["provider_pin"] == "together"

    async def test_mid_turn_discount_404_keeps_accumulated_metering(self) -> None:
        payloads: list[dict[str, Any] | BaseException] = [
            {
                "id": "gen-round0",
                "usage": {
                    "prompt_tokens": 11,
                    "completion_tokens": 4,
                    "cost": 0.012,
                    "buyer_cost_micro": 12000,
                },
                "choices": [{
                    "message": {
                        "role": "assistant",
                        "content": None,
                        "tool_calls": [{
                            "id": "c1",
                            "function": {
                                "name": "research_target",
                                "arguments": '{"parameters": {"project": "Smithing"}}',
                            },
                        }],
                    },
                }],
            },
            DiscountRouteUnavailableError("Discount route unavailable (HTTP 404): gone"),
        ]

        async def fake_complete(*_a: Any, **_k: Any) -> dict[str, Any]:
            item = payloads.pop(0)
            if isinstance(item, BaseException):
                raise item
            return item

        calls: list[tuple[str, dict[str, Any]]] = []

        class _FakeMcp:
            async def list_tools(self) -> list[Any]:
                return [{
                    "name": "research_target",
                    "description": "research",
                    "inputSchema": {"type": "object", "properties": {}},
                }]

            async def call_tool(self, name: str, args: dict[str, Any]) -> Any:
                calls.append((name, args))
                return SimpleNamespace(content=[SimpleNamespace(text=f"{name}-ok")])

            async def __aenter__(self) -> _FakeMcp:
                return self

            async def __aexit__(self, *_exc: object) -> None:
                return None

        harness = RawOpenRouterHarness(RawOpenRouterOptions(
            api_key="sk-surplus-test",
            base_url="https://surplus.example/min80/v1",
            model="deepseek/deepseek-v4-pro",
            routing_mode="surplus",
            min_discount_pct=80,
        ))
        harness._mcp_url = "http://127.0.0.1:9/mcp"
        harness._http = httpx.AsyncClient()
        try:
            with (
                patch(
                    "rle.harness.raw_openrouter.harness.Client",
                    lambda *_a, **_k: _FakeMcp(),
                ),
                patch(
                    "rle.harness.raw_openrouter.harness.complete_chat",
                    fake_complete,
                ),
            ):
                turn = await harness.send_turn("RLE turn")
        finally:
            await harness._http.aclose()

        assert calls == [("research_target", {"parameters": {"project": "Smithing"}})]
        assert turn.extras.get("skipped_tick") is not True
        assert turn.prompt_tokens == 11
        assert turn.completion_tokens == 4
        assert turn.extras["generation_ids"] == ["gen-round0"]
        assert turn.extras["request_ids"] == ["gen-round0"]
        assert turn.extras["cost_usd"] == pytest.approx(0.012)
        assert turn.extras["buyer_cost_micro"] == 12000
        assert turn.extras["discount_route_unavailable"] is True

    async def test_surplus_200_logs_full_provenance_to_events_and_cost_snapshot(
        self, tmp_path: Path,
    ) -> None:
        captured_bodies: list[dict[str, Any]] = []

        def llm_handler(request: httpx.Request) -> httpx.Response:
            captured_bodies.append(json.loads(request.content))
            return httpx.Response(
                200,
                headers={"x-request-id": "si-req-abc", "x-si-buyer-cost-micro": "15000"},
                json={
                    "id": "gen-surplus-1",
                    "model": "deepseek/deepseek-v4-pro",
                    "provider": "together",
                    "choices": [{
                        "message": {
                            "role": "assistant",
                            "content": None,
                            "tool_calls": [{
                                "id": "tc1",
                                "function": {
                                    "name": "end_turn",
                                    "arguments": '{"summary": "hold"}',
                                },
                            }],
                        },
                    }],
                    "usage": {
                        "prompt_tokens": 120,
                        "completion_tokens": 20,
                        "buyer_cost_micro": 15000,
                    },
                },
            )

        opts = RawOpenRouterOptions(
            api_key="sk-surplus-test",
            base_url="https://surplus.example/v1",
            model="deepseek/deepseek-v4-pro",
            routing_mode="surplus",
            provider="together",
            providers_blocked=["deepinfra"],
            max_retries=0,
        )
        harness = RawOpenRouterHarness(opts)
        log = EventLog(tmp_path / "events.jsonl")
        tracker = CostTracker("deepseek/deepseek-v4-pro")
        mock = MockRimAPI(stateful=True, seed=42)

        async with RimAPIClient("http://mock") as client:
            mock.attach(client)
            cfg = RLEConfig(tick_interval=0.0)
            ctx = HarnessContext(
                config=cfg, client=client, event_log=log, cost_tracker=tracker,
            )
            loop = RLEGameLoop(
                cfg, client, harness=harness, harness_context=ctx,
                scorer=CompositeScorer(), event_log=log, cost_tracker=tracker,
            )
            await loop._ensure_setup()
            assert harness._http is not None
            await harness._http.aclose()
            harness._http = httpx.AsyncClient(
                base_url="https://surplus.example/v1",
                headers=openrouter_headers("sk-surplus-test"),
                transport=httpx.MockTransport(llm_handler),
            )
            results = await loop.run(max_ticks=1)
        log.close()

        assert results[0].extras["status"] == "success"
        assert captured_bodies[0]["provider"] == {
            "only": ["together"],
            "allow_fallbacks": False,
            "ignore": ["deepinfra"],
        }

        snap = tracker.snapshot()
        assert snap.cost_source == CostSource.BILLED
        assert snap.buyer_cost_micro == 15000
        assert snap.billed_cost_usd == pytest.approx(0.015)
        assert snap.routing_mode == "surplus"
        assert snap.provider_pin == "together"
        assert snap.request_ids == ("si-req-abc",)

        calls = [e for e in log.events if e.event_type == EventType.PROVIDER_CALL]
        assert len(calls) == 1
        assert calls[0].data["model_id"] == "deepseek/deepseek-v4-pro"
        assert calls[0].data["request_id"] == "si-req-abc"
        assert calls[0].data["buyer_cost_micro"] == 15000
        assert calls[0].data["routing_mode"] == "surplus"
        assert calls[0].data["provider_pin"] == "together"
