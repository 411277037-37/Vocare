import argparse
import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

from .kokoro_provider import (
    CHINESE_VOICES,
    DEFAULT_MODEL,
    DEFAULT_SPEED,
    DEFAULT_VOICE,
    KokoroProvider,
)
from .provider import TTSError


def play(path: Path) -> None:
    """Play the result on macOS; a missing player is reported, not hidden."""
    player = shutil.which("afplay")
    if player is None:
        print("Playback skipped: afplay was not found on this system.", file=sys.stderr)
        return
    try:
        subprocess.run([player, str(path)], check=True)
    except subprocess.CalledProcessError as exc:
        print(f"Playback failed: {exc}", file=sys.stderr)


async def run(args: argparse.Namespace, provider: KokoroProvider) -> int:
    try:
        model_load_ms = await provider.preload()
        result = await provider.synthesize(
            args.text, voice=args.voice, speed=args.speed
        )
    except TTSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Text: {args.text}")
    print(f"Model: {result.model}")
    print(f"Voice: {args.voice} ({CHINESE_VOICES[args.voice]})")
    print(f"Speed: {args.speed}")
    print(f"Device: {result.device}")
    print(f"Audio path: {result.audio_path}")
    print(f"Model load time: {model_load_ms / 1000:.3f} s")
    print(f"Inference time: {result.processing_ms / 1000:.3f} s")
    print(f"Audio duration: {result.audio_duration_ms / 1000:.3f} s")
    print(f"RTF: {result.rtf:.4f}")
    print(f"Peak MLX memory: {(result.peak_memory_mb or 0):.1f} MB")
    print(f"CPU fallback: {result.cpu_fallback}")
    print(f"Expected CPU operations: {', '.join(result.cpu_operations)}")
    print(f"MLX devices: {provider.last_tensor_devices}")

    if not args.no_play:
        print("Playing...")
        play(result.audio_path)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Synthesize Chinese speech with Kokoro 82M on Apple MLX"
    )
    parser.add_argument("--text", required=True)
    parser.add_argument(
        "--voice",
        default=DEFAULT_VOICE,
        choices=sorted(CHINESE_VOICES),
        help="Kokoro Chinese preset voice (default: %(default)s)",
    )
    parser.add_argument(
        "--speed",
        type=float,
        default=DEFAULT_SPEED,
        help="speaking rate multiplier (default: %(default)s)",
    )
    parser.add_argument("--output", help="WAV path; defaults to a timestamped file")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument(
        "--no-play", action="store_true", help="write the WAV without playing it"
    )
    parser.add_argument(
        "--list-voices", action="store_true", help="print the Chinese voices and exit"
    )
    return parser


def main() -> int:
    parser = build_parser()
    if "--list-voices" in sys.argv:
        for name, gender in sorted(CHINESE_VOICES.items()):
            print(f"{name}\t{gender}")
        return 0

    args = parser.parse_args()
    provider = KokoroProvider(
        model_name=args.model,
        voice=args.voice,
        speed=args.speed,
        output_path=Path(args.output) if args.output else None,
    )
    print(f"Kokoro model: {args.model}")
    try:
        return asyncio.run(run(args, provider))
    except KeyboardInterrupt:
        return 130
    finally:
        provider.close()


if __name__ == "__main__":
    raise SystemExit(main())
