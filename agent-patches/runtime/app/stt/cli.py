import argparse
import asyncio
import sys

from .mlx_whisper_provider import MLXWhisperProvider
from .provider import STTError


def _seconds(milliseconds: float | None) -> str:
    return "unknown" if milliseconds is None else f"{milliseconds / 1000:.3f} s"


async def _run(audio_path: str) -> int:
    try:
        result = await MLXWhisperProvider().transcribe(audio_path)
    except STTError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Text: {result.text}")
    print(f"Language: {result.language or 'unknown'}")
    print(f"Model: {result.model}")
    print(f"Model load time: {_seconds(result.model_load_ms)}")
    print(f"Audio duration: {_seconds(result.duration_ms)}")
    print(f"Processing time: {_seconds(result.processing_ms)}")
    print(f"RTF: {result.rtf:.4f}" if result.rtf is not None else "RTF: unknown")
    print(f"Peak memory: {result.peak_memory_mb:.1f} MB")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(description="Transcribe audio with MLX Whisper")
    parser.add_argument("audio_path")
    args = parser.parse_args()
    return asyncio.run(_run(args.audio_path))


if __name__ == "__main__":
    raise SystemExit(main())

