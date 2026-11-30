"""Load MuseTalk 1.5 on Apple MPS and run one representative UNet step.

This deliberately excludes CPU fallback.  It is a compatibility/throughput
probe, not the production rendering entrypoint.
"""

from __future__ import annotations

import argparse
import json
import os
import resource
import time
from pathlib import Path

import torch
from diffusers import UNet2DConditionModel


def synchronize() -> None:
    torch.mps.synchronize()


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--batch-size", type=int, default=1)
    args = parser.parse_args()

    if os.environ.get("PYTORCH_ENABLE_MPS_FALLBACK") == "1":
        raise RuntimeError("CPU fallback must be disabled for this probe")
    if not torch.backends.mps.is_available():
        raise RuntimeError("Apple MPS is not available")

    model_root = args.model_root.resolve()
    config_path = model_root / "musetalkV15" / "musetalk.json"
    weights_path = model_root / "musetalkV15" / "unet.pth"
    with config_path.open(encoding="utf-8") as handle:
        config = json.load(handle)

    device = torch.device("mps")
    load_started = time.perf_counter()
    model = UNet2DConditionModel(**config)
    state = torch.load(
        weights_path,
        map_location="cpu",
        weights_only=True,
        mmap=True,
    )
    model.load_state_dict(state, assign=True)
    model = model.to(device=device, dtype=torch.float16).eval()
    del state
    synchronize()
    load_seconds = time.perf_counter() - load_started

    batch_size = args.batch_size
    latent = torch.randn(
        batch_size, 8, 32, 32, device=device, dtype=torch.float16
    )
    timestep = torch.tensor([0], device=device)
    audio = torch.randn(
        batch_size, 50, 384, device=device, dtype=torch.float16
    )

    with torch.inference_mode():
        warm_started = time.perf_counter()
        output = model(latent, timestep, encoder_hidden_states=audio).sample
        synchronize()
        first_seconds = time.perf_counter() - warm_started

        repeat_started = time.perf_counter()
        output = model(latent, timestep, encoder_hidden_states=audio).sample
        synchronize()
        warm_seconds = time.perf_counter() - repeat_started

    parameter_device = str(next(model.parameters()).device)
    result = {
        "torch_version": torch.__version__,
        "mps_available": torch.backends.mps.is_available(),
        "device": str(device),
        "parameter_device": parameter_device,
        "output_device": str(output.device),
        "dtype": str(next(model.parameters()).dtype),
        "batch_size": batch_size,
        "load_seconds": round(load_seconds, 4),
        "first_forward_seconds": round(first_seconds, 4),
        "warm_forward_seconds": round(warm_seconds, 4),
        "estimated_warm_fps": round(batch_size / warm_seconds, 3),
        "mps_driver_allocated_mb": round(
            torch.mps.driver_allocated_memory() / 1024**2, 1
        ),
        "peak_rss_mb": round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024**2, 1
        ),
        "cpu_fallback_enabled": False,
    }
    print(json.dumps(result, indent=2))


if __name__ == "__main__":
    main()
