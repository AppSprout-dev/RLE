"""Adversarial async concurrency and scoring-parity tests for ADR-004."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any, ClassVar

import httpx

from rle.agents.actions import Action, ActionPlan
from rle.config import RLEConfig
from rle.harness.brief import build_brief
from rle.harness.cli_base import HeadlessCliHarness, HeadlessCliOptions, TurnResult
from rle.harness.protocol import HarnessContext
from rle.mcp.ledger import NoActiveTickError, TickLedger
from rle.mcp.session import McpSession
from rle.orchestration.action_executor import ActionExecutor
from rle.orchestration.game_loop import RLEGameLoop, TickResult
from rle.orchestration.state_manager import GameStateManager
from rle.rimapi.client import RimAPIClient
from rle.scoring.metrics import MetricContext, efficiency, plan_coherence
from rle.testing.mock_rimapi import MockRimAPI
from rle.tracking.event_log import EventLog, EventType


class _SlowWriteMockRimAPI(MockRimAPI):
    """MockRimAPI that can stall a designated write POST on an asyncio.Event."""

    def __init__(self, *, stall_path: str) -> None:
        super().__init__()
        self._stall_path = stall_path
        self.write_started = asyncio.Event()
        self.release_write = asyncio.Event()
        self.write_posts: list[tuple[str, Any]] = []
        self._stalled_once = False

    async def async_handler(self, request: httpx.Request) -> httpx.Response:
        path = request.url.raw_path.decode().split("?")[0]
        if request.method == "POST" and path not in {
            "/api/v1/game/speed",
            "/api/v1/ui/window/close",
        }:
            body: Any = json.loads(request.content) if request.content else None
            self.write_posts.append((path, body))
            if path == self._stall_path and not self._stalled_once:
                self._stalled_once = True
                self.write_started.set()
                await self.release_write.wait()
        return self.handler(request)

    def attach(self, client: RimAPIClient, base_url: str = "http://mock") -> RimAPIClient:
        client._client = httpx.AsyncClient(
            transport=httpx.MockTransport(self.async_handler),
            base_url=base_url,
        )
        return client


class _RaceMcpHarness(HeadlessCliHarness):
    """Executes one fast write, kicks off a slow write, then hangs past tick_timeout_s."""

    name: ClassVar[str] = "race-mcp"

    def __init__(self, options: HeadlessCliOptions) -> None:
        super().__init__(options)
        self.slow_task: asyncio.Task[dict[str, Any]] | None = None
        self.did_timeout_turn = False
        self.ledger_active_during_score: list[bool] = []

    async def start_agent(self, mcp_url: str) -> None:
        return None

    async def send_turn(self, prompt: str) -> TurnResult:
        if not self.did_timeout_turn:
            self.did_timeout_turn = True
            # 1) Fast write completes before timeout.
            await self.session.act(
                "research_target", {"project": "Smithing"}, reason="fast",
            )
            # 2) Slow write starts before timeout and is in flight when loop cancels step().
            self.slow_task = asyncio.create_task(
                self.session.act(
                    "draft", {"is_drafted": True}, target_colonist_id="101", reason="slow",
                ),
            )
            await asyncio.sleep(5.0)
        # Tick 1 runs cleanly.
        await self.session.act(
            "research_target", {"project": "Battery"}, reason="tick1",
        )
        self.session.ledger.end_turn("clean tick 1")
        return TurnResult(text="ok", prompt_tokens=10, completion_tokens=4)

    async def stop_agent(self) -> None:
        if self.slow_task is not None and not self.slow_task.done():
            await asyncio.gather(self.slow_task, return_exceptions=True)

    async def on_tick_end(
        self, tick: int, state: Any, step: Any, execution: Any, score: Any,
    ) -> None:
        self.ledger_active_during_score.append(self.session.ledger.active)


class TestMcpLedgerConcurrency:
    async def test_slow_inflight_write_races_drain_and_finish(self, tmp_path: Path) -> None:
        log = EventLog(tmp_path / "events.jsonl")
        mock = _SlowWriteMockRimAPI(stall_path="/api/v1/pawn/edit/status")
        async with RimAPIClient("http://mock") as client:
            mock.attach(client)
            ledger = TickLedger(harness_name="race")
            session = McpSession(
                client=client,
                executor=ActionExecutor(client),
                ledger=ledger,
                emit=log.emit,
            )
            state = await GameStateManager(client, 30).refresh()
            session.begin_tick(0, state, build_brief(state, tick=0, macro_time=0.0))

            first_write = asyncio.create_task(
                session.act("draft", {"is_drafted": True}, target_colonist_id="101"),
            )
            await mock.write_started.wait()

            # Start draining while write #1 is stalled inside RIMAPI.
            drain_task = asyncio.create_task(ledger.drain_and_finish(drain_timeout_s=2.0))
            await asyncio.sleep(0.02)

            # Write #2 arrives during closing — MUST fail closed before reaching RIMAPI.
            try:
                await session.act("research_target", {"project": "Smithing"})
                raise AssertionError("Expected NoActiveTickError while closing")
            except NoActiveTickError:
                pass

            assert len(mock.write_posts) == 1

            # Release stalled write #1 and finish draining.
            mock.release_write.set()
            outcome_dict = await first_write
            step = await drain_task

        log.close()
        assert outcome_dict["ok"] is True
        assert ledger.active is False
        assert step.execution is not None
        assert step.execution.executed == 1
        assert step.execution.failed == 0
        assert step.execution.total == 1
        assert step.extras["fenced_writes"] == 1

        action_events = [e for e in log.events if e.event_type == EventType.ACTION_EXEC]
        assert len(action_events) == 1
        assert action_events[0].tick == 0
        assert action_events[0].data["action_type"] == "draft"
        assert action_events[0].data["tick_epoch"] == step.extras["tick_epoch"]

    async def test_loop_timeout_drains_mcp_writes_and_closes_ledger(
        self, tmp_path: Path,
    ) -> None:
        log = EventLog(tmp_path / "events.jsonl")
        mock = _SlowWriteMockRimAPI(stall_path="/api/v1/pawn/edit/status")
        harness = _RaceMcpHarness(HeadlessCliOptions(turn_timeout_s=10.0, idle_grace_s=0.05))

        async def _release_soon() -> None:
            await mock.write_started.wait()
            await asyncio.sleep(0.25)
            mock.release_write.set()

        releaser = asyncio.create_task(_release_soon())
        async with RimAPIClient("http://mock") as client:
            mock.attach(client)
            config = RLEConfig(tick_interval=0.0, tick_timeout_s=0.15)
            ctx = HarnessContext(
                config=config, client=client, event_log=log, tick_timeout_s=0.15,
            )
            loop = RLEGameLoop(
                config, client, harness=harness, harness_context=ctx, event_log=log,
            )
            results = await loop.run(max_ticks=2)
        await releaser
        log.close()

        assert len(results) == 2
        assert results[0].extras["status"] == "loop_timeout"
        assert harness.ledger_active_during_score == [False, False]
        assert harness.session.ledger.active is False

        # Tick 0 recorded both the fast write and the drained in-flight slow write.
        assert results[0].execution.executed == 2
        assert results[0].execution.total == 2
        assert [o.action_type for o in results[0].execution.outcomes] == [
            "research_target", "draft",
        ]

        # Tick 1 contains only its own write — zero cross-tick leakage.
        assert results[1].execution.executed == 1
        assert results[1].execution.total == 1
        assert [o.action_type for o in results[1].execution.outcomes] == ["research_target"]

        # Exact ADR-004 invariant: every write reaching RIMAPI appears in
        # exactly one scored tick and in events.jsonl.
        scored_outcomes = [o for r in results for o in r.execution.outcomes]
        action_events = [e for e in log.events if e.event_type == EventType.ACTION_EXEC]
        assert len(mock.write_posts) == 3
        assert len(scored_outcomes) == 3
        assert len(action_events) == 3
        assert [e.tick for e in action_events] == [0, 0, 1]

    async def test_executor_and_mcp_scoring_parity_for_missing_target_and_unknown(
        self, tmp_path: Path,
    ) -> None:
        actions = [
            Action(action_type="no_action"),
            Action(action_type="draft", parameters={"is_drafted": True}),
            Action(action_type="toggle_power", parameters={"power_on": False}),
            Action(action_type="bogus_unknown_action", parameters={}),
            Action(
                action_type="work_priority",
                target_colonist_id="101",
                parameters={"Growing": 1},
            ),
            Action(
                action_type="research_target",
                parameters={"project": "Smithing"},
            ),
        ]

        mock_exec = MockRimAPI()
        mock_mcp = MockRimAPI()
        log_mcp = EventLog(tmp_path / "mcp_events.jsonl")

        async with RimAPIClient("http://mock") as client_exec:
            mock_exec.attach(client_exec)
            state_exec = await GameStateManager(client_exec, 30).refresh()
            exec_result = await ActionExecutor(client_exec).execute(
                ActionPlan(role="felix", tick=state_exec.colony.tick, actions=actions),
                state=state_exec,
            )

        async with RimAPIClient("http://mock") as client_mcp:
            mock_mcp.attach(client_mcp)
            state_mcp = await GameStateManager(client_mcp, 30).refresh()
            ledger = TickLedger(harness_name="mcp")
            session = McpSession(
                client=client_mcp,
                executor=ActionExecutor(client_mcp),
                ledger=ledger,
                emit=log_mcp.emit,
            )
            session.begin_tick(0, state_mcp, build_brief(state_mcp, tick=0, macro_time=0.0))
            for action in actions:
                await session.act(
                    action.action_type,
                    action.parameters,
                    target_colonist_id=action.target_colonist_id,
                    reason=action.reason,
                )
            mcp_step = await ledger.drain_and_finish()
        log_mcp.close()

        assert mcp_step.execution is not None
        assert exec_result.executed == mcp_step.execution.executed == 2
        assert exec_result.failed == mcp_step.execution.failed == 3
        assert exec_result.total == mcp_step.execution.total == 5
        assert [o.success for o in exec_result.outcomes] == [
            o.success for o in mcp_step.execution.outcomes
        ]
        assert [o.error for o in exec_result.outcomes] == [
            o.error for o in mcp_step.execution.outcomes
        ]

        plan_exec = ActionPlan(role="felix", tick=state_exec.colony.tick, actions=actions)
        ctx_exec = MetricContext(tick_results=[
            TickResult(
                tick=state_exec.colony.tick,
                day=state_exec.colony.day,
                macro_time=0.0,
                plan=plan_exec,
                execution=exec_result,
            ),
        ])
        ctx_mcp = MetricContext(tick_results=[
            TickResult(
                tick=state_mcp.colony.tick,
                day=state_mcp.colony.day,
                macro_time=0.0,
                plan=mcp_step.plan,
                execution=mcp_step.execution,
            ),
        ])
        assert efficiency(state_exec, ctx_exec) == efficiency(state_mcp, ctx_mcp)
        assert plan_coherence(state_exec, ctx_exec) == plan_coherence(state_mcp, ctx_mcp)
