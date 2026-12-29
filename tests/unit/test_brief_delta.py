"""Tests for delta-encoded ScenarioBrief compression and exact recovery."""

from __future__ import annotations

import pytest

from rle.harness.brief import (
    ScenarioBrief,
    brief_state_hash,
    build_brief,
    reconstruct_brief_state,
)
from rle.mcp.ledger import TickLedger
from rle.mcp.session import McpSession
from rle.orchestration.action_executor import ActionExecutor
from rle.orchestration.state_manager import GameStateManager
from rle.rimapi.client import RimAPIClient
from rle.scenarios.loader import list_scenarios
from rle.testing.mock_rimapi import MockRimAPI

mcp_server = pytest.importorskip("rle.mcp.server")


async def _run_brief_benchmark(n_ticks: int, keyframe_interval: int = 10) -> tuple[int, int, int]:
    mock = MockRimAPI(stateful=True, seed=42)
    scenario = list_scenarios()[0]
    full_chars = 0
    delta_chars = 0
    prev_brief: ScenarioBrief | None = None
    reconstructed_state: dict[str, object] | None = None

    async with RimAPIClient("http://mock") as client:
        mock.attach(client)
        manager = GameStateManager(client, scenario.expected_duration_days)
        for tick in range(n_ticks):
            state = await manager.refresh()
            full_brief = build_brief(
                state, tick=tick, macro_time=manager.macro_time, scenario=scenario,
            )
            delta_brief = build_brief(
                state,
                tick=tick,
                macro_time=manager.macro_time,
                scenario=scenario,
                brief_mode="delta",
                prev_brief=prev_brief,
                keyframe_interval=keyframe_interval,
            )
            full_chars += len(full_brief.to_text())
            delta_chars += len(delta_brief.to_text())

            if delta_brief.is_keyframe:
                reconstructed_state = delta_brief.state
            else:
                assert reconstructed_state is not None
                assert delta_brief.state_delta is not None
                reconstructed_state = reconstruct_brief_state(
                    reconstructed_state, delta_brief.state_delta,
                )
            assert brief_state_hash(reconstructed_state) == delta_brief.state_hash
            assert delta_brief.state_hash == full_brief.state_hash

            # Advance simulated colony deterministically.
            if tick == 0:
                await client.create_growing_zone(0, "Plant_Rice", 10, 10, 15, 15)
            elif tick == 2:
                await client.place_building("SimpleResearchBench", 20, 20)
            await client.unpause_game()
            prev_brief = delta_brief

    return full_chars, delta_chars, n_ticks


class TestDeltaBriefCompression:
    def test_default_brief_mode_is_full(self) -> None:
        mock_state_brief = ScenarioBrief(
            tick=1, day=0, macro_time=0.0, goals={}, state={},
            map_summary=None, recent_events=[], actions=[],
        )
        assert mock_state_brief.brief_mode == "full"
        assert mock_state_brief.is_keyframe is True

    @pytest.mark.parametrize("n_ticks", [10, 25])
    async def test_delta_mode_achieves_40pct_reduction_and_exact_hash_recovery(
        self, n_ticks: int,
    ) -> None:
        full_chars, delta_chars, _ = await _run_brief_benchmark(n_ticks, keyframe_interval=10)
        reduction = (full_chars - delta_chars) / full_chars
        assert reduction >= 0.40, (
            f"{n_ticks}-tick reduction {reduction:.1%} below 40% "
            f"(full={full_chars}, delta={delta_chars})"
        )

    async def test_mcp_get_brief_supports_full_recovery_on_demand(self) -> None:
        mock = MockRimAPI(stateful=True, seed=42)
        scenario = list_scenarios()[0]
        async with RimAPIClient("http://mock") as client:
            mock.attach(client)
            manager = GameStateManager(client, scenario.expected_duration_days)
            s0 = await manager.refresh()
            b0 = build_brief(
                s0, tick=0, macro_time=manager.macro_time, scenario=scenario,
                brief_mode="delta", keyframe_interval=10,
            )
            await client.unpause_game()
            s1 = await manager.refresh()
            b1 = build_brief(
                s1, tick=1, macro_time=manager.macro_time, scenario=scenario,
                brief_mode="delta", prev_brief=b0, keyframe_interval=10,
            )
            session = McpSession(
                client=client,
                executor=ActionExecutor(client),
                ledger=TickLedger(harness_name="delta-test"),
            )
            session.begin_tick(1, s1, b1)
            server = mcp_server.build_server(session)

            delta_res = await server.call_tool("get_brief", {})
            full_res = await server.call_tool("get_brief", {"full": True})
            delta_text = str(delta_res.content[0].text)
            full_text = str(full_res.content[0].text)

            assert "delta from tick 0" in delta_text
            assert "## State delta" in delta_text
            assert "## Actions available" not in delta_text
            assert "## Scenario" in full_text
            assert "## Actions available" in full_text
            assert len(delta_text) < len(full_text)
