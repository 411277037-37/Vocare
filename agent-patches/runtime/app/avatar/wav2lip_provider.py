import asyncio
import hashlib
import json
import os
import time
import uuid
from datetime import datetime
from pathlib import Path

from .provider import (
    AudioNotFoundError,
    BaseVideoNotFoundError,
    EmptyOutputVideoError,
    FaceDetectionError,
    ModelLoadError,
    RenderError,
    UnsupportedMediaError,
    Wav2LipEnvironmentError,
)
from .provider import AvatarProvider
from .schemas import AvatarResult


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_WAV2LIP_ROOT = PROJECT_ROOT / "Wav2Lip"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "data" / "avatar" / "output"
DEFAULT_CACHE_ROOT = PROJECT_ROOT / "data" / "avatar" / "cache" / "wav2lip"
RESULT_PREFIX = "WAV2LIP_RESULT="


class Wav2LipProvider(AvatarProvider):
    MODEL_NAME = "Wav2Lip-256"
    VIDEO_SUFFIXES = {".mp4", ".mov", ".m4v", ".avi"}
    AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".flac"}

    def __init__(
        self,
        *,
        wav2lip_root: Path = DEFAULT_WAV2LIP_ROOT,
        checkpoint_path: Path | None = None,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        cache_root: Path = DEFAULT_CACHE_ROOT,
        face_det_batch_size: int = 4,
        wav2lip_batch_size: int = 8,
    ) -> None:
        self.wav2lip_root = Path(wav2lip_root)
        self.checkpoint_path = (
            Path(checkpoint_path).expanduser().resolve()
            if checkpoint_path
            else self.wav2lip_root / "models" / "wav2lip.pth"
        )
        self.output_dir = Path(output_dir)
        self.cache_root = Path(cache_root)
        self.face_det_batch_size = face_det_batch_size
        self.wav2lip_batch_size = wav2lip_batch_size

    def _validate_inputs(self, base_video: str, audio_path: str) -> tuple[Path, Path]:
        video = Path(base_video).expanduser().resolve()
        audio = Path(audio_path).expanduser().resolve()
        if not video.is_file():
            raise BaseVideoNotFoundError(f"Speaking base video not found: {video}")
        if not audio.is_file():
            raise AudioNotFoundError(f"Driving audio not found: {audio}")
        if video.suffix.lower() not in self.VIDEO_SUFFIXES:
            raise UnsupportedMediaError(f"Unsupported base video format: {video.suffix}")
        if audio.suffix.lower() not in self.AUDIO_SUFFIXES:
            raise UnsupportedMediaError(f"Unsupported audio format: {audio.suffix}")
        return video, audio

    def _validate_environment(self) -> tuple[Path, Path]:
        python = self.wav2lip_root / ".venv" / "bin" / "python"
        checkpoint = self.checkpoint_path
        if not python.is_file():
            raise Wav2LipEnvironmentError(f"Wav2Lip Python environment not found: {python}")
        if not checkpoint.is_file():
            raise Wav2LipEnvironmentError(f"Wav2Lip checkpoint not found: {checkpoint}")
        return python, checkpoint

    @property
    def model_name(self) -> str:
        stem = self.checkpoint_path.stem.lower()
        if "nogan" in stem:
            return "Wav2Lip-SD-NOGAN"
        if "gan" in stem:
            return "Wav2Lip-SD-GAN"
        return self.MODEL_NAME

    def _cache_dir_for(self, video: Path) -> Path:
        stat = video.stat()
        identity = f"{video}:{stat.st_size}:{stat.st_mtime_ns}".encode()
        return self.cache_root / hashlib.sha256(identity).hexdigest()[:16]

    def _next_output_path(self) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return self.output_dir / f"talking_{stamp}_{uuid.uuid4().hex[:8]}.mp4"

    @staticmethod
    def _parse_result(stdout: str) -> dict:
        for line in reversed(stdout.splitlines()):
            if line.startswith(RESULT_PREFIX):
                return json.loads(line[len(RESULT_PREFIX) :])
        raise RenderError("Wav2Lip worker did not return benchmark metadata")

    async def _run_worker(self, *worker_args: str) -> tuple[dict, float]:
        python, checkpoint = self._validate_environment()
        command = [
            str(python),
            "-m",
            "app.avatar.wav2lip_worker",
            *worker_args,
            "--checkpoint",
            str(checkpoint),
            "--wav2lip-root",
            str(self.wav2lip_root),
        ]
        env = os.environ.copy()
        # Unsupported MPS operators must fail visibly instead of silently moving to CPU.
        env["PYTORCH_ENABLE_MPS_FALLBACK"] = "0"
        env["PYTHONPATH"] = os.pathsep.join(
            value for value in (str(PROJECT_ROOT), env.get("PYTHONPATH", "")) if value
        )
        started = time.perf_counter()
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(PROJECT_ROOT),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_bytes, stderr_bytes = await process.communicate()
        elapsed_ms = (time.perf_counter() - started) * 1000
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        if process.returncode != 0:
            message = (stderr or stdout).strip()[-3000:]
            if "Face not detected" in message:
                raise FaceDetectionError(message)
            if "checkpoint" in message.lower() or "torchscript" in message.lower():
                raise ModelLoadError(message)
            raise RenderError(message or f"Wav2Lip worker exited with {process.returncode}")
        return self._parse_result(stdout), elapsed_ms

    async def render_speaking(
        self,
        base_video: str,
        audio_path: str,
        output_path: str | None = None,
    ) -> AvatarResult:
        video, audio = self._validate_inputs(base_video, audio_path)
        cache_dir = self._cache_dir_for(video)
        metadata_path = cache_dir / "metadata.json"
        cache_hit = metadata_path.is_file()

        if cache_hit:
            prepare, preparation_ms = {"cache_hit": True}, 0.0
        else:
            prepare, preparation_ms = await self._run_worker(
                "prepare",
                "--video",
                str(video),
                "--cache-dir",
                str(cache_dir),
                "--face-det-batch-size",
                str(self.face_det_batch_size),
            )

        destination = Path(output_path).expanduser().resolve() if output_path else self._next_output_path()
        destination.parent.mkdir(parents=True, exist_ok=True)
        render, render_wall_ms = await self._run_worker(
            "render",
            "--video",
            str(video),
            "--audio",
            str(audio),
            "--output",
            str(destination),
            "--cache-dir",
            str(cache_dir),
            "--wav2lip-batch-size",
            str(self.wav2lip_batch_size),
        )
        if not destination.is_file() or destination.stat().st_size <= 0:
            raise EmptyOutputVideoError(f"Wav2Lip produced an empty video: {destination}")

        audio_ms = float(render["audio_duration_ms"])
        processing_ms = preparation_ms + render_wall_ms
        return AvatarResult(
            video_path=destination,
            model=self.model_name,
            device=str(render["device"]),
            processing_ms=processing_ms,
            audio_duration_ms=audio_ms,
            video_duration_ms=float(render["video_duration_ms"]),
            fps=float(render["fps"]),
            frames=int(render["frames"]),
            rtf=processing_ms / audio_ms if audio_ms else 0.0,
            cache_hit=cache_hit or bool(prepare.get("cache_hit")),
            preparation_ms=preparation_ms,
            model_load_ms=float(render["model_load_ms"]),
            inference_ms=float(render["inference_ms"]),
            peak_memory_mb=float(render["peak_memory_mb"]),
            cpu_operations=["OpenCV video I/O", "NumPy compositing", "ffmpeg muxing"],
        )
