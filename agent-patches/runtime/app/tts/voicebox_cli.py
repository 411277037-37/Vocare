import argparse
import asyncio
import sys
from pathlib import Path

from .provider import TTSError
from .voicebox_provider import DEFAULT_PROFILE, MODEL_PROFILES, VoiceboxProvider


async def run(args: argparse.Namespace) -> int:
    transcript_path = Path(args.reference_text)
    if not transcript_path.is_file():
        print(f"Error: Reference transcript not found: {transcript_path}", file=sys.stderr)
        return 1
    reference_text = transcript_path.read_text(encoding="utf-8").strip()
    provider = VoiceboxProvider(
        profile=args.profile,
        output_path=Path(args.output) if args.output else None,
        seed=args.seed,
    )
    try:
        result = await provider.synthesize(
            args.text,
            reference_audio=args.reference_audio,
            reference_text=reference_text,
        )
    except TTSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Text: {args.text}")
    print(f"Reference: {args.reference_audio}")
    print(f"Profile: {provider.profile}")
    print(f"Model: {result.model}")
    print(f"Device: {result.device}")
    print(f"Audio path: {result.audio_path}")
    print(f"Model loading time: {(result.model_load_ms or 0) / 1000:.3f} s")
    print(f"Processing time: {result.processing_ms / 1000:.3f} s")
    print(f"Audio duration: {result.audio_duration_ms / 1000:.3f} s")
    print(f"RTF: {result.rtf:.4f}")
    print(f"Peak MLX memory: {(result.peak_memory_mb or 0):.1f} MB")
    print(f"CPU fallback: {result.cpu_fallback}")
    print(f"Expected CPU operations: {', '.join(result.cpu_operations)}")
    print(f"MLX devices: {provider.last_tensor_devices}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Clone speech with Voicebox Qwen3-TTS on Apple MLX"
    )
    parser.add_argument("--text", required=True)
    parser.add_argument("--reference-audio", required=True)
    parser.add_argument("--reference-text", required=True)
    parser.add_argument("--output")
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--profile",
        choices=sorted(MODEL_PROFILES),
        default=DEFAULT_PROFILE,
        help="quality is the 1.7B bf16 model, fast is the 0.6B 4-bit model "
        "(default: %(default)s)",
    )
    args = parser.parse_args()
    print(f"Voicebox model: {MODEL_PROFILES[args.profile]['model']}")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
