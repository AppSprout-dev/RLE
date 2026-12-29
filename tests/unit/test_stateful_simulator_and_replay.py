"""Tests for stateful MockRimAPI simulator, Keyframe+Delta Replay, ATIF v2.0, and rescoring."""

from __future__ import annotations

import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import pytest

from rle.agents.actions import Action, ActionPlan
from rle.config import RLEConfig
from rle.harness.protocol import BaseHarness, HarnessContext, StepResult
from rle.orchestration.game_loop import RLEGameLoop
from rle.rimapi.client import RimAPIClient
from rle.rimapi.schemas import GameState
from rle.rimapi.sse_client import RimAPIEvent
from rle.scenarios.schema import TriggeredIncident
from rle.scoring.composite import CompositeScorer
from rle.scoring.rescore import rescore_bundle
from rle.testing.mock_rimapi import MockRimAPI
from rle.tracking.replay import (
    ATIF_VERSION,
    REPLAY_FORMAT_VERSION,
    DeltaRecord,
    KeyframeRecord,
    ReplayRecorder,
    ReplayVerificationError,
    apply_state_diff,
    compute_state_diff,
    export_atif_v2,
    load_replay_bundle,
    save_atif_v2,
    save_replay_bundle,
    seek_state,
    verify_replay_bundle,
)

REPO_ROOT = Path(__file__).resolve().parents[2]


class _ScriptedPolicyHarness(BaseHarness):
    """Deterministic offline harness exercising zones, benches, research, and drafting."""

    name = "scripted-policy"

    async def step(
        self, state: GameState, tick: int, macro_time: float, events: list[RimAPIEvent],
    ) -> StepResult:
        actions: list[Action] = []
        if tick == 0:
            actions.append(Action(
                action_type="growing_zone",
                parameters={"plant_def": "Plant_Rice", "x1": 10, "z1": 10, "x2": 15, "z2": 15},
            ))
            actions.append(Action(
                action_type="blueprint",
                parameters={"def_name": "SimpleResearchBench", "x": 20, "z": 20},
            ))
        elif tick == 1:
            actions.append(Action(
                action_type="work_priority",
                target_colonist_id="101",
                parameters={"Research": 1},
            ))
        elif tick == 2:
            actions.append(Action(
                action_type="research_target",
                parameters={"project": "battery"},
            ))
        elif tick == 5:
            actions.append(Action(
                action_type="draft",
                target_colonist_id="103",
                parameters={"is_drafted": True},
            ))
        elif tick == 7:
            actions.append(Action(
                action_type="stockpile_zone",
                parameters={"x1": 30, "z1": 30, "x2": 34, "z2": 34, "name": "Main"},
            ))
        elif tick == 9:
            actions.append(Action(
                action_type="draft",
                target_colonist_id="103",
                parameters={"is_drafted": False},
            ))
        return StepResult(
            plan=ActionPlan(
                role=self.name,
                tick=state.colony.tick,
                actions=actions,
                summary=f"tick {tick} policy ({len(actions)} actions)",
            ),
        )


async def _run_25_tick_stateful(
    seed: int = 42, keyframe_interval: int = 5,
) -> tuple[Any, MockRimAPI]:
    mock = MockRimAPI(stateful=True, seed=seed)
    recorder = ReplayRecorder(
        scenario="Crashlanded Survival",
        harness="scripted-policy",
        model="offline-fixture",
        seed=seed,
        keyframe_interval=keyframe_interval,
        initial_population=3,
        initial_wealth=8000.0,
    )
    incident = TriggeredIncident(name="RaidEnemy", tick_offset=4, map_id=0)
    async with RimAPIClient("http://mock") as client:
        mock.attach(client)
        config = RLEConfig(tick_interval=0.0)
        ctx = HarnessContext(config=config, client=client, initial_population=3)
        loop = RLEGameLoop(
            config,
            client,
            harness=_ScriptedPolicyHarness(),
            harness_context=ctx,
            scorer=CompositeScorer(),
            initial_population=3,
            initial_wealth=8000.0,
            triggered_incidents=[incident],
            replay_recorder=recorder,
        )
        await loop.run(max_ticks=25)
    return recorder.build_bundle(), mock


class TestMockRimAPIStatefulness:
    async def test_default_mock_remains_stateless(self) -> None:
        mock = MockRimAPI()
        async with RimAPIClient("http://mock") as client:
            mock.attach(client)
            s1 = await client.get_game_state()
            await client.unpause_game()
            s2 = await client.get_game_state()
        assert s1.colony.tick == s2.colony.tick
        assert s1.colonists[0].colonist_id == "col_01"

    async def test_stateful_mock_is_deterministic_and_seed_sensitive(self) -> None:
        bundle_a, mock_a = await _run_25_tick_stateful(seed=42)
        bundle_b, mock_b = await _run_25_tick_stateful(seed=42)
        bundle_c, mock_c = await _run_25_tick_stateful(seed=99)

        assert mock_a.state_hash_history == mock_b.state_hash_history
        assert [r.state_hash for r in bundle_a.records] == [r.state_hash for r in bundle_b.records]
        assert mock_a.state_hash_history != mock_c.state_hash_history
        # Stateful tick counter actually advances.
        assert bundle_a.records[-1].game_tick > bundle_a.records[0].game_tick


class TestReplayBundleAtifAndRescore:
    def test_state_diff_handles_deletions_and_nested_dicts(self) -> None:
        prev = {"a": 1, "b": {"x": 10, "y": 20}, "c": "drop_me"}
        curr = {"a": 1, "b": {"x": 10, "z": 30}, "d": [1, 2]}
        diff = compute_state_diff(prev, curr)
        assert apply_state_diff(prev, diff) == curr

    async def test_25_tick_bundle_verify_seek_atif_and_exact_rescore(
        self, tmp_path: Path,
    ) -> None:
        t0 = time.monotonic()
        bundle, _mock = await _run_25_tick_stateful(seed=42, keyframe_interval=5)
        bundle_path = tmp_path / "replay_bundle.json"
        save_replay_bundle(bundle, bundle_path)

        loaded = load_replay_bundle(bundle_path, verify=True)
        receipt = verify_replay_bundle(loaded)
        assert receipt["verified"] is True
        assert receipt["format_version"] == REPLAY_FORMAT_VERSION
        assert receipt["tick_count"] == 25
        assert receipt["keyframe_count"] == 5
        assert receipt["delta_count"] == 20
        assert receipt["cot_keys_absent"] is True

        # Every keyframe tick is a KeyframeRecord; intermediate ticks are DeltaRecord.
        for rec in loaded.records:
            if rec.tick_index % 5 == 0:
                assert isinstance(rec, KeyframeRecord)
            else:
                assert isinstance(rec, DeltaRecord)

        # Seek reconstructs every tick identically.
        for rec in loaded.records:
            state = seek_state(loaded, rec.tick_index)
            assert state.colony.tick == rec.game_tick

        # Offline re-scoring reproduces live scores with delta == 0.0.
        rescore = rescore_bundle(loaded)
        elapsed_s = time.monotonic() - t0
        assert rescore.exact_match is True
        assert rescore.max_abs_delta == 0.0
        assert rescore.final_rescored_composite == rescore.final_recorded_composite
        assert elapsed_s < 2.0

        # ATIF v2.0 trajectory export validates cleanly with no CoT keys.
        atif = export_atif_v2(loaded)
        assert atif.schema_version == f"ATIF-v{ATIF_VERSION}"
        assert len(atif.steps) == 25
        atif_path = tmp_path / "atif.json"
        save_atif_v2(loaded, atif_path)
        assert atif_path.is_file()

        # CLI rescore_replay.py --strict succeeds with exact match.
        proc = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "rescore_replay.py"),
                "--bundle", str(bundle_path),
                "--atif-out", str(tmp_path / "cli_atif.json"),
                "--strict",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc.returncode == 0, proc.stderr + proc.stdout
        assert "exact_match=True" in proc.stdout
        assert "max_abs_delta=0.0" in proc.stdout

        # CLI replay_ticks.py --bundle --seek succeeds.
        replay_dir = tmp_path / "replay_out"
        proc_seek = subprocess.run(
            [
                sys.executable,
                str(REPO_ROOT / "scripts" / "replay_ticks.py"),
                "--bundle", str(bundle_path),
                "--replay-dir", str(replay_dir),
                "--seek", "12",
                "--interval", "0",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_seek.returncode == 0, proc_seek.stderr + proc_seek.stdout
        assert (replay_dir / "latest_tick.json").is_file()
        assert "tick_index=12" in proc_seek.stdout

    async def test_tampered_state_hash_and_cot_keys_fail_closed(self, tmp_path: Path) -> None:
        bundle, _mock = await _run_25_tick_stateful(seed=42, keyframe_interval=5)
        raw = bundle.model_dump(mode="json")

        # 1) Injected reasoning_trace fails closed.
        raw_cot1 = dict(raw)
        raw_cot1["reasoning_trace"] = "hidden chain of thought"
        with pytest.raises(ReplayVerificationError, match="reasoning_trace"):
            verify_replay_bundle(raw_cot1)

        # 2) Nested reasoning_traces fails closed even on load_replay_bundle.
        raw_cot2 = bundle.model_dump(mode="json")
        raw_cot2["records"][0]["reasoning_traces"] = ["step 1"]
        cot_path = tmp_path / "cot_bundle.json"
        import json
        cot_path.write_text(json.dumps(raw_cot2), encoding="utf-8")
        with pytest.raises(ReplayVerificationError, match="reasoning_traces"):
            load_replay_bundle(cot_path, verify=False)

        # 3) Tampered bundle_sha256 fails closed.
        raw_bad_hash = bundle.model_dump(mode="json")
        raw_bad_hash["bundle_sha256"] = "0" * 64
        with pytest.raises(ReplayVerificationError, match="bundle_sha256 mismatch"):
            verify_replay_bundle(raw_bad_hash)

        # 4) Tampered delta state_hash (even after recomputing bundle_sha256) fails closed.
        from rle.tracking.replay import ReplayBundle, compute_bundle_sha256

        bad_records = list(bundle.records)
        d1 = bad_records[1]
        assert isinstance(d1, DeltaRecord)
        bad_records[1] = d1.model_copy(update={"state_hash": "f" * 64})
        tampered = ReplayBundle(
            metadata=bundle.metadata,
            records=tuple(bad_records),
            bundle_sha256=compute_bundle_sha256(bundle.metadata, bad_records),
        )
        with pytest.raises(ReplayVerificationError, match="reconstructed state_hash mismatch"):
            verify_replay_bundle(tampered)
