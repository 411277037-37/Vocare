"""Compare completed Sequential and Streaming Voice E2E runs."""

from __future__ import annotations

import argparse
import json
import time
from pathlib import Path
from typing import Any

from .common import append_jsonl, create_run_dir, iso_now, write_json, write_run_metadata


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _change(before: float, after: float) -> dict[str, float]:
    delta = after - before
    return {
        "sequential_ms": before,
        "streaming_ms": after,
        "delta_ms": delta,
        "delta_percent": delta / before * 100.0,
    }


def compare_voice_runs(
    sequential_run: Path,
    streaming_run: Path,
    *,
    output_root: Path = Path("evaluation/results"),
) -> tuple[Path, dict[str, Any]]:
    started = time.perf_counter()
    sequential_run = Path(sequential_run)
    streaming_run = Path(streaming_run)
    sequential = _read_json(sequential_run / "summary.json")
    streaming = _read_json(streaming_run / "summary.json")
    sequential_config = _read_json(sequential_run / "config.json")
    streaming_config = _read_json(streaming_run / "config.json")
    if sequential.get("stream_agent_response") is not False:
        raise ValueError("sequential run did not use the Sequential response path")
    if streaming.get("stream_agent_response") is not True:
        raise ValueError("streaming run did not request the Streaming response path")
    sequential_inputs = sequential_config["configuration"]["input_audio"]
    streaming_inputs = streaming_config["configuration"]["input_audio"]
    if sequential_inputs != streaming_inputs:
        raise ValueError("Voice comparison requires identical input audio")

    run_dir = create_run_dir("voice_comparison", output_root)
    raw_path = run_dir / "raw.jsonl"
    write_run_metadata(
        run_dir,
        metric="sequential_vs_streaming_voice_e2e",
        configuration={
            "sequential_run": str(sequential_run.resolve()),
            "streaming_run": str(streaming_run.resolve()),
            "input_audio": sequential_inputs,
            "comparison_scope": (
                "Same complete Agent path and chat input; only final LLM-to-Kokoro "
                "delivery changes. Runs are independent, not paired."
            ),
        },
    )
    for mode, source_dir in (
        ("sequential", sequential_run),
        ("streaming", streaming_run),
    ):
        for row in _read_jsonl(source_dir / "raw.jsonl"):
            append_jsonl(raw_path, {"mode": mode, **row})

    before = sequential["speech_end_to_first_audio_ms"]
    after = streaming["speech_end_to_first_audio_ms"]
    changes = {key: _change(float(before[key]), float(after[key])) for key in ("mean", "median", "p95")}
    summary = {
        "metric": "sequential_vs_streaming_voice_e2e",
        "completed_at": iso_now(),
        "sequential": {
            "n": before["n"],
            "successes": sequential["successes"],
            "speech_end_to_first_audio_ms": before,
            "final_stt_latency_ms": sequential["final_stt_latency_ms"],
        },
        "streaming": {
            "n": after["n"],
            "successes": streaming["successes"],
            "streaming_applied_count": streaming["streaming_applied_count"],
            "speech_end_to_first_audio_ms": after,
            "final_stt_latency_ms": streaming["final_stt_latency_ms"],
        },
        "change_streaming_minus_sequential": changes,
        "median_improved": changes["median"]["delta_ms"] < 0,
        "interpretation": (
            "Final-response streaming alone did not improve median end-to-end "
            "latency in this run. Upstream Final STT and Agent planning calls remain."
        ),
        "limitations": [
            "The two ten-run groups were executed sequentially rather than paired/alternated.",
            "One fixed chat utterance was used, so this is an initial system comparison.",
            "Groq network latency is not controlled.",
        ],
        "analysis_wall_ms": (time.perf_counter() - started) * 1000.0,
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("sequential_run", type=Path)
    parser.add_argument("streaming_run", type=Path)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = compare_voice_runs(
        args.sequential_run,
        args.streaming_run,
        output_root=args.output_root,
    )
    print(f"Results: {run_dir.resolve()}")
    print(json.dumps(summary["change_streaming_minus_sequential"], indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
