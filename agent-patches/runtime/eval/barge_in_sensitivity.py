"""A: Barge-in confirmation-duration sensitivity on real hardware (needs a human).

Wraps the production-stack hardware harness
(`evaluation/voice_hardware_validation.py`, which builds the shipping
`build_voice_stack()`); the only thing that differs between arms is
`--barge-in-confirm-ms`. Pre-registered rule and stimuli:
eval/data/barge_in_confirmation_rule.md (hash-locked before any trial).

Nothing here synthesises a barge-in: every positive trial needs the operator to
actually speak over the assistant, and every negative trial needs a real
non-speech sound during playback. Production's 180 ms is never changed here.

Before running: set macOS sound output to the MacBook's built-in speakers and
input to the built-in microphone, keep the volume fixed for the whole session.

Run from the project root, in an interactive terminal:
    .venv-companion/bin/python -m eval.barge_in_sensitivity run --reps 2
    .venv-companion/bin/python -m eval.barge_in_sensitivity check      # no trials
    .venv-companion/bin/python -m eval.barge_in_sensitivity summarize <raw.jsonl>
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import random
import statistics
from datetime import datetime
from pathlib import Path
from typing import Any, Iterable

from .final_validation_common import RESULTS_DIR, production_config, provenance, sha256_file, write_json

RULE = Path("eval/data/barge_in_confirmation_rule.md")
RULE_SHA256 = "e2998df8c5018421dd7dea991d373351681e05c66d23576a15a053ba7c4b6df4"
PRODUCTION_MS = 180.0
THRESHOLDS = (100.0, 150.0, 180.0, 250.0, 300.0)
CONSERVATIVE_MS = 500.0
SCHEDULE_SEED = 20260930
MIN_SUCCESS = 0.90
SUCCESS_TOLERANCE = 0.05
COMPARABLE_MS = 30.0

# (stimulus_id, polarity, what the operator does during the assistant's speech)
STIMULI: tuple[tuple[str, str, str], ...] = (
    ("wait_short", "positive", "等等"),
    ("no_short", "positive", "不是"),
    ("change_time", "positive", "改成九點"),
    ("full_sentence", "positive", "等等，我想先問別的事情。"),
    ("full_fast", "positive", "等等，我想先問別的事情。（快速說）"),
    ("full_slow", "positive", "等等，我想先問別的事情。（慢慢說）"),
    ("full_quiet", "positive", "等等，我想先問別的事情。（小聲說）"),
    ("echo_only", "negative", "保持安靜，只有 AI 自己的聲音"),
    ("cough", "negative", "咳嗽一聲"),
    ("throat", "negative", "清喉嚨一次"),
    ("knock", "negative", "敲桌面兩下"),
    ("keyboard", "negative", "打鍵盤約兩秒"),
    ("short_env", "negative", "把杯子放到桌上（短促環境聲）"),
    ("non_speech", "negative", "揉紙或拍手一下（非語音噪音）"),
)
SPOKEN_TEXT = {  # what the transcript is compared against (instructions stripped)
    "full_fast": "等等，我想先問別的事情。",
    "full_slow": "等等，我想先問別的事情。",
    "full_quiet": "等等，我想先問別的事情。",
}


def schedule(thresholds: Iterable[float], reps: int, seed: int = SCHEDULE_SEED) -> list[dict[str, Any]]:
    """ABBA blocks: pass 1 in rotation order, pass 2 reversed; stimuli shuffled per block."""
    order = list(thresholds)
    rng = random.Random(seed)
    trials: list[dict[str, Any]] = []
    passes = max(1, reps)
    for pass_index in range(passes):
        blocks = order if pass_index % 2 == 0 else list(reversed(order))
        for threshold in blocks:
            stimuli = list(STIMULI)
            rng.shuffle(stimuli)
            for stimulus_id, polarity, action in stimuli:
                trials.append({"pass": pass_index + 1, "confirm_ms": threshold,
                               "stimulus": stimulus_id, "polarity": polarity, "action": action})
    for index, trial in enumerate(trials, start=1):
        trial["trial_id"] = index
    return trials


def _has_mark(timestamps: dict[str, Any], name: str) -> bool:
    return any(key.endswith(f".{name}") or key == name for key in timestamps)


def derive(record: dict[str, Any], polarity: str) -> dict[str, Any]:
    ts = record.get("timestamps") or {}
    confirmed = _has_mark(ts, "barge_in_confirmed")
    stopped = _has_mark(ts, "playback_stopped")
    barge_reason = any(reason == "barge_in" for reason in (record.get("cancel_reasons") or []))
    lat = record.get("latencies_ms") or {}
    out = {
        "barge_in_confirmed": confirmed,
        "mechanism_success": bool(confirmed and stopped and barge_reason) if polarity == "positive" else None,
        "harness_success": bool(record.get("success")) if polarity == "positive" else None,
        "false_interruption": (bool(record.get("false_barge_in")) or confirmed or (record.get("barge_in_count") or 0) > 0)
        if polarity == "negative" else None,
        "speech_start_to_confirmed_ms": lat.get("user_speech_start_to_barge_in_confirmed_ms"),
        "confirmed_to_playback_stop_ms": lat.get("barge_in_confirmed_to_playback_stopped_ms"),
        "speech_start_to_playback_stop_ms": lat.get("user_speech_start_to_playback_stopped_ms"),
        "estimated_onset": record.get("estimated_onset_lead_s") is not None,
    }
    return out


def _dist(values: Iterable[float | None]) -> dict[str, Any]:
    vals = sorted(v for v in values if v is not None)
    if not vals:
        return {"n": 0, "median": None, "p95": None}
    k = (len(vals) - 1) * 0.95
    lo = int(k)
    hi = min(lo + 1, len(vals) - 1)
    return {"n": len(vals), "median": statistics.median(vals), "p95": vals[lo] + (vals[hi] - vals[lo]) * (k - lo)}


def summarize(rows: list[dict[str, Any]]) -> dict[str, Any]:
    per: dict[str, Any] = {}
    for threshold in sorted({float(r["confirm_ms"]) for r in rows}):
        pos = [r for r in rows if float(r["confirm_ms"]) == threshold and r["polarity"] == "positive" and not r.get("skipped")]
        neg = [r for r in rows if float(r["confirm_ms"]) == threshold and r["polarity"] == "negative" and not r.get("skipped")]
        success = sum(bool(r["mechanism_success"]) for r in pos)
        per[str(threshold)] = {
            "positive_trials": len(pos),
            "mechanism_success": success,
            "mechanism_success_rate": success / len(pos) if pos else None,
            "harness_success": sum(bool(r["harness_success"]) for r in pos),
            "miss_rate": 1 - success / len(pos) if pos else None,
            "negative_trials": len(neg),
            "false_interruptions": sum(bool(r["false_interruption"]) for r in neg),
            "false_interruption_rate": sum(bool(r["false_interruption"]) for r in neg) / len(neg) if neg else None,
            "false_interruptions_by_stimulus": {
                s: sum(bool(r["false_interruption"]) for r in neg if r["stimulus"] == s)
                for s in sorted({r["stimulus"] for r in neg})
            },
            "success_by_stimulus": {
                s: sum(bool(r["mechanism_success"]) for r in pos if r["stimulus"] == s)
                for s in sorted({r["stimulus"] for r in pos})
            },
            "speech_start_to_confirmed_ms": _dist(r["speech_start_to_confirmed_ms"] for r in pos if r["mechanism_success"]),
            "confirmed_to_playback_stop_ms": _dist(r["confirmed_to_playback_stop_ms"] for r in pos if r["mechanism_success"]),
            "speech_start_to_playback_stop_ms": _dist(r["speech_start_to_playback_stop_ms"] for r in pos if r["mechanism_success"]),
        }
    return {"per_threshold": per, "decision": decide(per)}


def decide(per: dict[str, Any]) -> dict[str, Any]:
    base = per.get(str(PRODUCTION_MS))
    if not base or not base["positive_trials"] or not base["negative_trials"]:
        return {"status": "NOT_COMPLETED", "reason": "no complete 180 ms arm"}
    admissible = []
    for key, arm in per.items():
        if not arm["positive_trials"] or not arm["negative_trials"]:
            continue
        ok_fi = arm["false_interruptions"] <= base["false_interruptions"]
        ok_success = arm["mechanism_success_rate"] >= max(MIN_SUCCESS, base["mechanism_success_rate"] - SUCCESS_TOLERANCE)
        arm_admissible = ok_fi and ok_success
        arm["admissible"] = arm_admissible
        if arm_admissible:
            admissible.append(key)

    def median(key: str) -> float:
        value = per[key]["speech_start_to_playback_stop_ms"]["median"]
        return float("inf") if value is None else value

    fastest = min(admissible, key=median) if admissible else None
    comparable = [
        key for key in admissible
        if abs(median(key) - median(str(PRODUCTION_MS))) < COMPARABLE_MS
        and abs(per[key]["mechanism_success"] - base["mechanism_success"]) <= 1
        and abs(per[key]["false_interruptions"] - base["false_interruptions"]) <= 1
    ]
    production_ok = str(PRODUCTION_MS) in admissible
    return {
        "status": "COMPLETED",
        "admissible": admissible,
        "fastest_admissible": fastest,
        "comparable_to_180": comparable,
        "production_180_admissible": production_ok,
        "recommendation": (
            "180 ms remains reasonable; report the comparable range, not an optimum"
            if production_ok else "180 ms failed the rule; follow-up needed (production unchanged this round)"
        ),
        "production_changed": False,
    }


def write_outputs(rows: list[dict[str, Any]], stamp: str, meta: dict[str, Any]) -> tuple[Path, Path]:
    summary = summarize(rows)
    csv_path = RESULTS_DIR / f"barge_in_confirmation_sensitivity_{stamp}.csv"
    fields = ["trial_id", "pass", "confirm_ms", "stimulus", "polarity", "skipped", "barge_in_confirmed",
              "mechanism_success", "harness_success", "false_interruption", "speech_start_to_confirmed_ms",
              "confirmed_to_playback_stop_ms", "speech_start_to_playback_stop_ms", "estimated_onset", "failure_reason"]
    csv_path.parent.mkdir(parents=True, exist_ok=True)
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)
    json_path = write_json(RESULTS_DIR / f"barge_in_confirmation_sensitivity_{stamp}.json",
                           {**meta, **summary, "raw_csv": str(csv_path)})
    return csv_path, json_path


async def run_trials(trials: list[dict[str, Any]], *, run_dir: Path, auto: bool, cooldown_s: float,
                     raw_path: Path) -> list[dict[str, Any]]:
    import evaluation.voice_hardware_validation as vhv

    rows: list[dict[str, Any]] = []
    log_path = run_dir / "raw.log"
    current_ms: float | None = None
    session = None
    try:
        for trial in trials:
            if trial["confirm_ms"] != current_ms:
                if session is not None:
                    await session.stack.pipeline.close()
                current_ms = trial["confirm_ms"]
                overrides = ["--stream-response", "--log-turn-state", "--speaker-barge-in",
                             "--barge-in-confirm-ms", f"{current_ms:g}"]
                state_root = run_dir / f"state_{current_ms:g}ms_pass{trial['pass']}"
                overrides += vhv.isolated_state_overrides(state_root)
                # The shared harness leaves Decision Traces on the production DB; keep them per run here.
                overrides += ["--decision-trace-db", str(state_root / "state" / "decision_traces.db")]
                args = vhv._build_args(overrides)
                vhv._banner(f"切換到 confirmation = {current_ms:g} ms（載入模型中…）")
                session = await vhv.open_session(args)
            elif cooldown_s > 0:
                await asyncio.sleep(cooldown_s)
            positive = trial["polarity"] == "positive"
            if positive:
                vhv.BARGE_IN_INTERRUPTION = SPOKEN_TEXT.get(trial["stimulus"], trial["action"])
                vhv._banner(f"[{trial['trial_id']}/{len(trials)}] 插話測試：AI 開始說話後請說「{trial['action']}」")
            else:
                vhv._banner(f"[{trial['trial_id']}/{len(trials)}] 非語音干擾測試：AI 說話期間請 {trial['action']}，不要說話")
            answer = vhv._prompt_operator("準備好後按 Enter（輸入 s 跳過）", auto=auto)
            row = dict(trial)
            if answer.lower() == "s":
                row.update(skipped=True, failure_reason="skipped by operator")
            else:
                record = await vhv._run_trial(
                    trial_id=trial["trial_id"],
                    mode=vhv.MODE_BARGE_IN if positive else vhv.MODE_NORMAL,
                    prompt=vhv.BARGE_IN_PROMPT,
                    session=session,
                    log_path=log_path,
                    auto=auto,
                )
                raw = record.to_dict()
                row.update(skipped=False, failure_reason=raw.get("failure_reason"), **derive(raw, trial["polarity"]))
                row["record"] = raw
            rows.append(row)
            with raw_path.open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
    finally:
        if session is not None:
            await session.stack.pipeline.close()
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    run = sub.add_parser("run")
    run.add_argument("--reps", type=int, default=2, help="passes over all stimuli per threshold (ABBA)")
    run.add_argument("--thresholds", type=float, nargs="+", default=list(THRESHOLDS))
    run.add_argument("--include-500", action="store_true")
    run.add_argument("--auto-confirm", action="store_true")
    run.add_argument("--cooldown-s", type=float, default=8.0)
    sub.add_parser("check")
    summ = sub.add_parser("summarize")
    summ.add_argument("raw", type=Path)
    args = parser.parse_args()
    if sha256_file(RULE) != RULE_SHA256:
        raise SystemExit(f"{RULE} changed after it was locked; refusing")
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    meta = {"experiment": "A_barge_in_confirmation_sensitivity", "rule": {"path": str(RULE), "sha256": RULE_SHA256},
            "latency_definition": "VAD speech-start callback based (same as 2026-09-26); not the 2026-09-22 capture-clock definition",
            "provenance": provenance(), "production_config": production_config()["voice"]}

    if args.command == "summarize":
        rows = [json.loads(line) for line in args.raw.read_text(encoding="utf-8").splitlines() if line.strip()]
        csv_path, json_path = write_outputs(rows, stamp, {**meta, "status": "VERIFIED_HARDWARE", "raw_jsonl": str(args.raw)})
        print(f"JSON: {json_path}\nCSV:  {csv_path}")
        return 0

    import evaluation.voice_hardware_validation as vhv

    if args.command == "check":
        for ms in (*THRESHOLDS, CONSERVATIVE_MS):
            parsed = vhv._build_args(["--speaker-barge-in", "--stream-response", "--barge-in-confirm-ms", f"{ms:g}"])
            assert parsed.barge_in_confirm_ms == ms and parsed.speaker_barge_in
        plan = schedule(THRESHOLDS, 2)
        print(f"arguments parse for {list(THRESHOLDS) + [CONSERVATIVE_MS]} ms; default schedule = {len(plan)} trials "
              f"({sum(t['polarity'] == 'positive' for t in plan)} positive, {sum(t['polarity'] == 'negative' for t in plan)} negative)")
        return 0

    vhv.require_interactive_terminal()
    thresholds = list(args.thresholds) + ([CONSERVATIVE_MS] if args.include_500 else [])
    trials = schedule(thresholds, args.reps)
    run_dir = RESULTS_DIR / f"barge_in_confirmation_sensitivity_{stamp}_run"
    run_dir.mkdir(parents=True)
    raw_path = run_dir / "trials.jsonl"
    write_json(run_dir / "plan.json", {**meta, "trials": trials})
    rows = asyncio.run(run_trials(trials, run_dir=run_dir, auto=args.auto_confirm,
                                  cooldown_s=args.cooldown_s, raw_path=raw_path))
    csv_path, json_path = write_outputs(rows, stamp, {**meta, "status": "VERIFIED_HARDWARE", "raw_jsonl": str(raw_path)})
    print(f"JSON: {json_path}\nCSV:  {csv_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
