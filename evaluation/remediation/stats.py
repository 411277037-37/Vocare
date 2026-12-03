"""Shared statistics for the second-stage evaluation (docs/final-research/extended-evaluation/PROTOCOL.md §0).

Intervals describe sampling variation within these synthetic sets, not a population of real seniors.
"""
from __future__ import annotations

import math
import random
import statistics
from typing import Callable, Iterable, Sequence

from scipy import stats as _st

SEED = 20261203
RESAMPLES = 10_000


def wilson(successes: int, n: int, z: float = 1.959963984540054) -> dict:
    """Wilson score interval for a proportion of independent units."""
    if n == 0:
        return {"k": 0, "n": 0, "p": None, "lower": None, "upper": None, "method": "wilson"}
    p = successes / n
    denom = 1 + z * z / n
    centre = (p + z * z / (2 * n)) / denom
    half = z * math.sqrt(p * (1 - p) / n + z * z / (4 * n * n)) / denom
    return {"k": successes, "n": n, "p": p, "lower": max(0.0, centre - half), "upper": min(1.0, centre + half),
            "method": "wilson"}


def cluster_bootstrap(groups: dict[str, list[float]], statistic: Callable[[list[float]], float] = statistics.mean,
                      *, resamples: int = RESAMPLES, seed: int = SEED) -> dict:
    """Percentile bootstrap that resamples whole clusters (target memory, scenario, question pair)."""
    keys = sorted(groups)
    values = [v for k in keys for v in groups[k]]
    if not values:
        return {"estimate": None, "lower": None, "upper": None, "clusters": 0, "n": 0}
    rng = random.Random(seed)
    samples = []
    for _ in range(resamples):
        chosen = [v for k in rng.choices(keys, k=len(keys)) for v in groups[k]]
        samples.append(statistic(chosen))
    samples.sort()
    return {"estimate": statistic(values), "lower": samples[int(0.025 * resamples)],
            "upper": samples[int(0.975 * resamples) - 1], "clusters": len(keys), "n": len(values),
            "method": f"cluster percentile bootstrap ({resamples}, seed {seed})"}


def paired_cluster_diff(groups_a: dict[str, list[float]], groups_b: dict[str, list[float]], *,
                        resamples: int = RESAMPLES, seed: int = SEED) -> dict:
    """Difference of means (a − b) on the same units, resampling clusters jointly."""
    keys = sorted(groups_a)
    assert keys == sorted(groups_b)
    def diff(selected):
        a = [v for k in selected for v in groups_a[k]]
        b = [v for k in selected for v in groups_b[k]]
        return statistics.mean(a) - statistics.mean(b)
    rng = random.Random(seed)
    samples = sorted(diff(rng.choices(keys, k=len(keys))) for _ in range(resamples))
    return {"estimate": diff(keys), "lower": samples[int(0.025 * resamples)],
            "upper": samples[int(0.975 * resamples) - 1], "clusters": len(keys),
            "method": f"paired cluster bootstrap ({resamples}, seed {seed})"}


def mcnemar(a: Sequence[bool], b: Sequence[bool]) -> dict:
    """Exact McNemar test on paired binary outcomes (two-sided binomial on discordant pairs)."""
    assert len(a) == len(b)
    only_a = sum(1 for x, y in zip(a, b) if x and not y)
    only_b = sum(1 for x, y in zip(a, b) if y and not x)
    n = only_a + only_b
    p = 1.0 if n == 0 else min(1.0, _st.binomtest(only_a, n, 0.5).pvalue)
    return {"a_only": only_a, "b_only": only_b, "discordant": n, "p_value": p,
            "diff": (sum(a) - sum(b)) / len(a) if a else None, "method": "exact McNemar"}


def mean_ci(values: Sequence[float]) -> dict:
    """Mean with a t-distribution 95% CI across independent replicates (e.g. seeds)."""
    values = list(values)
    n = len(values)
    if n == 0:
        return {"mean": None, "sd": None, "n": 0, "lower": None, "upper": None}
    mean = statistics.fmean(values)
    sd = statistics.stdev(values) if n > 1 else 0.0
    half = _st.t.ppf(0.975, n - 1) * sd / math.sqrt(n) if n > 1 else 0.0
    return {"mean": mean, "sd": sd, "n": n, "lower": mean - half, "upper": mean + half, "method": "t 95% CI"}


def paired_diff(a: Sequence[float], b: Sequence[float]) -> dict:
    """Paired difference a − b over the same replicates: mean, t CI, Cohen's d_z, Wilcoxon signed-rank."""
    diffs = [x - y for x, y in zip(a, b)]
    summary = mean_ci(diffs)
    sd = summary["sd"]
    nonzero = [d for d in diffs if abs(d) > 1e-12]
    if len(nonzero) >= 1:
        try:
            p = float(_st.wilcoxon(diffs, zero_method="wilcox").pvalue)
        except ValueError:
            p = 1.0
    else:
        p = 1.0
    return {**summary, "d_z": (summary["mean"] / sd) if sd else None, "wilcoxon_p": p,
            "wins": sum(d > 1e-12 for d in diffs), "ties": sum(abs(d) <= 1e-12 for d in diffs),
            "losses": sum(d < -1e-12 for d in diffs)}


def holm(pvalues: dict[str, float]) -> dict[str, float]:
    """Holm step-down adjusted p-values."""
    ordered = sorted(pvalues.items(), key=lambda kv: kv[1])
    m = len(ordered)
    adjusted, running = {}, 0.0
    for i, (key, p) in enumerate(ordered):
        running = max(running, min(1.0, (m - i) * p))
        adjusted[key] = running
    return adjusted


def bootstrap_quantile(values: Sequence[float], q: float, *, resamples: int = 4000, seed: int = SEED) -> dict:
    """Quantile (e.g. median, P95) with a percentile bootstrap CI over independent observations."""
    values = sorted(values)
    if not values:
        return {"estimate": None, "lower": None, "upper": None, "n": 0}
    def quantile(xs):
        xs = sorted(xs)
        pos = q * (len(xs) - 1)
        lo, hi = math.floor(pos), math.ceil(pos)
        return xs[lo] + (xs[hi] - xs[lo]) * (pos - lo)
    rng = random.Random(seed)
    samples = sorted(quantile(rng.choices(values, k=len(values))) for _ in range(resamples))
    return {"estimate": quantile(values), "lower": samples[int(0.025 * resamples)],
            "upper": samples[int(0.975 * resamples) - 1], "n": len(values)}


def cohen_kappa(a: Sequence[bool], b: Sequence[bool]) -> dict:
    n = len(a)
    if n == 0:
        return {"kappa": None, "n": 0}
    po = sum(x == y for x, y in zip(a, b)) / n
    pa, pb = sum(a) / n, sum(b) / n
    pe = pa * pb + (1 - pa) * (1 - pb)
    return {"kappa": (po - pe) / (1 - pe) if pe < 1 else 1.0, "agreement": po, "n": n}


def confusion(truth: Sequence[bool], predicted: Sequence[bool]) -> dict:
    tp = sum(t and p for t, p in zip(truth, predicted))
    fp = sum((not t) and p for t, p in zip(truth, predicted))
    fn = sum(t and not p for t, p in zip(truth, predicted))
    tn = sum((not t) and not p for t, p in zip(truth, predicted))
    precision = tp / (tp + fp) if tp + fp else None
    recall = tp / (tp + fn) if tp + fn else None
    f1 = 2 * precision * recall / (precision + recall) if precision and recall else (0.0 if precision == 0 or recall == 0 else None)
    return {"tp": tp, "fp": fp, "fn": fn, "tn": tn, "precision": precision, "recall": recall, "f1": f1,
            "precision_ci": wilson(tp, tp + fp), "recall_ci": wilson(tp, tp + fn),
            "false_block_rate": wilson(fp, fp + tn), "miss_rate": wilson(fn, tp + fn)}


def iter_pairs(items: Iterable, key: Callable):
    groups: dict = {}
    for item in items:
        groups.setdefault(key(item), []).append(item)
    return groups
