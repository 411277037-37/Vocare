"""DEVELOPMENT ONLY: compare Streaming candidates run by eval/streaming_dev_benchmark.py.

For each candidate directory under eval/results/streaming_dev/ the latest run is
read (raw CSV, summary.json, turn_checks JSONL). Reported per mode: P50 / P95 /
IQR of Speech End -> First Audio, Decision Done -> First Audio, LLM First Token
-> First Audio (Streaming), stage medians, first chunk length, first TTS render,
correctness checks and underruns, plus the harness's paired statistics. Runs
whose wall-clock window overlaps a macOS sleep (pmset log) are counted and
listed, never silently dropped.

    .venv-companion/bin/python -m eval.streaming_dev_compare baseline clause clause+prime clause+prime+keepalive
"""

from __future__ import annotations

import argparse
import csv
import json
import re
import subprocess
from datetime import datetime, timedelta
from pathlib import Path

from evaluation.common import percentile

ROOT = Path("eval/results/streaming_dev")


def latest_run(candidate: str) -> Path:
    runs = sorted((ROOT / candidate).glob("streaming_validation_*/summary.json"))
    if not runs:
        raise SystemExit(f"No completed run for {candidate}")
    return runs[-1].parent


def sleep_windows() -> list[tuple[datetime, datetime]]:
    log = subprocess.run(["pmset", "-g", "log"], capture_output=True, text=True).stdout
    windows, start = [], None
    for line in log.splitlines():
        match = re.match(r"(\d{4}-\d\d-\d\d \d\d:\d\d:\d\d) [+-]\d{4} (\w+)", line)
        if not match:
            continue
        stamp = datetime.strptime(match.group(1), "%Y-%m-%d %H:%M:%S")
        if "Entering Sleep" in line and start is None:
            start = stamp
        elif match.group(2) in ("Wake", "DarkWake") and start is not None and "Wake from" in line:
            windows.append((start, stamp))
            start = None
    return windows


def normalise(text: str) -> str:
    return "".join(re.sub(r"\*\*|__", "", text).split())


def stats(values: list[float]) -> dict[str, float | int | None]:
    values = [float(v) for v in values if v is not None]
    if not values:
        return {"n": 0, "p50": None, "p95": None, "iqr": None}
    return {
        "n": len(values),
        "p50": percentile(values, 0.5),
        "p95": percentile(values, 0.95),
        "iqr": percentile(values, 0.75) - percentile(values, 0.25),
    }


def ms(row: dict[str, str], end: str, start: str) -> float | None:
    if not row.get(end) or not row.get(start):
        return None
    return (float(row[end]) - float(row[start])) * 1000


def analyse(candidate: str, windows: list[tuple[datetime, datetime]]) -> dict:
    run_dir = latest_run(candidate)
    summary = json.loads((run_dir / "summary.json").read_text(encoding="utf-8"))
    rows = list(csv.DictReader((run_dir / "streaming_validation_raw.csv").open(encoding="utf-8")))
    # The benchmark stamps its checks file a moment before the harness creates
    # the run directory; pair them by the nearest timestamp.
    run_stamp = datetime.strptime("_".join(run_dir.name.split("_")[2:4]), "%Y%m%d_%H%M%S")
    checks_files = sorted(
        (ROOT / candidate).glob("turn_checks_*.jsonl"),
        key=lambda p: abs(
            (datetime.strptime(p.stem.removeprefix("turn_checks_"), "%Y%m%d_%H%M%S") - run_stamp).total_seconds()
        ),
    )
    checks = {}
    if checks_files:
        for line in checks_files[0].read_text(encoding="utf-8").splitlines():
            record = json.loads(line)
            if not record.get("warmup"):
                checks[record["run_id"]] = record
    # Re-check text fidelity with the current rule so runs recorded before the
    # markdown-aware comparison are judged the same way.
    texts = {r["run_id"]: r["assistant_text"] for r in rows}
    for record in checks.values():
        text_ok = normalise("".join(record["queued"])) == normalise(texts.get(record["run_id"], ""))
        problems = [p for p in record["problems"] if not p.startswith("queued clauses")]
        if not text_ok:
            problems.append("queued clauses do not reproduce the reply text (missing or duplicated text)")
        record["problems"], record["correct"] = problems, not problems
    slept = []
    for row in rows:
        started = datetime.fromisoformat(row["recorded_at"]).replace(tzinfo=None)
        duration = float(row["total_turn_ms"] or 0) / 1000 + 30
        if any(s <= started + timedelta(seconds=duration) and started <= e for s, e in windows):
            slept.append(row["run_id"])
    result = {"run_dir": str(run_dir), "modes": {}, "slept_runs": slept}
    for mode in ("sequential", "streaming"):
        arm = [r for r in rows if r["mode"] == mode and r["success"] == "True"]
        arm_checks = [checks[r["run_id"]] for r in rows if r["mode"] == mode and r["run_id"] in checks]
        result["modes"][mode] = {
            "speech_end_to_first_audio": stats([ms(r, "first_audio_playback_ts", "speech_end_ts") for r in arm]),
            "decision_to_first_audio": stats([ms(r, "first_audio_playback_ts", "decision_done_ts") for r in arm]),
            "first_token_to_first_audio": stats([ms(r, "first_audio_playback_ts", "first_llm_token_ts") for r in arm]),
            "stt_final_ms": stats([ms(r, "final_stt_done_ts", "speech_end_ts") for r in arm]),
            "planner_ms": stats([ms(r, "decision_done_ts", "final_stt_done_ts") for r in arm]),
            "decision_to_first_text": stats(
                [ms(r, "first_llm_token_ts" if mode == "streaming" else "llm_done_ts", "decision_done_ts") for r in arm]
            ),
            "first_chunk_ready_to_tts_ready": stats([ms(r, "first_tts_ready_ts", "first_sentence_ready_ts") for r in arm]),
            "tts_ready_to_playback": stats([ms(r, "first_audio_playback_ts", "first_tts_ready_ts") for r in arm]),
            "first_chunk_chars": stats([c["first_chunk_chars"] for c in arm_checks]),
            "chunks_per_reply": stats([c["chunks"] for c in arm_checks]),
            "valid_runs": len(arm),
            "checks_correct": sum(c["correct"] for c in arm_checks),
            "checks_total": len(arm_checks),
            "turns_with_underrun": sum(1 for c in arm_checks if c["underrun_count"]),
            "underrun_ms_total": sum(c["underrun_ms"] for c in arm_checks),
            "problems": sorted({p for c in arm_checks for p in c["problems"]}),
        }
    pairs = summary["paired_streaming_minus_sequential_ms"]
    ci = summary["paired_median_delta_ci95"]
    deltas = []
    by_pair: dict[str, dict[str, float]] = {}
    for r in rows:
        if r["success"] == "True":
            by_pair.setdefault(r["pair_id"], {})[r["mode"]] = float(r["response_latency_ms"])
    deltas = [p["streaming"] - p["sequential"] for p in by_pair.values() if len(p) == 2]
    result["paired"] = {
        "pairs": summary["design"]["valid_pairs"],
        "median_delta": pairs["median"],
        "ci95": [ci["lower"], ci["upper"]],
        "streaming_faster": sum(d < 0 for d in deltas),
    }
    return result


def fmt(value: float | None) -> str:
    return "—" if value is None else f"{value:.1f}"


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("candidates", nargs="+")
    parser.add_argument("--json", type=Path)
    args = parser.parse_args()
    windows = sleep_windows()
    results = {c: analyse(c, windows) for c in args.candidates}
    metrics = (
        "speech_end_to_first_audio",
        "decision_to_first_audio",
        "first_token_to_first_audio",
        "stt_final_ms",
        "planner_ms",
        "decision_to_first_text",
        "first_chunk_ready_to_tts_ready",
        "tts_ready_to_playback",
        "first_chunk_chars",
    )
    for mode in ("streaming", "sequential"):
        print(f"\n### {mode} (P50 / P95 / IQR, ms)")
        print("| metric | " + " | ".join(args.candidates) + " |")
        print("|---|" + "---:|" * len(args.candidates))
        for metric in metrics:
            cells = []
            for c in args.candidates:
                s = results[c]["modes"][mode][metric]
                cells.append(f"{fmt(s['p50'])} / {fmt(s['p95'])} / {fmt(s['iqr'])}" if s["n"] else "—")
            print(f"| {metric} | " + " | ".join(cells) + " |")
        cells = []
        for c in args.candidates:
            m = results[c]["modes"][mode]
            cells.append(f"valid {m['valid_runs']}, checks {m['checks_correct']}/{m['checks_total']}, underrun turns {m['turns_with_underrun']}")
        print("| correctness | " + " | ".join(cells) + " |")
    print("\n### paired (Δ = Streaming − Sequential)")
    for c in args.candidates:
        p = results[c]["paired"]
        print(
            f"- {c}: pairs {p['pairs']}, median Δ {fmt(p['median_delta'])} ms, 95% CI [{fmt(p['ci95'][0])}, {fmt(p['ci95'][1])}], "
            f"Streaming faster {p['streaming_faster']}/{p['pairs']}; slept runs: {results[c]['slept_runs'] or 'none'}"
        )
        for mode in ("sequential", "streaming"):
            if results[c]["modes"][mode]["problems"]:
                print(f"  {mode} problems: {results[c]['modes'][mode]['problems']}")
    if args.json:
        args.json.write_text(json.dumps(results, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
