"""Cross-model analysis of the Stage S spread per the run-analysis playbook:
composite vs pinned baseline, action success BY TYPE (harness vs model failures),
parse health, trajectory shape, frontier reliability stats (pass^k, paired-seed
bootstrap CIs, routed-vs-direct Pareto), and frozen spread manifest.json.
"""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path
from typing import Any

from rle.scoring.bootstrap import bootstrap_ci, paired_seed_comparison
from rle.tracking.cost_tracker import (
    authoritative_cost_usd,
    infer_cost_source,
    is_pareto_cost_source,
)
from rle.tracking.metadata import SCORING_VERSION

# Failure substrings attributable to the harness / known RIMAPI quirks, not the model.
HARNESS_FAILURE_MARKERS = [
    "Invalid plant definition",          # Plant_Rice / Plant_Potato def-name quirk
    "invalid literal for int()",         # stockpile priority string crash (our executor)
    "Object reference not set",          # RIMAPI null-ref
]

_SEED_DIR_RE = re.compile(r"^seed(\d+)$")
_SUMMARY_NAME = "01_crashlanded_survival_summary.json"
_CSV_NAME = "01_crashlanded_survival.csv"


def _row_routing_mode(summary: dict[str, Any]) -> str:
    raw = summary.get("routing_mode")
    if isinstance(raw, str) and raw.strip():
        return raw.strip()
    cost_snap = summary.get("cost_snapshot")
    if isinstance(cost_snap, dict):
        raw = cost_snap.get("routing_mode")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    opts = summary.get("harness_options")
    if isinstance(opts, dict):
        raw = opts.get("routing_mode")
        if isinstance(raw, str) and raw.strip():
            return raw.strip()
    return "direct"


def _routing_tier(routing_mode: str) -> str:
    return "direct" if routing_mode == "direct" else "routed"


def _canonical_sha256(obj: Any) -> str:
    raw = json.dumps(obj, sort_keys=True, separators=(",", ":"), default=str)
    return hashlib.sha256(raw.encode("utf-8")).hexdigest()


def load_model(d: Path) -> dict[str, Any]:
    summary = json.loads((d / _SUMMARY_NAME).read_text(encoding="utf-8"))
    ticks = []
    with (d / _CSV_NAME).open(encoding="utf-8") as f:
        for row in csv.DictReader(f):
            ticks.append({
                k: (float(v) if v.replace(".", "", 1).replace("-", "", 1).isdigit() else v)
                for k, v in row.items()
            })
    by_type: dict[str, Counter[str]] = defaultdict(Counter)
    failures = []
    delib: dict[str, Any] = {"count": 0, "zero_action": 0, "latencies": [], "confidences": []}
    with (d / "events.jsonl").open(encoding="utf-8") as f:
        for ln in f:
            e = json.loads(ln)
            et, data = e.get("event_type"), e.get("data", {})
            if et == "action_exec":
                t = data.get("action_type", "?")
                ok = data.get("success")
                by_type[t]["ok" if ok else "fail"] += 1
                if not ok:
                    failures.append({"tick": e.get("tick"), "type": t,
                                     "error": (data.get("error") or "")[:160]})
            elif et == "deliberation":
                delib["count"] += 1
                delib["latencies"].append(data.get("latency_ms", 0))
                delib["confidences"].append(data.get("confidence", 0))
                if data.get("num_actions", 0) == 0:
                    delib["zero_action"] += 1

    harness_fails = sum(1 for fl in failures
                        if any(m in fl["error"] for m in HARNESS_FAILURE_MARKERS))
    total_ok = sum(c["ok"] for c in by_type.values())
    total_fail = sum(c["fail"] for c in by_type.values())
    total = total_ok + total_fail
    model_fails = total_fail - harness_fails
    return {
        "summary": summary,
        "ticks": ticks,
        "by_type": {t: dict(c) for t, c in sorted(by_type.items())},
        "failures": failures,
        "deliberation": {
            "count": delib["count"],
            "zero_action": delib["zero_action"],
            "avg_latency_ms": round(
                sum(delib["latencies"]) / max(len(delib["latencies"]), 1), 1),
            "avg_confidence": round(
                sum(delib["confidences"]) / max(len(delib["confidences"]), 1), 3),
        },
        "actions": {
            "total": total, "ok": total_ok, "fail": total_fail,
            "raw_success": round(total_ok / total, 4) if total else None,
            "harness_fails": harness_fails, "model_fails": model_fails,
            "ex_artifact_success": round(total_ok / (total - harness_fails), 4)
            if total - harness_fails else None,
        },
    }


def _discover_cell_runs(spread_dir: Path) -> dict[str, list[tuple[int | None, dict[str, Any]]]]:
    """Load both legacy single-seed and multi-seed ``seed<N>/`` cell layouts."""
    cells: dict[str, list[tuple[int | None, dict[str, Any]]]] = {}
    for d in sorted(spread_dir.iterdir()):
        if not d.is_dir():
            continue
        if (d / _SUMMARY_NAME).exists():
            run = load_model(d)
            raw_seed = run["summary"].get("random_seed")
            seed_val = int(raw_seed) if isinstance(raw_seed, int) else None
            cells[d.name] = [(seed_val, run)]
            continue
        seed_runs: list[tuple[int | None, dict[str, Any]]] = []
        for sub in sorted(d.iterdir()):
            if not sub.is_dir():
                continue
            m = _SEED_DIR_RE.match(sub.name)
            if m and (sub / _SUMMARY_NAME).exists():
                seed_runs.append((int(m.group(1)), load_model(sub)))
        if seed_runs:
            cells[d.name] = seed_runs
    return cells


def load_baseline_by_day(baseline_runs_dir: Path) -> dict[int, float]:
    """Day-indexed baseline composite: mean across seeds of per-day mean composite."""
    per_day: dict[int, list[float]] = defaultdict(list)
    for csv_path in sorted(baseline_runs_dir.glob(f"seed*/{_CSV_NAME}")):
        seed_days: dict[int, list[float]] = defaultdict(list)
        with csv_path.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                seed_days[int(float(row["day"]))].append(float(row["composite"]))
        for day, vals in seed_days.items():
            per_day[day].append(sum(vals) / len(vals))
    return {day: sum(v) / len(v) for day, v in sorted(per_day.items())}


def load_baseline_by_seed(baseline_runs_dir: Path) -> dict[int, float]:
    """Mean composite per baseline seed for paired-seed bootstrap comparison."""
    by_seed: dict[int, float] = {}
    for csv_path in sorted(baseline_runs_dir.glob(f"seed*/{_CSV_NAME}")):
        m = _SEED_DIR_RE.match(csv_path.parent.name)
        if not m:
            continue
        vals: list[float] = []
        with csv_path.open(encoding="utf-8") as f:
            for row in csv.DictReader(f):
                vals.append(float(row["composite"]))
        if vals:
            by_seed[int(m.group(1))] = round(sum(vals) / len(vals), 6)
    return by_seed


def _pareto_keys(rows: list[dict[str, Any]], tier: str) -> list[str]:
    eligible = [
        r for r in rows
        if r.get("pareto_eligible")
        and r.get("display_cost_usd") is not None
        and _routing_tier(str(r.get("routing_mode") or "direct")) == tier
    ]
    frontier: list[dict[str, Any]] = []
    for row in eligible:
        dominated = any(
            other["mean_composite"] >= row["mean_composite"]
            and other["display_cost_usd"] <= row["display_cost_usd"]
            and (
                other["mean_composite"] > row["mean_composite"]
                or other["display_cost_usd"] < row["display_cost_usd"]
            )
            for other in eligible
            if other is not row
        )
        if not dominated:
            frontier.append(row)
    frontier.sort(key=lambda r: r["mean_composite"], reverse=True)
    return [str(r["name"]) for r in frontier]


def build_spread_manifest(
    *,
    spread_dir: Path,
    rows: list[dict[str, Any]],
    cells: dict[str, list[tuple[int | None, dict[str, Any]]]],
    scenario_path: Path | None = None,
) -> dict[str, Any]:
    """Build a frozen hash-sealed manifest.json describing the spread."""
    summaries = [r["summary"] for runs in cells.values() for _, r in runs]
    scenario_name = next(
        (str(s.get("scenario")) for s in summaries if s.get("scenario")),
        "Crashlanded Survival",
    )
    save_name = next(
        (str(s.get("scenario_save_name")) for s in summaries if s.get("scenario_save_name")),
        None,
    )
    save_sha = next(
        (str(s.get("live_save_sha256")) for s in summaries if s.get("live_save_sha256")),
        None,
    )
    scoring_ver = next(
        (str(s.get("scoring_version")) for s in summaries if s.get("scoring_version")),
        SCORING_VERSION,
    )
    git_commit = next(
        (str(s.get("git_commit")) for s in summaries if s.get("git_commit")),
        "",
    )
    harness_versions: dict[str, dict[str, str]] = {}
    for row in rows:
        hv = row.get("harness_versions")
        if isinstance(hv, dict):
            harness_versions[str(row["name"])] = {str(k): str(v) for k, v in hv.items()}
    seeds = sorted({
        int(s) for r in rows for s in r.get("seeds", []) if isinstance(s, int)
    })
    routing_modes = sorted({str(r.get("routing_mode") or "direct") for r in rows})
    routing_mode = routing_modes[0] if len(routing_modes) == 1 else "mixed"

    scenario_sha256: str | None = None
    if scenario_path is not None and scenario_path.is_file():
        scenario_sha256 = hashlib.sha256(scenario_path.read_bytes()).hexdigest()

    body: dict[str, Any] = {
        "schema_version": 1,
        "spread_id": spread_dir.name,
        "scenario": scenario_name,
        "scenario_sha256": scenario_sha256,
        "save_name": save_name,
        "save_sha256": save_sha,
        "scoring_version": scoring_ver,
        "git_commit": git_commit,
        "harness_versions": harness_versions,
        "seeds": seeds,
        "routing_mode": routing_mode,
        "routing_modes": routing_modes,
        "n_cells": len(rows),
    }
    body["manifest_sha256"] = _canonical_sha256(body)
    return body


def _aggregate_cell(
    name: str,
    seed_runs: list[tuple[int | None, dict[str, Any]]],
    base_by_day: dict[int, float],
    base_by_seed: dict[int, float],
) -> dict[str, Any]:
    max_base_day = max(base_by_day) if base_by_day else 0
    latest_seed, latest = seed_runs[-1]
    summary = latest["summary"]
    routing_mode = _row_routing_mode(summary)
    harness = str(summary.get("harness") or "felix")

    per_seed_means: dict[int, float] = {}
    run_means: list[float] = []
    for seed_val, run in seed_runs:
        traj = [float(t["composite"]) for t in run["ticks"]]
        if not traj:
            continue
        mean_c = sum(traj) / len(traj)
        run_means.append(mean_c)
        if seed_val is not None:
            per_seed_means[seed_val] = mean_c

    traj = [float(t["composite"]) for t in latest["ticks"]]
    days = [t["day"] for t in latest["ticks"]]
    n_ticks = len(traj)
    base_slice = (
        [base_by_day[min(int(d), max_base_day)] for d in days]
        if base_by_day
        else [0.0 for _ in days]
    )
    delta = [round(a - b, 4) for a, b in zip(traj, base_slice)]
    ticks_above = sum(1 for x in delta if x > 0)

    # Aggregate action counts across all seeds in the cell.
    total_ok = sum(r["actions"]["ok"] for _, r in seed_runs)
    total_fail = sum(r["actions"]["fail"] for _, r in seed_runs)
    harness_fails = sum(r["actions"]["harness_fails"] for _, r in seed_runs)
    model_fails = sum(r["actions"]["model_fails"] for _, r in seed_runs)
    total_actions = total_ok + total_fail
    raw_success = round(total_ok / total_actions, 4) if total_actions else 0.0
    ex_art_denom = total_actions - harness_fails
    ex_artifact_success = round(total_ok / ex_art_denom, 4) if ex_art_denom else 0.0

    # Cost from latest run (preserving billed / console / estimated precedence).
    c = summary.get("cost_snapshot") or {}
    billed = summary.get("billed_cost")
    billed_dict = billed if isinstance(billed, dict) else None
    source = infer_cost_source(c, billed_dict)
    display = authoritative_cost_usd(c, billed_dict)

    # Multi-seed statistics (pass^k, paired-seed bootstrap CI, win rate).
    mean_composite = round(sum(run_means) / len(run_means), 4) if run_means else 0.0
    composite_ci: list[float] | None = None
    if len(run_means) >= 2:
        bci = bootstrap_ci(run_means, seed=42)
        composite_ci = [round(bci.ci_lower, 4), round(bci.ci_upper, 4)]

    pass_hat_k_out: dict[str, float] = {}
    paired_win_rate: float | None = None
    paired_delta_ci: list[float] | None = None
    shared_seeds = sorted(set(per_seed_means) & set(base_by_seed))
    if shared_seeds:
        pstats = paired_seed_comparison(per_seed_means, base_by_seed, seed=42)
        pass_hat_k_out = {str(k): round(v, 4) for k, v in pstats.pass_hat_k.items()}
        paired_win_rate = round(pstats.win_rate, 4)
        paired_delta_ci = [
            round(pstats.delta_ci.ci_lower, 4),
            round(pstats.delta_ci.ci_upper, 4),
        ]

    seeds_list = sorted(per_seed_means) if per_seed_means else (
        [latest_seed] if latest_seed is not None else []
    )
    final_scores = [
        float(r["summary"]["final_score"])
        for _, r in seed_runs
        if isinstance(r["summary"].get("final_score"), (int, float))
    ]
    final_composite = (
        round(sum(final_scores) / len(final_scores), 4)
        if final_scores
        else float(summary.get("final_score") or 0.0)
    )
    vs_base_mean = (
        round(
            sum(per_seed_means[s] - base_by_seed[s] for s in shared_seeds) / len(shared_seeds),
            4,
        )
        if shared_seeds
        else (round(sum(delta) / n_ticks, 4) if n_ticks else 0.0)
    )

    return {
        "model": summary["model"],
        "harness": harness,
        "harness_versions": summary.get("harness_versions") or {},
        "name": name,
        "routing_mode": routing_mode,
        "n_seeds": len(seed_runs),
        "seeds": seeds_list,
        "final_composite": final_composite,
        "mean_composite": mean_composite,
        "composite_ci": composite_ci,
        "vs_baseline_mean_delta": vs_base_mean,
        "paired_win_rate": paired_win_rate,
        "paired_delta_ci": paired_delta_ci,
        "pass_hat_k": pass_hat_k_out,
        "ticks_above_baseline": f"{ticks_above}/{n_ticks}",
        "end_day": days[-1] if days else 0,
        "raw_action_success": raw_success,
        "ex_artifact_success": ex_artifact_success,
        "harness_fails": harness_fails,
        "model_fails": model_fails,
        "zero_action_delibs": sum(r["deliberation"]["zero_action"] for _, r in seed_runs),
        "delib_count": sum(r["deliberation"]["count"] for _, r in seed_runs),
        "avg_latency_s": round(
            sum(r["deliberation"]["avg_latency_ms"] for _, r in seed_runs)
            / (len(seed_runs) * 1000),
            1,
        ),
        "avg_confidence": round(
            sum(r["deliberation"]["avg_confidence"] for _, r in seed_runs) / len(seed_runs),
            3,
        ),
        "wall_min": round(float(c.get("wall_time_s") or 0.0) / 60, 1),
        "est_cost_usd": round(float(c.get("estimated_cost_usd") or 0.0), 2),
        "real_cost_usd": (
            round(float(billed_dict["billed_cost_usd"]), 3)
            if billed_dict and billed_dict.get("billed_cost_usd") is not None
            else (
                round(float(c["billed_cost_usd"]), 3)
                if c.get("billed_cost_usd") is not None else None
            )
        ),
        "console_cost_usd": (
            round(float(c["console_cost_usd"]), 3)
            if c.get("console_cost_usd") is not None else None
        ),
        "display_cost_usd": round(display, 3) if display is not None else None,
        "cost_source": source.value,
        "pareto_eligible": is_pareto_cost_source(source),
        "trajectory": traj,
        "days": days,
        "baseline_slice": [round(x, 4) for x in base_slice],
    }


def main() -> None:
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--spread-dir", default="results/spread")
    ap.add_argument("--baseline",
                    default="src/rle/scenarios/definitions/01_crashlanded_survival.baseline.json")
    ap.add_argument("--baseline-runs", default="results/baseline/01_crashlanded_survival")
    ap.add_argument("--scenario-yaml", default=None,
                    help="Optional scenario YAML to hash into manifest.json")
    ap.add_argument("--out-json", default="results/spread/leaderboard.json")
    ap.add_argument("--out-md", default="results/spread/analysis.md")
    ap.add_argument(
        "--out-manifest",
        default=None,
        help="Output path for frozen manifest.json (default: <spread-dir>/manifest.json)",
    )
    args = ap.parse_args()

    spread_dir = Path(args.spread_dir)
    baseline = json.loads(Path(args.baseline).read_text(encoding="utf-8"))
    base_runs_dir = Path(args.baseline_runs)
    base_by_day = load_baseline_by_day(base_runs_dir)
    base_by_seed = load_baseline_by_seed(base_runs_dir)

    cells = _discover_cell_runs(spread_dir)
    rows = [
        _aggregate_cell(name, seed_runs, base_by_day, base_by_seed)
        for name, seed_runs in cells.items()
    ]
    rows.sort(key=lambda r: r["mean_composite"], reverse=True)

    pareto_direct = _pareto_keys(rows, "direct")
    pareto_routed = _pareto_keys(rows, "routed")
    for r in rows:
        r["pareto_direct"] = r["name"] in pareto_direct
        r["pareto_routed"] = r["name"] in pareto_routed

    scenario_yaml = Path(args.scenario_yaml) if args.scenario_yaml else (
        Path("src/rle/scenarios/definitions/01_crashlanded_survival.yaml")
    )
    manifest = build_spread_manifest(
        spread_dir=spread_dir,
        rows=rows,
        cells=cells,
        scenario_path=scenario_yaml if scenario_yaml.is_file() else None,
    )
    manifest_path = Path(args.out_manifest) if args.out_manifest else (spread_dir / "manifest.json")
    manifest_path.parent.mkdir(parents=True, exist_ok=True)
    manifest_path.write_text(json.dumps(manifest, indent=2) + "\n", encoding="utf-8")

    Path(args.out_json).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_json).write_text(json.dumps(
        {
            "baseline": {
                "mean_time_to_end_days": baseline["time_to_end_days_mean"],
                "n_runs": baseline["n_runs"],
            },
            "note": (
                "N=1 content-first spread; not statistically valid."
                if all(r["n_seeds"] <= 1 for r in rows)
                else "Multi-seed spread with pass^k, paired-seed bootstrap CIs, and Pareto tiers."
            ),
            "manifest_sha256": manifest["manifest_sha256"],
            "pareto": {
                "direct": pareto_direct,
                "routed": pareto_routed,
            },
            "rows": rows,
        },
        indent=2,
    ), encoding="utf-8")

    md = ["# Stage S Spread Leaderboard\n",
          "Ranked by **mean composite**.",
          f"Baseline: no-agent, N={baseline['n_runs']}, mean time-to-end "
          f"{baseline['time_to_end_days_mean']}d.\n",
          "| # | model | mode | N | mean comp | final | vs base Δ | win% | ticks>base "
          "| end day | act ok (raw) | act ok (ex-artifact) | harness/model fails "
          "| 0-act delibs | avg delib s | wall min | $ |",
          "|---|-------|------|---|-----------|-------|-----------|------|------------|"
          "---------|--------------|----------------------|---------------------|"
          "--------------|-------------|----------|---|"]
    for i, r in enumerate(rows, 1):
        win_s = f"{r['paired_win_rate']:.0%}" if r["paired_win_rate"] is not None else "—"
        md.append(
            f"| {i} | {r['name']} | {r['routing_mode']} | {r['n_seeds']} "
            f"| {r['mean_composite']:.3f} | {r['final_composite']:.3f} "
            f"| {r['vs_baseline_mean_delta']:+.3f} | {win_s} | {r['ticks_above_baseline']} "
            f"| {r['end_day']:.0f} "
            f"| {r['raw_action_success']:.0%} | {r['ex_artifact_success']:.0%} "
            f"| {r['harness_fails']}/{r['model_fails']} | {r['zero_action_delibs']} "
            f"| {r['avg_latency_s']} | {r['wall_min']} | {r['est_cost_usd']} |")
    md.append("\n## Per-model action success by type\n")
    for name, seed_runs in cells.items():
        _, m = seed_runs[-1]
        md.append(f"### {name}")
        for t, c in m["by_type"].items():
            ok, fail = c.get("ok", 0), c.get("fail", 0)
            flag = " ⚠ ALL FAILED" if ok == 0 and fail > 0 else ""
            md.append(f"- {t}: {ok}/{ok + fail}{flag}")
        if m["failures"]:
            md.append(f"- failures ({len(m['failures'])}):")
            for fl in m["failures"][:8]:
                md.append(f"  - tick {fl['tick']} {fl['type']}: {fl['error']}")
        md.append("")
    Path(args.out_md).parent.mkdir(parents=True, exist_ok=True)
    Path(args.out_md).write_text("\n".join(md), encoding="utf-8")
    print(f"wrote {args.out_json}, {args.out_md}, and {manifest_path}")
    for i, r in enumerate(rows, 1):
        print(f"{i}. {r['name']:<14} mode={r['routing_mode']:<7} N={r['n_seeds']} "
              f"mean={r['mean_composite']:.3f} final={r['final_composite']:.3f} "
              f"Δbase={r['vs_baseline_mean_delta']:+.3f} "
              f"ex-artifact-ok={r['ex_artifact_success']:.0%} "
              f"0act={r['zero_action_delibs']} ${r['est_cost_usd']}")


if __name__ == "__main__":
    main()
