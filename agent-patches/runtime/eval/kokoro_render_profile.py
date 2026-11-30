"""Where does one Kokoro render_audio() call spend its time? (development only)

Times the stages inside mlx-audio's Kokoro pipeline for texts of increasing
length: voice reload (mlx-audio clears its voice cache on every generate()),
Chinese G2P, model inference, and the remainder. Texts are generic development
sentences, not the formal streaming_validation inputs or their replies.

    .venv-companion/bin/python -m eval.kokoro_render_profile [--reps 5] [--out FILE]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from collections import defaultdict
from pathlib import Path

from app.tts.kokoro_provider import KokoroProvider

TEXTS = (
    "好的。",
    "早安呀！",
    "今天過得怎麼樣？",
    "聽起來你今天心情不錯，",
    "如果覺得累了，記得先坐下來休息一下。",
    "天氣變冷了，出門前記得多穿一件外套，也別忘了帶圍巾和手套喔。",
    "我們可以一起想想明天要做什麼，比如早上去公園散步，中午和家人吃頓飯，下午再找本喜歡的書慢慢看。",
)


def install_probes(model, timings: dict[str, float]) -> None:
    from mlx_audio.tts.models.kokoro.pipeline import KokoroPipeline

    pipeline = model._get_pipeline("z")
    original_load_voice = KokoroPipeline.load_voice
    original_infer = KokoroPipeline.infer
    original_g2p = pipeline.g2p

    def load_voice(self, *args, **kwargs):
        started = time.perf_counter()
        try:
            return original_load_voice(self, *args, **kwargs)
        finally:
            timings["voice_load_ms"] += (time.perf_counter() - started) * 1000

    def infer(*args, **kwargs):
        import mlx.core as mx

        started = time.perf_counter()
        output = original_infer(*args, **kwargs)
        if getattr(output, "audio", None) is not None:
            mx.eval(output.audio)
        timings["model_infer_ms"] += (time.perf_counter() - started) * 1000
        return output

    def g2p(*args, **kwargs):
        started = time.perf_counter()
        try:
            return original_g2p(*args, **kwargs)
        finally:
            timings["g2p_ms"] += (time.perf_counter() - started) * 1000

    KokoroPipeline.load_voice = load_voice
    KokoroPipeline.infer = staticmethod(infer)
    pipeline.g2p = g2p


async def run(reps: int) -> dict:
    tts = KokoroProvider()
    await tts.preload()
    await tts.render_audio("你好。")  # same warm-up as the harness
    timings: dict[str, float] = defaultdict(float)
    install_probes(tts._model, timings)
    rows = []
    for rep in range(reps):
        for text in TEXTS:
            timings.clear()
            started = time.perf_counter()
            rendered = await tts.render_audio(text)
            wall = (time.perf_counter() - started) * 1000
            parts = dict(timings)
            rows.append(
                {
                    "rep": rep,
                    "chars": len(text),
                    "audio_ms": rendered.samples.size / rendered.sample_rate * 1000,
                    "render_wall_ms": wall,
                    "processing_ms": rendered.processing_ms,
                    **parts,
                    "other_ms": wall - sum(parts.values()),
                }
            )
    tts.close()
    summary = {}
    for chars in sorted({row["chars"] for row in rows}):
        subset = [row for row in rows if row["chars"] == chars]
        summary[chars] = {
            key: statistics.median(row.get(key, 0.0) for row in subset)
            for key in ("audio_ms", "render_wall_ms", "voice_load_ms", "g2p_ms", "model_infer_ms", "other_ms")
        }
    return {"rows": rows, "median_by_chars": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reps", type=int, default=5)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args.reps))
    print(f"{'chars':>5} {'audio':>7} {'wall':>7} {'voice':>7} {'g2p':>7} {'infer':>7} {'other':>7}  (median ms)")
    for chars, s in result["median_by_chars"].items():
        print(
            f"{chars:>5} {s['audio_ms']:7.0f} {s['render_wall_ms']:7.1f} {s['voice_load_ms']:7.1f} "
            f"{s['g2p_ms']:7.1f} {s['model_infer_ms']:7.1f} {s['other_ms']:7.1f}"
        )
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
