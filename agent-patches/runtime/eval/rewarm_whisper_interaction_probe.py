"""Does the TTS re-warm slow down the *next* Whisper final STT? (development only)

Each iteration mimics one voice turn: Whisper on a development WAV (timed), an
optional re-warm render started right after it, 0.8 s of network wait, three
reply clauses rendered in order (first one timed), then 3 s of playback time.
Conditions alternate in blocks; each Whisper is attributed to the condition of
the turn before it, and the first turn of every block is dropped so no Whisper
follows a turn of the other condition.

    .venv-companion/bin/python -m eval.rewarm_whisper_interaction_probe [--blocks 3] [--out FILE]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import soundfile as sf

from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.tts.kokoro_provider import KokoroProvider

AUDIO = Path("data/audio/dev_streaming/dev04.wav")
CLAUSES = ("聽到孫子打電話來，", "一定很開心吧！", "你們都聊了些什麼呢？")
BLOCK = 4


async def run(blocks: int) -> dict:
    samples, rate = sf.read(AUDIO, dtype="float32")
    tts = KokoroProvider()
    await tts.preload()
    await tts.render_audio("你好。")
    whisper = MLXWhisperProvider(
        language="zh",
        initial_prompt=TRADITIONAL_CHINESE_PROMPT,
        condition_on_previous_text=False,
        hallucination_silence_threshold=1.0,
    )
    await whisper.transcribe_samples(samples, sample_rate=rate)
    rows = []
    previous = None
    pending: set[asyncio.Task] = set()
    for block in range(blocks * 2):
        condition = "rewarm" if block % 2 else "no_rewarm"
        for turn in range(BLOCK):
            started = time.perf_counter()
            await whisper.transcribe_samples(samples, sample_rate=rate)
            whisper_ms = (time.perf_counter() - started) * 1000
            if condition == "rewarm":
                task = asyncio.get_running_loop().create_task(tts.render_audio("嗯。"))
                pending.add(task)
                task.add_done_callback(pending.discard)
            await asyncio.sleep(0.8)
            started = time.perf_counter()
            await tts.render_audio(CLAUSES[0])
            first_render_ms = (time.perf_counter() - started) * 1000
            for clause in CLAUSES[1:]:
                await tts.render_audio(clause)
            rows.append(
                {
                    "block": block,
                    "turn": turn,
                    "condition": condition,
                    "previous_condition": previous,
                    "whisper_ms": whisper_ms,
                    "first_render_ms": first_render_ms,
                }
            )
            previous = condition
            await asyncio.sleep(3.0)
    tts.close()
    summary = {}
    for condition in ("no_rewarm", "rewarm"):
        whisper_after = [r["whisper_ms"] for r in rows if r["turn"] > 0 and r["previous_condition"] == condition]
        renders = [r["first_render_ms"] for r in rows if r["condition"] == condition]
        summary[condition] = {
            "whisper_after_this_condition_median_ms": statistics.median(whisper_after),
            "whisper_n": len(whisper_after),
            "first_render_median_ms": statistics.median(renders),
            "first_render_n": len(renders),
        }
    return {"audio": str(AUDIO), "rows": rows, "summary": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--blocks", type=int, default=3)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args.blocks))
    for name, s in result["summary"].items():
        print(
            f"{name:10s} next Whisper median {s['whisper_after_this_condition_median_ms']:7.1f} ms (n={s['whisper_n']})  "
            f"first render median {s['first_render_median_ms']:6.1f} ms (n={s['first_render_n']})"
        )
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
