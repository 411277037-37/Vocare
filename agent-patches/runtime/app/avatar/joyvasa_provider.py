import asyncio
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
    ModelLoadError,
    RenderError,
    UnsupportedMediaError,
)
from .provider import AvatarProvider
from .schemas import AvatarResult


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_RUNTIME_ROOT = PROJECT_ROOT / "external" / "fasterliveportrait-mlx"
DEFAULT_OUTPUT_DIR = PROJECT_ROOT / "data" / "avatar" / "output"
RESULT_PREFIX = "JOYVASA_RESULT="


class JoyVASAProvider(AvatarProvider):
    """Audio-driven whole-face animation rendered by the native MLX runtime."""

    MODEL_NAME = "JoyVASA-MLX + LivePortrait-MLX"
    IMAGE_SUFFIXES = {".jpg", ".jpeg", ".png", ".webp"}
    AUDIO_SUFFIXES = {".wav", ".mp3", ".m4a", ".aac", ".flac"}

    def __init__(
        self,
        *,
        runtime_root: Path = DEFAULT_RUNTIME_ROOT,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        mlx_profile: str = "quality",
        cfg_scale: float = 1.2,
    ) -> None:
        self.runtime_root = Path(runtime_root).expanduser().resolve()
        self.output_dir = Path(output_dir).expanduser().resolve()
        self.mlx_profile = mlx_profile
        self.cfg_scale = cfg_scale

    def _validate_inputs(self, source_image: str, audio_path: str) -> tuple[Path, Path]:
        source = Path(source_image).expanduser().resolve()
        audio = Path(audio_path).expanduser().resolve()
        if not source.is_file():
            raise BaseVideoNotFoundError(f"Source portrait not found: {source}")
        if not audio.is_file():
            raise AudioNotFoundError(f"Driving audio not found: {audio}")
        if source.suffix.lower() not in self.IMAGE_SUFFIXES:
            raise UnsupportedMediaError(f"Unsupported source image format: {source.suffix}")
        if audio.suffix.lower() not in self.AUDIO_SUFFIXES:
            raise UnsupportedMediaError(f"Unsupported audio format: {audio.suffix}")
        return source, audio

    def _validate_environment(self) -> Path:
        python = self.runtime_root / ".venv" / "bin" / "python"
        config = self.runtime_root / "configs" / "mlx_infer.yaml"
        if not python.is_file():
            raise ModelLoadError(f"FasterLivePortrait-MLX environment not found: {python}")
        if not config.is_file():
            raise ModelLoadError(f"FasterLivePortrait-MLX config not found: {config}")
        return python

    def _next_output_path(self) -> Path:
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        return self.output_dir / f"joyvasa_talking_{stamp}_{uuid.uuid4().hex[:8]}.mp4"

    @staticmethod
    def _parse_result(stdout: str) -> dict:
        for line in reversed(stdout.splitlines()):
            if line.startswith(RESULT_PREFIX):
                return json.loads(line[len(RESULT_PREFIX) :])
        raise RenderError("JoyVASA worker did not return benchmark metadata")

    async def _run_worker(
        self,
        source: Path,
        audio: Path,
        output: Path,
    ) -> tuple[dict, float]:
        python = self._validate_environment()
        command = [
            str(python),
            "-m",
            "app.avatar.joyvasa_worker",
            "--source-image",
            str(source),
            "--audio",
            str(audio),
            "--output",
            str(output),
            "--runtime-root",
            str(self.runtime_root),
            "--mlx-profile",
            self.mlx_profile,
            "--cfg-scale",
            str(self.cfg_scale),
        ]
        env = os.environ.copy()
        # Reuse the complete local Hub snapshot and never trigger an implicit download.
        env["HF_HUB_OFFLINE"] = "1"
        env["PYTHONPATH"] = os.pathsep.join(
            value for value in (str(PROJECT_ROOT), str(self.runtime_root), env.get("PYTHONPATH", "")) if value
        )
        started = time.perf_counter()
        process = await asyncio.create_subprocess_exec(
            *command,
            cwd=str(self.runtime_root),
            env=env,
            stdout=asyncio.subprocess.PIPE,
            stderr=asyncio.subprocess.PIPE,
        )
        stdout_bytes, stderr_bytes = await process.communicate()
        elapsed_ms = (time.perf_counter() - started) * 1000
        stdout = stdout_bytes.decode("utf-8", errors="replace")
        stderr = stderr_bytes.decode("utf-8", errors="replace")
        if process.returncode != 0:
            message = (stderr or stdout).strip()[-5000:]
            if "weight" in message.lower() or "checkpoint" in message.lower():
                raise ModelLoadError(message)
            raise RenderError(message or f"JoyVASA worker exited with {process.returncode}")
        return self._parse_result(stdout), elapsed_ms

    async def render_speaking(
        self,
        base_video: str,
        audio_path: str,
        output_path: str | None = None,
    ) -> AvatarResult:
        # The shared interface calls this base_video; JoyVASA intentionally expects
        # a still source portrait so audio can drive the entire face and head jointly.
        source, audio = self._validate_inputs(base_video, audio_path)
        destination = Path(output_path).expanduser().resolve() if output_path else self._next_output_path()
        destination.parent.mkdir(parents=True, exist_ok=True)
        render, wall_ms = await self._run_worker(source, audio, destination)
        if not destination.is_file() or destination.stat().st_size <= 0:
            raise EmptyOutputVideoError(f"JoyVASA produced an empty video: {destination}")

        audio_ms = float(render["audio_duration_ms"])
        return AvatarResult(
            video_path=destination,
            model=self.MODEL_NAME,
            device=str(render["device"]),
            processing_ms=wall_ms,
            audio_duration_ms=audio_ms,
            video_duration_ms=float(render["video_duration_ms"]),
            fps=float(render["fps"]),
            frames=int(render["frames"]),
            rtf=wall_ms / audio_ms if audio_ms else 0.0,
            cache_hit=True,
            preparation_ms=float(render["preparation_ms"]),
            model_load_ms=float(render["model_load_ms"]),
            inference_ms=float(render["inference_ms"]),
            peak_memory_mb=float(render["peak_memory_mb"]),
            cpu_operations=list(render.get("cpu_operations", [])),
        )
