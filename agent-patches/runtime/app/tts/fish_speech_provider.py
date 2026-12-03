import asyncio
import json
import os
import resource
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import numpy as np

from .provider import (
    DeviceVerificationError,
    EmptyOutputAudioError,
    EmptyReferenceTextError,
    InvalidReferenceAudioError,
    ModelLoadError,
    MPSOutOfMemoryError,
    ReferenceAudioNotFoundError,
    ReferenceTooShortError,
    SynthesisError,
    TTSProvider,
    UnsupportedMPSOperationError,
)
from .schemas import TTSResult


REFERENCE_MIN_DURATION_MS = 10_000.0
REFERENCE_MAX_DURATION_MS = 30_000.0
DEFAULT_MODEL = "fishaudio/s1-mini"
DEFAULT_CHECKPOINT = Path("checkpoints/s1-mini")
DEFAULT_OUTPUT_DIR = Path("data/voices/output")
CPU_OPERATIONS = [
    "checkpoint deserialization",
    "audio file decoding and prompt assembly",
    "final tensor transfer for WAV writing",
]

class FishSpeechProvider(TTSProvider):
    def __init__(
        self,
        *,
        checkpoint_path: Path = DEFAULT_CHECKPOINT,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        output_path: Path | None = None,
        device: str = "mps",
    ) -> None:
        self.model_name = DEFAULT_MODEL
        self.checkpoint_path = Path(checkpoint_path)
        self.output_dir = Path(output_dir)
        self.output_path = Path(output_path) if output_path else None
        self.device = device
        self.compile = False
        self._model: Any | None = None
        self._codec: Any | None = None
        self._decode_one_token: Any | None = None
        self._model_load_ms: float | None = None
        self._load_lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._reference_cache: dict[tuple[str, int, str], Any] = {}
        self.last_tensor_devices: dict[str, str] = {}

    async def synthesize(
        self,
        text: str,
        reference_audio: str | None = None,
        reference_text: str | None = None,
    ) -> TTSResult:
        if not text.strip():
            raise SynthesisError("Synthesis text cannot be blank")
        voice_mode = self._validate_reference(reference_audio, reference_text)
        return await asyncio.to_thread(
            self._synthesize_sync,
            text.strip(),
            Path(reference_audio) if reference_audio else None,
            reference_text.strip() if reference_text else None,
            voice_mode,
        )

    def _validate_reference(
        self, reference_audio: str | None, reference_text: str | None
    ) -> str:
        if reference_audio is None and reference_text is None:
            return "standard"
        if not reference_text or not reference_text.strip():
            raise EmptyReferenceTextError("Reference transcript cannot be blank")
        if not reference_audio:
            raise ReferenceAudioNotFoundError("Reference audio is required for clone mode")
        path = Path(reference_audio)
        if not path.is_file():
            raise ReferenceAudioNotFoundError(f"Reference audio not found: {path}")
        if path.suffix.lower() != ".wav":
            raise InvalidReferenceAudioError("Reference audio must be a WAV file")
        try:
            probe = subprocess.run(
                [
                    "ffprobe", "-v", "error", "-show_entries",
                    "stream=codec_name,sample_rate,channels:format=duration",
                    "-of", "json", str(path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            metadata = json.loads(probe.stdout)
            duration_ms = float(metadata["format"]["duration"]) * 1000
            stream = metadata["streams"][0]
        except (FileNotFoundError, subprocess.CalledProcessError, KeyError, IndexError, ValueError, json.JSONDecodeError) as exc:
            raise InvalidReferenceAudioError(f"Reference WAV cannot be decoded: {path}") from exc
        if duration_ms < REFERENCE_MIN_DURATION_MS:
            raise ReferenceTooShortError(
                f"Reference is {duration_ms / 1000:.2f}s; minimum is {REFERENCE_MIN_DURATION_MS / 1000:.0f}s"
            )
        if duration_ms > REFERENCE_MAX_DURATION_MS:
            raise InvalidReferenceAudioError(
                f"Reference is {duration_ms / 1000:.2f}s; maximum is {REFERENCE_MAX_DURATION_MS / 1000:.0f}s"
            )
        if stream.get("codec_name") != "pcm_s16le" or int(stream.get("channels", 0)) != 1:
            raise InvalidReferenceAudioError("Reference WAV must be mono 16-bit PCM")
        return "clone"

    def _ensure_models_loaded(self) -> None:
        if self._model is not None and self._codec is not None:
            return
        with self._load_lock:
            if self._model is not None and self._codec is not None:
                return
            try:
                import torch
                from fish_speech.models.dac.inference import load_model as load_codec_model
                from fish_speech.models.text2semantic.inference import (
                    init_model,
                )

                if self.device != "mps":
                    raise DeviceVerificationError(
                        f"CPU fallback is disabled; requested device was '{self.device}'"
                    )
                if not torch.backends.mps.is_available():
                    raise DeviceVerificationError("PyTorch MPS is not available")
                if os.environ.get("PYTORCH_ENABLE_MPS_FALLBACK") == "1":
                    raise DeviceVerificationError(
                        "PYTORCH_ENABLE_MPS_FALLBACK=1 is not allowed for this benchmark"
                    )
                required = ["config.json", "model.pth", "codec.pth"]
                missing = [name for name in required if not (self.checkpoint_path / name).is_file()]
                if missing:
                    raise ModelLoadError(f"Missing checkpoint files: {', '.join(missing)}")

                started = time.perf_counter()
                precision = torch.bfloat16
                model, decode_one_token = init_model(
                    self.checkpoint_path,
                    torch.device(self.device),
                    precision,
                    compile=False,
                )
                with torch.device(self.device):
                    model.setup_caches(
                        max_batch_size=1,
                        max_seq_len=model.config.max_seq_len,
                        dtype=next(model.parameters()).dtype,
                    )
                codec = load_codec_model(
                    config_name="modded_dac_vq",
                    checkpoint_path=self.checkpoint_path / "codec.pth",
                    device=self.device,
                )
                torch.mps.synchronize()
                self._model_load_ms = (time.perf_counter() - started) * 1000
                self._model = model
                self._codec = codec
                self._decode_one_token = decode_one_token
                self._verify_model_devices()
            except (DeviceVerificationError, ModelLoadError):
                raise
            except Exception as exc:
                raise self._map_runtime_error(exc, loading=True) from exc

    def _verify_model_devices(self) -> None:
        model_device = str(next(self._model.parameters()).device)
        codec_device = str(next(self._codec.parameters()).device)
        self.last_tensor_devices.update(model=model_device, codec=codec_device)
        if not model_device.startswith("mps") or not codec_device.startswith("mps"):
            raise DeviceVerificationError(
                f"Expected model and codec on MPS, got model={model_device}, codec={codec_device}"
            )

    def _reference_tokens(self, path: Path, text: str):
        import torch
        import torchaudio

        key = (str(path.resolve()), path.stat().st_mtime_ns, text)
        if key not in self._reference_cache:
            audio, sample_rate = torchaudio.load(str(path))
            if audio.shape[0] > 1:
                audio = audio.mean(0, keepdim=True)
            audio = torchaudio.functional.resample(
                audio, sample_rate, self._codec.sample_rate
            )
            audios = audio[None].to(self.device)
            audio_lengths = torch.tensor(
                [audios.shape[2]], device=self.device, dtype=torch.long
            )
            with torch.inference_mode():
                tokens = self._codec.encode(audios, audio_lengths)[0][0]
            self.last_tensor_devices["reference_tokens"] = str(tokens.device)
            if not str(tokens.device).startswith("mps"):
                raise DeviceVerificationError(
                    f"Reference tokens unexpectedly on {tokens.device}"
                )
            self._reference_cache = {key: tokens.cpu()}
        return self._reference_cache[key]

    def _synthesize_sync(
        self,
        text: str,
        reference_audio: Path | None,
        reference_text: str | None,
        voice_mode: str,
    ) -> TTSResult:
        with self._inference_lock:
            self._ensure_models_loaded()
            try:
                import soundfile as sf
                import torch
                from fish_speech.models.text2semantic.inference import (
                    GenerateResponse,
                    generate_long,
                )

                prompt_tokens = None
                prompt_text = None
                if reference_audio is not None and reference_text is not None:
                    prompt_tokens = [self._reference_tokens(reference_audio, reference_text)]
                    prompt_text = [reference_text]

                started = time.perf_counter()
                responses = generate_long(
                    model=self._model,
                    device=torch.device(self.device),
                    decode_one_token=self._decode_one_token,
                    text=text,
                    num_samples=1,
                    max_new_tokens=1024,
                    top_p=0.8,
                    repetition_penalty=1.1,
                    temperature=0.8,
                    compile=False,
                    iterative_prompt=True,
                    chunk_length=300,
                    prompt_text=prompt_text,
                    prompt_tokens=prompt_tokens,
                )
                codes = [
                    response.codes
                    for response in responses
                    if isinstance(response, GenerateResponse) and response.action == "sample"
                ]
                if not codes:
                    raise EmptyOutputAudioError("Fish Speech generated no semantic audio tokens")
                merged_codes = torch.cat(codes, dim=1)
                self.last_tensor_devices["generated_codes"] = str(merged_codes.device)
                if not str(merged_codes.device).startswith("mps"):
                    raise DeviceVerificationError(
                        f"Generated codes unexpectedly on {merged_codes.device}"
                    )
                feature_lengths = torch.tensor(
                    [merged_codes.shape[1]], device=self.device, dtype=torch.long
                )
                with torch.inference_mode():
                    audio = self._codec.decode(
                        merged_codes.to(self.device)[None], feature_lengths
                    )[0][0].squeeze()
                self.last_tensor_devices["decoded_audio"] = str(audio.device)
                if not str(audio.device).startswith("mps"):
                    raise DeviceVerificationError(f"Decoded audio unexpectedly on {audio.device}")
                torch.mps.synchronize()
                processing_ms = (time.perf_counter() - started) * 1000

                sample_rate = int(self._codec.sample_rate)
                samples = audio.detach().float().cpu().numpy()
                if samples.size == 0 or not np.any(np.isfinite(samples)):
                    raise EmptyOutputAudioError("Generated WAV would be empty")
                output_path = self._next_output_path()
                output_path.parent.mkdir(parents=True, exist_ok=True)
                sf.write(output_path, samples, sample_rate, subtype="PCM_16")
                if not output_path.is_file() or output_path.stat().st_size <= 44:
                    raise EmptyOutputAudioError(f"Generated WAV is empty: {output_path}")
                duration_ms = len(samples) / sample_rate * 1000
                return TTSResult(
                    audio_path=output_path,
                    model=self.model_name,
                    voice_mode=voice_mode,
                    device="mps",
                    processing_ms=processing_ms,
                    audio_duration_ms=duration_ms,
                    rtf=processing_ms / duration_ms,
                    model_load_ms=self._model_load_ms,
                    peak_memory_mb=resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / (1024 * 1024),
                    cpu_fallback=False,
                    cpu_operations=list(CPU_OPERATIONS),
                )
            except (DeviceVerificationError, EmptyOutputAudioError):
                raise
            except Exception as exc:
                raise self._map_runtime_error(exc, loading=False) from exc

    def _next_output_path(self) -> Path:
        if self.output_path is not None:
            return self.output_path
        stamp = time.strftime("%Y%m%d_%H%M%S")
        return self.output_dir / f"fish_{stamp}_{time.time_ns() % 1_000_000_000:09d}.wav"

    @staticmethod
    def _map_runtime_error(exc: Exception, *, loading: bool):
        message = str(exc)
        lowered = message.lower()
        if "out of memory" in lowered or "mps backend out of memory" in lowered:
            return MPSOutOfMemoryError(f"MPS out of memory: {message}")
        if "not implemented for the mps" in lowered or "mps" in lowered and "not supported" in lowered:
            return UnsupportedMPSOperationError(f"Unsupported MPS operation: {message}")
        if loading:
            return ModelLoadError(f"Failed to load Fish Speech on MPS: {message}")
        return SynthesisError(f"Fish Speech inference failed: {message}")
