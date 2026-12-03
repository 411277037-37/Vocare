"""B1: re-read the recorded barge-in hardware run; no new measurement.

Run from the project root:
    .venv-companion/bin/python -m eval.b1_barge_in_readout
"""

from __future__ import annotations

import json
import statistics
from pathlib import Path

RUN = Path("evaluation/results/voice_hardware_formal_20260926_145718_713765")
KEYS = (
    "user_speech_start_to_barge_in_confirmed_ms",
    "barge_in_confirmed_to_playback_stopped_ms",
    "user_speech_start_to_playback_stopped_ms",
)


def main() -> int:
    rows = [json.loads(line) for line in (RUN / "barge_in_trials.jsonl").open(encoding="utf-8")]
    per_trial = [
        {
            "trial_id": r["trial_id"],
            "success": r["success"],
            "failure_reason": r.get("failure_reason"),
            "estimated_onset_lead_s": r.get("estimated_onset_lead_s"),
            **{k: (r.get("latencies_ms") or {}).get(k) for k in KEYS},
        }
        for r in rows
    ]
    out = {"run": str(RUN), "trials": len(rows), "per_trial": per_trial}
    for label, subset in (
        ("successful_trials", [t for t in per_trial if t["success"]]),
        ("all_trials_with_stop_timing", [t for t in per_trial if t[KEYS[2]] is not None]),
    ):
        out[label] = {
            "n": len(subset),
            **{k: statistics.median([t[k] for t in subset]) for k in KEYS},
        }
    Path("eval/results").mkdir(parents=True, exist_ok=True)
    target = Path("eval/results/b1_barge_in_readout.json")
    target.write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: out[k] for k in ("successful_trials", "all_trials_with_stop_timing")}, ensure_ascii=False, indent=1))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
