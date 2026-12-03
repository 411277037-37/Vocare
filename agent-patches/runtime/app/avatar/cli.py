import argparse
import asyncio
import sys
from pathlib import Path

from .provider import AvatarError
from .wav2lip_provider import Wav2LipProvider


async def run(args: argparse.Namespace) -> int:
    provider = Wav2LipProvider(
        checkpoint_path=Path(args.checkpoint) if args.checkpoint else None,
        face_det_batch_size=args.face_det_batch_size,
        wav2lip_batch_size=args.batch_size,
    )
    try:
        result = await provider.render_speaking(args.base_video, args.audio, args.output)
    except AvatarError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Base video: {args.base_video}")
    print(f"Audio: {args.audio}")
    print(f"Model: {result.model}")
    print(f"Device: {result.device}")
    print(f"Output: {result.video_path}")
    print(f"Cache hit: {result.cache_hit}")
    print(f"Preparation: {result.preparation_ms / 1000:.3f} s")
    print(f"Model loading: {(result.model_load_ms or 0) / 1000:.3f} s")
    print(f"Wav2Lip inference: {(result.inference_ms or 0) / 1000:.3f} s")
    print(f"Total processing: {result.processing_ms / 1000:.3f} s")
    print(f"Audio duration: {result.audio_duration_ms / 1000:.3f} s")
    print(f"Video duration: {result.video_duration_ms / 1000:.3f} s")
    print(f"FPS: {result.fps:.3f}")
    print(f"RTF: {result.rtf:.3f}")
    print(f"Peak process memory: {(result.peak_memory_mb or 0):.1f} MB")
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Render a moving speaking avatar with a cached Wav2Lip base video"
    )
    parser.add_argument("--base-video", required=True)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--output")
    parser.add_argument("--checkpoint", help="Optional Wav2Lip TorchScript checkpoint")
    parser.add_argument("--face-det-batch-size", type=int, default=4)
    parser.add_argument("--batch-size", type=int, default=8)
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
