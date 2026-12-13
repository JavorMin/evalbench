"""Statistics (numpy + stdlib only). Every function has a reference-value test in tests/test_stats.py.

Unit of resampling is the CASE: reps of one case are averaged first, because reps of the same case are not
independent samples (resampling rows would make intervals too narrow).
"""
from __future__ import annotations

from math import comb, sqrt

import numpy as np

from . import config

N_BOOT = 10_000


def bootstrap_ci(values, n_boot: int = N_BOOT, seed: int = config.SEED, alpha: float = 0.05) -> tuple[float, float]:
    """Percentile bootstrap CI of the mean of per-case values (0/1 pass or scores)."""
    x = np.asarray(values, dtype=float)
    if x.size == 0:
        return (float("nan"), float("nan"))
    rng = np.random.default_rng(seed)
    means = x[rng.integers(0, x.size, size=(n_boot, x.size))].mean(axis=1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return (float(lo), float(hi))


def paired_bootstrap(a, b, n_boot: int = N_BOOT, seed: int = config.SEED, alpha: float = 0.05) -> dict:
    """Difference of means (b - a) over paired cases, with a percentile CI from resampling case indices."""
    a, b = np.asarray(a, dtype=float), np.asarray(b, dtype=float)
    if a.shape != b.shape:
        raise ValueError("paired samples must have the same length")
    if a.size == 0:
        return {"diff": float("nan"), "ci": (float("nan"), float("nan")), "n": 0}
    d = b - a
    rng = np.random.default_rng(seed)
    means = d[rng.integers(0, d.size, size=(n_boot, d.size))].mean(axis=1)
    lo, hi = np.quantile(means, [alpha / 2, 1 - alpha / 2])
    return {"diff": float(d.mean()), "ci": (float(lo), float(hi)), "n": int(d.size)}


def mcnemar_exact(b: int, c: int) -> float:
    """Two-sided exact McNemar p-value. b = pass->fail flips, c = fail->pass flips (only discordant pairs matter)."""
    n = b + c
    if n == 0:
        return 1.0
    k = min(b, c)
    p = 2 * sum(comb(n, i) for i in range(k + 1)) / 2**n
    return min(1.0, p)


def cohen_kappa(y1: list, y2: list) -> float:
    """Cohen's kappa for two raters over any set of categories."""
    if len(y1) != len(y2) or not y1:
        raise ValueError("need two equal-length, non-empty label lists")
    cats = sorted(set(y1) | set(y2))
    n = len(y1)
    po = sum(a == b for a, b in zip(y1, y2)) / n
    pe = sum((y1.count(c) / n) * (y2.count(c) / n) for c in cats)
    if pe == 1.0:
        return 1.0 if po == 1.0 else 0.0
    return (po - pe) / (1 - pe)


def noise_floor(n_cases: int, reps: int) -> float:
    """Rule-of-thumb half-width of a 95% interval on a pass rate (H10): about 1/sqrt(cases x reps)."""
    return 1 / sqrt(n_cases * reps) if n_cases and reps else float("nan")


def percentile(values, q: float) -> float:
    x = np.asarray(values, dtype=float)
    return float(np.percentile(x, q)) if x.size else float("nan")
