"""Minimal MuseTalk 1.5 renderer for an Apple-Silicon comparison test.

The official project targets CUDA.  This adapter keeps the neural generation
models on MPS, disables implicit CPU fallback, and reuses the face boxes already
prepared by this project's Wav2Lip pipeline.  It intentionally avoids MMPose and
MMCV because a still/avatar video does not need landmark detection twice.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import resource
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import cv2
import numpy as np
import torch
from diffusers import AutoencoderKL, UNet2DConditionModel
from transformers import AutoFeatureExtractor, WhisperModel


RESULT_PREFIX = "MUSETALK_MPS_RESULT="


def synchronize() -> None:
    torch.mps.synchronize()


def video_frames(path: Path) -> tuple[list[np.ndarray], float]:
    capture = cv2.VideoCapture(str(path))
    if not capture.isOpened():
        raise RuntimeError(f"Unable to read source video: {path}")
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    frames: list[np.ndarray] = []
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        frames.append(frame)
    capture.release()
    if not frames or fps <= 0:
        raise RuntimeError(f"Source video has no usable frames: {path}")
    return frames, fps


def audio_duration(path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(result.stdout.strip())


def load_unet(model_root: Path, device: torch.device) -> UNet2DConditionModel:
    config_path = model_root / "musetalkV15" / "musetalk.json"
    weights_path = model_root / "musetalkV15" / "unet.pth"
    with config_path.open(encoding="utf-8") as handle:
        config = json.load(handle)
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
    return model


def positional_encoding(length: int, device: torch.device) -> torch.Tensor:
    position = torch.arange(length, dtype=torch.float32).unsqueeze(1)
    divisor = torch.exp(
        torch.arange(0, 384, 2, dtype=torch.float32)
        * (-math.log(10000.0) / 384)
    )
    encoding = torch.zeros(length, 384, dtype=torch.float32)
    encoding[:, 0::2] = torch.sin(position * divisor)
    encoding[:, 1::2] = torch.cos(position * divisor)
    return encoding.unsqueeze(0).to(device=device, dtype=torch.float16)


def select_inputs(
    frames: list[np.ndarray],
    coords: np.ndarray,
    source_fps: float,
    output_fps: float,
    frame_count: int,
) -> tuple[list[np.ndarray], list[tuple[int, int, int, int]]]:
    selected_frames: list[np.ndarray] = []
    selected_boxes: list[tuple[int, int, int, int]] = []
    usable = min(len(frames), len(coords))
    for index in range(frame_count):
        source_index = int(round(index * source_fps / output_fps)) % usable
        frame = frames[source_index]
        y1, y2, x1, x2 = (int(value) for value in coords[source_index])
        if y2 <= y1 or x2 <= x1:
            raise RuntimeError(f"Invalid face box at frame {source_index}")
        selected_frames.append(frame)
        selected_boxes.append((x1, y1, x2, y2))
    return selected_frames, selected_boxes


def face_tensors(
    frames: list[np.ndarray],
    boxes: list[tuple[int, int, int, int]],
) -> torch.Tensor:
    tensors = []
    for frame, (x1, y1, x2, y2) in zip(frames, boxes):
        crop = frame[y1:y2, x1:x2]
        crop = cv2.resize(crop, (256, 256), interpolation=cv2.INTER_LANCZOS4)
        crop = cv2.cvtColor(crop, cv2.COLOR_BGR2RGB)
        tensors.append(crop)
    array = np.asarray(tensors, dtype=np.float32) / 255.0
    return torch.from_numpy(array).permute(0, 3, 1, 2).contiguous()


def encode_faces(
    vae: AutoencoderKL,
    faces: torch.Tensor,
    device: torch.device,
    batch_size: int,
) -> list[torch.Tensor]:
    encoded: list[torch.Tensor] = []
    scale = vae.config.scaling_factor
    with torch.inference_mode():
        for start in range(0, len(faces), batch_size):
            batch = faces[start : start + batch_size].to(
                device=device, dtype=torch.float16
            )
            normalized = batch * 2.0 - 1.0
            masked = normalized.clone()
            masked[:, :, 128:, :] = -1.0
            combined = torch.cat([masked, normalized], dim=0)
            latents = vae.encode(combined).latent_dist.mode() * scale
            size = len(batch)
            model_input = torch.cat([latents[:size], latents[size:]], dim=1)
            encoded.extend(tensor.cpu() for tensor in model_input.split(1))
    synchronize()
    return encoded


def audio_prompts(
    audio_path: Path,
    whisper_root: Path,
    whisper: WhisperModel,
    device: torch.device,
    frame_count: int,
    fps: float,
) -> torch.Tensor:
    import librosa

    extractor = AutoFeatureExtractor.from_pretrained(
        whisper_root, local_files_only=True
    )
    audio, sampling_rate = librosa.load(audio_path, sr=16_000)
    features = extractor(
        audio, return_tensors="pt", sampling_rate=sampling_rate
    ).input_features.to(device=device, dtype=torch.float16)
    with torch.inference_mode():
        hidden = whisper.encoder(features, output_hidden_states=True).hidden_states
        hidden = torch.stack(hidden, dim=2)

    actual_length = math.floor(len(audio) / 16_000 * 50)
    hidden = hidden[:, :actual_length]
    multiplier = 50 / fps
    left = 2
    right = 2
    padding = math.ceil(multiplier)
    hidden = torch.cat(
        [
            torch.zeros_like(hidden[:, : padding * left]),
            hidden,
            torch.zeros_like(hidden[:, : padding * 3 * right]),
        ],
        dim=1,
    )
    chunks = []
    for frame_index in range(frame_count):
        audio_index = math.floor(frame_index * multiplier)
        clip = hidden[:, audio_index : audio_index + 10]
        if clip.shape[1] != 10:
            raise RuntimeError(f"Short audio feature at frame {frame_index}")
        chunks.append(clip.reshape(1, 50, 384))
    return torch.cat(chunks, dim=0)


def infer(
    unet: UNet2DConditionModel,
    vae: AutoencoderKL,
    latents: list[torch.Tensor],
    prompts: torch.Tensor,
    device: torch.device,
    batch_size: int,
) -> tuple[list[np.ndarray], float]:
    generated: list[np.ndarray] = []
    timestep = torch.tensor([0], device=device)
    encoding = positional_encoding(50, device)
    started = time.perf_counter()
    with torch.inference_mode():
        for start in range(0, len(latents), batch_size):
            latent_batch = torch.cat(latents[start : start + batch_size]).to(
                device=device, dtype=torch.float16
            )
            prompt_batch = prompts[start : start + batch_size]
            prompt_batch = prompt_batch + encoding
            prediction = unet(
                latent_batch,
                timestep,
                encoder_hidden_states=prompt_batch,
            ).sample
            prediction = prediction / vae.config.scaling_factor
            images = vae.decode(prediction).sample
            images = (images / 2 + 0.5).clamp(0, 1)
            images = (
                images.float().cpu().permute(0, 2, 3, 1).numpy() * 255.0
            ).round().astype(np.uint8)
            generated.extend(image[:, :, ::-1] for image in images)
    synchronize()
    return generated, time.perf_counter() - started


def prepare_blending(
    repo_root: Path,
    frames: list[np.ndarray],
    boxes: list[tuple[int, int, int, int]],
) -> tuple[list[np.ndarray], list[list[int]]]:
    sys.path.insert(0, str(repo_root))
    old_cwd = Path.cwd()
    os.chdir(repo_root)
    try:
        from musetalk.utils.blending import get_image_prepare_material
        from musetalk.utils.face_parsing import FaceParsing

        parser = FaceParsing()
        masks: list[np.ndarray] = []
        crops: list[list[int]] = []
        for frame, box in zip(frames, boxes):
            mask, crop = get_image_prepare_material(
                frame,
                list(box),
                upper_boundary_ratio=0.5,
                expand=1.5,
                mode="jaw",
                fp=parser,
            )
            masks.append(mask)
            crops.append(crop)
        return masks, crops
    finally:
        os.chdir(old_cwd)


def blend_frames(
    repo_root: Path,
    frames: list[np.ndarray],
    boxes: list[tuple[int, int, int, int]],
    faces: list[np.ndarray],
    masks: list[np.ndarray],
    crops: list[list[int]],
) -> list[np.ndarray]:
    sys.path.insert(0, str(repo_root))
    from musetalk.utils.blending import get_image_blending

    output = []
    for frame, box, face, mask, crop in zip(frames, boxes, faces, masks, crops):
        x1, y1, x2, y2 = box
        resized = cv2.resize(
            face, (x2 - x1, y2 - y1), interpolation=cv2.INTER_LANCZOS4
        )
        output.append(get_image_blending(frame.copy(), resized, box, mask, crop))
    return output


def mux_video(
    frames: list[np.ndarray], output: Path, audio: Path, fps: float
) -> None:
    output.parent.mkdir(parents=True, exist_ok=True)
    height, width = frames[0].shape[:2]
    with tempfile.TemporaryDirectory(prefix="musetalk_", dir=output.parent) as tmp:
        silent = Path(tmp) / "silent.mp4"
        writer = cv2.VideoWriter(
            str(silent), cv2.VideoWriter_fourcc(*"mp4v"), fps, (width, height)
        )
        if not writer.isOpened():
            raise RuntimeError("Unable to initialize video writer")
        for frame in frames:
            writer.write(frame)
        writer.release()
        subprocess.run(
            [
                "ffmpeg",
                "-hide_banner",
                "-loglevel",
                "error",
                "-y",
                "-i",
                str(silent),
                "-i",
                str(audio),
                "-c:v",
                "libx264",
                "-crf",
                "18",
                "-pix_fmt",
                "yuv420p",
                "-c:a",
                "aac",
                "-shortest",
                "-movflags",
                "+faststart",
                str(output),
            ],
            check=True,
        )


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--repo-root", type=Path, required=True)
    parser.add_argument("--model-root", type=Path, required=True)
    parser.add_argument("--video", type=Path, required=True)
    parser.add_argument("--audio", type=Path, required=True)
    parser.add_argument("--coords", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--seconds", type=float, default=3.0)
    parser.add_argument("--fps", type=float, default=25.0)
    parser.add_argument("--batch-size", type=int, default=8)
    args = parser.parse_args()

    if os.environ.get("PYTORCH_ENABLE_MPS_FALLBACK") == "1":
        raise RuntimeError("CPU fallback must remain disabled")
    if not torch.backends.mps.is_available():
        raise RuntimeError("Apple MPS is not available")

    repo_root = args.repo_root.resolve()
    model_root = args.model_root.resolve()
    video_path = args.video.resolve()
    audio_path = args.audio.resolve()
    output_path = args.output.resolve()
    coords = np.load(args.coords.resolve())
    duration = min(args.seconds, audio_duration(audio_path))
    frame_count = max(1, math.floor(duration * args.fps))
    source, source_fps = video_frames(video_path)
    frames, boxes = select_inputs(
        source, coords, source_fps, args.fps, frame_count
    )

    device = torch.device("mps")
    total_started = time.perf_counter()
    load_started = time.perf_counter()
    unet = load_unet(model_root, device)
    vae = AutoencoderKL.from_pretrained(
        model_root / "sd-vae",
        torch_dtype=torch.float16,
        local_files_only=True,
    ).to(device).eval()
    whisper = WhisperModel.from_pretrained(
        model_root / "whisper",
        torch_dtype=torch.float16,
        local_files_only=True,
    ).to(device).eval()
    synchronize()
    load_seconds = time.perf_counter() - load_started

    prep_started = time.perf_counter()
    prompts = audio_prompts(
        audio_path,
        model_root / "whisper",
        whisper,
        device,
        frame_count,
        args.fps,
    )
    faces = face_tensors(frames, boxes)
    latents = encode_faces(vae, faces, device, args.batch_size)
    masks, crops = prepare_blending(repo_root, frames, boxes)
    prep_seconds = time.perf_counter() - prep_started

    cold_faces, cold_seconds = infer(
        unet, vae, latents, prompts, device, args.batch_size
    )
    del cold_faces
    warm_faces, warm_seconds = infer(
        unet, vae, latents, prompts, device, args.batch_size
    )
    composite_started = time.perf_counter()
    composites = blend_frames(
        repo_root, frames, boxes, warm_faces, masks, crops
    )
    mux_video(composites, output_path, audio_path, args.fps)
    composite_seconds = time.perf_counter() - composite_started
    synchronize()

    parameter_devices = {
        str(next(unet.parameters()).device),
        str(next(vae.parameters()).device),
        str(next(whisper.parameters()).device),
    }
    result = {
        "model": "MuseTalk 1.5",
        "torch_version": torch.__version__,
        "mps_available": torch.backends.mps.is_available(),
        "device": str(device),
        "model_parameter_devices": sorted(parameter_devices),
        "cpu_fallback_enabled": False,
        "explicit_cpu_operations": [
            "audio decode and feature extraction",
            "precomputed face-box lookup",
            "face-parsing masks and paste-back compositing",
            "H.264/AAC encoding",
        ],
        "frames": frame_count,
        "fps": args.fps,
        "source_fps": source_fps,
        "output_duration_seconds": frame_count / args.fps,
        "model_load_seconds": round(load_seconds, 4),
        "preparation_seconds": round(prep_seconds, 4),
        "cold_generation_seconds": round(cold_seconds, 4),
        "warm_generation_seconds": round(warm_seconds, 4),
        "warm_generation_fps": round(frame_count / warm_seconds, 3),
        "composite_and_encode_seconds": round(composite_seconds, 4),
        "total_seconds": round(time.perf_counter() - total_started, 4),
        "mps_driver_allocated_mb": round(
            torch.mps.driver_allocated_memory() / 1024**2, 1
        ),
        "peak_rss_mb": round(
            resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024**2, 1
        ),
        "output": str(output_path),
    }
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False))


if __name__ == "__main__":
    main()
