"""Benchmark Kokoro 82M Chinese TTS in one process and one provider instance.

Inference time is the provider's own generation timer, which excludes model
load, WAV writing and playback. Every voice and speed gets a warm-up render
first, so one-off costs (jieba dictionary build, voice download, Metal kernel
compilation) never land inside a measured run.
"""

import argparse
import asyncio
import json
import platform
import wave
from pathlib import Path

from app.tts.kokoro_provider import CHINESE_VOICES, KokoroProvider


SENTENCES = {
    "short": "今天吃飯了嗎？",
    "general": "你好，今天過得怎麼樣？",
    "medium": "你好，今天天氣很好，下午有空的話可以出去走一走。",
    "long": "今天看起來精神不錯，如果下午沒有其他事情，可以到附近的公園散散步，回來之後再休息一下。",
    "number": "今天是 2026 年 8 月 14 日。",
    "mixed": "今天我們來測試 AI Companion 的 Text-to-Speech 功能。",
    "emotion": "真的嗎？太好了！那我們今天就出去走走吧。",
}
AB_VOICES = ["zf_xiaoxiao", "zf_xiaoni", "zm_yunxi", "zm_yunyang"]
AB_TEXT = SENTENCES["general"]
SPEED_TEXT = "你好，今天過得怎麼樣？今天有記得吃飯嗎？"
SPEEDS = [0.9, 1.0, 1.1]
WARMUP_TEXT = "你好。"


def wav_facts(path: Path) -> dict:
    with wave.open(str(path), "rb") as handle:
        return {
            "sample_rate": handle.getframerate(),
            "channels": handle.getnchannels(),
            "bits": handle.getsampwidth() * 8,
            "file_size_bytes": path.stat().st_size,
        }


async def render(provider, out_dir: Path, name: str, text: str, voice: str, speed: float) -> dict:
    path = out_dir / f"{name}.wav"
    provider.output_path = path
    result = await provider.synthesize(text, voice=voice, speed=speed)
    return {
        "name": name,
        "text": text,
        "voice": voice,
        "gender": CHINESE_VOICES[voice],
        "speed": speed,
        "inference_ms": round(result.processing_ms, 1),
        "audio_ms": round(result.audio_duration_ms, 1),
        "rtf": round(result.rtf, 4),
        "peak_memory_mb": round(result.peak_memory_mb or 0, 1),
        "audio_path": str(result.audio_path),
        **wav_facts(result.audio_path),
    }


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--voice", default="zf_xiaoxiao", choices=sorted(CHINESE_VOICES))
    parser.add_argument("--output-dir", type=Path, default=Path("data/voices/output/kokoro"))
    args = parser.parse_args()

    import importlib.metadata as md

    import mlx.core as mx
    from mlx.utils import tree_flatten

    out_dir = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)
    provider = KokoroProvider(output_dir=out_dir)
    load_ms = await provider.preload()

    leaves = tree_flatten(provider._model.parameters())
    arrays = [v for _, v in leaves if isinstance(v, mx.array)]
    env = {
        "python": platform.python_version(),
        "machine": platform.machine(),
        "mlx": md.version("mlx"),
        "mlx_audio": md.version("mlx-audio"),
        "misaki": md.version("misaki"),
        "model": provider.model_name,
        "sample_rate": provider.sample_rate,
        "metal_available": bool(mx.metal.is_available()),
        "default_device": str(mx.default_device()),
        "param_leaves_mlx_arrays": f"{len(arrays)}/{len(leaves)}",
        "param_bytes_mb": round(sum(a.nbytes for a in arrays) / 1e6, 1),
        "model_load_ms": round(load_ms, 1),
    }
    print(json.dumps({"environment": env}, ensure_ascii=False, indent=2), flush=True)

    report: dict[str, list] = {"sentences": [], "voices": [], "speeds": []}

    # Warm up the default voice before any timed run.
    await render(provider, out_dir, "_warmup", WARMUP_TEXT, args.voice, 1.0)

    print("\n--- fixed sentences ---", flush=True)
    for name, text in SENTENCES.items():
        row = await render(provider, out_dir, f"sentence_{name}_{args.voice}", text, args.voice, 1.0)
        report["sentences"].append(row)
        print(f"{name:<8} infer={row['inference_ms']/1000:5.3f}s audio={row['audio_ms']/1000:5.2f}s "
              f"rtf={row['rtf']:.4f}", flush=True)

    print("\n--- voice A/B ---", flush=True)
    for voice in AB_VOICES:
        # First use downloads the voice tensor; keep that out of the timing.
        await render(provider, out_dir, f"_warmup_{voice}", WARMUP_TEXT, voice, 1.0)
        row = await render(provider, out_dir, f"voice_{voice}", AB_TEXT, voice, 1.0)
        report["voices"].append(row)
        print(f"{voice:<12} ({row['gender']:<6}) infer={row['inference_ms']/1000:5.3f}s "
              f"audio={row['audio_ms']/1000:5.2f}s rtf={row['rtf']:.4f}", flush=True)

    print("\n--- speed sweep ---", flush=True)
    for speed in SPEEDS:
        row = await render(provider, out_dir, f"speed_{speed}", SPEED_TEXT, args.voice, speed)
        report["speeds"].append(row)
        print(f"speed={speed} infer={row['inference_ms']/1000:5.3f}s "
              f"audio={row['audio_ms']/1000:5.2f}s rtf={row['rtf']:.4f}", flush=True)

    rtfs = [r["rtf"] for r in report["sentences"]]
    summary = {
        "model_load_ms": round(load_ms, 1),
        "best_rtf": min(rtfs),
        "worst_rtf": max(rtfs),
        "average_rtf_sentences": round(sum(rtfs) / len(rtfs), 4),
        "devices": provider.last_tensor_devices,
        "cpu_fallback": False,
    }
    provider.close()

    payload = {"environment": env, "summary": summary, **report}
    path = out_dir / "kokoro_benchmark.json"
    path.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    print("\n" + json.dumps({"summary": summary}, ensure_ascii=False, indent=2), flush=True)
    print(f"report: {path}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
