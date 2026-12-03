"""E6 analysis by stage, including the stages a path finished before it failed (written after the run: the locked
voice_latency.py analysis only summarises complete rows, and every cloud row failed at Gemini TTS, 429 daily quota).

    $PY evaluation/extended/voice_stages.py
"""
from __future__ import annotations

import collections
import json
import statistics
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import stats  # noqa: E402

RUN = HERE.parent.parent / "docs/final-research/extended-evaluation/results/voice/holdout"


def main():
    data = json.loads((RUN / "raw.json").read_text())
    rows = data["rows"]
    out = {"valid_power": data["valid"], "power": [data["power_before"], data["power_after"]],
           "network_rtt_ms": data["network_rtt_ms"], "models": data["models"], "cold": data["cold"], "paths": {}}
    for path in ("cloud", "local"):
        recs = [r["paths"][path] for r in rows]
        entry = {"n": len(recs), "complete_ok": sum(bool(r.get("ok")) for r in recs),
                 "errors": collections.Counter((r.get("error") or "").split(":")[0] + (" 429" if "429" in (r.get("error") or "") else "")
                                               for r in recs if not r.get("ok"))}
        for metric in ("stt_ms", "agent_ms", "tts_first_ms", "tts_rest_ms", "first_audio_ms", "complete_audio_ms"):
            values = [r[metric] for r in recs if metric in r and (metric in ("stt_ms", "agent_ms") or r.get("ok"))]
            entry[metric] = None if not values else {
                "n": len(values), "p50": stats.bootstrap_quantile(values, 0.5), "p95": stats.bootstrap_quantile(values, 0.95),
                "mean": statistics.fmean(values), "max": max(values)}
        cers = [r for r in recs if "cer" in r]
        entry["cer_mean"] = statistics.fmean(r["cer"] for r in cers) if cers else None
        entry["cer_s2t_mean"] = statistics.fmean(r["cer_s2t"] for r in cers) if cers else None
        entry["stt_failures"] = sum("stt_ms" not in r for r in recs)
        entry["by_length_first_audio_p50"] = {
            length: statistics.median(v) if (v := [r["paths"][path]["first_audio_ms"] for r in rows
                                                     if r["length"] == length and r["paths"][path].get("ok")]) else None
            for length in ("short", "medium", "long")}
        entry["by_task_first_audio_p50"] = {
            task: statistics.median(v) if (v := [r["paths"][path]["first_audio_ms"] for r in rows
                                                   if r["task"] == task and r["paths"][path].get("ok")]) else None
            for task in ("chat", "memory", "reminder", "health", "info")}
        entry["by_task_agent_p50"] = {
            task: statistics.median(v) if (v := [r["paths"][path]["agent_ms"] for r in rows
                                                   if r["task"] == task and "agent_ms" in r["paths"][path]]) else None
            for task in ("chat", "memory", "reminder", "health", "info")}
        out["paths"][path] = entry
    both = [r for r in rows if "stt_ms" in r["paths"]["cloud"] and "stt_ms" in r["paths"]["local"]]
    out["paired_stt_local_minus_cloud"] = stats.paired_diff([r["paths"]["local"]["stt_ms"] for r in both],
                                                            [r["paths"]["cloud"]["stt_ms"] for r in both])
    both_c = [r for r in rows if "cer_s2t" in r["paths"]["cloud"] and "cer_s2t" in r["paths"]["local"]]
    out["paired_cer_s2t_local_minus_cloud"] = stats.paired_diff([r["paths"]["local"]["cer_s2t"] for r in both_c],
                                                                [r["paths"]["cloud"]["cer_s2t"] for r in both_c])
    out["routes"] = collections.Counter(r["paths"]["local"].get("route") for r in rows)
    (RUN / "stages.json").write_text(json.dumps(out, ensure_ascii=False, indent=1, default=dict))
    for path, e in out["paths"].items():
        print(path, "complete", e["complete_ok"], "/", e["n"], dict(e["errors"]), "stt fail", e["stt_failures"])
        for metric in ("stt_ms", "agent_ms", "tts_first_ms", "first_audio_ms", "complete_audio_ms"):
            if e[metric]:
                print("  ", metric, "n", e[metric]["n"], "p50", round(e[metric]["p50"]["estimate"]),
                      [round(e[metric]["p50"]["lower"]), round(e[metric]["p50"]["upper"])],
                      "p95", round(e[metric]["p95"]["estimate"]), "max", round(e[metric]["max"]))
        print("   cer", e["cer_mean"] and round(e["cer_mean"], 3), "s2t", e["cer_s2t_mean"] and round(e["cer_s2t_mean"], 3))
        print("   by length", {k: v and round(v) for k, v in e["by_length_first_audio_p50"].items()})
        print("   by task first", {k: v and round(v) for k, v in e["by_task_first_audio_p50"].items()})
        print("   by task agent", {k: v and round(v) for k, v in e["by_task_agent_p50"].items()})
    p = out["paired_stt_local_minus_cloud"]
    print("paired stt local-cloud", round(p["mean"]), [round(p["lower"]), round(p["upper"])], p["n"], f"{p['wilcoxon_p']:.2g}")
    c = out["paired_cer_s2t_local_minus_cloud"]
    print("paired cer local-cloud", round(c["mean"], 4), [round(c["lower"], 4), round(c["upper"], 4)], c["n"])
    print("cold", data["cold"], "valid", data["valid"], data["network_rtt_ms"])


if __name__ == "__main__":
    main()
