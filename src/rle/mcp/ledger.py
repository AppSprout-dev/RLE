"""Per-tick write ledger shared between the MCP tools and the harness.

Tool-using harnesses act *during* their turn (they need tool results to
decide the next call), so nothing is left for the loop to execute. The ledger
records every write attempted in the current tick and turns it into the
``StepResult`` the environment scores. No ``mcp`` import here — the harness
base and the scorer depend on this module even when the MCP extra is absent.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from dataclasses import dataclass, field
from typing import Any

from rle.agents.actions import Action, ActionOutcome, ActionPlan, ExecutionResult
from rle.harness.protocol import StepResult

logger = logging.getLogger(__name__)


class NoActiveTickError(RuntimeError):
    """A write arrived while the environment was not inside a harness step."""


@dataclass
class TickLedger:
    harness_name: str = "mcp"
    active: bool = False
    tick: int = -1
    game_tick: int = 0
    tick_epoch: int = 0
    actions: list[Action] = field(default_factory=list)
    outcomes: list[ActionOutcome] = field(default_factory=list)
    summary: str = ""
    extras: dict[str, Any] = field(default_factory=dict)
    turn_done: asyncio.Event = field(default_factory=asyncio.Event)
    _closing: bool = field(default=False, init=False, repr=False)
    _inflight_writes: int = field(default=0, init=False, repr=False)
    _write_lock: asyncio.Lock = field(default_factory=asyncio.Lock, init=False, repr=False)
    _drained: asyncio.Event = field(default_factory=asyncio.Event, init=False, repr=False)
    _finished_epoch: int = field(default=-1, init=False, repr=False)
    _last_step_result: StepResult | None = field(default=None, init=False, repr=False)

    def __post_init__(self) -> None:
        self._drained.set()

    def begin(self, tick: int, game_tick: int) -> int:
        self.tick_epoch += 1
        self.active = True
        self._closing = False
        self.tick = tick
        self.game_tick = game_tick
        self.actions = []
        self.outcomes = []
        self.summary = ""
        self.extras = {}
        self.turn_done = asyncio.Event()
        self._inflight_writes = 0
        self._drained = asyncio.Event()
        self._drained.set()
        self._write_lock = asyncio.Lock()
        self._last_step_result = None
        return self.tick_epoch

    def require_active(self) -> None:
        if not self.active or self._closing:
            raise NoActiveTickError(
                "No tick is in progress — the environment is between turns. "
                "Wait for the next prompt before acting.",
            )

    def begin_closing(self) -> None:
        """Synchronously fence out new writes while draining in-flight ones."""
        self._closing = True

    @asynccontextmanager
    async def write_slot(self) -> AsyncIterator[int]:
        """Serialize and fence one write against ``begin_closing`` / ``finish``.

        Checking ``active`` and ``_closing`` both before awaiting the lock and
        again while holding it guarantees that no write enters RIMAPI after a
        tick closes, while already-entered writes stay counted until drained.
        """
        self.require_active()
        async with self._write_lock:
            self.require_active()
            epoch = self.tick_epoch
            self._inflight_writes += 1
            self._drained.clear()
            try:
                yield epoch
            finally:
                self._inflight_writes -= 1
                if self._inflight_writes == 0:
                    self._drained.set()

    def record(self, action: Action, outcome: ActionOutcome | None) -> None:
        self.require_active()
        self.actions.append(action)
        if outcome is not None:
            self.outcomes.append(outcome)

    def record_for_epoch(
        self, epoch: int, action: Action, outcome: ActionOutcome | None,
    ) -> None:
        """Record an already-entered write under its captured ``tick_epoch``.

        Allowed while ``_closing`` is True so a write that reached RIMAPI before
        a turn ended or timed out is still accounted for in its exact tick.
        """
        if not self.active or epoch != self.tick_epoch:
            raise NoActiveTickError(
                f"Write epoch {epoch} no longer active (current epoch {self.tick_epoch}).",
            )
        self.actions.append(action)
        if outcome is not None:
            self.outcomes.append(outcome)

    def end_turn(self, summary: str = "") -> None:
        if summary:
            self.summary = summary
        self.turn_done.set()

    def finish(self) -> StepResult:
        """Close the tick and package what happened as a StepResult."""
        if (
            not self.active
            and not self._closing
            and self._last_step_result is not None
            and self._finished_epoch == self.tick_epoch
        ):
            return self._last_step_result

        closed_epoch = self.tick_epoch
        self.active = False
        self._closing = False
        self.tick_epoch += 1

        executed = sum(1 for o in self.outcomes if o.success)
        failed = len(self.outcomes) - executed
        plan = ActionPlan(
            role=self.harness_name,
            tick=self.game_tick,
            actions=list(self.actions),
            summary=self.summary or f"{len(self.actions)} tool call(s)",
        )
        execution = ExecutionResult(
            executed=executed,
            failed=failed,
            total=len(self.outcomes),
            outcomes=tuple(self.outcomes),
        )
        result = StepResult(
            plan=plan,
            execution=execution,
            proposals=(plan,),
            extras={
                "turn_ended": self.turn_done.is_set(),
                "tick_epoch": closed_epoch,
                "fenced_writes": len(self.outcomes),
                **self.extras,
            },
        )
        self._last_step_result = result
        self._finished_epoch = self.tick_epoch
        return result

    async def drain_and_finish(self, *, drain_timeout_s: float = 5.0) -> StepResult:
        """Fence new writes, drain in-flight writes, then close idempotently."""
        if (
            not self.active
            and not self._closing
            and self._last_step_result is not None
            and self._finished_epoch == self.tick_epoch
        ):
            return self._last_step_result

        self.begin_closing()
        if self._inflight_writes > 0:
            try:
                await asyncio.wait_for(self._drained.wait(), timeout=drain_timeout_s)
            except asyncio.TimeoutError:
                logger.error(
                    "TickLedger drain timed out after %.2fs with %d write(s) still in flight "
                    "(tick=%d, epoch=%d)",
                    drain_timeout_s, self._inflight_writes, self.tick, self.tick_epoch,
                )
                self.extras["drain_timed_out"] = True
        return self.finish()
