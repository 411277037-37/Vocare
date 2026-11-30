"""Why is Kokoro's first render slow right after MLX Whisper? (development only)

Every condition runs: Whisper transcription -> [intervention] -> 0.8 s wait
(the planner + Final LLM network time in the pipeline) -> timed Kokoro render
of one generic sentence. Conditions are interleaved round-robin.

    .venv-companion/bin/python -m eval.kokoro_after_whisper_probe [--reps 8] [--out FILE]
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
WAIT_S = 0.8


async def run(reps: int) -> dict:
    import mlx.core as mx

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
    audio = (rng.standard_normal(TARGET_SAMPLE_RATE * 3) * 0.05).astype(np.float32)
    await whisper.transcribe_samples(audio, sample_rate=TARGET_SAMPLE_RATE)

    async def no_op() -> None:
        return None

    async def clear_cache() -> None:
        mx.clear_cache()

    async def primer_render() -> None:
        # A throw-away render on the TTS thread, started while the network
        # requests would be in flight.
        await tts.render_audio("嗯。")

    async def primer_render_concurrent() -> None:
        # Same primer but not awaited before the wait starts.
        asyncio.get_running_loop().create_task(tts.render_audio("嗯。"))

    conditions = {
        "whisper_wait_render": no_op,
        "whisper_clear_cache_wait_render": clear_cache,
        "whisper_primer_wait_render": primer_render,
        "whisper_primer_concurrent_wait_render": primer_render_concurrent,
    }
    rows = []
    for rep in range(reps):
        for name, intervention in conditions.items():
            await whisper.transcribe_samples(audio, sample_rate=TARGET_SAMPLE_RATE)
            intervention_started = time.perf_counter()
            await intervention()
            intervention_ms = (time.perf_counter() - intervention_started) * 1000
            cache_mb = mx.get_cache_memory() / 2**20
            await asyncio.sleep(max(0.0, WAIT_S - intervention_ms / 1000))
            started = time.perf_counter()
            await tts.render_audio(TEXT)
            first = (time.perf_counter() - started) * 1000
            started = time.perf_counter()
            await tts.render_audio(TEXT)
            second = (time.perf_counter() - started) * 1000
            rows.append(
                {
                    "rep": rep,
                    "condition": name,
                    "intervention_ms": intervention_ms,
                    "cache_mb_before_render": cache_mb,
                    "first_render_ms": first,
                    "second_render_ms": second,
                }
            )
    tts.close()
    summary = {}
    for name in conditions:
        subset = [r for r in rows if r["condition"] == name]
        summary[name] = {
            "first_median_ms": statistics.median(r["first_render_ms"] for r in subset),
            "first_max_ms": max(r["first_render_ms"] for r in subset),
            "second_median_ms": statistics.median(r["second_render_ms"] for r in subset),
            "intervention_median_ms": statistics.median(r["intervention_ms"] for r in subset),
            "cache_mb_median": statistics.median(r["cache_mb_before_render"] for r in subset),
        }
    return {"text": TEXT, "wait_s": WAIT_S, "rows": rows, "summary": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reps", type=int, default=8)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args.reps))
    for name, s in result["summary"].items():
        print(
            f"{name:40s} first {s['first_median_ms']:7.1f} (max {s['first_max_ms']:6.1f})  "
            f"second {s['second_median_ms']:6.1f}  intervention {s['intervention_median_ms']:6.1f}  "
            f"cache {s['cache_mb_median']:7.1f} MB"
        )
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
