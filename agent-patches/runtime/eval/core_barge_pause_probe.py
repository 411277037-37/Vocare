"""Synthetic DEVELOPMENT Silero pause probe; never a hardware Barge-in score.

No mic/playback. Two new phrases are rendered using macOS speech, with known
silence inserted between them. Threshold, padding and confirmation are not
tuned. Only the end-of-utterance silence window is compared (700/1100 ms).
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path

import numpy as np
import soundfile as sf

from app.stt.vad import SpeechSegmenter
from eval.final_validation_common import provenance, sha256_file, write_json
from eval.make_streaming_dev_audio import render


def active_phrase(path: Path) -> np.ndarray:
    audio, rate = sf.read(path, dtype="float32")
    nonzero = np.flatnonzero(np.abs(audio) > 1e-4)
    if rate != 16000 or not nonzero.size:
        raise RuntimeError("Invalid system voice generation; no evaluation allowed")
    # Small margins retain phonetic onset/offset. Inserted gap is documented,
    # while the precise acoustic and VAD gaps remain observable in raw audio.
    return audio[max(0, nonzero[0] - 640):min(audio.size, nonzero[-1] + 641)]


def main() -> int:
    run_dir = Path("eval/results/core_revision_20261003/barge_pause") / f"{datetime.now():%Y%m%d_%H%M%S}"
    run_dir.mkdir(parents=True, exist_ok=False)
    config = {"status": "SYNTHETIC_DEVELOPMENT_ONLY", "microphone_opened": False,
              "playback": False, "threshold": 0.5, "pad_ms": 300,
              "confirmation_ms": "not exercised; production unchanged at 180",
              "provenance": provenance()}
    write_json(run_dir / "config.json", config)
    paths = [run_dir / "first.wav", run_dir / "continuation.wav"]
    for text, path in zip(("先停一下。", "我想改成九點半。"), paths):
        render(text, "Meijia", path)
    first, continuation = map(active_phrase, paths)
    cases = []
    for gap_ms in (300, 600, 900, 1200, 1600):
        audio = np.concatenate([np.zeros(6400, dtype=np.float32), first,
                                np.zeros(gap_ms * 16, dtype=np.float32), continuation,
                                np.zeros(32000, dtype=np.float32)])
        path = run_dir / f"pause_{gap_ms}ms.wav"
        sf.write(path, audio, 16000, subtype="PCM_16")
        case = {"gap_inserted_ms": gap_ms, "wav": str(path), "sha256": sha256_file(path),
                "first_phrase_start": 6400, "first_phrase_end": 6400 + first.size,
                "continuation_start": 6400 + first.size + gap_ms * 16,
                "continuation_end": 6400 + first.size + gap_ms * 16 + continuation.size,
                "arms": {}}
        for silence_ms in (700, 1100):
            segmenter = SpeechSegmenter(threshold=0.5, silence_duration_ms=silence_ms, speech_pad_ms=300)
            segmenter.load()
            events = []
            for offset in range(0, audio.size, 512):
                events.extend(segmenter.feed(audio[offset:offset + 512]))
            spans = []
            start = None
            for event in events:
                if event.is_start:
                    start = event.sample
                elif start is not None:
                    spans.append([start, event.sample])
                    start = None
            case["arms"][str(silence_ms)] = {
                "events": [{"kind": e.kind, "sample": e.sample} for e in events],
                "spans": spans,
                "single_span_preserves_both": any(s <= case["first_phrase_start"] and e >= case["continuation_end"] for s, e in spans),
            }
        cases.append(case)
        print(json.dumps(case, ensure_ascii=False), flush=True)
    write_json(run_dir / "summary.json", {**config, "cases": cases})
    print(f"Results: {run_dir}", flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
