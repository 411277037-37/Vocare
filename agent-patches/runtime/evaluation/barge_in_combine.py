"""Combine persisted Barge-in observations without rerunning audio hardware.

This is intended for an interrupted interactive session that was resumed in a
new process.  It copies every source row into a new immutable run directory,
keeps its provenance, and calculates statistics only from successful rows.
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Sequence

from evaluation.common import (
    DEFAULT_RESULTS_DIR,
    append_jsonl,
    bootstrap_median_interval,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    if not path.is_file():
        raise FileNotFoundError(f"Barge-in raw results not found: {path}")
    rows: list[dict[str, Any]] = []
    for line_number, line in enumerate(
        path.read_text(encoding="utf-8").splitlines(), start=1
    ):
        if not line.strip():
            continue
        try:
            value = json.loads(line)
        except json.JSONDecodeError as exc:
            raise ValueError(f"Invalid JSON at {path}:{line_number}") from exc
        if not isinstance(value, dict):
            raise ValueError(f"Expected JSON object at {path}:{line_number}")
        rows.append(value)
    return rows


def combine_barge_in_runs(
    source_dirs: Sequence[Path],
    *,
    output_root: Path = DEFAULT_RESULTS_DIR,
) -> tuple[Path, dict[str, Any]]:
    if not source_dirs:
        raise ValueError("At least one source run is required")

    resolved_sources = [Path(path) for path in source_dirs]
    run_dir = create_run_dir("barge_in_combined", output_root)
    write_run_metadata(
        run_dir,
        metric="barge_in_latency_combined",
        configuration={
            "source_runs": [str(path) for path in resolved_sources],
            "aggregation": "all persisted rows; statistics use status=ok only",
            "definition": (
                "VAD speech-start sample mapped to capture clock -> "
                "playback abort/close completed"
            ),
        },
    )

    output_rows: list[dict[str, Any]] = []
    for source_dir in resolved_sources:
        for row in _read_jsonl(source_dir / "raw.jsonl"):
            copied = dict(row)
            copied["source_run"] = str(source_dir)
            copied["source_trial"] = row.get("trial")
            copied["combined_trial"] = len(output_rows) + 1
            output_rows.append(copied)
            append_jsonl(run_dir / "raw.jsonl", copied)

    successful = [row for row in output_rows if row.get("status") == "ok"]
    failed = [row for row in output_rows if row.get("status") != "ok"]
    latency_values = [float(row["barge_in_latency_ms"]) for row in successful]
    teardown_values = [float(row["stop_teardown_ms"]) for row in successful]
    summary: dict[str, Any] = {
        "metric": "barge_in_latency_combined",
        "completed_at": iso_now(),
        "definition": (
            "User speech-start sample on the capture clock to actual playback "
            "stream abort/close completion"
        ),
        "source_runs": [str(path) for path in resolved_sources],
        "raw_rows": len(output_rows),
        "successful_trials": len(successful),
        "failed_trials": len(failed),
        "barge_in_latency_ms": latency_statistics(latency_values),
        "barge_in_median_ci95": bootstrap_median_interval(latency_values),
        "stop_teardown_ms": latency_statistics(teardown_values),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Combine persisted Barge-in runs into one traceable result"
    )
    parser.add_argument("source_dirs", nargs="+", type=Path)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_RESULTS_DIR)
    return parser


def main(argv: Sequence[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    run_dir, summary = combine_barge_in_runs(
        args.source_dirs,
        output_root=args.output_root,
    )
    stats = summary["barge_in_latency_ms"]
    print(f"Results: {run_dir}")
    print(f"Successful trials: {summary['successful_trials']}")
    print(f"Median: {stats['median']:.1f} ms")
    print(f"P95: {stats['p95']:.1f} ms")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
