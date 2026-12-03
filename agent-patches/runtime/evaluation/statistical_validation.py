"""Validate repeated-measure uncertainty with audio-clip cluster bootstrap."""

from __future__ import annotations

import argparse
import json
from collections import defaultdict
from pathlib import Path
from typing import Any

from .common import (
    bootstrap_median_interval,
    cluster_bootstrap_median_interval,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)


def _rows(run_dir: Path) -> list[dict[str, Any]]:
    path = Path(run_dir) / "raw.jsonl"
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _clip_id(row: dict[str, Any], field: str) -> str:
    value = row.get(field)
    if not value:
        raise ValueError(f"missing cluster field {field!r}")
    return Path(str(value)).name


def _metric_validation(
    rows: list[dict[str, Any]],
    *,
    metric_field: str,
    clip_field: str,
) -> dict[str, Any]:
    clusters: dict[str, list[float]] = defaultdict(list)
    for row in rows:
        if row.get("status") != "ok" or row.get(metric_field) is None:
            continue
        clusters[_clip_id(row, clip_field)].append(float(row[metric_field]))
    values = [value for cluster in clusters.values() for value in cluster]
    if not values:
        raise ValueError(f"no successful values for {metric_field}")
    return {
        "descriptive": latency_statistics(values),
        "run_level_median_ci95": bootstrap_median_interval(values),
        "clip_cluster_median_ci95": cluster_bootstrap_median_interval(clusters),
        "cluster_sizes": {key: len(clusters[key]) for key in sorted(clusters)},
    }


def validate_repeated_measure_uncertainty(
    *,
    stt_run: Path,
    voice_run: Path,
    output_root: Path = Path("evaluation/results"),
) -> tuple[Path, dict[str, Any]]:
    stt_run = Path(stt_run)
    voice_run = Path(voice_run)
    stt_rows = _rows(stt_run)
    voice_rows = _rows(voice_run)

    summary = {
        "metric": "repeated_measure_statistical_validation",
        "completed_at": iso_now(),
        "design": (
            "14 unique audio clips with three repeated runs per clip. Run-level "
            "bootstrap treats observations independently; cluster bootstrap "
            "resamples unique clips and retains all repeated runs."
        ),
        "interpretation": {
            "median": "central tendency of observed runs",
            "p95": "upper-tail behavior of observed runs",
            "confidence_interval": "uncertainty of the estimated median",
            "cluster_interval": (
                "uncertainty after accounting for dependence among repeats of "
                "the same audio clip"
            ),
        },
        "stt": {
            "rtf": _metric_validation(
                stt_rows, metric_field="rtf", clip_field="audio_path"
            ),
            "final_stt_latency_ms": _metric_validation(
                stt_rows,
                metric_field="final_stt_latency_ms",
                clip_field="audio_path",
            ),
        },
        "voice": {
            "speech_end_to_first_audio_ms": _metric_validation(
                voice_rows,
                metric_field="speech_end_to_first_audio_ms",
                clip_field="input_audio",
            ),
            "final_stt_latency_ms": _metric_validation(
                voice_rows,
                metric_field="final_stt_latency_ms",
                clip_field="input_audio",
            ),
        },
        "source_runs": {
            "stt": str(stt_run),
            "voice": str(voice_run),
        },
    }

    for family in (summary["stt"], summary["voice"]):
        for metric in family.values():
            cluster_ci = metric["clip_cluster_median_ci95"]
            if cluster_ci["cluster_n"] != 14 or cluster_ci["observation_n"] != 42:
                raise ValueError("expected 14 clips × 3 runs for repeated-measure analysis")
            if set(metric["cluster_sizes"].values()) != {3}:
                raise ValueError("every audio clip must have exactly three successful runs")

    run_dir = create_run_dir("statistical_validation", output_root)
    write_run_metadata(
        run_dir,
        metric="repeated_measure_statistical_validation",
        configuration={
            "source_runs": {
                "stt": str(stt_run),
                "voice": str(voice_run),
            },
            "bootstrap_resamples": 10_000,
            "bootstrap_seed": 20260922,
            "resampling_units": ["individual run", "unique audio clip"],
            "raw_data_policy": "read-only analysis of persisted raw.jsonl rows",
        },
    )
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--stt-run", type=Path, required=True)
    parser.add_argument("--voice-run", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = validate_repeated_measure_uncertainty(
        stt_run=args.stt_run,
        voice_run=args.voice_run,
        output_root=args.output_root,
    )
    print(f"Results: {run_dir.resolve()}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
