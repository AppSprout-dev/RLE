"""Deterministic offline re-scorer for Keyframe + Delta ``ReplayBundle`` files.

Mirrors ``RLEGameLoop.run_tick()``'s exact ordering:
1. Record draft responses against previously seen threats.
2. Compute ``CompositeScorer.score(state, metric_context)``.
3. Append ``TickResult`` / ``GameState`` / newly seen threats to ``metric_context``.

This guarantees ``delta == 0.0`` reproduction against live scores without
re-running any model or RIMAPI instance.
"""

from __future__ import annotations

from pydantic import BaseModel, ConfigDict

from rle.agents.actions import ActionPlan, ExecutionResult, resolve_endpoint
from rle.orchestration.game_loop import TickResult
from rle.scoring.composite import CompositeScorer
from rle.scoring.metrics import MetricContext
from rle.tracking.replay import (
    ReplayBundle,
    iter_reconstructed_ticks,
    verify_replay_bundle,
)


class RescoreTickReport(BaseModel):
    """Per-tick comparison between recorded and offline-rescored values."""

    model_config = ConfigDict(frozen=True)

    tick_index: int
    recorded_composite: float | None
    rescored_composite: float
    delta: float
    metrics: dict[str, float]


class RescoreReport(BaseModel):
    """Aggregate result of offline re-scoring an entire ``ReplayBundle``."""

    model_config = ConfigDict(frozen=True)

    bundle_sha256: str
    scoring_version: str
    tick_count: int
    exact_match: bool
    max_abs_delta: float
    final_recorded_composite: float | None
    final_rescored_composite: float | None
    ticks: tuple[RescoreTickReport, ...]


def rescore_bundle(
    bundle: ReplayBundle,
    *,
    weights: dict[str, float] | None = None,
    verify_hashes: bool = True,
) -> RescoreReport:
    """Re-score every tick in ``bundle`` deterministically offline."""
    if verify_hashes:
        verify_replay_bundle(bundle)

    scorer = CompositeScorer(weights or bundle.metadata.scoring_weights or None)
    ctx = MetricContext(
        initial_population=bundle.metadata.initial_population,
        initial_wealth=bundle.metadata.initial_wealth,
    )

    tick_reports: list[RescoreTickReport] = []
    max_abs_delta = 0.0
    exact_match = True

    for rec, state in iter_reconstructed_ticks(bundle):
        outcomes = tuple(a.to_outcome() for a in rec.actions)
        exec_result = ExecutionResult(
            executed=rec.executed,
            failed=rec.failed,
            total=rec.total,
            outcomes=outcomes,
        )

        # Mirror RLEGameLoop step 4a: record draft response BEFORE scoring.
        drafted = any(
            o.success
            and resolve_endpoint(o.action_type) == "draft"
            and o.parameters.get("is_drafted", True) is not False
            for o in exec_result.outcomes
        )
        if drafted:
            for threat in ctx.threats_seen:
                seen = ctx.threat_seen_tick.get(threat.threat_id, rec.tick_index)
                ctx.first_draft_tick.setdefault(
                    threat.threat_id, max(0, rec.tick_index - seen),
                )

        # Mirror RLEGameLoop step 5: score BEFORE appending current tick.
        snap = scorer.score(state, ctx)

        recorded = rec.score_composite
        delta = 0.0 if recorded is None else round(snap.composite - recorded, 6)
        abs_delta = abs(delta)
        if abs_delta > max_abs_delta:
            max_abs_delta = abs_delta
        if recorded is not None and abs_delta != 0.0:
            exact_match = False

        tick_reports.append(
            RescoreTickReport(
                tick_index=rec.tick_index,
                recorded_composite=recorded,
                rescored_composite=snap.composite,
                delta=delta,
                metrics=dict(snap.metrics),
            ),
        )

        # Mirror RLEGameLoop step 10: update metric context AFTER scoring.
        result = TickResult(
            tick=state.colony.tick,
            day=state.colony.day,
            macro_time=rec.macro_time,
            plan=ActionPlan(
                role=rec.harness or bundle.metadata.harness,
                tick=state.colony.tick,
                actions=[],
                summary=rec.summary,
            ),
            execution=exec_result,
            score=snap,
            harness=rec.harness or bundle.metadata.harness,
            step_latency_s=rec.cost.latency_s,
        )
        ctx.tick_results.append(result)
        ctx.state_history.append(state)
        already_drafted = any(c.is_drafted for c in state.colonists)
        seen_ids = {t.threat_id for t in ctx.threats_seen}
        for threat in state.threats:
            if threat.enemy_count <= 0 and threat.threat_level <= 0.0:
                continue
            if threat.threat_id in seen_ids:
                continue
            ctx.threats_seen.append(threat)
            ctx.threat_seen_tick[threat.threat_id] = rec.tick_index
            if already_drafted:
                ctx.first_draft_tick[threat.threat_id] = 0

    return RescoreReport(
        bundle_sha256=bundle.bundle_sha256,
        scoring_version=bundle.metadata.scoring_version,
        tick_count=len(tick_reports),
        exact_match=exact_match,
        max_abs_delta=max_abs_delta,
        final_recorded_composite=(
            tick_reports[-1].recorded_composite if tick_reports else None
        ),
        final_rescored_composite=(
            tick_reports[-1].rescored_composite if tick_reports else None
        ),
        ticks=tuple(tick_reports),
    )
