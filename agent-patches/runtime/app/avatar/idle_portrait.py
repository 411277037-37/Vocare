"""Turn one still portrait into a short looping idle video on this Mac.

FasterLivePortrait-MLX runs in its own environment and moves the face with a gentle idle motion,
about 8 seconds: the small sway of the head and a blink from the clip recorded on 2026-08-11, with
the mouth, cheeks and brows left as they are in the photo (data/avatar/driving/idle_gentle.pkl, made by
scripts/make_gentle_idle_motion.py). The full clip ends in a wide smile, and amplified 1.5 times it
turned faces that are not straight to the camera into a crooked grimace. The photo first gets a soft margin made from its own edge colours
(repeated, then blurred), so the face crop never runs past its edge into sharp stripes. The margin
must hold no face: an enlarged copy of the photo was tried and the detector chose its giant blurred face.
The framing follows where the picture moves, like a video call: a head-and-shoulders square around the
moving face, or the whole photo when it is already a close-up (the model's own face crop is wider than
a close-up selfie and overflowed it). ffmpeg then plays it forwards and backwards
so the loop has no jump, as H.264 a browser can show, and keeps its first frame as a JPEG poster.
It is not driven by speech and does not move the lips to words. Nothing is sent off the computer.
"""

from __future__ import annotations

import json
import os
import select
import shutil
import subprocess
import tempfile
import threading
import time
import uuid
from pathlib import Path

import numpy as np
from PIL import Image, ImageFilter

from .provider import FaceDetectionError, ModelLoadError, RenderError


PROJECT_ROOT = Path(__file__).resolve().parents[2]
RUNTIME_ROOT = PROJECT_ROOT / "external" / "fasterliveportrait-mlx"
IDLE_MOTION = PROJECT_ROOT / "data" / "avatar" / "driving" / "idle_gentle.pkl"
RENDER_TIMEOUT_SECONDS = 900
HEAD_ROOM = 2.2  # the square's side, as a multiple of the moving region's larger side
MOTION_STRENGTH = 1.0
EDGE_ROOM = 0.3  # blurred margin around the photo, as a share of its longer side


def pad_portrait(source: Path, target: Path) -> None:
    """Save `source` with a soft margin of EDGE_ROOM on every side, made only from its edge pixels."""
    with Image.open(source) as opened:
        image = opened.convert("RGB")
    room = int(max(image.size) * EDGE_ROOM)
    edges = np.pad(np.asarray(image), ((room, room), (room, room), (0, 0)), mode="edge")
    canvas = Image.fromarray(edges).filter(ImageFilter.GaussianBlur(max(image.size) * 0.06))
    canvas.paste(image, (room, room))
    canvas.save(target, format="JPEG", quality=92)


def environment_problem() -> str:
    """Why rendering cannot start on this computer, or "" when it can."""
    if not (RUNTIME_ROOT / ".venv" / "bin" / "python").is_file():
        return "FasterLivePortrait-MLX environment is missing"
    if not (RUNTIME_ROOT / "configs" / "mlx_infer.yaml").is_file():
        return "FasterLivePortrait-MLX config is missing"
    if not IDLE_MOTION.is_file():
        return "idle motion file is missing"
    if not shutil.which("ffmpeg"):
        return "ffmpeg is missing"
    return ""


def moving_square(video: Path, photo_box: tuple[int, int, int, int]) -> tuple[int, int, int]:
    """(x, y, side) of a square inside `photo_box` (x, y, width, height) framing what moves in `video`."""
    probe = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                            "-of", "csv=p=0", str(video)], check=True, capture_output=True, text=True, timeout=60)
    width, height = (int(value) for value in probe.stdout.strip().split(",")[:2])
    small = 256 / max(width, height)
    w, h = max(2, round(width * small)), max(2, round(height * small))
    raw = subprocess.run(["ffmpeg", "-v", "error", "-i", str(video), "-vf", f"fps=5,scale={w}:{h}",
                          "-f", "rawvideo", "-pix_fmt", "gray", "-"], check=True, capture_output=True, timeout=120).stdout
    frames = np.frombuffer(raw, dtype=np.uint8).reshape(-1, h, w).astype(np.int16)
    changed = (np.abs(frames - frames[0]) > 14).sum(axis=0) >= 2  # moved in at least two sampled frames
    left, top, box_w, box_h = photo_box
    if changed.sum() < 20:
        side = min(box_w, box_h)
        return left + (box_w - side) // 2, top + (box_h - side) // 2, side
    ys, xs = np.nonzero(changed)
    x0, x1 = np.percentile(xs, [2, 98]) / small
    y0, y1 = np.percentile(ys, [2, 98]) / small
    side = min(int(max(x1 - x0, y1 - y0) * HEAD_ROOM), box_w, box_h)
    if side >= 0.8 * min(box_w, box_h):  # already a close-up: keep the whole photo
        side = min(box_w, box_h)
    x = int(min(max((x0 + x1) / 2 - side / 2, left), left + box_w - side))
    y = int(min(max((y0 + y1) / 2 - side / 2, top), top + box_h - side))
    return x, y, side


def render_idle_loop(source: Path, destination: Path, *, profile: str = "quality") -> dict:
    """Render `source` (a portrait JPEG/PNG) into `destination` (MP4) plus a poster beside it
    (same name, .jpg). Returns timing metadata."""
    problem = environment_problem()
    if problem:
        raise ModelLoadError(problem)
    destination.parent.mkdir(parents=True, exist_ok=True)
    results = RUNTIME_ROOT / "results"
    results.mkdir(exist_ok=True)
    started = time.perf_counter()
    with tempfile.TemporaryDirectory(prefix="vocare-motion-") as work:
        # A unique file name marks this run's output inside the runtime's shared results folder.
        stem = f"vocare-{uuid.uuid4().hex}"
        image = Path(work) / f"{stem}.jpg"
        pad_portrait(source, image)
        with Image.open(source) as opened:
            photo_width, photo_height = opened.size
        room = int(max(photo_width, photo_height) * EDGE_ROOM)
        before = {entry.name for entry in results.iterdir()}
        environment = os.environ.copy()
        environment["HF_HUB_OFFLINE"] = "1"  # use the cached weights; never download during a render
        try:
            process = subprocess.run(
                [str(RUNTIME_ROOT / ".venv" / "bin" / "python"), "run.py", "--src_image", str(image),
                 "--dri_video", str(IDLE_MOTION), "--cfg", "configs/mlx_infer.yaml", "--paste_back",
                 "--mlx-profile", profile, "--driving-multiplier", str(MOTION_STRENGTH)],
                cwd=RUNTIME_ROOT, env=environment, capture_output=True, text=True, timeout=RENDER_TIMEOUT_SECONDS,
            )
            created = [results / name for name in {entry.name for entry in results.iterdir()} - before]
            output = next((found for folder in created for found in folder.glob(f"{image.name}-*-org.mp4")), None)
            if process.returncode != 0:
                raise RenderError((process.stderr or process.stdout).strip()[-2000:] or f"exit {process.returncode}")
            if f"no face in {image}" in process.stdout or output is None:
                raise FaceDetectionError("no face found in the portrait")
            portrait_seconds = time.perf_counter() - started
            x, y, side = moving_square(output, (room, room, photo_width, photo_height))
            partial = destination.with_suffix(".partial.mp4")
            subprocess.run(
                ["ffmpeg", "-v", "error", "-y", "-i", str(output),
                 "-filter_complex", f"[0:v]crop={side}:{side}:{x}:{y},scale=512:512:flags=lanczos,split[a][b];[b]reverse[r];[a][r]concat=n=2:v=1[v]", "-map", "[v]",
                 "-c:v", "libx264", "-pix_fmt", "yuv420p", "-crf", "20", "-preset", "medium",
                 "-movflags", "+faststart", "-an", str(partial)],
                check=True, capture_output=True, timeout=300,
            )
            poster = destination.with_suffix(".partial.jpg")
            subprocess.run(["ffmpeg", "-v", "error", "-y", "-i", str(partial), "-frames:v", "1", "-q:v", "3", str(poster)],
                           check=True, capture_output=True, timeout=60)
            os.replace(poster, destination.with_suffix(".jpg"))
            os.replace(partial, destination)
        finally:
            for folder in [results / name for name in {entry.name for entry in results.iterdir()} - before]:
                shutil.rmtree(folder, ignore_errors=True)
            destination.with_suffix(".partial.mp4").unlink(missing_ok=True)
            destination.with_suffix(".partial.jpg").unlink(missing_ok=True)
    return {"portrait_seconds": round(portrait_seconds, 1), "total_seconds": round(time.perf_counter() - started, 1),
            "profile": profile, "motion": IDLE_MOTION.name, "strength": MOTION_STRENGTH, "frame": [x, y, side]}


WAV2LIP_ROOT = PROJECT_ROOT / "Wav2Lip"
WAV2LIP_CHECKPOINT = WAV2LIP_ROOT / "models" / "gdrive_wav2lip" / "Wav2Lip-SD-GAN.pt"
# Optional: Saafke/FSRCNN_Tensorflow models/FSRCNN_x2.pb (Apache-2.0). Without it the mouth is upscaled
# by interpolation as before.
MOUTH_SUPER_RESOLUTION = WAV2LIP_ROOT / "models" / "FSRCNN_x2.pb"


def lipsync_problem() -> str:
    """Why lip-sync cannot run on this computer, or "" when it can."""
    if not (WAV2LIP_ROOT / ".venv" / "bin" / "python").is_file():
        return "Wav2Lip environment is missing"
    if not WAV2LIP_CHECKPOINT.is_file():
        return "Wav2Lip-SD-GAN checkpoint is missing"
    return ""


class LipsyncWorker:
    """One always-on Wav2Lip process (app.avatar.wav2lip_worker serve): the model and the idle loop's
    frames stay loaded, so a request costs only its own speech. Starting a process per request spent
    about 5 of every 9 seconds on starting Python, loading torch, the model and the video. Requests run
    one at a time; a dead or stuck process is replaced. Closing its stdin (the server exiting) ends it."""

    RESULT_PREFIX = "WAV2LIP_RESULT="

    def __init__(self) -> None:
        self.process: subprocess.Popen | None = None
        self.lock = threading.Lock()

    def _start(self) -> None:
        environment = os.environ.copy()
        environment["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"  # unsupported MPS operators fail visibly
        environment["PYTHONPATH"] = os.pathsep.join(filter(None, (str(PROJECT_ROOT), environment.get("PYTHONPATH", ""))))
        self.process = subprocess.Popen(
            [str(WAV2LIP_ROOT / ".venv" / "bin" / "python"), "-m", "app.avatar.wav2lip_worker", "serve",
             "--checkpoint", str(WAV2LIP_CHECKPOINT), "--wav2lip-root", str(WAV2LIP_ROOT), "--keep-still",
             *(["--super-resolution", str(MOUTH_SUPER_RESOLUTION)] if MOUTH_SUPER_RESOLUTION.is_file() else [])],
            cwd=PROJECT_ROOT, env=environment, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
            stderr=subprocess.DEVNULL, text=True, bufsize=1,
        )
        self._read(timeout=180)

    def _read(self, timeout: float) -> dict:
        deadline = time.monotonic() + timeout
        while True:
            remaining = deadline - time.monotonic()
            if remaining <= 0 or not select.select([self.process.stdout], [], [], remaining)[0]:
                self.close()
                raise RenderError("lip-sync worker did not answer in time")
            line = self.process.stdout.readline()
            if not line:
                self.close()
                raise RenderError("lip-sync worker stopped")
            if line.startswith(self.RESULT_PREFIX):
                return json.loads(line[len(self.RESULT_PREFIX):])

    def render(self, request: dict, timeout: float = 600) -> dict:
        with self.lock:
            if self.process is None or self.process.poll() is not None:
                self._start()
            self.process.stdin.write(json.dumps(request) + "\n")
            self.process.stdin.flush()
            result = self._read(timeout)
        if not result.get("ok"):
            error = str(result.get("error", ""))
            raise FaceDetectionError(error) if "Face not detected" in error else RenderError(error or "lip-sync failed")
        return result

    def close(self) -> None:
        if self.process is not None:
            self.process.kill()
            self.process.wait()
            self.process = None


_LIPSYNC = LipsyncWorker()


def render_lipsync(base_video: Path, audio: Path, destination: Path, *, cache_root: Path, start_frame: int = 0) -> dict:
    """`base_video` (the idle loop) with its mouth following `audio` (a WAV), sound included.

    Wav2Lip-SD-GAN on Apple MPS, the model picked on 2026-08-13: it redraws the mouth only, so the idle
    blinks and head sway stay. The face boxes of the loop are cached under `cache_root` (about 35 s the
    first time). `start_frame` continues from where the previous sentence of a reply stopped. JoyVASA,
    tried first, moved the whole face so little on these photos that the greeting looked still
    (peak change 3.0 against 8.5 here); MuseTalk 1.5 was softer on them and 5-10 times slower.
    """
    problem = lipsync_problem()
    if problem:
        raise ModelLoadError(problem)
    from .wav2lip_provider import Wav2LipProvider

    destination.parent.mkdir(parents=True, exist_ok=True)
    partial = destination.with_suffix(".partial.mp4")
    started = time.perf_counter()
    cache_dir = Wav2LipProvider(cache_root=cache_root)._cache_dir_for(Path(base_video).resolve())
    try:
        result = _LIPSYNC.render({"video": str(Path(base_video).resolve()), "audio": str(Path(audio).resolve()),
                                  "output": str(partial.resolve()), "cache_dir": str(cache_dir), "start_frame": int(start_frame)})
        os.replace(partial, destination)
    finally:
        partial.unlink(missing_ok=True)
    return {"total_seconds": round(time.perf_counter() - started, 1), "frames": int(result.get("frames", 0)),
            "start_frame": int(start_frame)}

