"""Tests for the leaderboard generator."""

from __future__ import annotations

import pytest

from rle.tracking.leaderboard import Leaderboard, LeaderboardEntry


def _history_entry(
    model: str,
    scenarios: list[dict[str, object]],
    cost_usd: float = 0.0,
    tokens: int = 0,
) -> dict[str, object]:
    return {
        "model": model,
        "scenarios": scenarios,
        "cost": {"estimated_cost_usd": cost_usd, "total_tokens": tokens, "wall_time_s": 10.0},
        "timestamp": "2026-04-09T12:00:00Z",
        "git_commit": "abc1234",
    }


def _scenario(name: str, score: float) -> dict[str, object]:
    return {"name": name, "score": score}


HISTORY = [
    _history_entry("claude-3.5", [_scenario("Crashlanded", 0.82), _scenario("Winter", 0.71)],
                   cost_usd=2.40, tokens=50000),
    _history_entry("gpt-4o", [_scenario("Crashlanded", 0.78), _scenario("Winter", 0.68)],
                   cost_usd=1.80, tokens=40000),
    _history_entry("nemotron-120b", [_scenario("Crashlanded", 0.75), _scenario("Winter", 0.65)],
                   cost_usd=0.0, tokens=30000),
]


class TestFromHistory:
    def test_groups_by_model(self) -> None:
        lb = Leaderboard()
        entries = lb.from_history(HISTORY)
        models = [e.model for e in entries]
        assert "claude-3.5" in models
        assert "gpt-4o" in models
        assert "nemotron-120b" in models

    def test_sorted_by_composite_descending(self) -> None:
        lb = Leaderboard()
        entries = lb.from_history(HISTORY)
        scores = [e.composite_score for e in entries]
        assert scores == sorted(scores, reverse=True)

    def test_takes_latest_run_per_model(self) -> None:
        history = [
            _history_entry("model-a", [_scenario("S1", 0.5)]),
            _history_entry("model-a", [_scenario("S1", 0.9)]),
        ]
        lb = Leaderboard()
        entries = lb.from_history(history)
        assert len(entries) == 1
        # Composite should reflect both runs averaged
        assert entries[0].n_runs == 2

    def test_empty_history(self) -> None:
        lb = Leaderboard()
        assert lb.from_history([]) == []


class TestToMarkdown:
    def test_produces_valid_markdown(self) -> None:
        lb = Leaderboard()
        entries = lb.from_history(HISTORY)
        md = lb.to_markdown(entries)
        lines = md.strip().split("\n")
        assert len(lines) >= 3  # header + separator + at least 1 row
        assert "| Harness | Model |" in lines[0]
        assert "---" in lines[1]

    def test_includes_cost_column(self) -> None:
        lb = Leaderboard()
        entries = lb.from_history(HISTORY)
        md = lb.to_markdown(entries)
        assert "Cost" in md
        assert "$2.40" in md

    def test_includes_significance_markers(self) -> None:
        entry = LeaderboardEntry(
            model="test",
            composite_score=0.8,
            scenarios={"S1": 0.82},
            significance_vs_baseline={"S1": "**"},
        )
        lb = Leaderboard()
        md = lb.to_markdown([entry])
        assert "0.82**" in md

    def test_empty_entries(self) -> None:
        lb = Leaderboard()
        assert lb.to_markdown([]) == ""


class TestParetoFrontier:
    def test_identifies_dominated_entries(self) -> None:
        entries = [
            LeaderboardEntry(model="A", composite_score=0.9, total_cost_usd=3.0),
            LeaderboardEntry(model="B", composite_score=0.8, total_cost_usd=1.0),
            LeaderboardEntry(model="C", composite_score=0.7, total_cost_usd=2.0),
        ]
        lb = Leaderboard()
        frontier = lb.pareto_frontier(entries)
        models = [e.model for e in frontier]
        assert "A" in models  # highest score
        assert "B" in models  # cheapest with decent score
        assert "C" not in models  # dominated by B (lower score AND higher cost)

    def test_same_cost_returns_highest_score(self) -> None:
        entries = [
            LeaderboardEntry(model="A", composite_score=0.9, total_cost_usd=1.0),
            LeaderboardEntry(model="B", composite_score=0.7, total_cost_usd=1.0),
        ]
        lb = Leaderboard()
        frontier = lb.pareto_frontier(entries)
        assert len(frontier) == 1
        assert frontier[0].model == "A"

    def test_single_entry(self) -> None:
        entry = LeaderboardEntry(model="solo", composite_score=0.5, total_cost_usd=1.0)
        lb = Leaderboard()
        assert lb.pareto_frontier([entry]) == [entry]

    def test_empty(self) -> None:
        lb = Leaderboard()
        assert lb.pareto_frontier([]) == []

    def test_unknown_zero_is_not_a_pareto_point(self) -> None:
        entries = [
            LeaderboardEntry(
                model="raw", composite_score=0.9, total_cost_usd=0.0,
                cost_source="unknown",
            ),
            LeaderboardEntry(
                model="felix", composite_score=0.8, total_cost_usd=0.86,
                cost_source="billed",
            ),
        ]
        frontier = Leaderboard().pareto_frontier(entries)
        assert [e.model for e in frontier] == ["felix"]

    def test_from_history_prefers_billed_and_tags_source(self) -> None:
        run = {
            **_history_entry("m", [_scenario("S1", 0.5)], cost_usd=3.5, tokens=10),
        }
        run["cost_snapshot"] = {
            "estimated_cost_usd": 3.5,
            "billed_cost_usd": 0.8,
            "cost_source": "billed",
            "total_tokens": 10,
            "wall_time_s": 10.0,
        }
        entry = Leaderboard().from_history([run])[0]
        assert entry.total_cost_usd == pytest.approx(0.8)
        assert entry.cost_source == "billed"


class TestHarnessKeys:
    def test_same_model_two_harnesses_are_two_rows(self) -> None:
        history = [
            {**_history_entry("gpt-4o", [_scenario("S1", 0.8)]), "harness": "felix"},
            {**_history_entry("gpt-4o", [_scenario("S1", 0.6)]), "harness": "some-tool"},
        ]
        entries = Leaderboard().from_history(history)
        keys = {(e.harness, e.model) for e in entries}
        assert keys == {("felix", "gpt-4o"), ("some-tool", "gpt-4o")}
        assert entries[0].label == "felix/gpt-4o"

    def test_legacy_entries_default_to_felix(self) -> None:
        entries = Leaderboard().from_history(HISTORY)
        assert all(e.harness == "felix" for e in entries)

    def test_quarantined_scenarios_excluded_and_counted(self) -> None:
        run = _history_entry("m", [
            {"name": "S1", "score": 0.9, "mean_step_latency_s": 2.0},
            {"name": "S2", "score": 0.1, "harness_failed": True, "mean_step_latency_s": 50.0},
        ])
        entry = Leaderboard().from_history([run])[0]
        assert entry.scenarios == {"S1": 0.9}
        assert entry.composite_score == 0.9
        assert entry.n_quarantined == 1
        assert entry.mean_step_latency_s == 2.0
        md = Leaderboard().to_markdown([entry])
        assert "1 (1 quarantined)" in md and "s/step" in md

    def test_reads_cost_snapshot_block(self) -> None:
        run = {**_history_entry("m", [_scenario("S1", 0.5)])}
        run["cost_snapshot"] = run.pop("cost")
        run["cost_snapshot"]["estimated_cost_usd"] = 3.5
        assert Leaderboard().from_history([run])[0].total_cost_usd == 3.5

    def test_routing_mode_splits_rows_and_pareto_tiers(self) -> None:
        history = [
            {
                **_history_entry("deepseek/v4", [_scenario("S1", 0.82)], cost_usd=1.0),
                "harness": "raw-openrouter",
                "routing_mode": "direct",
            },
            {
                **_history_entry("deepseek/v4", [_scenario("S1", 0.85)], cost_usd=0.4),
                "harness": "raw-openrouter",
                "routing_mode": "surplus",
            },
        ]
        lb = Leaderboard()
        entries = lb.from_history(history)
        assert len(entries) == 2
        tiers = lb.pareto_by_routing_mode(entries)
        assert [e.routing_mode for e in tiers["direct"]] == ["direct"]
        assert [e.routing_mode for e in tiers["routed"]] == ["surplus"]
