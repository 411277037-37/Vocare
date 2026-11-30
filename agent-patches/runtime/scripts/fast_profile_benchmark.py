"""Benchmark one Voicebox TTS profile in a single process and provider instance.

Inference time is the provider's own generation timer, which excludes model
load, WAV writing and playback.
"""

import argparse
import asyncio
import json
import platform
import subprocess
import sys
import wave
from dataclasses import asdict
from pathlib import Path

from app.tts.voicebox_provider import MODEL_PROFILES, VoiceboxProvider


TEXTS = {
    "short": "今天吃飯了嗎？",
    "medium": "你好，今天天氣很好，下午有空的話可以出去走一走。",
    "long": (
        "今天看起來精神不錯，如果下午沒有其他事情，可以到附近的公園散散步，"
        "回來之後再休息一下。"
    ),
    "warm": "你好，今天過得怎麼樣？",
}
WARM_RUNS = 3


def wav_facts(path: Path) -> dict:
    with wave.open(str(path), "rb") as handle:
        return {
            "sample_rate": handle.getframerate(),
            "channels": handle.getnchannels(),
            "sample_width_bytes": handle.getsampwidth(),
            "frames": handle.getnframes(),
        }


def icl_cache_size(provider: VoiceboxProvider) -> int | None:
    """Entries in mlx-audio's official ICL cache, or None if it has none."""
    cache = getattr(provider._model, "_icl_cache", None)
    return None if cache is None else len(cache)


async def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--profile", choices=sorted(MODEL_PROFILES), required=True)
    parser.add_argument("--reference-audio", default="data/voices/reference/reference.wav")
    parser.add_argument("--reference-text", default="data/voices/reference/reference.txt")
    parser.add_argument("--output-dir", type=Path, default=Path("data/voices/output/fast_benchmark"))
    parser.add_argument("--label", default=None, help="suffix for output files")
    args = parser.parse_args()

    label = args.label or args.profile
    reference_text = Path(args.reference_text).read_text(encoding="utf-8").strip()
    out_dir = args.output_dir
    out_dir.mkdir(parents=True, exist_ok=True)

    import mlx.core as mx
    import importlib.metadata as md

    provider = VoiceboxProvider(profile=args.profile)

    # Load once, up front, so no run's inference time includes it.
    load_ms = await provider.preload()
    from mlx.utils import tree_flatten

    leaves = tree_flatten(provider._model.parameters())
    arrays = [v for _, v in leaves if isinstance(v, mx.array)]
    env = {
        "python": platform.python_version(),
        "machine": platform.machine(),
        "mlx": md.version("mlx"),
        "mlx_audio": md.version("mlx-audio"),
        "transformers": md.version("transformers"),
        "huggingface_hub": md.version("huggingface-hub"),
        "voicebox_commit": provider.voicebox_commit,
        "profile": args.profile,
        "model": provider.model_name,
        "model_size": provider.model_size,
        "metal_available": bool(mx.metal.is_available()),
        "default_device": str(mx.default_device()),
        "param_leaves_total": len(leaves),
        "param_leaves_mlx_arrays": len(arrays),
        "param_bytes_mb": round(sum(a.nbytes for a in arrays) / 1e6, 1),
        "model_load_ms": round(load_ms, 1),
        "active_memory_after_load_mb": round(mx.get_active_memory() / 1e6, 1),
    }
    print(json.dumps({"environment": env}, ensure_ascii=False, indent=2), flush=True)

    runs = []
    plan = [(name, TEXTS[name]) for name in ("short", "medium", "long")]
    plan += [("warm", TEXTS["warm"])] * WARM_RUNS

    for index, (name, text) in enumerate(plan):
        cache_before = icl_cache_size(provider)
        path = out_dir / f"{label}_{name}_{index:02d}.wav"
        provider.output_path = path
        result = await provider.synthesize(
            text, reference_audio=args.reference_audio, reference_text=reference_text
        )
        cache_after = icl_cache_size(provider)
        row = asdict(result)
        row["audio_path"] = str(result.audio_path)
        row.update(
            test=name,
            index=index,
            text=text,
            file_size_bytes=result.audio_path.stat().st_size,
            icl_cache_before=cache_before,
            icl_cache_after=cache_after,
            icl_cache_hit=(
                None if cache_before is None else cache_before > 0 and cache_after == cache_before
            ),
            **wav_facts(result.audio_path),
        )
        runs.append(row)
        print(
            f"{name:<6} #{index} inference={result.processing_ms/1000:6.2f}s "
            f"audio={result.audio_duration_ms/1000:5.2f}s rtf={result.rtf:5.2f} "
            f"peak={result.peak_memory_mb:7.0f}MB cache={cache_before}->{cache_after}",
            flush=True,
        )

    warm = [r for r in runs if r["test"] == "warm"]
    summary = {
        "first_generation_ms": round(runs[0]["processing_ms"], 1),
        "warm_inference_ms_each": [round(r["processing_ms"], 1) for r in warm],
        "warm_inference_ms_avg": round(sum(r["processing_ms"] for r in warm) / len(warm), 1),
        "warm_audio_ms_avg": round(sum(r["audio_duration_ms"] for r in warm) / len(warm), 1),
        "warm_rtf_each": [round(r["rtf"], 3) for r in warm],
        "warm_rtf_avg": round(sum(r["rtf"] for r in warm) / len(warm), 3),
        "peak_memory_mb_max": round(max(r["peak_memory_mb"] for r in runs), 1),
        "devices": provider.last_tensor_devices,
        "cpu_fallback": any(r["cpu_fallback"] for r in runs),
    }
    provider.close()

    report = {"environment": env, "summary": summary, "runs": runs}
    report_path = out_dir / f"{label}_benchmark.json"
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({"summary": summary}, ensure_ascii=False, indent=2), flush=True)
    print(f"report: {report_path}", flush=True)


if __name__ == "__main__":
    asyncio.run(main())
