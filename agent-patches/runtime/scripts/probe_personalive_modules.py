"""Run PersonaLive's local neural modules on Apple MPS without checkpoints."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import time

import torch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
PERSONALIVE_ROOT = PROJECT_ROOT / "external" / "personalive-mps-probe"
WEIGHTS_ROOT = PERSONALIVE_ROOT / "pretrained_weights" / "personalive"
sys.path.insert(0, str(PERSONALIVE_ROOT))

from src.liveportrait.motion_extractor import MotionExtractor  # noqa: E402
from src.models.pose_guider import PoseGuider  # noqa: E402


def tensor_devices(value):
    if isinstance(value, torch.Tensor):
        return sorted({str(value.device)})
    if isinstance(value, dict):
        return sorted(
            {
                str(item.device)
                for item in value.values()
                if isinstance(item, torch.Tensor)
            }
        )
    return []


def load_weights(module, filename, strict=True):
    started = time.perf_counter()
    state_dict = torch.load(
        WEIGHTS_ROOT / filename,
        map_location="cpu",
        weights_only=True,
    )
    result = module.load_state_dict(state_dict, strict=strict)
    return {
        "load_ms": round((time.perf_counter() - started) * 1000, 3),
        "missing_keys": list(result.missing_keys),
        "unexpected_keys": list(result.unexpected_keys),
    }


def run_module(name, module, sample, filename, strict=True):
    checkpoint = load_weights(module, filename, strict=strict)
    module = module.to(device="mps", dtype=torch.float16).eval()
    parameter_devices = sorted({str(parameter.device) for parameter in module.parameters()})
    timings = []
    output = None
    for _ in range(2):
        torch.mps.synchronize()
        started = time.perf_counter()
        with torch.inference_mode():
            output = module(sample)
        torch.mps.synchronize()
        timings.append(round((time.perf_counter() - started) * 1000, 3))
    return {
        "name": name,
        "parameters": sum(parameter.numel() for parameter in module.parameters()),
        "checkpoint": str(WEIGHTS_ROOT / filename),
        "checkpoint_load": checkpoint,
        "parameter_devices": parameter_devices,
        "output_devices": tensor_devices(output),
        "cold_forward_ms": timings[0],
        "warm_forward_ms": timings[1],
    }


def main() -> int:
    if not torch.backends.mps.is_available():
        print(json.dumps({"mps_available": False}, indent=2))
        return 1

    report = {
        "torch": torch.__version__,
        "mps_available": True,
        "modules": [],
    }
    try:
        report["modules"].append(
            run_module(
                "PoseGuider",
                PoseGuider(),
                torch.randn(1, 3, 4, 64, 64, device="mps", dtype=torch.float16),
                "pose_guider.pth",
            )
        )
        torch.mps.empty_cache()
        report["modules"].append(
            run_module(
                "MotionExtractor",
                MotionExtractor(num_kp=21),
                torch.randn(1, 3, 256, 256, device="mps", dtype=torch.float16),
                "motion_extractor.pth",
                strict=False,
            )
        )
        report["all_passed"] = True
    except Exception as error:  # pragma: no cover - hardware dependent
        report["all_passed"] = False
        report["error"] = f"{type(error).__name__}: {error}"

    if hasattr(torch.mps, "current_allocated_memory"):
        report["mps_current_allocated_bytes"] = torch.mps.current_allocated_memory()
    if hasattr(torch.mps, "driver_allocated_memory"):
        report["mps_driver_allocated_bytes"] = torch.mps.driver_allocated_memory()
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["all_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
