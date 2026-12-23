"""Heavy Wav2Lip worker executed with the isolated Wav2Lip Python environment."""

import argparse
import functools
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

from app.avatar.fsrcnn import FSRCNN, upscale_bgr


RESULT_PREFIX = "WAV2LIP_RESULT="
MEL_STEP_SIZE = 16
IMAGE_SIZE = 96
MOUTH_TEMPORAL_HISTORY = 0.12
MOUTH_MASK_CENTER_Y = 0.69
MOUTH_MASK_RADIUS_X = 0.40
MOUTH_MASK_RADIUS_Y = 0.30
SHARPEN = 0.35
SHARPEN_AFTER_SUPER_RESOLUTION = 0.15
# Colour change (0..255, after blurring) from the photo that counts as "the mouth moved here".
MOVED_LOW = 6.0
MOVED_HIGH = 16.0


def _select_device() -> torch.device:
    if torch.cuda.is_available():
        return torch.device("cuda")
    if hasattr(torch.backends, "mps") and torch.backends.mps.is_available():
        return torch.device("mps")
    return torch.device("cpu")


def _read_video(video_path: Path) -> tuple[list[np.ndarray], float]:
    capture = cv2.VideoCapture(str(video_path))
    if not capture.isOpened():
        raise ValueError(f"Unable to open speaking base video: {video_path}")
    fps = float(capture.get(cv2.CAP_PROP_FPS))
    frames: list[np.ndarray] = []
    while True:
        ok, frame = capture.read()
        if not ok:
            break
        frames.append(frame)
    capture.release()
    if not frames or fps <= 0:
        raise ValueError(f"Speaking base video has no usable frames: {video_path}")
    return frames, fps


def _largest_faces(detector, batch: np.ndarray) -> list:
    """Like FaceAlignment.get_detections_for_batch, but the largest face in each frame rather than the
    first detected: with two people in a photo, LivePortrait animates the largest face, so the mouth
    that speaks must be that same face."""
    results = []
    for found in detector.face_detector.detect_from_batch(batch[..., ::-1].copy()):
        if len(found) == 0:
            results.append(None)
            continue
        boxes = np.clip(np.asarray(found)[:, :4], 0, None)
        x1, y1, x2, y2 = map(int, boxes[int(np.argmax((boxes[:, 2] - boxes[:, 0]) * (boxes[:, 3] - boxes[:, 1])))])
        results.append((x1, y1, x2, y2))
    return results


def _smooth_boxes(boxes: np.ndarray, window_size: int = 5) -> np.ndarray:
    smoothed = boxes.astype(np.float64, copy=True)
    for index in range(len(smoothed)):
        if index + window_size > len(smoothed):
            window = smoothed[len(smoothed) - window_size :]
        else:
            window = smoothed[index : index + window_size]
        smoothed[index] = np.mean(window, axis=0)
    return smoothed.astype(np.int32)


def _source_identity(video_path: Path) -> dict:
    stat = video_path.stat()
    return {
        "path": str(video_path.resolve()),
        "size": stat.st_size,
        "mtime_ns": stat.st_mtime_ns,
    }


def _cache_is_valid(metadata_path: Path, coords_path: Path, video_path: Path) -> bool:
    if not metadata_path.is_file() or not coords_path.is_file():
        return False
    try:
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        coords = np.load(coords_path)
    except (OSError, ValueError, json.JSONDecodeError):
        return False
    return metadata.get("source") == _source_identity(video_path) and len(coords) == metadata.get("frames")


def _prepare(args: argparse.Namespace, device: torch.device) -> dict:
    video_path = Path(args.video).resolve()
    cache_dir = Path(args.cache_dir).resolve()
    metadata_path = cache_dir / "metadata.json"
    coords_path = cache_dir / "coords.npy"
    if _cache_is_valid(metadata_path, coords_path, video_path):
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
        return {**metadata, "cache_hit": True, "device": str(device)}

    started = time.perf_counter()
    frames, fps = _read_video(video_path)
    from avatars.wav2lip import face_detection

    detector = face_detection.FaceAlignment(
        face_detection.LandmarksType._2D,
        flip_input=False,
        device=device,
    )
    batch_size = max(1, args.face_det_batch_size)
    predictions = []
    while True:
        try:
            predictions = []
            for index in range(0, len(frames), batch_size):
                batch = np.asarray(frames[index : index + batch_size])
                predictions.extend(_largest_faces(detector, batch))
            break
        except RuntimeError:
            if batch_size == 1:
                raise
            batch_size //= 2

    boxes = []
    top, bottom, left, right = args.pads
    for frame_index, (rect, frame) in enumerate(zip(predictions, frames)):
        if rect is None:
            raise ValueError(f"Face not detected in speaking base frame {frame_index}")
        x1 = max(0, int(rect[0]) - left)
        y1 = max(0, int(rect[1]) - top)
        x2 = min(frame.shape[1], int(rect[2]) + right)
        y2 = min(frame.shape[0], int(rect[3]) + bottom)
        boxes.append((y1, y2, x1, x2))
    coords = _smooth_boxes(np.asarray(boxes))

    cache_dir.mkdir(parents=True, exist_ok=True)
    with tempfile.NamedTemporaryFile(dir=cache_dir, suffix=".npy", delete=False) as temporary:
        temporary_path = Path(temporary.name)
        np.save(temporary, coords)
    temporary_path.replace(coords_path)
    metadata = {
        "source": _source_identity(video_path),
        "fps": fps,
        "frames": len(frames),
        "width": int(frames[0].shape[1]),
        "height": int(frames[0].shape[0]),
        "face_det_batch_size": batch_size,
        "preparation_ms": (time.perf_counter() - started) * 1000,
    }
    metadata_path.write_text(json.dumps(metadata, indent=2), encoding="utf-8")
    return {**metadata, "cache_hit": False, "device": str(device)}


def _audio_duration_ms(audio_path: Path) -> float:
    result = subprocess.run(
        [
            "ffprobe",
            "-v",
            "error",
            "-show_entries",
            "format=duration",
            "-of",
            "default=noprint_wrappers=1:nokey=1",
            str(audio_path),
        ],
        check=True,
        capture_output=True,
        text=True,
    )
    return float(result.stdout.strip()) * 1000


def _mel_chunks(audio_path: Path, fps: float, wav2lip_root: Path) -> list[np.ndarray]:
    sys.path.insert(0, str(wav2lip_root))
    from avatars.wav2lip import audio as wav2lip_audio

    wav = wav2lip_audio.load_wav(str(audio_path), 16_000)
    mel = wav2lip_audio.melspectrogram(wav)
    if np.isnan(mel).any():
        raise ValueError("Driving audio produced invalid mel features")
    if mel.shape[1] < MEL_STEP_SIZE:
        mel = np.pad(mel, ((0, 0), (0, MEL_STEP_SIZE - mel.shape[1])))

    chunks = []
    multiplier = 80.0 / fps
    target_frames = max(1, math.ceil(len(wav) / 16_000 * fps))
    for index in range(target_frames):
        start = int(index * multiplier)
        if start + MEL_STEP_SIZE > mel.shape[1]:
            chunks.append(mel[:, -MEL_STEP_SIZE:])
        else:
            chunks.append(mel[:, start : start + MEL_STEP_SIZE])
    return chunks


def _smoothstep(edge_start: float, edge_end: float, values: np.ndarray) -> np.ndarray:
    normalized = np.clip((values - edge_start) / (edge_end - edge_start), 0.0, 1.0)
    return normalized * normalized * (3.0 - 2.0 * normalized)


@functools.lru_cache(maxsize=8)
def _mouth_alpha_mask(height: int, width: int) -> np.ndarray:
    """Return a feathered mouth-only mask that preserves cheeks and jaw edges."""
    y, x = np.mgrid[0:height, 0:width].astype(np.float32)
    x_normalized = x / max(width - 1, 1)
    y_normalized = y / max(height - 1, 1)
    distance = np.sqrt(
        ((x_normalized - 0.5) / MOUTH_MASK_RADIUS_X) ** 2
        + ((y_normalized - MOUTH_MASK_CENTER_Y) / MOUTH_MASK_RADIUS_Y) ** 2
    )
    ellipse = 1.0 - _smoothstep(0.55, 1.0, distance)
    upper_gate = _smoothstep(0.43, 0.55, y_normalized)
    lower_gate = 1.0 - _smoothstep(0.91, 0.99, y_normalized)
    return (ellipse * upper_gate * lower_gate)[:, :, None]


def _moved_mask(original: np.ndarray, prediction: np.ndarray, previous: np.ndarray | None = None) -> np.ndarray:
    """Where the generated face really differs from the photo (the lips, teeth, a dropping chin), at a
    quarter of the face size. Everywhere else the photo's own sharp pixels are kept. The mask is grown,
    softened, and fades out over a few frames so its edge does not flicker."""
    small_photo = cv2.pyrDown(cv2.pyrDown(original))  # a quarter size, about 25x faster than INTER_AREA here
    small_generated = cv2.pyrDown(cv2.pyrDown(prediction))
    size = (small_photo.shape[1], small_photo.shape[0])
    sigma = max(0.6, size[0] * 0.015)
    photo = cv2.GaussianBlur(small_photo.astype(np.float32), (0, 0), sigma)
    generated = cv2.GaussianBlur(small_generated.astype(np.float32), (0, 0), sigma)
    moved = _smoothstep(MOVED_LOW, MOVED_HIGH, np.abs(photo - generated).max(axis=2))
    grow = max(3, int(size[0] * 0.05) | 1)
    moved = cv2.dilate(moved, cv2.getStructuringElement(cv2.MORPH_ELLIPSE, (grow, grow)))
    moved = cv2.GaussianBlur(moved, (0, 0), size[0] * 0.03)
    if previous is not None and previous.shape == moved.shape:
        moved = np.maximum(moved, previous * 0.7)
    return moved


def _blend_face(original: np.ndarray, prediction: np.ndarray, moved: np.ndarray | None = None) -> np.ndarray:
    blended = prediction.astype(np.float32, copy=True)
    source = original.astype(np.float32, copy=False)
    edge = min(20, blended.shape[0] // 3, blended.shape[1] // 3)
    for offset in range(edge):
        original_weight = (edge - offset) / edge
        prediction_weight = offset / edge
        blended[-1 - offset] = prediction_weight * blended[-1 - offset] + original_weight * source[-1 - offset]
        blended[:, offset] = original_weight * blended[:, offset] + prediction_weight * source[:, offset]
        blended[:, -1 - offset] = prediction_weight * blended[:, -1 - offset] + original_weight * source[:, -1 - offset]
    green_mask = np.expand_dims((source[:, :, 1] - source[:, :, 2]) > 60, -1)
    blended = blended * (1 - green_mask) + source * green_mask

    # The installed checkpoint generates a 96 px face. Restrict it to a soft
    # oval around the mouth so the original eyes, cheeks and jawline stay sharp.
    height, width = source.shape[:2]
    alpha = _mouth_alpha_mask(height, width)
    if moved is not None:
        alpha = alpha * cv2.resize(moved, (width, height), interpolation=cv2.INTER_LINEAR)[:, :, None]
    result = blended * alpha + source * (1.0 - alpha)
    return np.clip(result, 0, 255).astype(np.uint8)


def _load_model(checkpoint: Path, device: torch.device):
    started = time.perf_counter()
    try:
        model = torch.jit.load(str(checkpoint), map_location=device)
    except (RuntimeError, ValueError) as error:
        # Only TorchScript, which is what models/wav2lip.pth is. A pickled model would run whatever code the file holds.
        raise ValueError("Unsupported Wav2Lip checkpoint format (TorchScript expected)") from error
    model = model.to(device).eval()
    if device.type == "mps":
        torch.mps.synchronize()
    return model, (time.perf_counter() - started) * 1000


def _render(args: argparse.Namespace, device: torch.device, keep: dict | None = None) -> dict:
    """Mouth `args.audio` onto `args.video`. `keep`, from the serve loop, holds the model and the last
    videos' frames between requests so only the new speech is computed. `args.start_frame` continues a
    reply from where its previous sentence stopped, so sentence clips join without a jump."""
    started = time.perf_counter()
    video_path = Path(args.video).resolve()
    audio_path = Path(args.audio).resolve()
    output_path = Path(args.output).resolve()
    cache_dir = Path(args.cache_dir).resolve()
    checkpoint = Path(args.checkpoint).resolve()
    metadata_path = cache_dir / "metadata.json"
    coords_path = cache_dir / "coords.npy"
    if not _cache_is_valid(metadata_path, coords_path, video_path):
        raise ValueError("Speaking base face cache is missing or stale; run prepare first")

    metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    coords = np.load(coords_path)
    video_key = (str(video_path), json.dumps(_source_identity(video_path), sort_keys=True, default=str))
    if keep is not None and video_key in keep.setdefault("videos", {}):
        frames, fps = keep["videos"][video_key]
    else:
        frames, fps = _read_video(video_path)
        if keep is not None:
            keep["videos"] = {video_key: (frames, fps), **dict(list(keep["videos"].items())[-1:])}  # this and one more
    chunks = _mel_chunks(audio_path, fps, Path(args.wav2lip_root).resolve())
    if keep is not None and "model" in keep:
        model, model_load_ms = keep["model"], 0.0
    else:
        model, model_load_ms = _load_model(checkpoint, device)
        if keep is not None:
            keep["model"] = model
    upscaler = None
    if getattr(args, "super_resolution", None):
        if keep is not None and "upscaler" in keep:
            upscaler = keep["upscaler"]
        else:
            upscaler = FSRCNN(Path(args.super_resolution)).to(device).eval()
            if keep is not None:
                keep["upscaler"] = upscaler
    sharpen = float(getattr(args, "sharpen", SHARPEN_AFTER_SUPER_RESOLUTION if upscaler is not None else SHARPEN))
    keep_still = bool(getattr(args, "keep_still", False))
    start_frame = int(getattr(args, "start_frame", 0) or 0)
    model_device = str(next(model.parameters()).device)

    output_path.parent.mkdir(parents=True, exist_ok=True)
    with tempfile.TemporaryDirectory(prefix="wav2lip_", dir=str(output_path.parent)) as temporary_dir:
        # Frames go straight to one high-quality H.264 encode with the sound. The former OpenCV "mp4v"
        # file re-encoded by ffmpeg lost detail twice, so a talking clip looked softer than the idle loop.
        encoder = subprocess.Popen(
            [
                "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
                "-f", "rawvideo", "-pix_fmt", "bgr24",
                "-s", f"{int(metadata['width'])}x{int(metadata['height'])}", "-r", str(fps), "-i", "-",
                "-i", str(audio_path),
                "-c:v", "libx264", "-preset", "medium", "-crf", "17", "-pix_fmt", "yuv420p",
                "-c:a", "aac", "-b:a", "128k", "-shortest", "-movflags", "+faststart",
                str(output_path),
            ],
            stdin=subprocess.PIPE,
        )

        inference_started = time.perf_counter()
        previous_prediction = None
        previous_moved = None
        batch_size = max(1, args.wav2lip_batch_size)
        with torch.inference_mode():
            for start in range(0, len(chunks), batch_size):
                batch_chunks = chunks[start : start + batch_size]
                image_batch = []
                mel_batch = []
                batch_frames = []
                batch_coords = []
                for offset, mel in enumerate(batch_chunks):
                    frame_index = (start_frame + start + offset) % len(frames)
                    frame = frames[frame_index].copy()
                    y1, y2, x1, x2 = (int(value) for value in coords[frame_index])
                    face = cv2.resize(frame[y1:y2, x1:x2], (IMAGE_SIZE, IMAGE_SIZE))
                    image_batch.append(face)
                    mel_batch.append(mel)
                    batch_frames.append(frame)
                    batch_coords.append((y1, y2, x1, x2))

                images = np.asarray(image_batch)
                masked = images.copy()
                masked[:, IMAGE_SIZE // 2 :] = 0
                images = np.concatenate((masked, images), axis=3) / 255.0
                mels = np.reshape(np.asarray(mel_batch), (len(mel_batch), 80, 16, 1))
                images_tensor = torch.from_numpy(images.transpose(0, 3, 1, 2)).float().to(device)
                mel_tensor = torch.from_numpy(mels.transpose(0, 3, 1, 2)).float().to(device)
                predictions = model(mel_tensor, images_tensor)
                if upscaler is not None:
                    predictions = upscale_bgr(upscaler, predictions)
                predictions = predictions.cpu().numpy().transpose(0, 2, 3, 1) * 255.0

                for prediction, frame, (y1, y2, x1, x2) in zip(
                    predictions, batch_frames, batch_coords
                ):
                    prediction = cv2.resize(
                        prediction.astype(np.uint8),
                        (x2 - x1, y2 - y1),
                        interpolation=cv2.INTER_LANCZOS4,
                    )
                    if previous_prediction is not None:
                        history = cv2.resize(
                            previous_prediction,
                            (x2 - x1, y2 - y1),
                            interpolation=cv2.INTER_LINEAR,
                        )
                        prediction = cv2.addWeighted(
                            prediction,
                            1.0 - MOUTH_TEMPORAL_HISTORY,
                            history,
                            MOUTH_TEMPORAL_HISTORY,
                            0,
                        )
                    previous_prediction = prediction.copy()
                    if sharpen:
                        softened = cv2.GaussianBlur(prediction, (0, 0), 0.8)
                        prediction = cv2.addWeighted(prediction, 1.0 + sharpen, softened, -sharpen, 0)
                    moved = None
                    if keep_still:
                        moved = previous_moved = _moved_mask(frame[y1:y2, x1:x2], prediction, previous_moved)
                    frame[y1:y2, x1:x2] = _blend_face(frame[y1:y2, x1:x2], prediction, moved)
                    encoder.stdin.write(np.ascontiguousarray(frame).tobytes())
        if device.type == "mps":
            torch.mps.synchronize()
        inference_ms = (time.perf_counter() - inference_started) * 1000
        encoder.stdin.close()
        if encoder.wait() != 0:
            raise RuntimeError("ffmpeg could not encode the lip-synced video")

    audio_duration_ms = _audio_duration_ms(audio_path)
    video_duration_ms = len(chunks) / fps * 1000
    peak_memory_mb = resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024)
    mps_driver_mb = None
    if device.type == "mps" and hasattr(torch.mps, "driver_allocated_memory"):
        mps_driver_mb = torch.mps.driver_allocated_memory() / (1024 * 1024)
        peak_memory_mb = max(peak_memory_mb, mps_driver_mb)
    return {
        "device": model_device,
        "frames": len(chunks),
        "start_frame": start_frame,
        "fps": fps,
        "audio_duration_ms": audio_duration_ms,
        "video_duration_ms": video_duration_ms,
        "model_load_ms": model_load_ms,
        "inference_ms": inference_ms,
        "worker_total_ms": (time.perf_counter() - started) * 1000,
        "peak_memory_mb": peak_memory_mb,
        "mps_driver_memory_mb": mps_driver_mb,
        "output": str(output_path),
    }


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser()
    subparsers = parser.add_subparsers(dest="command", required=True)

    prepare = subparsers.add_parser("prepare")
    prepare.add_argument("--video", required=True)
    prepare.add_argument("--cache-dir", required=True)
    prepare.add_argument("--face-det-batch-size", type=int, default=4)
    prepare.add_argument("--pads", nargs=4, type=int, default=[0, 10, 0, 0])

    render = subparsers.add_parser("render")
    render.add_argument("--video", required=True)
    render.add_argument("--audio", required=True)
    render.add_argument("--output", required=True)
    render.add_argument("--cache-dir", required=True)
    render.add_argument("--wav2lip-batch-size", type=int, default=8)
    render.add_argument("--start-frame", type=int, default=0)

    # One JSON request per stdin line, one RESULT line back: the model and frames stay loaded.
    serve = subparsers.add_parser("serve")

    for subparser in (render, serve):
        # FSRCNN x2 (app/avatar/fsrcnn.py) instead of plain interpolation for the 96 px mouth.
        subparser.add_argument("--super-resolution", default=None, help="path to FSRCNN_x2.pb")
        # Keep the photo's own pixels wherever the generated mouth did not change it.
        subparser.add_argument("--keep-still", action="store_true")

    for subparser in (prepare, render, serve):
        subparser.add_argument("--checkpoint", required=True)
        subparser.add_argument("--wav2lip-root", required=True)
    return parser


def main() -> int:
    args = _build_parser().parse_args()
    wav2lip_root = Path(args.wav2lip_root).resolve()
    sys.path.insert(0, str(wav2lip_root))
    device = _select_device()
    if args.command == "serve":
        _serve(args, device)
        return 0
    result = _prepare(args, device) if args.command == "prepare" else _render(args, device)
    print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False))
    return 0


def _serve(args: argparse.Namespace, device: torch.device) -> None:
    """Requests: {"video", "audio", "output", "cache_dir", "start_frame"?}. The face cache is made on
    the first request for a video (about 35 s), then each request only lip-syncs its own audio."""
    keep: dict = {}
    print(RESULT_PREFIX + json.dumps({"ok": True, "ready": True}), flush=True)
    for line in sys.stdin:
        if not line.strip():
            continue
        try:
            job = json.loads(line)
            request = argparse.Namespace(
                video=job["video"], audio=job["audio"], output=job["output"], cache_dir=job["cache_dir"],
                start_frame=int(job.get("start_frame", 0)), wav2lip_batch_size=int(job.get("batch_size", 8)),
                face_det_batch_size=4, pads=[0, 10, 0, 0], checkpoint=args.checkpoint, wav2lip_root=args.wav2lip_root,
                super_resolution=args.super_resolution, keep_still=args.keep_still,
            )
            cache_dir = Path(request.cache_dir).resolve()
            if not _cache_is_valid(cache_dir / "metadata.json", cache_dir / "coords.npy", Path(request.video).resolve()):
                _prepare(request, device)
            result = {"ok": True, **_render(request, device, keep)}
        except Exception as exc:  # reported to the caller; the loop keeps serving
            result = {"ok": False, "error": f"{type(exc).__name__}: {exc}"[:1000]}
        print(RESULT_PREFIX + json.dumps(result, ensure_ascii=False, default=str), flush=True)


if __name__ == "__main__":
    raise SystemExit(main())
