"""Bootstrap confidence intervals for RLE benchmark statistics."""

from __future__ import annotations

import math
import random
from collections.abc import Sequence

from pydantic import BaseModel, ConfigDict


class BootstrapCI(BaseModel):
    """Bootstrap confidence interval at a configurable confidence level."""

    model_config = ConfigDict(frozen=True)

    mean: float
    ci_lower: float  # lower percentile bound
    ci_upper: float  # upper percentile bound
    std: float
    n_samples: int
    n_bootstrap: int = 10_000


class PassHatKReport(BaseModel):
    """Reliability-under-variance ``pass^k`` curve over ``n`` independent trials."""

    model_config = ConfigDict(frozen=True)

    n: int
    c: int
    threshold: float | None = None
    values: dict[int, float]


class PairedSeedStats(BaseModel):
    """Paired-seed comparison of an agent vs unmanaged baseline."""

    model_config = ConfigDict(frozen=True)

    n_paired_seeds: int
    seeds: tuple[int, ...]
    agent_mean: float
    baseline_mean: float
    delta_ci: BootstrapCI
    wins: int
    ties: int
    losses: int
    win_rate: float
    win_rate_ci: BootstrapCI
    pass_hat_k: dict[int, float]
    significant_vs_baseline: bool


def bootstrap_ci(
    values: list[float],
    n_bootstrap: int = 10_000,
    ci: float = 0.95,
    seed: int | None = None,
) -> BootstrapCI:
    """Compute bootstrap confidence interval using percentile method.

    Uses only stdlib random.choices() — no scipy/numpy dependency (see ADR-003).

    Args:
        values: Sample values (need at least 1)
        n_bootstrap: Number of bootstrap resamples (default 10,000)
        ci: Confidence level (default 0.95)
        seed: Optional random seed for reproducibility

    Raises:
        ValueError: If values is empty.
    """
    if not values:
        raise ValueError("values must not be empty")

    n = len(values)
    mean = sum(values) / n

    if n == 1:
        return BootstrapCI(
            mean=mean,
            ci_lower=mean,
            ci_upper=mean,
            std=0.0,
            n_samples=n,
            n_bootstrap=n_bootstrap,
        )

    # Sample std (ddof=1) — consistent with PairedResult._std in delta.py
    std = math.sqrt(sum((x - mean) ** 2 for x in values) / (n - 1))

    rng = random.Random(seed)
    boot_means = sorted(sum(rng.choices(values, k=n)) / n for _ in range(n_bootstrap))

    alpha = 1.0 - ci
    lower_idx = max(0, min(int(alpha / 2 * n_bootstrap), n_bootstrap - 1))
    upper_idx = max(0, min(int(math.ceil((1.0 - alpha / 2) * n_bootstrap)) - 1, n_bootstrap - 1))

    return BootstrapCI(
        mean=mean,
        ci_lower=boot_means[lower_idx],
        ci_upper=boot_means[upper_idx],
        std=std,
        n_samples=n,
        n_bootstrap=n_bootstrap,
    )


def bootstrap_paired_delta(
    agent_scores: list[float],
    baseline_scores: list[float],
    n_bootstrap: int = 10_000,
    ci: float = 0.95,
    seed: int | None = None,
) -> BootstrapCI:
    """Bootstrap CI for the agent-baseline delta.

    Resamples paired differences to get CI on the performance gap.

    Args:
        agent_scores: Scores from the agent run.
        baseline_scores: Scores from the baseline run.
        n_bootstrap: Number of bootstrap resamples.
        ci: Confidence level (default 0.95).
        seed: Optional random seed for reproducibility.
    """
    n = min(len(agent_scores), len(baseline_scores))
    deltas = [agent_scores[i] - baseline_scores[i] for i in range(n)]
    return bootstrap_ci(deltas, n_bootstrap=n_bootstrap, ci=ci, seed=seed)


def pass_hat_k(n: int, c: int, k: int) -> float:
    """Compute ``pass^k`` = C(c, k) / C(n, k): probability all ``k`` draws pass.

    Measures reliability under variance across ``n`` independent seeds where
    ``c`` succeeded (0.0 when ``c < k``). Uses exact integer combinatorics.
    """
    if n < 1:
        raise ValueError(f"n must be >= 1, got {n}")
    if c < 0 or c > n:
        raise ValueError(f"c must be in [0, n], got c={c}, n={n}")
    if k < 1 or k > n:
        raise ValueError(f"k must be in [1, n], got k={k}, n={n}")
    if c < k:
        return 0.0
    return math.comb(c, k) / math.comb(n, k)


def pass_hat_k_from_outcomes(
    outcomes: Sequence[bool],
    ks: Sequence[int] | None = None,
    *,
    threshold: float | None = None,
) -> PassHatKReport:
    """Compute a ``pass^k`` curve from boolean per-seed success outcomes."""
    if not outcomes:
        raise ValueError("outcomes must not be empty")
    n = len(outcomes)
    c = sum(1 for ok in outcomes if ok)
    chosen_ks = list(range(1, n + 1)) if ks is None else sorted({k for k in ks if 1 <= k <= n})
    values = {k: round(pass_hat_k(n, c, k), 6) for k in chosen_ks}
    return PassHatKReport(n=n, c=c, threshold=threshold, values=values)


def compute_pass_hat_k_curve(
    scores: Sequence[float],
    threshold: float,
    ks: Sequence[int] | None = None,
) -> PassHatKReport:
    """Compute ``pass^k`` for ``scores`` passing ``score >= threshold``."""
    return pass_hat_k_from_outcomes(
        [s >= threshold for s in scores],
        ks=ks,
        threshold=threshold,
    )


def paired_seed_comparison(
    agent_by_seed: dict[int, float],
    baseline_by_seed: dict[int, float],
    *,
    n_bootstrap: int = 10_000,
    ci: float = 0.95,
    seed: int | None = 42,
) -> PairedSeedStats:
    """Paired-seed bootstrap delta, win-rate vs baseline, and ``pass^k`` curve.

    Pairs only seeds present in both dictionaries. A seed counts as a win when
    ``agent > baseline`` (strictly positive delta).
    """
    shared = sorted(set(agent_by_seed) & set(baseline_by_seed))
    if not shared:
        raise ValueError("No shared seeds between agent and baseline")

    agent_vals = [float(agent_by_seed[s]) for s in shared]
    base_vals = [float(baseline_by_seed[s]) for s in shared]
    delta_ci = bootstrap_paired_delta(
        agent_vals, base_vals, n_bootstrap=n_bootstrap, ci=ci, seed=seed,
    )

    wins = sum(1 for a, b in zip(agent_vals, base_vals) if a > b)
    ties = sum(1 for a, b in zip(agent_vals, base_vals) if a == b)
    losses = len(shared) - wins - ties
    win_indicators = [1.0 if a > b else 0.0 for a, b in zip(agent_vals, base_vals)]
    win_rate_ci = bootstrap_ci(
        win_indicators, n_bootstrap=n_bootstrap, ci=ci, seed=seed,
    )
    phk = pass_hat_k_from_outcomes([a > b for a, b in zip(agent_vals, base_vals)])
    significant = delta_ci.n_samples >= 2 and (
        delta_ci.ci_lower > 0.0 or delta_ci.ci_upper < 0.0
    )

    return PairedSeedStats(
        n_paired_seeds=len(shared),
        seeds=tuple(shared),
        agent_mean=round(sum(agent_vals) / len(agent_vals), 6),
        baseline_mean=round(sum(base_vals) / len(base_vals), 6),
        delta_ci=delta_ci,
        wins=wins,
        ties=ties,
        losses=losses,
        win_rate=round(wins / len(shared), 6),
        win_rate_ci=win_rate_ci,
        pass_hat_k=phk.values,
        significant_vs_baseline=significant,
    )
