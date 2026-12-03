import argparse
import asyncio
import sys
from pathlib import Path

from .fish_speech_provider import FishSpeechProvider
from .provider import TTSError


async def run(args) -> int:
    reference_text = None
    if args.reference_text:
        path = Path(args.reference_text)
        if not path.is_file():
            print(f"Error: Reference transcript not found: {path}", file=sys.stderr)
            return 1
        reference_text = path.read_text(encoding="utf-8").strip()
    provider = FishSpeechProvider(output_path=Path(args.output) if args.output else None)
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
    print(f"Reference: {args.reference_audio or 'none'}")
    print(f"Model: {result.model}")
    print(f"Device: {result.device}")
    print(f"Audio path: {result.audio_path}")
    print(f"Model loading time: {(result.model_load_ms or 0) / 1000:.3f} s")
    print(f"Processing time: {result.processing_ms / 1000:.3f} s")
    print(f"Audio duration: {result.audio_duration_ms / 1000:.3f} s")
    print(f"RTF: {result.rtf:.4f}")
    print(f"Peak memory: {result.peak_memory_mb:.1f} MB")
    print(f"CPU fallback: {result.cpu_fallback}")
    print(f"Tensor devices: {provider.last_tensor_devices}")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Synthesize speech with Fish Speech")
    parser.add_argument("--text", required=True)
    parser.add_argument("--reference-audio")
    parser.add_argument("--reference-text", help="Path to the reference transcript")
    parser.add_argument("--output")
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())

