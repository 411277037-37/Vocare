"""Compute confidence intervals from persisted formal-evaluation raw rows."""

from __future__ import annotations

import argparse
import json
from pathlib import Path
from typing import Any, Iterable

from .common import (
    bootstrap_median_interval,
    create_run_dir,
    iso_now,
    wilson_interval,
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


def _successful_values(
    rows: Iterable[dict[str, Any]], field: str
) -> list[float]:
    return [
        float(row[field])
        for row in rows
        if row.get("status") == "ok" and row.get(field) is not None
    ]


def analyze_formal_uncertainty(
    *,
    router_run: Path,
    rag_run: Path,
    stt_run: Path,
    voice_run: Path,
    barge_in_run: Path,
    output_root: Path = Path("evaluation/results"),
) -> tuple[Path, dict[str, Any]]:
    sources = {
        "router": Path(router_run),
        "rag": Path(rag_run),
        "stt": Path(stt_run),
        "voice": Path(voice_run),
        "barge_in": Path(barge_in_run),
    }
    rows = {name: _rows(path) for name, path in sources.items()}

    router_correct = sum(bool(row.get("correct")) for row in rows["router"])
    rag_top1 = sum(bool(row.get("top1_hit")) for row in rows["rag"])
    summary = {
        "metric": "formal_evaluation_uncertainty",
        "completed_at": iso_now(),
        "methods": {
            "proportions": "two-sided Wilson score 95% interval",
            "medians": (
                "two-sided percentile bootstrap 95% interval, 10,000 "
                "resamples, deterministic seed 20260922"
            ),
        },
        "router_accuracy": wilson_interval(router_correct, len(rows["router"])),
        "rag_top1_hit_rate": wilson_interval(rag_top1, len(rows["rag"])),
        "stt_median_rtf": bootstrap_median_interval(
            _successful_values(rows["stt"], "rtf")
        ),
        "voice_median_speech_end_to_first_audio_ms": bootstrap_median_interval(
            _successful_values(rows["voice"], "speech_end_to_first_audio_ms")
        ),
        "barge_in_median_latency_ms": bootstrap_median_interval(
            _successful_values(rows["barge_in"], "barge_in_latency_ms")
        ),
        "source_runs": {name: str(path) for name, path in sources.items()},
    }
    run_dir = create_run_dir("formal_uncertainty", output_root)
    write_run_metadata(
        run_dir,
        metric="formal_evaluation_uncertainty",
        configuration={
            "source_runs": {name: str(path) for name, path in sources.items()},
            "raw_data_policy": "read-only analysis of persisted raw.jsonl rows",
        },
    )
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--router-run", type=Path, required=True)
    parser.add_argument("--rag-run", type=Path, required=True)
    parser.add_argument("--stt-run", type=Path, required=True)
    parser.add_argument("--voice-run", type=Path, required=True)
    parser.add_argument("--barge-in-run", type=Path, required=True)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = analyze_formal_uncertainty(
        router_run=args.router_run,
        rag_run=args.rag_run,
        stt_run=args.stt_run,
        voice_run=args.voice_run,
        barge_in_run=args.barge_in_run,
        output_root=args.output_root,
    )
    print(f"Results: {run_dir.resolve()}")
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
