"""Day 04: compare 5s / 10s / 20s reference clips for Qwen3-TTS voice cloning.

The model is loaded once and warmed up once; every reference length is then
measured on that same warm instance, so model load never lands inside an
inference time.
"""

import argparse
import asyncio
import hashlib
import json
import wave
from pathlib import Path

from .provider import TTSError
from .reference_trim import trim_wav, wav_duration_seconds
from .voicebox_provider import VoiceboxProvider


DEFAULT_TEXT = "今天天氣很好，我們一起出去走走吧。"
DEFAULT_LENGTHS = [5.0, 10.0, 20.0]
WARMUP_TEXT = "你好。"


def sha256(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def pcm_frames(path: Path) -> bytes:
    with wave.open(str(path), "rb") as handle:
        return handle.readframes(handle.getnframes())


def prepare_reference(source: Path, out_dir: Path, seconds: float) -> tuple[Path, float, str]:
    """Reuse a prepared clip and its transcript, or cut one on the spot."""
    clip = out_dir / f"ref_{int(seconds)}s.wav"
    transcript_path = clip.with_suffix(".txt")
    if clip.is_file() and transcript_path.is_file():
        return clip, wav_duration_seconds(clip), transcript_path.read_text(encoding="utf-8").strip()

    actual = trim_wav(source, clip, seconds)
    if not transcript_path.is_file():
        raise SystemExit(
            f"{clip} has no transcript at {transcript_path}.\n"
            "Run: .venv/bin/python -m scripts.day04_prepare_references"
        )
    return clip, actual, transcript_path.read_text(encoding="utf-8").strip()


async def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", default="data/voices/reference/reference.wav")
    parser.add_argument("--text", default=DEFAULT_TEXT)
    parser.add_argument("--reference-dir", type=Path, default=Path("data/references"))
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/day04"))
    parser.add_argument("--lengths", type=float, nargs="+", default=DEFAULT_LENGTHS)
    parser.add_argument("--seed", type=int, default=42)
    args = parser.parse_args()

    source = Path(args.reference)
    if not source.is_file():
        raise SystemExit(f"Reference not found: {source}")
    args.output_dir.mkdir(parents=True, exist_ok=True)

    provider = VoiceboxProvider(profile="quality", seed=args.seed)
    try:
        model_load_s = await provider.preload() / 1000
        print(f"Model:           {provider.model_name}")
        print(f"Model load:      {model_load_s:.3f} s")

        # Warm up on the shortest clip; this run is reported but never scored.
        warm_clip, _, warm_text = prepare_reference(source, args.reference_dir, args.lengths[0])
        provider.output_path = args.output_dir / "_warmup.wav"
        warm = await provider.synthesize(
            WARMUP_TEXT, reference_audio=str(warm_clip), reference_text=warm_text
        )
        print(f"Warm-up:         {warm.processing_ms / 1000:.3f} s")

        reference_digest = sha256(source)
        results = []
        for seconds in args.lengths:
            clip, actual, transcript = prepare_reference(source, args.reference_dir, seconds)
            output = args.output_dir / f"voice_clone_{int(seconds)}s.wav"
            provider.output_path = output
            result = await provider.synthesize(
                args.text, reference_audio=str(clip), reference_text=transcript
            )
            # The point of cloning is new speech, not the reference played back.
            is_copy = pcm_frames(output) == pcm_frames(clip)

            print()
            print(f"Reference:       {actual:.2f} s  ({clip})")
            print(f"Inference:       {result.processing_ms / 1000:.3f} s")
            print(f"Generated audio: {result.audio_duration_ms / 1000:.3f} s")
            print(f"RTF:             {result.rtf:.3f}")
            print(f"Output:          {output}")

            results.append(
                {
                    "reference_seconds": round(actual, 3),
                    "reference_requested_seconds": seconds,
                    "reference_path": str(clip),
                    "reference_text": transcript,
                    "inference_seconds": round(result.processing_ms / 1000, 3),
                    "generated_audio_seconds": round(result.audio_duration_ms / 1000, 3),
                    "rtf": round(result.rtf, 3),
                    "peak_memory_mb": round(result.peak_memory_mb or 0, 1),
                    "output": str(output),
                    "output_is_copy_of_reference": is_copy,
                    # Filled in by ear; nothing here guesses at voice quality.
                    "naturalness": None,
                    "speaker_similarity": None,
                }
            )

        print("\nReference | Inference | Audio Duration | RTF")
        print("----------|-----------|----------------|-----")
        for row in results:
            print(
                f"{row['reference_seconds']:>6.2f}s   | "
                f"{row['inference_seconds']:>6.2f}s   | "
                f"{row['generated_audio_seconds']:>10.2f}s     | "
                f"{row['rtf']:.2f}"
            )

        payload = {
            "day": 4,
            "model": provider.model_name,
            "device": provider.device,
            "mlx_devices": provider.last_tensor_devices,
            "target_text": args.text,
            "source_reference": str(source),
            "source_reference_sha256": reference_digest,
            "source_reference_seconds": round(wav_duration_seconds(source), 3),
            "seed": args.seed,
            "model_load_seconds": round(model_load_s, 3),
            "warmup_seconds": round(warm.processing_ms / 1000, 3),
            "results": results,
        }
        report = args.output_dir / "results.json"
        report.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        print(f"\nresults.json:    {report}")

        scores = args.output_dir / "quality_scores.md"
        lines = [
            "# Day 04 voice cloning — listening scores",
            "",
            f"Target text: {args.text}",
            "",
            "Score these by ear. Nothing here is measured automatically.",
            "",
            "| Reference | Naturalness | Speaker Similarity |",
            "|---|---|---|",
        ]
        lines += [f"| {row['reference_seconds']:.2f}s | | |" for row in results]
        scores.write_text("\n".join(lines) + "\n", encoding="utf-8")
        print(f"scores sheet:    {scores}")
    except TTSError as exc:
        raise SystemExit(f"Error: {exc}") from exc
    finally:
        provider.close()


if __name__ == "__main__":
    asyncio.run(main())
