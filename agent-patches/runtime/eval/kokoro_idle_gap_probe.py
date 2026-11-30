"""Does Kokoro's first render slow down after the GPU sits idle? (development only)

In the voice pipeline the first TTS render follows ~0.8 s of network wait
(planner + Final LLM) and, before that, MLX Whisper. This probe renders one
short generic sentence after a controlled idle gap, optionally preceded by a
Whisper transcription, so the two conditions can be compared with back-to-back
renders. Conditions are interleaved round-robin to spread slow drift.

    .venv-companion/bin/python -m eval.kokoro_idle_gap_probe [--reps 6] [--out FILE]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import numpy as np

from app.audio.recorder import TARGET_SAMPLE_RATE
from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.tts.kokoro_provider import KokoroProvider

TEXT = "聽起來真不錯！"
CONDITIONS = (
    ("back_to_back", 0.0, False),
    ("idle_0.3s", 0.3, False),
    ("idle_0.8s", 0.8, False),
    ("idle_2s", 2.0, False),
    ("idle_5s", 5.0, False),
    ("whisper_then_idle_0.8s", 0.8, True),
)


async def run(reps: int) -> dict:
    tts = KokoroProvider()
    await tts.preload()
    await tts.render_audio("你好。")
    whisper = MLXWhisperProvider(
        language="zh",
        initial_prompt=TRADITIONAL_CHINESE_PROMPT,
        condition_on_previous_text=False,
        hallucination_silence_threshold=1.0,
    )
    rng = np.random.default_rng(0)
    speechish = (rng.standard_normal(TARGET_SAMPLE_RATE * 3) * 0.05).astype(np.float32)
    await whisper.transcribe_samples(speechish, sample_rate=TARGET_SAMPLE_RATE)
    rows = []
    for rep in range(reps):
        for name, gap, with_whisper in CONDITIONS:
            if name == "back_to_back":
                await tts.render_audio(TEXT)  # keep the GPU busy right before
            if with_whisper:
                await whisper.transcribe_samples(speechish, sample_rate=TARGET_SAMPLE_RATE)
            if gap:
                await asyncio.sleep(gap)
            started = time.perf_counter()
            rendered = await tts.render_audio(TEXT)
            rows.append(
                {
                    "rep": rep,
                    "condition": name,
                    "render_wall_ms": (time.perf_counter() - started) * 1000,
                    "processing_ms": rendered.processing_ms,
                }
            )
    tts.close()
    summary = {
        name: {
            "median_ms": statistics.median(r["render_wall_ms"] for r in rows if r["condition"] == name),
            "max_ms": max(r["render_wall_ms"] for r in rows if r["condition"] == name),
            "n": sum(1 for r in rows if r["condition"] == name),
        }
        for name, *_ in CONDITIONS
    }
    return {"text": TEXT, "rows": rows, "summary": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reps", type=int, default=6)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args.reps))
    for name, s in result["summary"].items():
        print(f"{name:26s} median {s['median_ms']:7.1f} ms  max {s['max_ms']:7.1f} ms  n={s['n']}")
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
