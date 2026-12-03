"""Exercise PersonaLive's 3D UNet code path on MPS with a reduced model."""

from __future__ import annotations

import json
from pathlib import Path
import sys
import time

import torch


PROJECT_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(PROJECT_ROOT / "external" / "personalive-mps-probe"))

from src.models.unet_3d import UNet3DConditionModel  # noqa: E402


def main() -> int:
    motion_kwargs = {
        "num_attention_heads": 4,
        "num_transformer_block": 1,
        "cross_attention_dim": 16,
        "attention_block_types": ["Spatial_Cross", "Spatial_Cross"],
        "temporal_position_encoding": False,
        "temporal_position_encoding_max_len": 32,
        "temporal_attention_dim_div": 1,
    }
    temporal_kwargs = {
        "num_attention_heads": 4,
        "num_transformer_block": 1,
        "attention_block_types": ["Temporal_Self", "Temporal_Self"],
        "temporal_position_encoding": True,
        "temporal_position_encoding_max_len": 32,
        "temporal_attention_dim_div": 1,
    }
    model = UNet3DConditionModel(
        sample_size=32,
        block_out_channels=(32, 32, 64, 64),
        layers_per_block=1,
        cross_attention_dim=16,
        attention_head_dim=(4, 4, 8, 8),
        norm_num_groups=8,
        use_inflated_groupnorm=True,
        use_motion_module=True,
        use_temporal_module=True,
        motion_module_resolutions=(1, 2, 4, 8),
        motion_module_mid_block=True,
        motion_module_type="Vanilla",
        temporal_module_type="Vanilla",
        motion_module_kwargs=motion_kwargs,
        temporal_module_kwargs=temporal_kwargs,
        unet_use_cross_frame_attention=False,
        unet_use_temporal_attention=False,
    ).to(device="mps", dtype=torch.float16).eval()

    sample = torch.randn(1, 4, 4, 32, 32, device="mps", dtype=torch.float16)
    hidden = torch.randn(4, 1, 16, device="mps", dtype=torch.float16)
    timings = []
    output = None
    try:
        for _ in range(2):
            torch.mps.synchronize()
            started = time.perf_counter()
            with torch.inference_mode():
                output = model(
                    sample,
                    timestep=torch.full((4,), 999, device="mps", dtype=torch.int32),
                    encoder_hidden_states=hidden,
                    return_dict=False,
                )[0]
            torch.mps.synchronize()
            timings.append(round((time.perf_counter() - started) * 1000, 3))
        report = {
            "torch": torch.__version__,
            "mps_available": torch.backends.mps.is_available(),
            "parameters": sum(parameter.numel() for parameter in model.parameters()),
            "parameter_devices": sorted(
                {str(parameter.device) for parameter in model.parameters()}
            ),
            "output_device": str(output.device),
            "output_shape": list(output.shape),
            "cold_forward_ms": timings[0],
            "warm_forward_ms": timings[1],
            "note": "Reduced UNet validates code/operators, not full-model speed.",
        }
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return 0
    except Exception as error:  # pragma: no cover - hardware dependent
        print(
            json.dumps(
                {
                    "torch": torch.__version__,
                    "mps_available": torch.backends.mps.is_available(),
                    "error": f"{type(error).__name__}: {error}",
                },
                ensure_ascii=False,
                indent=2,
            )
        )
        return 2


if __name__ == "__main__":
    raise SystemExit(main())
