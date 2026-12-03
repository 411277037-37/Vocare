"""Fresh core-round human Barge-in validation, never an automatic recording.

`check` validates the development schedule without opening the microphone.
`run --operator-ready` requires an interactive operator and a frozen development
candidate (or final freeze). This never freezes formal evaluation by itself.
Uses the unchanged production hardware harness with isolated state stores.
No unmute, volume change, VAD threshold change or confirmation tuning exists.
"""
from __future__ import annotations

import argparse
import asyncio
import json
from datetime import datetime
from pathlib import Path

from eval.barge_in_sensitivity import _dist, derive
from eval.final_validation_common import provenance, sha256_file, write_json

CASES = Path("eval/data/core_barge_dev_20261003.json")
ROOT = Path("eval/results/core_revision_20261003")


def load_cases(path: Path) -> dict:
    payload = json.loads(path.read_text(encoding="utf-8"))
    cases = payload["cases"]
    if payload["status"] != "DEVELOPMENT_ONLY_HUMAN_REQUIRED" or len(cases) != 20:
        raise ValueError("Fresh human-required development schedule expected")
    if payload["confirmation_ms"] != 180 or payload["vad_threshold"] != 0.5:
        raise ValueError("Detection/confirmation gates must not be lowered")
    if len({c["id"] for c in cases}) != len(cases):
        raise ValueError("Duplicate trial ids")
    for case in cases:
        if case["polarity"] not in ("positive", "negative"):
            raise ValueError("Invalid polarity")
        if case["polarity"] == "positive" and not case["expected"]:
            raise ValueError("Positive trials need a full expected transcript")
    return payload


def summarize(rows: list[dict]) -> dict:
    started = [r for r in rows if not r.get("skipped")]
    positive = [r for r in started if r["polarity"] == "positive"]
    negative = [r for r in started if r["polarity"] == "negative"]
    successes = [r for r in positive if r.get("mechanism_success") and r.get("harness_success")
                 and r.get("operator_capture_complete") is True]
    return {"status": "HUMAN_DEVELOPMENT_VALIDATION", "scheduled_total": len(rows),
            "started_total": len(started), "skipped": len(rows) - len(started),
            "positive_total": len(positive), "success": len(successes),
            "detection_success": sum(bool(r.get("mechanism_success")) for r in positive),
            "unconfirmed_capture_labels": sum(r.get("operator_capture_complete") is None for r in positive),
            "negative_total": len(negative),
            "false_positive": sum(bool(r.get("false_interruption")) for r in negative),
            "confirmation_latency_ms": _dist(r.get("speech_start_to_confirmed_ms") for r in positive if r.get("mechanism_success")),
            "stop_latency_ms": _dist(r.get("confirmed_to_playback_stop_ms") for r in positive if r.get("mechanism_success")),
            "latency_definition": "VAD speech-start callback / estimated onset → confirmation → actual playback stop, not microphone ADC capture time",
            "remaining_failures": [r for r in started if
                                   (r["polarity"] == "positive" and r not in successes)
                                   or (r["polarity"] == "negative" and r.get("false_interruption"))]}


async def run(payload: dict, run_dir: Path) -> list[dict]:
    import evaluation.voice_hardware_validation as vhv
    vhv.require_interactive_terminal()
    overrides = ["--stream-response", "--log-turn-state", "--speaker-barge-in",
                 "--barge-in-confirm-ms", "180", *vhv.isolated_state_overrides(run_dir)]
    args = vhv._build_args(overrides)
    environment = vhv.capture_environment(args, notes="Fresh core Barge-in development schedule",
                                          mode=vhv.MODE_BARGE_IN)
    vhv.confirm_output_device(environment, speaker_aec=True, auto=False)
    if environment.get("system_output_muted") is not False:
        raise RuntimeError("Output is muted or unknown; operator must prepare audible playback, never auto-unmute")
    write_json(run_dir / "environment.json", environment)
    answer = vhv._prompt_operator("你現在可以配合錄音與真人插話測試嗎？輸入 yes 才開始", auto=False)
    if answer.strip().lower() != "yes":
        raise RuntimeError("Operator did not confirm recording readiness")
    session = None
    original_expected = vhv.BARGE_IN_INTERRUPTION
    rows = []
    try:
        session = await vhv.open_session(args)
        for index, case in enumerate(payload["cases"], 1):
            positive = case["polarity"] == "positive"
            row = dict(case, trial_id=index)
            vhv._banner(f"[{index}/20] {case['category']}：{case['instruction']}\n要說的完整內容：{case['expected'] or '不要說話'}")
            answer = vhv._prompt_operator("準備好按 Enter；s 跳過；q 結束", auto=False).lower()
            if answer == "q":
                break
            if answer == "s":
                row.update(skipped=True, failure_reason="Skipped by operator")
            else:
                vhv.BARGE_IN_INTERRUPTION = case["expected"] or ""
                record = await vhv._run_trial(trial_id=index,
                                             mode=vhv.MODE_BARGE_IN if positive else vhv.MODE_NORMAL,
                                             prompt=payload["initial_prompt"], session=session,
                                             log_path=run_dir / "hardware_turns.jsonl", auto=False)
                raw = record.to_dict()
                row.update(skipped=False, record=raw, failure_reason=raw.get("failure_reason"),
                           **derive(raw, case["polarity"]))
                row["operator_capture_complete"] = None
                if positive:
                    print(f"實際辨識：{raw.get('interruption_text')!r}", flush=True)
                    label = vhv._prompt_operator("整段插話含停頓前後、重复詞都完整保留嗎？y/n/u（不確定）", auto=False).lower()
                    row["operator_capture_complete"] = True if label == "y" else False if label == "n" else None
            rows.append(row)
            with (run_dir / "raw.jsonl").open("a", encoding="utf-8") as handle:
                handle.write(json.dumps(row, ensure_ascii=False) + "\n")
            write_json(run_dir / "summary.json", summarize(rows))
    finally:
        vhv.BARGE_IN_INTERRUPTION = original_expected
        if session is not None:
            await session.stack.pipeline.close()
    return rows


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("command", choices=("check", "run", "summarize"))
    parser.add_argument("--cases", type=Path, default=CASES)
    parser.add_argument("--operator-ready", action="store_true")
    parser.add_argument("--freeze", type=Path, default=ROOT / "freeze_candidate.json")
    parser.add_argument("--raw", type=Path)
    args = parser.parse_args()
    payload = load_cases(args.cases)
    if args.command == "check":
        print(json.dumps({"cases": len(payload["cases"]), "positive": sum(c["polarity"] == "positive" for c in payload["cases"]),
                          "confirmation_ms": 180, "vad_threshold": 0.5, "microphone_opened": False}, ensure_ascii=False))
        return 0
    if args.command == "summarize":
        if args.raw is None:
            raise SystemExit("--raw is required")
        rows = [json.loads(line) for line in args.raw.read_text(encoding="utf-8").splitlines() if line]
        print(json.dumps(summarize(rows), ensure_ascii=False, indent=2))
        return 0
    if not args.operator_ready:
        raise SystemExit("Live recording requires an operator: run --operator-ready in an interactive terminal")
    freeze = json.loads(args.freeze.read_text(encoding="utf-8"))
    current = provenance()
    if freeze.get("status") not in ("FROZEN_FOR_HUMAN_DEVELOPMENT_ONLY", "FROZEN_BEFORE_ONCE_ONLY_FINAL_VALIDATION"):
        raise SystemExit("A verified development candidate or final freeze is required")
    if freeze["app_tree_sha256"] != current["app_tree_sha256"]:
        raise SystemExit("Production differs from frozen candidate; refusing live validation")
    run_dir = ROOT / "barge_hardware" / f"{datetime.now():%Y%m%d_%H%M%S}"
    run_dir.mkdir(parents=True, exist_ok=False)
    write_json(run_dir / "config.json", {"cases_sha256": sha256_file(args.cases), "provenance": current,
                                         "freeze": str(args.freeze), "silence_duration_ms": freeze.get("barge_silence_duration_ms")})
    rows = asyncio.run(run(payload, run_dir))
    summary = summarize(rows)
    summary["schedule_complete"] = len(rows) == len(payload["cases"])
    write_json(run_dir / "summary.json", summary)
    print(f"Results: {run_dir}", flush=True)
    return 0 if summary["schedule_complete"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
