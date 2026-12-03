"""Shared raw-result storage and descriptive statistics."""

from __future__ import annotations

import json
import platform
import random
import statistics
import sys
from datetime import datetime
from pathlib import Path
from statistics import NormalDist
from typing import Any, Iterable


DEFAULT_RESULTS_DIR = Path("evaluation/results")
DEFAULT_BOOTSTRAP_RESAMPLES = 10_000
DEFAULT_BOOTSTRAP_SEED = 20260922


def iso_now() -> str:
    return datetime.now().astimezone().isoformat()


def percentile(values: Iterable[float], probability: float) -> float | None:
    """Return a linearly interpolated percentile without extra dependencies."""
    samples = sorted(float(value) for value in values)
    if not samples:
        return None
    if not 0 <= probability <= 1:
        raise ValueError("probability must be between 0 and 1")
    position = (len(samples) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(samples) - 1)
    fraction = position - lower
    return samples[lower] + (samples[upper] - samples[lower]) * fraction


def latency_statistics(values: Iterable[float]) -> dict[str, float | int | None]:
    """Summarize milliseconds or ratios; the caller labels the unit."""
    samples = [float(value) for value in values]
    if not samples:
        return {
            "n": 0,
            "mean": None,
            "median": None,
            "min": None,
            "max": None,
            "p95": None,
        }
    ordered = sorted(samples)
    count = len(ordered)
    middle = count // 2
    median = (
        ordered[middle]
        if count % 2
        else (ordered[middle - 1] + ordered[middle]) / 2
    )
    return {
        "n": count,
        "mean": sum(ordered) / count,
        "median": median,
        "min": ordered[0],
        "max": ordered[-1],
        "p95": percentile(ordered, 0.95),
    }


def wilson_interval(
    successes: int,
    total: int,
    *,
    confidence: float = 0.95,
) -> dict[str, float | int | str]:
    """Wilson score interval for a binomial proportion."""
    if total < 1:
        raise ValueError("total must be at least 1")
    if not 0 <= successes <= total:
        raise ValueError("successes must be between zero and total")
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between zero and one")
    z = NormalDist().inv_cdf(0.5 + confidence / 2)
    proportion = successes / total
    denominator = 1 + z * z / total
    center = (proportion + z * z / (2 * total)) / denominator
    margin = (
        z
        * ((proportion * (1 - proportion) / total + z * z / (4 * total * total)) ** 0.5)
        / denominator
    )
    return {
        "method": "Wilson score interval",
        "confidence": confidence,
        "successes": successes,
        "n": total,
        "lower": max(0.0, center - margin),
        "upper": min(1.0, center + margin),
    }


def bootstrap_median_interval(
    values: Iterable[float],
    *,
    confidence: float = 0.95,
    resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
) -> dict[str, float | int | str | None]:
    """Deterministic percentile-bootstrap interval for the sample median."""
    samples = [float(value) for value in values]
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between zero and one")
    if resamples < 1:
        raise ValueError("resamples must be at least 1")
    if not samples:
        return {
            "method": "percentile bootstrap",
            "confidence": confidence,
            "resamples": resamples,
            "seed": seed,
            "n": 0,
            "estimate": None,
            "lower": None,
            "upper": None,
        }
    generator = random.Random(seed)
    count = len(samples)
    medians = [
        statistics.median(generator.choices(samples, k=count))
        for _ in range(resamples)
    ]
    alpha = (1 - confidence) / 2
    return {
        "method": "percentile bootstrap",
        "confidence": confidence,
        "resamples": resamples,
        "seed": seed,
        "n": count,
        "estimate": float(statistics.median(samples)),
        "lower": percentile(medians, alpha),
        "upper": percentile(medians, 1 - alpha),
    }


def cluster_bootstrap_median_interval(
    clusters: dict[str, Iterable[float]],
    *,
    confidence: float = 0.95,
    resamples: int = DEFAULT_BOOTSTRAP_RESAMPLES,
    seed: int = DEFAULT_BOOTSTRAP_SEED,
) -> dict[str, float | int | str | None]:
    """Bootstrap a median while resampling complete clusters.

    Every selected cluster contributes all of its observations. Selecting the
    same cluster more than once duplicates that complete cluster in the
    resample. This preserves within-cluster dependence instead of treating
    repeated measurements as independent observations.
    """
    if not 0 < confidence < 1:
        raise ValueError("confidence must be between zero and one")
    if resamples < 1:
        raise ValueError("resamples must be at least 1")

    prepared = {
        str(cluster_id): [float(value) for value in values]
        for cluster_id, values in clusters.items()
    }
    if any(not values for values in prepared.values()):
        raise ValueError("each cluster must contain at least one observation")
    cluster_ids = sorted(prepared)
    observations = [
        value for cluster_id in cluster_ids for value in prepared[cluster_id]
    ]
    if not cluster_ids:
        return {
            "method": "cluster percentile bootstrap",
            "resampling_unit": "cluster",
            "confidence": confidence,
            "resamples": resamples,
            "seed": seed,
            "cluster_n": 0,
            "observation_n": 0,
            "estimate": None,
            "lower": None,
            "upper": None,
        }

    generator = random.Random(seed)
    cluster_count = len(cluster_ids)
    medians: list[float] = []
    for _ in range(resamples):
        selected = generator.choices(cluster_ids, k=cluster_count)
        sample = [value for cluster_id in selected for value in prepared[cluster_id]]
        medians.append(float(statistics.median(sample)))

    alpha = (1 - confidence) / 2
    return {
        "method": "cluster percentile bootstrap",
        "resampling_unit": "unique audio clip",
        "confidence": confidence,
        "resamples": resamples,
        "seed": seed,
        "cluster_n": cluster_count,
        "observation_n": len(observations),
        "estimate": float(statistics.median(observations)),
        "lower": percentile(medians, alpha),
        "upper": percentile(medians, 1 - alpha),
    }


def create_run_dir(metric: str, root: Path = DEFAULT_RESULTS_DIR) -> Path:
    """Create a unique result directory and never overwrite a prior run."""
    stamp = datetime.now().astimezone().strftime("%Y%m%d_%H%M%S_%f")
    path = root / f"{metric}_{stamp}"
    path.mkdir(parents=True, exist_ok=False)
    return path


def append_jsonl(path: Path, record: dict[str, Any]) -> None:
    """Persist one raw observation immediately, including failed observations."""
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False, default=str) + "\n")
        handle.flush()


def write_json(path: Path, payload: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        json.dumps(payload, ensure_ascii=False, indent=2, default=str) + "\n",
        encoding="utf-8",
    )


def write_run_metadata(
    run_dir: Path,
    *,
    metric: str,
    configuration: dict[str, Any],
) -> Path:
    path = run_dir / "config.json"
    write_json(
        path,
        {
            "metric": metric,
            "started_at": iso_now(),
            "python": sys.version,
            "platform": platform.platform(),
            "machine": platform.machine(),
            "configuration": configuration,
        },
    )
    return path
