"""CLI wiring for --brief-mode and --replay-bundle on the run entrypoints."""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

import pytest

from rle.cli_run import (
    add_eval_run_args,
    apply_brief_mode,
    make_replay_recorder,
    persist_replay_bundle,
    replay_output_path,
)
from rle.config import RLEConfig
from rle.harness.protocol import HarnessContext
from rle.harness.registry import HarnessOptionsError, create_harness
from rle.orchestration.game_loop import RLEGameLoop
from rle.rimapi.client import RimAPIClient
from rle.scenarios.loader import list_scenarios
from rle.scoring.composite import CompositeScorer
from rle.testing.mock_rimapi import MockRimAPI
from rle.tracking.replay import load_replay_bundle, verify_replay_bundle

ROOT = Path(__file__).resolve().parents[2]
pytest.importorskip("mcp")


def _parser_with_eval_flags() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    add_eval_run_args(parser)
    return parser


class TestEvalCliFlags:
    def test_defaults_keep_full_briefs_and_replay_off(self) -> None:
        args = _parser_with_eval_flags().parse_args([])
        assert args.brief_mode == "full"
        assert args.replay_bundle is None

    def test_parses_delta_and_replay_path(self) -> None:
        args = _parser_with_eval_flags().parse_args([
            "--brief-mode", "delta",
            "--replay-bundle", "out/replay.json",
        ])
        assert args.brief_mode == "delta"
        assert args.replay_bundle == "out/replay.json"

    def test_run_benchmark_help_lists_flags(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "run_benchmark.py"), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "--brief-mode" in proc.stdout
        assert "--replay-bundle" in proc.stdout
        assert "{full,delta}" in proc.stdout or "full" in proc.stdout

    def test_run_scenario_help_lists_flags(self) -> None:
        proc = subprocess.run(
            [sys.executable, str(ROOT / "scripts" / "run_scenario.py"), "--help"],
            check=True,
            capture_output=True,
            text=True,
        )
        assert "--brief-mode" in proc.stdout
        assert "--replay-bundle" in proc.stdout

    def test_apply_brief_mode_sets_delta_on_mcp_harness(self) -> None:
        merged = apply_brief_mode("raw-openrouter", {}, "delta")
        assert merged["brief_mode"] == "delta"
        kept = apply_brief_mode("raw-grok", {"brief_mode": "delta"}, "full")
        assert kept["brief_mode"] == "delta"
        defaulted = apply_brief_mode("raw-openrouter", {}, "full")
        assert defaulted["brief_mode"] == "full"

    def test_apply_brief_mode_rejects_delta_on_baseline(self) -> None:
        with pytest.raises(HarnessOptionsError, match="ScenarioBrief"):
            apply_brief_mode("baseline", {}, "delta")
        assert apply_brief_mode("baseline", {}, "full") == {}

    def test_replay_output_path_file_vs_directory(self, tmp_path: Path) -> None:
        single = replay_output_path(
            tmp_path / "run.json",
            harness="raw-openrouter",
            scenario_slug="crashlanded",
        )
        assert single == tmp_path / "run.json"
        multi = replay_output_path(
            tmp_path / "bundles",
            harness="baseline",
            scenario_slug="crashlanded",
            run_id=1,
            multi=True,
        )
        assert multi == tmp_path / "bundles" / "baseline_crashlanded_run2_replay.json"
        multi_file = replay_output_path(
            tmp_path / "cli_replay.json",
            harness="raw-openrouter",
            scenario_slug="crashlanded",
            run_id=0,
            multi=True,
        )
        assert multi_file == tmp_path / "cli_replay_raw-openrouter_crashlanded_run1.json"


class TestFlagsReachTheLoop:
    async def test_delta_brief_mode_and_replay_recorder_on_smoke_harness(
        self, tmp_path: Path,
    ) -> None:
        scenario = list_scenarios()[0]
        mock = MockRimAPI(stateful=True, seed=7)
        recorder = make_replay_recorder(
            scenario=scenario,
            harness="raw-openrouter",
            model="offline-fixture",
            seed=7,
        )
        async with RimAPIClient("http://mock") as client:
            mock.attach(client)
            cfg = RLEConfig(tick_interval=0.0)
            ctx = HarnessContext(
                config=cfg,
                client=client,
                scenario=scenario,
                initial_population=scenario.initial_population,
                smoke=True,
            )
            harness = create_harness(
                "raw-openrouter",
                ctx,
                apply_brief_mode("raw-openrouter", {}, "delta"),
                smoke=True,
            )
            loop = RLEGameLoop(
                cfg,
                client,
                harness=harness,
                harness_context=ctx,
                scorer=CompositeScorer(),
                scenario=scenario,
                initial_population=scenario.initial_population,
                replay_recorder=recorder,
            )
            await loop.run(max_ticks=3)

        assert harness.options.brief_mode == "delta"  # type: ignore[attr-defined]
        prev = harness._prev_brief  # type: ignore[attr-defined]
        assert prev is not None
        assert prev.brief_mode == "delta"
        bundle_path = tmp_path / "smoke_replay.json"
        persist_replay_bundle(recorder, bundle_path)
        loaded = load_replay_bundle(bundle_path, verify=True)
        verify_replay_bundle(loaded)
        assert len(loaded.records) == 3
        assert loaded.metadata.harness == "raw-openrouter"

    def test_run_benchmark_smoke_records_replay_bundle(self, tmp_path: Path) -> None:
        bundle = tmp_path / "cli_replay.json"
        out = tmp_path / "out"
        proc = subprocess.run(
            [
                sys.executable,
                str(ROOT / "scripts" / "run_benchmark.py"),
                "--smoke-test",
                "--ticks", "2",
                "--harness", "raw-openrouter",
                "--brief-mode", "delta",
                "--replay-bundle", str(bundle),
                "--output", str(out),
                "--seed", "3",
            ],
            check=False,
            capture_output=True,
            text=True,
            cwd=str(ROOT),
        )
        assert proc.returncode == 0, proc.stdout + proc.stderr
        written = sorted(tmp_path.glob("cli_replay_raw-openrouter_*_replay.json"))
        if not written:
            written = sorted(tmp_path.glob("cli_replay_*.json"))
        assert written, proc.stdout + proc.stderr
        loaded = load_replay_bundle(written[0], verify=True)
        assert loaded.records
        assert loaded.metadata.harness == "raw-openrouter"
        assert loaded.metadata.seed == 3
