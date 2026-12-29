"""Tests for multi-seed analyze_spread, manifest.json, export_site_data, and HF push guard."""

from __future__ import annotations

import csv
import json
import subprocess
import sys
from pathlib import Path
from typing import Any
from unittest.mock import MagicMock

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
SCRIPTS = REPO_ROOT / "scripts"
if str(SCRIPTS) not in sys.path:
    sys.path.insert(0, str(SCRIPTS))

import push_hf  # noqa: E402

from rle.tracking.hf_logger import (  # noqa: E402
    ExistingSpreadError,
    HFLogger,
    validate_additive_spread_target,
)


def _write_csv(path: Path, scores: list[float]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as f:
        writer = csv.writer(f)
        writer.writerow(["tick", "day", "composite"])
        for i, score in enumerate(scores):
            writer.writerow([i * 2500, i // 2, f"{score:.4f}"])


def _write_cell_seed(
    cell_dir: Path,
    *,
    model: str,
    harness: str,
    seed: int,
    routing_mode: str,
    scores: list[float],
    cost_usd: float,
) -> None:
    sdir = cell_dir / f"seed{seed}"
    sdir.mkdir(parents=True, exist_ok=True)
    summary = {
        "scenario": "Crashlanded Survival",
        "scenario_save_name": "rle_crashlanded_v1.rws",
        "live_save_sha256": "abc123savepin",
        "scoring_version": "1.2",
        "git_commit": "deadbeef",
        "harness": harness,
        "harness_versions": {"harness": harness, "model": model},
        "model": model,
        "random_seed": seed,
        "routing_mode": routing_mode,
        "final_score": scores[-1],
        "cost_snapshot": {
            "estimated_cost_usd": cost_usd,
            "billed_cost_usd": cost_usd,
            "cost_source": "billed",
            "routing_mode": routing_mode,
            "wall_time_s": 12.0,
        },
    }
    (sdir / "01_crashlanded_survival_summary.json").write_text(
        json.dumps(summary, indent=2), encoding="utf-8",
    )
    _write_csv(sdir / "01_crashlanded_survival.csv", scores)
    events = [
        {
            "timestamp": 1.0,
            "tick": 0,
            "event_type": "deliberation",
            "agent": harness,
            "data": {"latency_ms": 500, "confidence": 0.8, "num_actions": 1},
        },
        {
            "timestamp": 1.1,
            "tick": 0,
            "event_type": "action_exec",
            "agent": harness,
            "data": {"action_type": "research_target", "success": True, "error": None},
        },
    ]
    (sdir / "events.jsonl").write_text(
        "\n".join(json.dumps(e) for e in events) + "\n", encoding="utf-8",
    )


class TestMultiSeedSpreadAndManifest:
    def test_analyze_and_export_multi_seed_spread(self, tmp_path: Path) -> None:
        spread_dir = tmp_path / "spread-synth-2026-12-28"
        base_runs_dir = tmp_path / "baseline"
        site_dir = tmp_path / "site"

        for seed, base_scores in (
            (42, [0.55, 0.56, 0.54]),
            (43, [0.52, 0.54, 0.53]),
            (44, [0.58, 0.57, 0.56]),
        ):
            _write_csv(base_runs_dir / f"seed{seed}" / "01_crashlanded_survival.csv", base_scores)

        # Direct model beats baseline on 3/3 seeds.
        for seed, scores in (
            (42, [0.70, 0.72, 0.74]),
            (43, [0.68, 0.70, 0.71]),
            (44, [0.72, 0.73, 0.75]),
        ):
            _write_cell_seed(
                spread_dir / "direct_model",
                model="deepseek/deepseek-v4-pro",
                harness="raw-openrouter",
                seed=seed,
                routing_mode="direct",
                scores=scores,
                cost_usd=1.20,
            )

        # Routed Surplus screening cell beats baseline on 2/3 seeds at lower cost.
        for seed, scores in (
            (42, [0.69, 0.70, 0.71]),
            (43, [0.50, 0.49, 0.48]),
            (44, [0.66, 0.67, 0.68]),
        ):
            _write_cell_seed(
                spread_dir / "surplus_model",
                model="deepseek/deepseek-v4-pro",
                harness="raw-openrouter",
                seed=seed,
                routing_mode="surplus",
                scores=scores,
                cost_usd=0.35,
            )

        out_json = spread_dir / "leaderboard.json"
        out_md = spread_dir / "analysis.md"
        out_manifest = spread_dir / "manifest.json"
        proc_analyze = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "analyze_spread.py"),
                "--spread-dir", str(spread_dir),
                "--baseline-runs", str(base_runs_dir),
                "--out-json", str(out_json),
                "--out-md", str(out_md),
                "--out-manifest", str(out_manifest),
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_analyze.returncode == 0, proc_analyze.stderr + proc_analyze.stdout

        board = json.loads(out_json.read_text(encoding="utf-8"))
        manifest = json.loads(out_manifest.read_text(encoding="utf-8"))
        assert manifest["schema_version"] == 1
        assert manifest["scoring_version"] == "1.2"
        assert manifest["save_sha256"] == "abc123savepin"
        assert manifest["seeds"] == [42, 43, 44]
        assert manifest["routing_mode"] == "mixed"
        assert manifest["routing_modes"] == ["direct", "surplus"]
        assert len(manifest["manifest_sha256"]) == 64

        assert board["pareto"]["direct"] == ["direct_model"]
        assert board["pareto"]["routed"] == ["surplus_model"]

        by_name = {r["name"]: r for r in board["rows"]}
        assert by_name["direct_model"]["paired_win_rate"] == pytest.approx(1.0)
        assert by_name["direct_model"]["pass_hat_k"]["3"] == pytest.approx(1.0)
        assert by_name["direct_model"]["paired_delta_ci"][0] > 0.0
        assert by_name["surplus_model"]["paired_win_rate"] == pytest.approx(2 / 3, abs=1e-4)
        assert by_name["surplus_model"]["pass_hat_k"]["2"] == pytest.approx(1 / 3, abs=1e-4)
        assert by_name["surplus_model"]["pass_hat_k"]["3"] == 0.0

        proc_export = subprocess.run(
            [
                sys.executable,
                str(SCRIPTS / "export_site_data.py"),
                "--spread-dir", str(spread_dir),
                "--date", "2026-12-28",
                "--out", str(site_dir),
                "--n-runs", "3",
            ],
            capture_output=True,
            text=True,
            check=False,
        )
        assert proc_export.returncode == 0, proc_export.stderr + proc_export.stdout
        assert (site_dir / "site_data.json").is_file()
        assert (site_dir / "data.fragment.ts").is_file()
        assert (site_dir / "manifest.json").is_file()

        site_data = json.loads((site_dir / "site_data.json").read_text(encoding="utf-8"))
        assert site_data["manifest"]["manifest_sha256"] == manifest["manifest_sha256"]
        models_by_key = {m["key"]: m for m in site_data["models"]}
        assert models_by_key["direct_model"]["routingMode"] == "direct"
        assert models_by_key["direct_model"]["paretoTier"] == "direct"
        assert models_by_key["surplus_model"]["routingMode"] == "surplus"
        assert models_by_key["surplus_model"]["paretoTier"] == "routed"


class TestHfAdditiveSpreadGuard:
    def test_validate_blocks_existing_spread_and_path_traversal(self) -> None:
        existing = [
            "README.md",
            "runs/spread-2026-06-11/leaderboard.json",
            "runs/spread-2026-09-07/site/site_data.json",
        ]
        with pytest.raises(ExistingSpreadError, match="spread-2026-06-11"):
            validate_additive_spread_target("2026-06-11", existing)
        with pytest.raises(ValueError, match="Invalid spread date"):
            validate_additive_spread_target("../evil", existing)
        assert validate_additive_spread_target("2026-12-28", existing) == "runs/spread-2026-12-28"

    def test_push_spread_refuses_existing_dir_without_uploading(self, tmp_path: Path) -> None:
        hf = HFLogger(enabled=False)
        fake_api = MagicMock()
        fake_api.list_repo_files.return_value = ["runs/spread-2026-06-11/leaderboard.json"]
        hf._api = fake_api

        with pytest.raises(ExistingSpreadError, match="spread-2026-06-11"):
            push_hf.ensure_additive_spread_upload(hf, "2026-06-11")
        with pytest.raises(ExistingSpreadError, match="spread-2026-06-11"):
            hf.push_spread(tmp_path, "2026-06-11")
        fake_api.upload_folder.assert_not_called()
        fake_api.upload_file.assert_not_called()

    def test_push_spread_allows_new_additive_date_without_delete_patterns(
        self, tmp_path: Path,
    ) -> None:
        hf = HFLogger(enabled=False)
        fake_api = MagicMock()
        fake_api.list_repo_files.return_value = ["runs/spread-2026-06-11/leaderboard.json"]
        hf._api = fake_api

        hf.push_spread(tmp_path, "2026-12-28")
        fake_api.upload_folder.assert_called_once()
        kwargs: dict[str, Any] = fake_api.upload_folder.call_args.kwargs
        assert kwargs["path_in_repo"] == "runs/spread-2026-12-28"
        assert "delete_patterns" not in kwargs
