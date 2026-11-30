"""Day 04: one-shot Qwen3-TTS voice cloning from a reference clip."""

import argparse
import asyncio
import shutil
import subprocess
import sys
from pathlib import Path

from .provider import TTSError
from .reference_trim import wav_duration_seconds
from .voicebox_provider import VoiceboxProvider


def play(path: Path) -> None:
    player = shutil.which("afplay")
    if player is None:
        print("Playback skipped: afplay was not found.", file=sys.stderr)
        return
    try:
        subprocess.run([player, str(path)], check=True)
    except subprocess.CalledProcessError as exc:
        print(f"Playback failed: {exc}", file=sys.stderr)


def resolve_reference_text(args: argparse.Namespace) -> str:
    """Qwen3-TTS ICL needs the transcript of the reference audio itself."""
    if args.reference_text:
        candidate = Path(args.reference_text)
        if candidate.is_file():
            return candidate.read_text(encoding="utf-8").strip()
        return args.reference_text.strip()

    sibling = Path(args.reference).with_suffix(".txt")
    if sibling.is_file():
        return sibling.read_text(encoding="utf-8").strip()
    raise SystemExit(
        f"No reference transcript. Pass --reference-text, or place one at {sibling}"
    )


async def run(args: argparse.Namespace, provider: VoiceboxProvider) -> int:
    reference_text = resolve_reference_text(args)
    try:
        model_load_s = await provider.preload() / 1000
        result = await provider.synthesize(
            args.text,
            reference_audio=args.reference,
            reference_text=reference_text,
        )
    except TTSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Model:           {result.model}")
    print(f"Device:          {result.device}")
    print(f"Reference:       {args.reference} "
          f"({wav_duration_seconds(Path(args.reference)):.2f} s)")
    print(f"Reference text:  {reference_text}")
    print(f"Target text:     {args.text}")
    print(f"Model load:      {model_load_s:.3f} s")
    print(f"Inference:       {result.processing_ms / 1000:.3f} s")
    print(f"Generated audio: {result.audio_duration_ms / 1000:.3f} s")
    print(f"RTF:             {result.rtf:.3f}")
    print(f"Output:          {result.audio_path}")
    print(f"MLX devices:     {provider.last_tensor_devices}")

    if not args.no_play:
        print("Playing...")
        play(result.audio_path)
    return 0


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reference", required=True, help="reference WAV, mono 16-bit PCM")
    parser.add_argument("--text", required=True, help="text to speak in the cloned voice")
    parser.add_argument("--output", help="output WAV path")
    parser.add_argument(
        "--reference-text",
        help="transcript of the reference audio, inline or a path; "
        "defaults to the .txt sitting next to --reference",
    )
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument("--no-play", action="store_true")
    return parser


def main() -> int:
    args = build_parser().parse_args()
    provider = VoiceboxProvider(
        profile="quality",
        output_path=Path(args.output) if args.output else None,
        seed=args.seed,
    )
    try:
        return asyncio.run(run(args, provider))
    except KeyboardInterrupt:
        return 130
    finally:
        provider.close()


if __name__ == "__main__":
    raise SystemExit(main())
