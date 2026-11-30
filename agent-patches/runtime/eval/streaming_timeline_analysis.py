"""Per-stage Speech End -> First Audio timeline from an existing streaming run.

Read-only analysis: it re-reads a finished run's raw CSV and never re-runs the
pipeline. The first TTS chunk is reconstructed with the production chunker that
was in force for that run (or the one passed with --chunker), so its length is
what Kokoro actually received.

    .venv-companion/bin/python -m eval.streaming_timeline_analysis <run_dir>
"""

from __future__ import annotations

import argparse
import csv
import json
import statistics
from pathlib import Path

from app.tts.kokoro_streaming import IncrementalSentenceChunker
from evaluation.common import percentile

STAGES = (
    ("speech_end_to_stt_final", "speech_end_ts", "final_stt_done_ts"),
    ("stt_final_to_decision_done", "final_stt_done_ts", "decision_done_ts"),
    # Sequential has no token stream: its first text is the complete reply.
    ("decision_to_llm_first_text", "decision_done_ts", "first_text_ts"),
    ("llm_first_text_to_first_tts_chunk", "first_text_ts", "first_sentence_ready_ts"),
    ("first_tts_chunk_to_audio_ready", "first_sentence_ready_ts", "first_tts_ready_ts"),
    ("audio_ready_to_playback", "first_tts_ready_ts", "first_audio_playback_ts"),
    ("speech_end_to_first_audio", "speech_end_ts", "first_audio_playback_ts"),
)


def _f(value: str) -> float | None:
    return float(value) if value not in ("", None) else None


def first_chunk(text: str) -> str:
    chunker = IncrementalSentenceChunker()
    ready = chunker.feed(text)
    return ready[0] if ready else (chunker.finish() or [""])[0]


def summarize(values: list[float]) -> dict[str, float | int | None]:
    if not values:
        return {"n": 0, "median": None, "p95": None}
    return {
        "n": len(values),
        "median": statistics.median(values),
        "p95": percentile(values, 0.95),
        "min": min(values),
        "max": max(values),
    }


def analyse(run_dir: Path) -> dict:
    try:
        import tiktoken

        encoder = tiktoken.get_encoding("o200k_base")
    except Exception:  # pragma: no cover - optional
        encoder = None
    rows = [
        r
        for r in csv.DictReader((run_dir / "streaming_validation_raw.csv").open(encoding="utf-8"))
        if r["success"] == "True"
    ]
    output: dict = {"run_dir": str(run_dir), "modes": {}}
    for mode in ("sequential", "streaming"):
        arm = [r for r in rows if r["mode"] == mode]
        stage_values: dict[str, list[float]] = {name: [] for name, *_ in STAGES}
        chars: list[float] = []
        tokens: list[float] = []
        reply_chars: list[float] = []
        for r in arm:
            ts = {k: _f(v) for k, v in r.items() if k.endswith("_ts")}
            ts["first_text_ts"] = ts["first_llm_token_ts"] if mode == "streaming" else ts["llm_done_ts"]
            for name, start, end in STAGES:
                if ts.get(start) is not None and ts.get(end) is not None:
                    stage_values[name].append((ts[end] - ts[start]) * 1000)
            chunk = first_chunk(r["assistant_text"])
            chars.append(len(chunk))
            reply_chars.append(len(r["assistant_text"]))
            if encoder is not None:
                tokens.append(len(encoder.encode(chunk)))
        output["modes"][mode] = {
            "stages_ms": {name: summarize(values) for name, values in stage_values.items()},
            "first_chunk_chars": summarize(chars),
            "first_chunk_tokens_o200k": summarize(tokens),
            "reply_chars": summarize(reply_chars),
        }
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("run_dir", type=Path)
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    result = analyse(args.run_dir)
    for mode, data in result["modes"].items():
        print(f"== {mode}")
        for name, stats in data["stages_ms"].items():
            if stats["n"]:
                print(f"  {name:36s} median {stats['median']:8.1f}  p95 {stats['p95']:8.1f}  (n={stats['n']})")
        for key in ("first_chunk_chars", "first_chunk_tokens_o200k", "reply_chars"):
            stats = data[key]
            if stats["n"]:
                print(f"  {key:36s} median {stats['median']:8.1f}  p95 {stats['p95']:8.1f}  max {stats['max']:.0f}")
    if args.json:
        args.json.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
