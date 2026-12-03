"""Generate a short PersonaLive video on Apple MPS without CPU fallback."""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import resource
import sys
import time


os.environ.setdefault("PYTORCH_ENABLE_MPS_FALLBACK", "0")
os.environ.setdefault("MPLCONFIGDIR", "/tmp/personalive-mpl")

import cv2  # noqa: E402
import numpy as np  # noqa: E402
from PIL import Image  # noqa: E402
import torch  # noqa: E402


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PERSONALIVE_ROOT = PROJECT_ROOT / "external" / "personalive-mps-probe"
sys.path.insert(0, str(PERSONALIVE_ROOT))

from src.wrapper import PersonaLive  # noqa: E402


def parse_args():
    parser = argparse.ArgumentParser()
    parser.add_argument(
        "--source",
        type=Path,
        default=PROJECT_ROOT / "data" / "avatar" / "source" / "family.jpg",
    )
    parser.add_argument(
        "--driving",
        type=Path,
        default=PROJECT_ROOT / "data" / "avatar" / "driving" / "idle_driver.mp4",
    )
    parser.add_argument(
        "--output",
        type=Path,
        default=PROJECT_ROOT / "data" / "avatar" / "output" / "personalive_mps_4s.mp4",
    )
    parser.add_argument("--seconds", type=float, default=4.0)
    parser.add_argument("--fps", type=float, default=16.0)
    return parser.parse_args()


def load_driving_frames(path: Path, fps: float, seconds: float):
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"Cannot open driving video: {path}")
    source_fps = capture.get(cv2.CAP_PROP_FPS) or fps
    required = int(round(seconds * fps))
    frames = []
    target_index = 0
    source_index = 0
    try:
        while len(frames) < required:
            ok, frame = capture.read()
            if not ok:
                break
            expected = int(round(target_index * source_fps / fps))
            if source_index >= expected:
                frame = cv2.cvtColor(frame, cv2.COLOR_BGR2RGB)
                frame = cv2.resize(frame, (512, 512), interpolation=cv2.INTER_AREA)
                tensor = torch.from_numpy(frame.copy()).to("mps", dtype=torch.float32)
                tensor = (tensor / 255.0) * 2.0 - 1.0
                frames.append(tensor.permute(2, 0, 1).unsqueeze(0))
                target_index += 1
            source_index += 1
    finally:
        capture.release()
    if len(frames) < required:
        raise RuntimeError(f"Driving video yielded {len(frames)} of {required} frames")
    usable = len(frames) - (len(frames) % 4)
    return frames[:usable]


def main() -> int:
    args = parse_args()
    for path in (args.source, args.driving):
        if not path.is_file():
            raise SystemExit(f"Missing input: {path}")
    if not torch.backends.mps.is_available():
        raise SystemExit("MPS is unavailable")

    os.chdir(PERSONALIVE_ROOT)
    config_args = argparse.Namespace(
        config_path="./configs/prompts/personalive_online.yaml"
    )
    started = time.perf_counter()
    print("Loading full PersonaLive model on mps:0...", flush=True)
    pipeline = PersonaLive(config_args, torch.device("mps"))
    torch.mps.synchronize()
    load_seconds = time.perf_counter() - started
    model_devices = sorted(
        {
            str(parameter.device)
            for module in (
                pipeline.pose_guider,
                pipeline.motion_encoder,
                pipeline.pose_encoder,
                pipeline.denoising_unet,
                pipeline.reference_unet,
                pipeline.vae,
                pipeline.image_encoder,
            )
            for parameter in module.parameters()
        }
    )
    print(f"Model loaded in {load_seconds:.2f}s on {model_devices}", flush=True)

    reference = Image.open(args.source).convert("RGB")
    fuse_started = time.perf_counter()
    pipeline.fuse_reference(reference)
    torch.mps.synchronize()
    fuse_seconds = time.perf_counter() - fuse_started
    print(f"Reference fused in {fuse_seconds:.2f}s", flush=True)

    frames = load_driving_frames(args.driving, args.fps, args.seconds)
    args.output.parent.mkdir(parents=True, exist_ok=True)
    writer = cv2.VideoWriter(
        str(args.output),
        cv2.VideoWriter_fourcc(*"mp4v"),
        args.fps,
        (512, 512),
    )
    if not writer.isOpened():
        raise RuntimeError(f"Cannot create output: {args.output}")

    generation_started = time.perf_counter()
    chunk_times = []
    try:
        for offset in range(0, len(frames), 4):
            chunk = torch.cat(frames[offset : offset + 4], dim=0)
            chunk_started = time.perf_counter()
            output_frames = pipeline.process_input(chunk)
            torch.mps.synchronize()
            chunk_seconds = time.perf_counter() - chunk_started
            chunk_times.append(chunk_seconds)
            for frame in output_frames:
                rgb = np.clip(frame * 255.0, 0, 255).astype(np.uint8)
                writer.write(cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR))
            print(
                f"Chunk {offset // 4 + 1}/{len(frames) // 4}: "
                f"{chunk_seconds:.2f}s",
                flush=True,
            )
    finally:
        writer.release()
    generation_seconds = time.perf_counter() - generation_started
    output_duration = len(frames) / args.fps
    report = {
        "source": str(args.source.resolve()),
        "driving": str(args.driving.resolve()),
        "output": str(args.output.resolve()),
        "torch": torch.__version__,
        "device": "mps:0",
        "model_devices": model_devices,
        "cpu_fallback_enabled": os.environ["PYTORCH_ENABLE_MPS_FALLBACK"] != "0",
        "frames": len(frames),
        "fps": args.fps,
        "duration_seconds": output_duration,
        "model_load_seconds": round(load_seconds, 3),
        "reference_fuse_seconds": round(fuse_seconds, 3),
        "generation_seconds": round(generation_seconds, 3),
        "processing_fps": round(len(frames) / generation_seconds, 3),
        "rtf": round(generation_seconds / output_duration, 3),
        "chunk_seconds": [round(value, 3) for value in chunk_times],
        "peak_process_rss_bytes": resource.getrusage(resource.RUSAGE_SELF).ru_maxrss,
        "mps_current_allocated_bytes": torch.mps.current_allocated_memory(),
        "mps_driver_allocated_bytes": torch.mps.driver_allocated_memory(),
    }
    report_path = args.output.with_suffix(".json")
    report_path.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n")
    print(json.dumps(report, ensure_ascii=False, indent=2), flush=True)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
