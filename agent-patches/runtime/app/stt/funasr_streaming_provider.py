"""Stateful FunASR Paraformer streaming provider.

This integration deliberately uses explicit CPU inference on macOS. FunASR's
official streaming example supports CPU/CUDA, but does not currently promise
that Paraformer Streaming is fully supported by PyTorch MPS. No device fallback
is performed here.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, Callable

import numpy as np

from app.audio.recorder import TARGET_SAMPLE_RATE

from .provider import ModelLoadError, StreamingSTTProvider, TranscriptionError
from .schemas import StreamingSTTResult


DEFAULT_FUNASR_MODEL = "funasr/paraformer-zh-streaming"
DEFAULT_FUNASR_REVISION = "apache-2.0-20260804"
DEFAULT_FUNASR_DEVICE = "cpu"
# Small streaming chunks suffer from PyTorch CPU thread overhead on this Mac.
# The counterbalanced 14-clip probe compares 1/2/4 threads; callers can override.
DEFAULT_FUNASR_CPU_THREADS = 1

# Official Paraformer Streaming settings. The middle value represents 600 ms
# and therefore 9,600 waveform samples at 16 kHz.
FUNASR_CHUNK_SIZE = (0, 10, 5)
FUNASR_CHUNK_STRIDE_SAMPLES = FUNASR_CHUNK_SIZE[1] * 960
ENCODER_CHUNK_LOOK_BACK = 4
DECODER_CHUNK_LOOK_BACK = 1


class FunASRStreamingProvider(StreamingSTTProvider):
    """Keep one Paraformer model and decoder cache alive across audio chunks."""

    def __init__(
        self,
        *,
        model: str = DEFAULT_FUNASR_MODEL,
        revision: str = DEFAULT_FUNASR_REVISION,
        device: str = DEFAULT_FUNASR_DEVICE,
        cpu_threads: int = DEFAULT_FUNASR_CPU_THREADS,
        model_instance: Any | None = None,
        model_loader: Callable[[], Any] | None = None,
    ) -> None:
        if device != "cpu":
            raise ModelLoadError(
                "This macOS FunASR integration currently supports explicit CPU only; "
                "MPS has not been validated by the official streaming implementation"
            )
        if type(cpu_threads) is not int or cpu_threads < 1:
            raise ValueError("cpu_threads must be a positive integer")
        self.model = model
        self.revision = revision
        self.requested_device = device
        self.cpu_threads = cpu_threads
        self._model = model_instance
        self._model_loader = model_loader
        self._actual_device: str | None = "cpu" if model_instance is not None else None
        self._model_load_ms: float | None = 0.0 if model_instance is not None else None
        self._cache: dict[str, Any] = {}
        self._pending = np.empty(0, dtype=np.float32)
        self._sequence = 0
        self._needs_final = False
        self._executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix="funasr")
        self._load_lock = asyncio.Lock()
        self._closed = False

    @property
    def is_loaded(self) -> bool:
        return self._model is not None

    @property
    def actual_device(self) -> str | None:
        return self._actual_device

    @property
    def model_load_ms(self) -> float | None:
        return self._model_load_ms

    @property
    def pending_samples(self) -> int:
        return int(self._pending.size)

    async def load(self) -> float:
        if self._closed:
            raise ModelLoadError("FunASR provider is closed")
        if self._model is not None:
            return self._model_load_ms or 0.0
        async with self._load_lock:
            if self._model is not None:
                return self._model_load_ms or 0.0
            loop = asyncio.get_running_loop()
            try:
                await loop.run_in_executor(self._executor, self._load_sync)
            except ModelLoadError:
                raise
            except Exception as exc:
                raise ModelLoadError(
                    f"Failed to load FunASR model '{self.model}' on CPU: {exc}"
                ) from exc
        return self._model_load_ms or 0.0

    def _load_sync(self) -> None:
        started = time.perf_counter()
        if self._model_loader is not None:
            model = self._model_loader()
        else:
            try:
                from funasr import AutoModel
                from huggingface_hub import snapshot_download
            except ImportError as exc:
                raise ModelLoadError(
                    "FunASR is not installed. Activate .venv-funasr and install "
                    "requirements-funasr.txt"
                ) from exc

            try:
                model_path = snapshot_download(
                    repo_id=self.model,
                    revision=self.revision,
                    local_files_only=True,
                )
            except Exception as exc:
                raise ModelLoadError(
                    f"FunASR model is not present in the Hugging Face cache: {self.model} "
                    f"({self.revision}). Download it once with: hf download {self.model} "
                    f"--revision {self.revision}"
                ) from exc
            model = AutoModel(
                model=str(Path(model_path)),
                device=self.requested_device,
                disable_update=True,
                ncpu=self.cpu_threads,
            )

        actual_device = self._detect_device(model)
        if actual_device != self.requested_device:
            raise ModelLoadError(
                f"FunASR requested {self.requested_device}, but model tensors are on "
                f"{actual_device}; refusing silent fallback"
            )
        self._model = model
        self._actual_device = actual_device
        self._model_load_ms = (time.perf_counter() - started) * 1000

    @staticmethod
    def _detect_device(model: Any) -> str:
        try:
            return str(next(model.model.parameters()).device)
        except (AttributeError, StopIteration, TypeError) as exc:
            raise ModelLoadError("Could not verify the FunASR model tensor device") from exc

    async def feed(
        self, samples: np.ndarray, *, is_final: bool = False
    ) -> list[StreamingSTTResult]:
        if self._closed:
            raise TranscriptionError("FunASR provider is closed")
        await self.load()
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if audio.size and not np.all(np.isfinite(audio)):
            raise TranscriptionError("Streaming audio contains NaN or infinite samples")
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(
                self._executor, self._feed_sync, np.ascontiguousarray(audio), is_final
            )
        except TranscriptionError:
            raise
        except Exception as exc:
            raise TranscriptionError(f"FunASR streaming inference failed: {exc}") from exc

    def _feed_sync(
        self, samples: np.ndarray, is_final: bool
    ) -> list[StreamingSTTResult]:
        if samples.size:
            self._pending = (
                np.concatenate((self._pending, samples))
                if self._pending.size
                else samples.copy()
            )

        chunks: list[tuple[np.ndarray, bool]] = []
        while self._pending.size >= FUNASR_CHUNK_STRIDE_SAMPLES:
            final_chunk = is_final and self._pending.size == FUNASR_CHUNK_STRIDE_SAMPLES
            chunks.append((self._pending[:FUNASR_CHUNK_STRIDE_SAMPLES].copy(), final_chunk))
            self._pending = self._pending[FUNASR_CHUNK_STRIDE_SAMPLES:]
        if is_final and self._pending.size:
            chunks.append((self._pending.copy(), True))
            self._pending = np.empty(0, dtype=np.float32)

        results: list[StreamingSTTResult] = []
        for chunk, final_chunk in chunks:
            results.append(self._generate_chunk(chunk, is_final=final_chunk))
        # VAD may report the end immediately after an exact 600 ms boundary.
        # The previous call then sent a non-final full chunk and there is no
        # remainder here. FunASR accepts an empty final chunk to flush/reset its
        # online frontend, so the last word is not left waiting in the cache.
        if is_final and not chunks and self._needs_final:
            results.append(
                self._generate_chunk(np.empty(0, dtype=np.float32), is_final=True)
            )
        return results

    def _generate_chunk(
        self, chunk: np.ndarray, *, is_final: bool
    ) -> StreamingSTTResult:
        started = time.perf_counter()
        try:
            raw = self._model.generate(
                input=chunk,
                cache=self._cache,
                is_final=is_final,
                chunk_size=list(FUNASR_CHUNK_SIZE),
                encoder_chunk_look_back=ENCODER_CHUNK_LOOK_BACK,
                decoder_chunk_look_back=DECODER_CHUNK_LOOK_BACK,
                disable_pbar=True,
            )
        except Exception as exc:
            raise TranscriptionError(f"FunASR chunk inference failed: {exc}") from exc
        processing_ms = (time.perf_counter() - started) * 1000
        text = "".join(
            str(item.get("text", ""))
            for item in (raw or [])
            if isinstance(item, dict)
        )
        result = StreamingSTTResult(
            text=text,
            model=self.model,
            device=self._actual_device or self.requested_device,
            is_final=is_final,
            processing_ms=processing_ms,
            audio_duration_ms=chunk.size / TARGET_SAMPLE_RATE * 1000,
            sequence=self._sequence,
        )
        self._needs_final = not is_final
        self._sequence += 1
        return result

    async def reset(self) -> None:
        if self._closed:
            return
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._executor, self._reset_sync)

    def _reset_sync(self) -> None:
        self._cache = {}
        self._pending = np.empty(0, dtype=np.float32)
        self._sequence = 0
        self._needs_final = False

    async def close(self) -> None:
        if self._closed:
            return
        self._closed = True
        await asyncio.to_thread(self._executor.shutdown, True)

    async def __aenter__(self) -> "FunASRStreamingProvider":
        await self.load()
        return self

    async def __aexit__(self, *_exc: object) -> None:
        await self.close()
