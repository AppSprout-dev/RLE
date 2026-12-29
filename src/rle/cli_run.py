"""Shared CLI flags for ScenarioBrief mode and replay-bundle recording.

``--brief-mode`` defaults to ``full`` so published-result comparability is
unchanged until a calibrated full-vs-delta comparison is signed off.
``--replay-bundle`` turns on ``ReplayRecorder`` for real runs.
"""

from __future__ import annotations

import argparse
from pathlib import Path
from typing import Any

from rle.harness.registry import HarnessOptionsError, get_plugin
from rle.scenarios.schema import ScenarioConfig
from rle.tracking.metadata import collect_metadata
from rle.tracking.replay import ReplayBundle, ReplayRecorder, save_replay_bundle

BRIEF_MODES: tuple[str, ...] = ("full", "delta")


def add_eval_run_args(parser: argparse.ArgumentParser) -> None:
    """Register ``--brief-mode`` and ``--replay-bundle`` on a run CLI."""
    parser.add_argument(
        "--brief-mode",
        choices=BRIEF_MODES,
        default="full",
        help=(
            "ScenarioBrief encoding for MCP harnesses: 'full' (default, "
            "comparable with published results) or 'delta' (keyframes plus "
            "compact state diffs). Default stays 'full'."
        ),
    )
    parser.add_argument(
        "--replay-bundle",
        default=None,
        metavar="PATH",
        help=(
            "Record a Keyframe+Delta replay bundle. PATH may be a .json file "
            "(single-run) or a directory (one bundle per harness/scenario/run)."
        ),
    )


def apply_brief_mode(
    harness_name: str,
    options: dict[str, Any],
    brief_mode: str,
) -> dict[str, Any]:
    """Merge ``--brief-mode`` into harness options when the schema supports it."""
    if brief_mode not in BRIEF_MODES:
        raise HarnessOptionsError(
            f"--brief-mode must be one of {BRIEF_MODES}, got {brief_mode!r}",
        )
    plugin = get_plugin(harness_name)
    supports = "brief_mode" in plugin.option_schema().model_fields
    merged = dict(options)
    if not supports:
        if brief_mode != "full":
            raise HarnessOptionsError(
                f"--brief-mode {brief_mode!r} requires a harness that serves "
                f"ScenarioBrief (got {harness_name!r})",
            )
        return merged
    if brief_mode != "full":
        merged["brief_mode"] = brief_mode
    elif "brief_mode" not in merged:
        merged["brief_mode"] = "full"
    return merged


def replay_output_path(
    dest: Path,
    *,
    harness: str,
    scenario_slug: str,
    run_id: int = 0,
    multi: bool = False,
) -> Path:
    """Resolve the JSON path for one recorded run."""
    if dest.suffix.lower() == ".json" and not multi:
        return dest
    if dest.suffix.lower() == ".json":
        name = f"{dest.stem}_{harness}_{scenario_slug}_run{run_id + 1}.json"
        return dest.parent / name
    name = f"{harness}_{scenario_slug}"
    if multi or run_id:
        name = f"{name}_run{run_id + 1}"
    return dest / f"{name}_replay.json"


def make_replay_recorder(
    *,
    scenario: ScenarioConfig,
    harness: str,
    model: str,
    seed: int | None,
    routing_mode: str = "direct",
    initial_wealth: float = 0.0,
) -> ReplayRecorder:
    """Build a recorder whose metadata matches the live run."""
    meta = collect_metadata(random_seed=seed)
    git_commit = meta.get("git_commit")
    return ReplayRecorder(
        scenario=scenario.name,
        harness=harness,
        model=model,
        seed=seed,
        initial_population=scenario.initial_population,
        initial_wealth=initial_wealth,
        scoring_weights=scenario.scoring_weights or None,
        routing_mode=routing_mode,
        git_commit=str(git_commit) if git_commit else "",
        save_sha256=scenario.save_sha256,
    )


def persist_replay_bundle(recorder: ReplayRecorder, path: Path) -> ReplayBundle:
    """Write the finished bundle and return it for callers that want the hash."""
    bundle = recorder.build_bundle()
    save_replay_bundle(bundle, path)
    return bundle
