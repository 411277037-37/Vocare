"""Small, weight-free MPS operator probe for PersonaLive.

This checks the tensor operations used by the portrait pipeline without
downloading or loading its multi-gigabyte checkpoints.
"""

from __future__ import annotations

import json
import platform
import sys
import time

import torch
import torch.nn.functional as functional


def run_case(name: str, operation):
    torch.mps.synchronize()
    started = time.perf_counter()
    try:
        output = operation()
        if isinstance(output, torch.Tensor):
            output.sum().item()
            device = str(output.device)
            shape = list(output.shape)
        else:
            device = None
            shape = None
        torch.mps.synchronize()
        return {
            "name": name,
            "ok": True,
            "device": device,
            "shape": shape,
            "elapsed_ms": round((time.perf_counter() - started) * 1000, 3),
        }
    except Exception as error:  # pragma: no cover - hardware dependent
        return {
            "name": name,
            "ok": False,
            "error": f"{type(error).__name__}: {error}",
        }


def main() -> int:
    available = torch.backends.mps.is_available()
    report = {
        "python": sys.version.split()[0],
        "architecture": platform.machine(),
        "torch": torch.__version__,
        "mps_built": torch.backends.mps.is_built(),
        "mps_available": available,
        "cases": [],
    }
    if not available:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 1

    device = torch.device("mps")
    image = torch.randn(1, 8, 4, 32, 32, device=device)
    attention = torch.randn(2, 4, 64, 32, device=device)
    grid_input = torch.randn(1, 4, 32, 32, device=device)
    grid = torch.randn(1, 16, 16, 2, device=device).tanh()

    report["cases"] = [
        run_case(
            "inflated_conv2d",
            lambda: torch.nn.Conv2d(8, 8, 3, padding=1).to(device)(
                image.permute(0, 2, 1, 3, 4).reshape(4, 8, 32, 32)
            ),
        ),
        run_case(
            "interpolate_5d_nearest",
            lambda: functional.interpolate(image, scale_factor=(1, 2, 2), mode="nearest"),
        ),
        run_case(
            "scaled_dot_product_attention",
            lambda: functional.scaled_dot_product_attention(attention, attention, attention),
        ),
        run_case(
            "grid_sample_2d",
            lambda: functional.grid_sample(grid_input, grid, align_corners=False),
        ),
        run_case(
            "einsum",
            lambda: torch.einsum(
                "nhwpqc->nchpwq",
                torch.randn(1, 4, 4, 2, 2, 8, device=device),
            ),
        ),
        run_case(
            "gather",
            lambda: torch.gather(
                torch.randn(1, 64, 32, device=device),
                1,
                torch.arange(32, device=device).reshape(1, 32, 1).repeat(1, 1, 32),
            ),
        ),
        run_case(
            "fp16_conv2d",
            lambda: torch.nn.Conv2d(8, 8, 3, padding=1)
            .to(device=device, dtype=torch.float16)(
                torch.randn(1, 8, 32, 32, device=device, dtype=torch.float16)
            ),
        ),
    ]
    report["all_passed"] = all(case["ok"] for case in report["cases"])
    print(json.dumps(report, ensure_ascii=False, indent=2))
    return 0 if report["all_passed"] else 2


if __name__ == "__main__":
    raise SystemExit(main())
