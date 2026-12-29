"""Keyframe + Delta Replay Bundle (Issue #86), verification, and ATIF v2.0 exporter.

Provides:
- Canonical per-tick SHA-256 ``state_hash`` over normalized ``GameState``
  (volatile wall-clock ``timestamp`` excluded so offline replays match bit-for-bit).
- Lossless Keyframe + Delta encoding (full snapshot every ``K`` ticks, compact
  recursive JSON diffs in between) for fast scrubbable viewers and small HF artifacts.
- Fail-closed proof-receipt discipline: any object carrying ``reasoning_trace``
  or ``reasoning_traces`` raises ``ReplayVerificationError``.
- ATIF v2.0-aligned trajectory exporter (Pydantic-validated, ``extra="forbid"``).
"""

from __future__ import annotations

import copy
import hashlib
import json
from collections.abc import Iterator, Sequence
from pathlib import Path
from typing import TYPE_CHECKING, Any, Literal

from pydantic import BaseModel, ConfigDict, Field

from rle.agents.actions import ActionOutcome
from rle.rimapi.schemas import GameState
from rle.scoring.composite import DEFAULT_WEIGHTS, ScoreSnapshot
from rle.tracking.metadata import SCORING_VERSION

if TYPE_CHECKING:
    from rle.orchestration.game_loop import TickResult

REPLAY_FORMAT_VERSION = "1.0"
ATIF_VERSION = "2.0"
FORBIDDEN_COT_KEYS: frozenset[str] = frozenset({"reasoning_trace", "reasoning_traces"})
_DELETE_SENTINEL = "__rle_deleted__"


class ReplayVerificationError(ValueError):
    """Raised when a replay bundle fails hash, schema, or fail-closed CoT checks."""


def assert_no_cot_keys(obj: Any, path: str = "$") -> None:
    """Recursively reject ``reasoning_trace`` / ``reasoning_traces`` anywhere in ``obj``."""
    if isinstance(obj, dict):
        for key, value in obj.items():
            if str(key) in FORBIDDEN_COT_KEYS:
                raise ReplayVerificationError(
                    f"Forbidden chain-of-thought key {key!r} at {path}: "
                    "chain-of-thought is narrative, not proof.",
                )
            assert_no_cot_keys(value, f"{path}.{key}")
    elif isinstance(obj, list):
        for idx, item in enumerate(obj):
            assert_no_cot_keys(item, f"{path}[{idx}]")


def canonical_state_dict(state: GameState | dict[str, Any]) -> dict[str, Any]:
    """JSON-normalized colony snapshot with volatile wall-clock ``timestamp`` zeroed."""
    raw = state.model_dump(mode="json") if isinstance(state, GameState) else copy.deepcopy(state)
    raw["timestamp"] = 0.0
    return raw


def canonical_json(obj: Any) -> str:
    return json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)


def canonical_state_hash(state: GameState | dict[str, Any]) -> str:
    """SHA-256 hex digest of a canonical colony snapshot."""
    return hashlib.sha256(
        canonical_json(canonical_state_dict(state)).encode("utf-8"),
    ).hexdigest()


def compute_state_diff(prev: dict[str, Any], curr: dict[str, Any]) -> dict[str, Any]:
    """Compute a compact, lossless recursive JSON diff from ``prev`` to ``curr``."""
    patch: dict[str, Any] = {}
    for key in prev:
        if key not in curr:
            patch[key] = {_DELETE_SENTINEL: True}
    for key, curr_val in curr.items():
        if key not in prev:
            patch[key] = copy.deepcopy(curr_val)
        else:
            prev_val = prev[key]
            if isinstance(prev_val, dict) and isinstance(curr_val, dict):
                sub = compute_state_diff(prev_val, curr_val)
                if sub:
                    patch[key] = sub
            elif prev_val != curr_val:
                patch[key] = copy.deepcopy(curr_val)
    return patch


def apply_state_diff(prev: dict[str, Any], diff: dict[str, Any]) -> dict[str, Any]:
    """Apply a patch produced by ``compute_state_diff`` to ``prev``."""
    out = copy.deepcopy(prev)
    for key, val in diff.items():
        if isinstance(val, dict) and val.get(_DELETE_SENTINEL) is True and len(val) == 1:
            out.pop(key, None)
        elif (
            isinstance(val, dict)
            and key in out
            and isinstance(out[key], dict)
            and not (val.get(_DELETE_SENTINEL) is True and len(val) == 1)
        ):
            out[key] = apply_state_diff(out[key], val)
        else:
            out[key] = copy.deepcopy(val)
    return out


class ReplayActionRecord(BaseModel):
    """Per-action outcome recorded inside a keyframe or delta tick."""

    model_config = ConfigDict(frozen=True)

    action_type: str
    endpoint: str
    target_colonist_id: str | None = None
    success: bool
    error: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)

    @classmethod
    def from_outcome(cls, outcome: ActionOutcome) -> ReplayActionRecord:
        return cls(
            action_type=outcome.action_type,
            endpoint=outcome.endpoint,
            target_colonist_id=outcome.target_colonist_id,
            success=outcome.success,
            error=outcome.error,
            parameters=copy.deepcopy(outcome.parameters),
        )

    def to_outcome(self) -> ActionOutcome:
        return ActionOutcome(
            action_type=self.action_type,
            endpoint=self.endpoint,
            target_colonist_id=self.target_colonist_id,
            success=self.success,
            error=self.error,
            parameters=copy.deepcopy(self.parameters),
        )


class ReplayCostRecord(BaseModel):
    """Per-tick cost and latency provenance attached to a replay record."""

    model_config = ConfigDict(frozen=True)

    latency_s: float = 0.0
    cost_usd: float | None = None
    buyer_cost_micro: int | None = None
    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    request_id: str | None = None
    provider_pin: str | None = None
    routing_mode: str = "direct"


class ReplayMetadata(BaseModel):
    """Top-level metadata required to verify and offline re-score a replay bundle."""

    model_config = ConfigDict(frozen=True)

    format_version: str = REPLAY_FORMAT_VERSION
    scoring_version: str = SCORING_VERSION
    scenario: str
    harness: str
    model: str
    seed: int | None = None
    keyframe_interval: int = Field(default=5, ge=1)
    initial_population: int = 3
    initial_wealth: float = 0.0
    scoring_weights: dict[str, float] = Field(default_factory=lambda: dict(DEFAULT_WEIGHTS))
    routing_mode: str = "direct"
    git_commit: str = ""
    save_sha256: str | None = None


class KeyframeRecord(BaseModel):
    """Full colony state snapshot emitted at tick 0 and every ``K`` ticks."""

    model_config = ConfigDict(frozen=True)

    record_type: Literal["keyframe"] = "keyframe"
    tick_index: int
    game_tick: int
    day: int
    macro_time: float
    state_hash: str
    colony_snapshot: dict[str, Any]
    actions: tuple[ReplayActionRecord, ...] = ()
    executed: int = 0
    failed: int = 0
    total: int = 0
    score_composite: float | None = None
    score_metrics: dict[str, float] = Field(default_factory=dict)
    score_delta: dict[str, float] = Field(default_factory=dict)
    cost: ReplayCostRecord = Field(default_factory=ReplayCostRecord)
    harness: str = ""
    summary: str = ""


class DeltaRecord(BaseModel):
    """Compact state diff + action outcomes + score deltas between keyframes."""

    model_config = ConfigDict(frozen=True)

    record_type: Literal["delta"] = "delta"
    tick_index: int
    base_tick_index: int
    game_tick: int
    day: int
    macro_time: float
    state_hash: str
    state_patch: dict[str, Any]
    actions: tuple[ReplayActionRecord, ...] = ()
    executed: int = 0
    failed: int = 0
    total: int = 0
    score_composite: float | None = None
    score_metrics: dict[str, float] = Field(default_factory=dict)
    score_delta: dict[str, float] = Field(default_factory=dict)
    cost: ReplayCostRecord = Field(default_factory=ReplayCostRecord)
    harness: str = ""
    summary: str = ""


ReplayRecord = KeyframeRecord | DeltaRecord


class ReplayBundle(BaseModel):
    """Versioned, hash-sealed keyframe+delta replay bundle."""

    model_config = ConfigDict(frozen=True)

    metadata: ReplayMetadata
    records: tuple[ReplayRecord, ...]
    bundle_sha256: str


def compute_bundle_sha256(
    metadata: ReplayMetadata,
    records: Sequence[ReplayRecord],
) -> str:
    payload = {
        "metadata": metadata.model_dump(mode="json"),
        "records": [r.model_dump(mode="json") for r in records],
    }
    return hashlib.sha256(canonical_json(payload).encode("utf-8")).hexdigest()


def _compute_score_delta(
    prev: ScoreSnapshot | None,
    curr: ScoreSnapshot | None,
) -> dict[str, float]:
    if curr is None:
        return {}
    if prev is None:
        return {
            "composite": 0.0,
            **{k: 0.0 for k in sorted(curr.metrics)},
        }
    delta: dict[str, float] = {
        "composite": round(curr.composite - prev.composite, 6),
    }
    for key in sorted(set(prev.metrics) | set(curr.metrics)):
        delta[key] = round(curr.metrics.get(key, 0.0) - prev.metrics.get(key, 0.0), 6)
    return delta


def _cost_from_result(result: TickResult, default_routing_mode: str) -> ReplayCostRecord:
    extras = result.extras or {}
    raw_cost = extras.get("cost_usd")
    cost_usd = float(raw_cost) if isinstance(raw_cost, (int, float)) else None
    raw_micro = extras.get("buyer_cost_micro")
    buyer_micro = (
        int(raw_micro)
        if isinstance(raw_micro, int) and not isinstance(raw_micro, bool)
        else None
    )
    req_id = extras.get("request_id")
    if not isinstance(req_id, str):
        req_ids = extras.get("request_ids")
        if isinstance(req_ids, list) and req_ids:
            req_id = str(req_ids[0])
        else:
            req_id = None
    pin = extras.get("provider_pin")
    return ReplayCostRecord(
        latency_s=result.step_latency_s,
        cost_usd=cost_usd,
        buyer_cost_micro=buyer_micro,
        request_id=req_id,
        provider_pin=str(pin) if isinstance(pin, str) and pin else None,
        routing_mode=str(extras.get("routing_mode") or default_routing_mode),
    )


class ReplayRecorder:
    """Incrementally records a run into a Keyframe + Delta ``ReplayBundle``."""

    def __init__(
        self,
        *,
        scenario: str,
        harness: str,
        model: str,
        seed: int | None = None,
        keyframe_interval: int = 5,
        initial_population: int = 3,
        initial_wealth: float = 0.0,
        scoring_weights: dict[str, float] | None = None,
        routing_mode: str = "direct",
        git_commit: str = "",
        save_sha256: str | None = None,
    ) -> None:
        self.metadata = ReplayMetadata(
            scenario=scenario,
            harness=harness,
            model=model,
            seed=seed,
            keyframe_interval=keyframe_interval,
            initial_population=initial_population,
            initial_wealth=initial_wealth,
            scoring_weights=dict(scoring_weights or DEFAULT_WEIGHTS),
            routing_mode=routing_mode,
            git_commit=git_commit,
            save_sha256=save_sha256,
        )
        self._records: list[ReplayRecord] = []
        self._prev_state: dict[str, Any] | None = None
        self._prev_score: ScoreSnapshot | None = None

    def record_tick(
        self,
        tick_index: int,
        state: GameState,
        result: TickResult,
        *,
        cost: ReplayCostRecord | None = None,
    ) -> ReplayRecord:
        curr_dict = canonical_state_dict(state)
        state_hash = hashlib.sha256(canonical_json(curr_dict).encode("utf-8")).hexdigest()
        actions = tuple(ReplayActionRecord.from_outcome(o) for o in result.execution.outcomes)
        score = result.score
        score_delta = _compute_score_delta(self._prev_score, score)
        cost_record = cost or _cost_from_result(result, self.metadata.routing_mode)

        is_keyframe = (
            self._prev_state is None
            or tick_index == 0
            or tick_index % self.metadata.keyframe_interval == 0
        )
        record: ReplayRecord
        if is_keyframe:
            record = KeyframeRecord(
                tick_index=tick_index,
                game_tick=state.colony.tick,
                day=state.colony.day,
                macro_time=result.macro_time,
                state_hash=state_hash,
                colony_snapshot=curr_dict,
                actions=actions,
                executed=result.execution.executed,
                failed=result.execution.failed,
                total=result.execution.total,
                score_composite=score.composite if score else None,
                score_metrics=dict(score.metrics) if score else {},
                score_delta=score_delta,
                cost=cost_record,
                harness=result.harness or self.metadata.harness,
                summary=result.plan.summary,
            )
        else:
            assert self._prev_state is not None
            patch = compute_state_diff(self._prev_state, curr_dict)
            record = DeltaRecord(
                tick_index=tick_index,
                base_tick_index=self._records[-1].tick_index,
                game_tick=state.colony.tick,
                day=state.colony.day,
                macro_time=result.macro_time,
                state_hash=state_hash,
                state_patch=patch,
                actions=actions,
                executed=result.execution.executed,
                failed=result.execution.failed,
                total=result.execution.total,
                score_composite=score.composite if score else None,
                score_metrics=dict(score.metrics) if score else {},
                score_delta=score_delta,
                cost=cost_record,
                harness=result.harness or self.metadata.harness,
                summary=result.plan.summary,
            )

        self._records.append(record)
        self._prev_state = curr_dict
        self._prev_score = score
        return record

    def build_bundle(self) -> ReplayBundle:
        digest = compute_bundle_sha256(self.metadata, self._records)
        return ReplayBundle(
            metadata=self.metadata,
            records=tuple(self._records),
            bundle_sha256=digest,
        )


def verify_replay_bundle(bundle_or_raw: ReplayBundle | dict[str, Any]) -> dict[str, Any]:
    """Verify hash integrity, reconstruction chain, and fail-closed CoT rules.

    Returns a deterministic verification receipt dict containing no CoT fields.
    Raises ``ReplayVerificationError`` on any violation.
    """
    if isinstance(bundle_or_raw, dict):
        assert_no_cot_keys(bundle_or_raw)
        try:
            bundle = ReplayBundle.model_validate(bundle_or_raw)
        except Exception as exc:
            raise ReplayVerificationError(f"Invalid replay bundle schema: {exc}") from exc
    else:
        assert_no_cot_keys(bundle_or_raw.model_dump(mode="json"))
        bundle = bundle_or_raw

    expected_bundle_hash = compute_bundle_sha256(bundle.metadata, bundle.records)
    if bundle.bundle_sha256 != expected_bundle_hash:
        raise ReplayVerificationError(
            f"bundle_sha256 mismatch: expected {expected_bundle_hash}, "
            f"got {bundle.bundle_sha256}",
        )

    prev_state: dict[str, Any] | None = None
    keyframes = 0
    deltas = 0
    for rec in bundle.records:
        if isinstance(rec, KeyframeRecord):
            keyframes += 1
            curr = canonical_state_dict(rec.colony_snapshot)
            digest = hashlib.sha256(canonical_json(curr).encode("utf-8")).hexdigest()
            if digest != rec.state_hash:
                raise ReplayVerificationError(
                    f"Keyframe tick {rec.tick_index} state_hash mismatch: "
                    f"expected {digest}, got {rec.state_hash}",
                )
            prev_state = curr
        else:
            deltas += 1
            if prev_state is None:
                raise ReplayVerificationError(
                    f"Delta tick {rec.tick_index} appears before any keyframe",
                )
            curr = apply_state_diff(prev_state, rec.state_patch)
            digest = hashlib.sha256(canonical_json(curr).encode("utf-8")).hexdigest()
            if digest != rec.state_hash:
                raise ReplayVerificationError(
                    f"Delta tick {rec.tick_index} reconstructed state_hash mismatch: "
                    f"expected {digest}, got {rec.state_hash}",
                )
            prev_state = curr

    return {
        "verified": True,
        "format_version": bundle.metadata.format_version,
        "scoring_version": bundle.metadata.scoring_version,
        "bundle_sha256": bundle.bundle_sha256,
        "tick_count": len(bundle.records),
        "keyframe_count": keyframes,
        "delta_count": deltas,
        "keyframe_interval": bundle.metadata.keyframe_interval,
        "cot_keys_absent": True,
    }


def iter_reconstructed_ticks(
    bundle: ReplayBundle,
) -> Iterator[tuple[ReplayRecord, GameState]]:
    """Yield ``(record, GameState)`` for every tick in ``bundle``."""
    prev_state: dict[str, Any] | None = None
    for rec in bundle.records:
        if isinstance(rec, KeyframeRecord):
            curr = canonical_state_dict(rec.colony_snapshot)
        else:
            if prev_state is None:
                raise ReplayVerificationError(
                    f"Delta tick {rec.tick_index} appears before any keyframe",
                )
            curr = apply_state_diff(prev_state, rec.state_patch)
        prev_state = curr
        yield rec, GameState.model_validate(curr)


def seek_state(bundle: ReplayBundle, tick_index: int) -> GameState:
    """Jump to the latest keyframe at or before ``tick_index`` and roll forward."""
    if not bundle.records:
        raise ReplayVerificationError("Replay bundle contains no records")
    target_pos: int | None = None
    keyframe_pos: int | None = None
    for idx, rec in enumerate(bundle.records):
        if rec.tick_index <= tick_index and isinstance(rec, KeyframeRecord):
            keyframe_pos = idx
        if rec.tick_index == tick_index:
            target_pos = idx
            break
    if target_pos is None:
        raise KeyError(f"tick_index {tick_index} not found in replay bundle")
    if keyframe_pos is None:
        raise ReplayVerificationError(
            f"No keyframe found at or before tick_index {tick_index}",
        )
    kf = bundle.records[keyframe_pos]
    assert isinstance(kf, KeyframeRecord)
    curr = canonical_state_dict(kf.colony_snapshot)
    for rec in bundle.records[keyframe_pos + 1: target_pos + 1]:
        assert isinstance(rec, DeltaRecord)
        curr = apply_state_diff(curr, rec.state_patch)
    return GameState.model_validate(curr)


def save_replay_bundle(bundle: ReplayBundle, path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    raw = bundle.model_dump(mode="json")
    assert_no_cot_keys(raw)
    path.write_text(json.dumps(raw, indent=2), encoding="utf-8")
    return path


def load_replay_bundle(path: Path, *, verify: bool = True) -> ReplayBundle:
    raw = json.loads(path.read_text(encoding="utf-8"))
    if not isinstance(raw, dict):
        raise ReplayVerificationError("Replay bundle JSON must be an object")
    assert_no_cot_keys(raw)
    bundle = ReplayBundle.model_validate(raw)
    if verify:
        verify_replay_bundle(raw)
    return bundle


# ---------------------------------------------------------------------------
# ATIF v2.0-aligned trajectory exporter (strict, no CoT fields)
# ---------------------------------------------------------------------------


class AtifAgent(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    name: str
    model_name: str
    extra: dict[str, Any] = Field(default_factory=dict)


class AtifToolCall(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    tool_call_id: str
    function_name: str
    arguments: dict[str, Any] = Field(default_factory=dict)


class AtifObservationResult(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    source_call_id: str
    content: str


class AtifObservation(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    results: tuple[AtifObservationResult, ...] = ()


class AtifStepMetrics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    prompt_tokens: int = 0
    completion_tokens: int = 0
    reasoning_tokens: int = 0
    cost_usd: float | None = None
    buyer_cost_micro: int | None = None
    latency_s: float = 0.0
    extra: dict[str, Any] = Field(default_factory=dict)


class AtifStep(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    step_id: int
    source: Literal["agent", "system"] = "agent"
    message: str
    tool_calls: tuple[AtifToolCall, ...] = ()
    observation: AtifObservation | None = None
    metrics: AtifStepMetrics | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class AtifFinalMetrics(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    total_steps: int
    total_prompt_tokens: int
    total_completion_tokens: int
    total_reasoning_tokens: int
    total_cost_usd: float | None = None
    final_composite_score: float | None = None
    extra: dict[str, Any] = Field(default_factory=dict)


class AtifTrajectory(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")

    schema_version: Literal["ATIF-v2.0"] = "ATIF-v2.0"
    session_id: str
    agent: AtifAgent
    steps: tuple[AtifStep, ...]
    final_metrics: AtifFinalMetrics
    extra: dict[str, Any] = Field(default_factory=dict)


def export_atif_v2(
    bundle: ReplayBundle,
    *,
    session_id: str | None = None,
) -> AtifTrajectory:
    """Convert a verified ``ReplayBundle`` into an ATIF v2.0-aligned trajectory."""
    verify_replay_bundle(bundle)
    sid = session_id or f"rle-{bundle.bundle_sha256[:16]}"
    steps: list[AtifStep] = []
    total_prompt = total_completion = total_reasoning = 0
    total_cost = 0.0
    has_cost = False
    final_composite: float | None = None

    for rec in bundle.records:
        tool_calls: list[AtifToolCall] = []
        obs_results: list[AtifObservationResult] = []
        for idx, act in enumerate(rec.actions):
            call_id = f"t{rec.tick_index}_a{idx}"
            args: dict[str, Any] = {"parameters": dict(act.parameters)}
            if act.target_colonist_id is not None:
                args["target_colonist_id"] = act.target_colonist_id
            tool_calls.append(
                AtifToolCall(
                    tool_call_id=call_id,
                    function_name=act.action_type,
                    arguments=args,
                ),
            )
            obs_results.append(
                AtifObservationResult(
                    source_call_id=call_id,
                    content=canonical_json({
                        "ok": act.success,
                        "endpoint": act.endpoint,
                        "error": act.error,
                    }),
                ),
            )

        total_prompt += rec.cost.prompt_tokens
        total_completion += rec.cost.completion_tokens
        total_reasoning += rec.cost.reasoning_tokens
        if rec.cost.cost_usd is not None:
            total_cost += rec.cost.cost_usd
            has_cost = True
        elif rec.cost.buyer_cost_micro is not None:
            total_cost += rec.cost.buyer_cost_micro / 1_000_000.0
            has_cost = True
        if rec.score_composite is not None:
            final_composite = rec.score_composite

        steps.append(
            AtifStep(
                step_id=rec.tick_index,
                source="agent",
                message=rec.summary or f"tick {rec.tick_index} ({rec.executed}/{rec.total} ok)",
                tool_calls=tuple(tool_calls),
                observation=AtifObservation(results=tuple(obs_results)) if obs_results else None,
                metrics=AtifStepMetrics(
                    prompt_tokens=rec.cost.prompt_tokens,
                    completion_tokens=rec.cost.completion_tokens,
                    reasoning_tokens=rec.cost.reasoning_tokens,
                    cost_usd=rec.cost.cost_usd,
                    buyer_cost_micro=rec.cost.buyer_cost_micro,
                    latency_s=rec.cost.latency_s,
                    extra={
                        "request_id": rec.cost.request_id,
                        "provider_pin": rec.cost.provider_pin,
                        "routing_mode": rec.cost.routing_mode,
                    },
                ),
                extra={
                    "record_type": rec.record_type,
                    "game_tick": rec.game_tick,
                    "day": rec.day,
                    "state_hash": rec.state_hash,
                    "score_composite": rec.score_composite,
                    "score_delta": dict(rec.score_delta),
                },
            ),
        )

    trajectory = AtifTrajectory(
        session_id=sid,
        agent=AtifAgent(
            name=bundle.metadata.harness,
            model_name=bundle.metadata.model,
            extra={"routing_mode": bundle.metadata.routing_mode},
        ),
        steps=tuple(steps),
        final_metrics=AtifFinalMetrics(
            total_steps=len(steps),
            total_prompt_tokens=total_prompt,
            total_completion_tokens=total_completion,
            total_reasoning_tokens=total_reasoning,
            total_cost_usd=round(total_cost, 6) if has_cost else None,
            final_composite_score=final_composite,
            extra={"scoring_version": bundle.metadata.scoring_version},
        ),
        extra={
            "scenario": bundle.metadata.scenario,
            "seed": bundle.metadata.seed,
            "bundle_sha256": bundle.bundle_sha256,
            "format_version": bundle.metadata.format_version,
        },
    )
    assert_no_cot_keys(trajectory.model_dump(mode="json"))
    return trajectory


def save_atif_v2(bundle: ReplayBundle, path: Path, *, session_id: str | None = None) -> Path:
    trajectory = export_atif_v2(bundle, session_id=session_id)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(trajectory.model_dump_json(indent=2), encoding="utf-8")
    return path
