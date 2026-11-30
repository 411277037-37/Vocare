import argparse
import asyncio
import sys

from .joyvasa_provider import JoyVASAProvider
from .provider import AvatarError


async def run(args: argparse.Namespace) -> int:
    provider = JoyVASAProvider(mlx_profile=args.mlx_profile, cfg_scale=args.cfg_scale)
    try:
        result = await provider.render_speaking(args.source_image, args.audio, args.output)
    except AvatarError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1

    print(f"Source image: {args.source_image}")
    print(f"Audio: {args.audio}")
    print(f"Model: {result.model}")
    print(f"Device: {result.device}")
    print(f"Output: {result.video_path}")
    print(f"Model loading: {(result.model_load_ms or 0) / 1000:.3f} s")
    print(f"Source preparation: {result.preparation_ms / 1000:.3f} s")
    print(f"Motion + full-face rendering: {(result.inference_ms or 0) / 1000:.3f} s")
    print(f"Total processing: {result.processing_ms / 1000:.3f} s")
    print(f"Audio duration: {result.audio_duration_ms / 1000:.3f} s")
    print(f"Video duration: {result.video_duration_ms / 1000:.3f} s")
    print(f"FPS: {result.fps:.3f}")
    print(f"RTF: {result.rtf:.3f}")
    print(f"Peak MLX memory: {(result.peak_memory_mb or 0):.1f} MB")
    print("CPU utility operations: " + "; ".join(result.cpu_operations))
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Generate a whole-face, audio-driven portrait with JoyVASA and LivePortrait on MLX"
    )
    parser.add_argument("--source-image", required=True)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--output")
    parser.add_argument("--mlx-profile", choices=("quality", "balanced", "turbo", "custom"), default="quality")
    parser.add_argument("--cfg-scale", type=float, default=1.2)
    return asyncio.run(run(parser.parse_args()))


if __name__ == "__main__":
    raise SystemExit(main())
