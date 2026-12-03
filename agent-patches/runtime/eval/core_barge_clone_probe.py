"""Verify sequential shared-model VAD against fresh-model pause segmentation.

Reuses only synthetic development WAVs. No mic, playback, confirmation latency
or human Barge-in accuracy is measured by this probe.
"""
from __future__ import annotations

import argparse
import json
from datetime import datetime
from pathlib import Path

import soundfile as sf

from app.stt.vad import SpeechSegmenter
from eval.final_validation_common import provenance, sha256_file, write_json

DEFAULT_SOURCE = Path("eval/results/core_revision_20261003/barge_pause/20261003_200111/summary.json")


def events(segmenter, samples) -> list[dict]:
    segmenter.reset()
    result = []
    for offset in range(0, len(samples), 512):
        result.extend({"kind": item.kind, "sample": item.sample}
                      for item in segmenter.feed(samples[offset:offset + 512]))
    return result


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE)
    args = parser.parse_args()
    source = json.loads(args.source.read_text(encoding="utf-8"))
    if source.get("status") != "SYNTHETIC_DEVELOPMENT_ONLY":
        raise RuntimeError("Only synthetic development audio is accepted")
    ordinary = SpeechSegmenter()
    ordinary.load()
    cloned = ordinary.clone_with_silence_duration(1100)
    standalone = SpeechSegmenter(silence_duration_ms=1100)
    standalone.load()
    rows = []
    for case in source["cases"]:
        wav = Path(case["wav"])
        if sha256_file(wav) != case["sha256"]:
            raise RuntimeError(f"Development audio changed: {wav}")
        audio, rate = sf.read(wav, dtype="float32")
        if rate != 16000:
            raise RuntimeError("16 kHz audio required")
        baseline = events(ordinary, audio)
        candidate = events(cloned, audio)
        reference = events(standalone, audio)
        # Switch back again: recurrent state must not contaminate normal VAD.
        normal_again = events(ordinary, audio)
        rows.append({"gap_inserted_ms": case["gap_inserted_ms"], "wav": str(wav),
                     "ordinary_events": baseline, "cloned_events": candidate,
                     "standalone_events": reference,
                     "clone_matches_standalone": candidate == reference,
                     "ordinary_unchanged_after_clone": baseline == normal_again})
    result = {"status": "SYNTHETIC_DEVELOPMENT_ONLY", "provenance": provenance(),
              "source": str(args.source), "microphone_opened": False, "playback": False,
              "model_shared": cloned._model is ordinary._model,
              "threshold": cloned.threshold, "pad_ms": cloned.speech_pad_ms,
              "ordinary_silence_ms": ordinary.silence_duration_ms,
              "barge_silence_ms": cloned.silence_duration_ms, "cases": rows,
              "all_verified": all(r["clone_matches_standalone"] and r["ordinary_unchanged_after_clone"] for r in rows),
              "not_measured": ["human detection", "echo false positives", "confirmation latency", "playback stop latency"]}
    path = Path("eval/results/core_revision_20261003/barge_clone") / f"{datetime.now():%Y%m%d_%H%M%S}/summary.json"
    write_json(path, result)
    print(json.dumps({"result": str(path), "all_verified": result["all_verified"]}, ensure_ascii=False))
    return 0 if result["all_verified"] else 1


if __name__ == "__main__":
    raise SystemExit(main())
