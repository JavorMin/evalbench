"""Each statistic against a hand-computed or published reference value."""
import math

import numpy as np
import pytest

from evalbench import stats


def test_cohen_kappa_wikipedia_example():
    # Wikipedia "Cohen's kappa" worked example: 50 items, yes/yes 20, yes/no 5, no/yes 10, no/no 15 -> po .7, pe .5, k .4
    r1 = ["y"] * 20 + ["y"] * 5 + ["n"] * 10 + ["n"] * 15
    r2 = ["y"] * 20 + ["n"] * 5 + ["y"] * 10 + ["n"] * 15
    assert stats.cohen_kappa(r1, r2) == pytest.approx(0.4)


def test_cohen_kappa_perfect_and_chance():
    assert stats.cohen_kappa(["p", "f", "p"], ["p", "f", "p"]) == 1.0
    # independent raters with identical marginals: po = .5, pe = .5 -> 0
    assert stats.cohen_kappa(["p", "p", "f", "f"], ["p", "f", "p", "f"]) == pytest.approx(0.0)


def test_mcnemar_exact_reference_values():
    # b=1, c=6: n=7, P(X<=1) = (1+7)/128 = 0.0625, two-sided 0.125 (matches scipy.stats.binomtest(1, 7).pvalue)
    assert stats.mcnemar_exact(1, 6) == pytest.approx(0.125)
    # b=0, c=10: 2 * 1/1024
    assert stats.mcnemar_exact(0, 10) == pytest.approx(2 / 1024)
    assert stats.mcnemar_exact(5, 5) == 1.0
    assert stats.mcnemar_exact(0, 0) == 1.0


def test_paired_bootstrap_constant_difference_and_sign():
    a = [0, 0, 1, 1, 0, 1, 0, 1]
    res = stats.paired_bootstrap(a, a)
    assert res["diff"] == 0 and res["ci"] == (0.0, 0.0)
    b = [1] * 8
    res = stats.paired_bootstrap([0] * 8, b)
    assert res["diff"] == 1.0 and res["ci"] == (1.0, 1.0)


def test_paired_bootstrap_ci_matches_normal_approximation():
    rng = np.random.default_rng(0)
    a = rng.integers(0, 2, 400)
    b = np.where(rng.random(400) < 0.15, 1 - a, a)  # 15% of cases flip
    res = stats.paired_bootstrap(a, b)
    d = b - a
    se = d.std(ddof=1) / math.sqrt(d.size)
    lo, hi = res["ci"]
    assert lo == pytest.approx(d.mean() - 1.96 * se, abs=0.01)
    assert hi == pytest.approx(d.mean() + 1.96 * se, abs=0.01)


def test_bootstrap_ci_close_to_wald_for_large_n():
    x = [1] * 260 + [0] * 40  # 260/300
    lo, hi = stats.bootstrap_ci(x)
    p = 260 / 300
    se = math.sqrt(p * (1 - p) / 300)
    assert lo == pytest.approx(p - 1.96 * se, abs=0.01)
    assert hi == pytest.approx(p + 1.96 * se, abs=0.01)
    assert stats.bootstrap_ci(x) == stats.bootstrap_ci(x)  # seeded (H14)


def test_noise_floor_matches_plan_rule_of_thumb():
    assert stats.noise_floor(60, 2) == pytest.approx(0.0913, abs=1e-3)   # plan: about +/- 9 points
    assert stats.noise_floor(300, 2) == pytest.approx(0.0408, abs=1e-3)  # plan: about +/- 4 points


def test_percentile_linear_interpolation():
    # numpy linear method: p50 of 1..10 = 5.5, p95 = 9.55
    assert stats.percentile(range(1, 11), 50) == pytest.approx(5.5)
    assert stats.percentile(range(1, 11), 95) == pytest.approx(9.55)
    assert math.isnan(stats.percentile([], 50))
