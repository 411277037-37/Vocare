"""Read-only analysis of exact DEVELOPMENT token/queue/worker/playback events."""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import numpy as np

from eval.final_validation_common import write_json


def distribution(values: list[float]) -> dict:
    return {"n": len(values), "p50": float(np.median(values)) if values else None,
            "p95": float(np.percentile(values, 95)) if values else None}


def analyse(path: Path) -> dict:
    rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line]
    measured = [row for row in rows if not row["warmup"]]
    output = {"status": "DEVELOPMENT_ONLY", "raw_checks": str(path),
              "total": len(measured), "correct": sum(r["correct"] for r in measured),
              "invalid_or_failed": [r["run_id"] for r in measured if r["status"] != "ok"],
              "modes": {}}
    for mode in ("sequential", "streaming"):
        records = [r for r in measured if r["mode"] == mode and r["status"] == "ok"]
        metrics: dict[str, list[float]] = {}
        tts_overlap = playback_overlap = 0
        for row in records:
            stamps = dict(row["timeline"])
            stamps["final_llm_request_at"] = row.get("final_llm_request_at")
            first = row["queued"][0] if row["queued"] else None
            request = row["render_requests"][0] if row["render_requests"] else {}
            worker = next((e for e in row["tts_worker_events"]
                           if e["text"] == first and request.get("request_at") is not None
                           and e["start_at"] >= request["request_at"]), {})
            stamps["tts_request_at"] = request.get("request_at")
            stamps["tts_worker_start_at"] = worker.get("start_at")
            stages = {
                "speech_end_to_final_stt_ms": ("speech_end_ts", "final_stt_done_ts"),
                "stt_to_decision_ms": ("final_stt_done_ts", "decision_done_ts"),
                "decision_to_llm_request_ms": ("decision_done_ts", "final_llm_request_at"),
                "llm_request_to_first_token_ms": ("final_llm_request_at", "first_llm_token_ts"),
                "first_token_to_usable_chunk_ms": ("first_llm_token_ts", "first_sentence_ready_ts"),
                "usable_chunk_to_tts_request_ms": ("first_sentence_ready_ts", "tts_request_at"),
                "tts_executor_queue_ms": ("tts_request_at", "tts_worker_start_at"),
                "tts_worker_to_audio_ready_ms": ("tts_worker_start_at", "first_tts_ready_ts"),
                "audio_ready_to_playback_ms": ("first_tts_ready_ts", "first_audio_playback_ts"),
                "speech_end_to_first_audio_ms": ("speech_end_ts", "first_audio_playback_ts"),
                "decision_to_first_audio_ms": ("decision_done_ts", "first_audio_playback_ts"),
                "first_token_to_first_audio_ms": ("first_llm_token_ts", "first_audio_playback_ts"),
                "llm_request_to_complete_ms": ("final_llm_request_at", "llm_done_ts"),
            }
            for name, (start, end) in stages.items():
                if stamps.get(start) is not None and stamps.get(end) is not None:
                    metrics.setdefault(name, []).append(1000 * (float(stamps[end]) - float(stamps[start])))
            if row.get("first_chunk_chars") is not None:
                metrics.setdefault("first_chunk_chars", []).append(row["first_chunk_chars"])
            if stamps.get("llm_done_ts") is not None:
                tts_overlap += bool(worker.get("start_at") is not None and worker["start_at"] < stamps["llm_done_ts"])
                playback_overlap += bool(stamps.get("first_audio_playback_ts") is not None and stamps["first_audio_playback_ts"] < stamps["llm_done_ts"])
        output["modes"][mode] = {
            "valid_turns": len(records), "metrics": {k: distribution(v) for k, v in metrics.items()},
            "tts_started_before_llm_done": tts_overlap, "playback_started_before_llm_done": playback_overlap,
            "underrun_count": sum(r["underrun_count"] for r in records),
            "underrun_ms": sum(r["underrun_ms"] for r in records),
        }
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("checks", type=Path)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = analyse(args.checks)
    write_json(args.output, result)
    print(json.dumps(result, ensure_ascii=False, indent=2))
    return 0 if result["total"] and result["correct"] == result["total"] and not result["invalid_or_failed"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
