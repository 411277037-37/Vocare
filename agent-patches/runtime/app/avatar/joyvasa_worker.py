from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import time
from pathlib import Path


RESULT_PREFIX = "JOYVASA_RESULT="


def _video_metadata(path: Path) -> tuple[float, float, int]:
    import cv2

    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"Could not read generated video: {path}")
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    frames = int(capture.get(cv2.CAP_PROP_FRAME_COUNT))
    capture.release()
    duration_ms = frames / fps * 1000 if fps > 0 else 0.0
    return fps, duration_ms, frames


def _audio_duration_ms(path: Path) -> float:
    import soundfile as sf

    info = sf.info(str(path))
    if info.frames <= 0 or info.samplerate <= 0:
        raise RuntimeError(f"Driving audio is empty: {path}")
    return info.frames / info.samplerate * 1000


def render(args: argparse.Namespace) -> dict:
    runtime_root = Path(args.runtime_root).expanduser().resolve()
    sys.path.insert(0, str(runtime_root))
    os.chdir(runtime_root)

    import mlx.core as mx
    from omegaconf import OmegaConf

    from src.pipelines.gradio_live_portrait_pipeline import GradioLivePortraitPipeline
    from src.runtime_assets import ensure_runtime_assets

    source = Path(args.source_image).expanduser().resolve()
    audio = Path(args.audio).expanduser().resolve()
    output = Path(args.output).expanduser().resolve()
    output.parent.mkdir(parents=True, exist_ok=True)

    mx.reset_peak_memory()
    started = time.perf_counter()
    config = OmegaConf.load(runtime_root / "configs" / "mlx_infer.yaml")
    ensure_runtime_assets(config)
    config.infer_params.flag_pasteback = True
    config.infer_params.cfg_scale = float(args.cfg_scale)

    pipeline = GradioLivePortraitPipeline(cfg=config)
    pipeline.set_mlx_profile(args.mlx_profile)

    load_started = time.perf_counter()
    pipeline._ensure_models_loaded(is_animal=False)
    model_load_ms = (time.perf_counter() - load_started) * 1000

    prepare_started = time.perf_counter()
    pipeline._ensure_source_prepared(str(source))
    preparation_ms = (time.perf_counter() - prepare_started) * 1000

    save_dir = output.parent / f".{output.stem}_work"
    inference_started = time.perf_counter()
    generated, _crop, _reported_total = pipeline.run_audio_driving(
        str(audio),
        str(source),
        save_dir=str(save_dir),
    )
    inference_ms = (time.perf_counter() - inference_started) * 1000
    shutil.copy2(generated, output)
    shutil.rmtree(save_dir, ignore_errors=True)

    # Force pending MLX kernels to finish before recording timing and memory.
    mx.synchronize()
    fps, video_duration_ms, frames = _video_metadata(output)
    audio_duration_ms = _audio_duration_ms(audio)
    peak_memory_mb = float(mx.get_peak_memory()) / (1024 * 1024)
    total_ms = (time.perf_counter() - started) * 1000
    device = str(mx.default_device())
    return {
        "device": device,
        "audio_duration_ms": audio_duration_ms,
        "video_duration_ms": video_duration_ms,
        "fps": fps,
        "frames": frames,
        "model_load_ms": model_load_ms,
        "preparation_ms": preparation_ms,
        "inference_ms": inference_ms,
        "worker_total_ms": total_ms,
        "peak_memory_mb": peak_memory_mb,
        "cpu_operations": [
            "SoundFile/Scipy audio decode and 16 kHz resampling",
            "OpenCV video encoding and paste-back compositing",
            "ffmpeg H.264/AAC muxing",
        ],
    }


def main() -> int:
    parser = argparse.ArgumentParser(description="MLX JoyVASA whole-face rendering worker")
    parser.add_argument("--source-image", required=True)
    parser.add_argument("--audio", required=True)
    parser.add_argument("--output", required=True)
    parser.add_argument("--runtime-root", required=True)
    parser.add_argument("--mlx-profile", default="quality")
    parser.add_argument("--cfg-scale", type=float, default=1.2)
    result = render(parser.parse_args())
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
