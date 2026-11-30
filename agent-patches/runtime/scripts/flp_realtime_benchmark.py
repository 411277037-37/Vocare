"""Benchmark the FasterLivePortrait-MLX realtime webcam pipeline with video frames.

This exercises the same ``execute_realtime_frame`` method used by the Gradio
webcam uploader without requiring a real camera during automated testing.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import resource
import subprocess
import sys
import time

import cv2
import numpy as np


PROJECT_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_REPO = PROJECT_ROOT / "external" / "fasterliveportrait-mlx"


def parse_args() -> argparse.Namespace:
    parser = argparse.ArgumentParser()
    parser.add_argument("--source", type=Path, default=PROJECT_ROOT / "data/avatar/source/family.jpg")
    parser.add_argument(
        "--driver",
        type=Path,
        default=DEFAULT_REPO / "assets/examples/driving/d14.mp4",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "data/avatar/output/realtime_photo_mlx_test.mp4",
    )
    parser.add_argument(
        "--profile",
        choices=("quality", "reference", "speed", "turbo", "ultra", "safe-turbo", "safe-ultra"),
        default="turbo",
    )
    parser.add_argument("--frames", type=int, default=120)
    parser.add_argument("--fps", type=float, default=30.0)
    parser.add_argument("--start-seconds", type=float, default=0.5)
    return parser.parse_args()


def extract_update_value(result):
    if isinstance(result, np.ndarray):
        return result
    if isinstance(result, dict):
        return result.get("value")
    value = getattr(result, "value", None)
    if value is not None:
        return value
    kwargs = getattr(result, "kwargs", None)
    if isinstance(kwargs, dict):
        return kwargs.get("value")
    return None


def main() -> int:
    args = parse_args()
    source = args.source.expanduser().resolve()
    driver = args.driver.expanduser().resolve()
    output = args.output.expanduser().resolve()
    repo = DEFAULT_REPO.resolve()

    for label, path in (("source", source), ("driver", driver), ("repo", repo)):
        if not path.exists():
            raise FileNotFoundError(f"{label} not found: {path}")
    if args.frames < 2:
        raise ValueError("--frames must be at least 2")

    # The complete snapshot is already cached. Never contact the network during
    # the benchmark or redownload existing weights.
    os.environ.setdefault("HF_HUB_OFFLINE", "1")
    os.chdir(repo)
    sys.path.insert(0, str(repo))

    import mlx.core as mx
    from omegaconf import OmegaConf
    from src.pipelines.gradio_live_portrait_pipeline import GradioLivePortraitPipeline
    from src.runtime_assets import ensure_runtime_assets
    from src.utils.mlx_profiles import apply_mlx_profile

    if not mx.metal.is_available():
        raise RuntimeError("MLX Metal device is unavailable; refusing a CPU-only benchmark")

    pipeline_profile = args.profile
    if args.profile in ("safe-turbo", "safe-ultra"):
        # Begin with the proven-stable reference path. Only temporal output
        # reuse is enabled; fused/compiled operators remain disabled.
        apply_mlx_profile("reference")
        if args.profile == "safe-turbo":
            os.environ["FLP_MLX_TEMPORAL_WARP_INTERVAL"] = "3"
            os.environ["FLP_MLX_TEMPORAL_WARP_THRESHOLD"] = "0.0015"
        else:
            os.environ["FLP_MLX_TEMPORAL_WARP_INTERVAL"] = "8"
            os.environ["FLP_MLX_TEMPORAL_WARP_THRESHOLD"] = "0.02"
        pipeline_profile = "custom"
    else:
        apply_mlx_profile(args.profile)
    cfg = OmegaConf.load("configs/mlx_infer.yaml")
    ensure_runtime_assets(cfg)
    pipeline = GradioLivePortraitPipeline(cfg)
    pipeline.set_mlx_profile(pipeline_profile)

    capture = cv2.VideoCapture(str(driver))
    if not capture.isOpened():
        raise RuntimeError(f"cannot open driving video: {driver}")

    capture.set(cv2.CAP_PROP_POS_MSEC, max(0.0, args.start_seconds) * 1000.0)
    output.parent.mkdir(parents=True, exist_ok=True)
    encoder = None
    frame_times: list[float] = []
    output_frames = 0
    attempted_frames = 0
    source_prepare_and_first_frame_s = None
    started = time.perf_counter()

    try:
        while output_frames < args.frames and attempted_frames < args.frames * 5:
            attempted_frames += 1
            ok, frame_bgr = capture.read()
            if not ok:
                capture.set(cv2.CAP_PROP_POS_FRAMES, 0)
                ok, frame_bgr = capture.read()
            if not ok:
                raise RuntimeError("driving video contains no readable frames")

            frame_rgb = cv2.cvtColor(frame_bgr, cv2.COLOR_BGR2RGB)
            frame_started = time.perf_counter()
            result = pipeline.execute_realtime_frame(
                webcam_frame=frame_rgb,
                input_source_image_path=str(source),
                source_mode="Image",
                driving_mode="Webcam",
                mlx_profile=pipeline_profile,
            )
            mx.synchronize()
            elapsed = time.perf_counter() - frame_started
            rendered = extract_update_value(result)
            if rendered is None:
                if attempted_frames <= 3:
                    print(f"attempt {attempted_frames}: no rendered frame; result={result!r}", flush=True)
                continue

            rendered = np.asarray(rendered)
            if rendered.dtype != np.uint8:
                rendered = np.clip(rendered, 0, 255).astype(np.uint8)
            if rendered.ndim != 3 or rendered.shape[2] != 3:
                raise RuntimeError(f"unexpected output frame shape: {rendered.shape}")

            if encoder is None:
                height, width = rendered.shape[:2]
                encoder = subprocess.Popen(
                    [
                        "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                        "-f", "rawvideo", "-pixel_format", "rgb24",
                        "-video_size", f"{width}x{height}", "-framerate", str(args.fps),
                        "-i", "-", "-an", "-c:v", "libx264", "-preset", "veryfast",
                        "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(output),
                    ],
                    stdin=subprocess.PIPE,
                )
                source_prepare_and_first_frame_s = elapsed

            assert encoder.stdin is not None
            encoder.stdin.write(np.ascontiguousarray(rendered).tobytes())
            frame_times.append(elapsed)
            output_frames += 1
    finally:
        capture.release()
        if encoder is not None:
            if encoder.stdin is not None:
                encoder.stdin.close()
            encoder.wait()

    if output_frames < args.frames:
        raise RuntimeError(
            f"realtime pipeline produced {output_frames}/{args.frames} frames "
            f"after {attempted_frames} driver frames"
        )

    total_s = time.perf_counter() - started
    warm_times = frame_times[1:]
    warm_total = sum(warm_times)
    warm_fps = len(warm_times) / warm_total if warm_total else 0.0
    metrics = {
        "source": str(source),
        "driver": str(driver),
        "output": str(output),
        "profile": args.profile,
        "device": "MLX Metal",
        "metal_available": bool(mx.metal.is_available()),
        "frames": output_frames,
        "attempted_driver_frames": attempted_frames,
        "encoded_fps": args.fps,
        "output_duration_s": output_frames / args.fps,
        "source_prepare_and_first_frame_s": source_prepare_and_first_frame_s,
        "warm_pipeline_fps": warm_fps,
        "warm_mean_frame_ms": (warm_total / len(warm_times) * 1000.0) if warm_times else None,
        "warm_p95_frame_ms": float(np.percentile(warm_times, 95) * 1000.0) if warm_times else None,
        "total_wall_s": total_s,
        "peak_rss_mb": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024.0 * 1024.0),
        "mlx_peak_memory_mb": mx.get_peak_memory() / (1024.0 * 1024.0),
    }
    metrics_path = output.with_suffix(".json")
    metrics_path.write_text(json.dumps(metrics, indent=2), encoding="utf-8")
    print(json.dumps(metrics, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
