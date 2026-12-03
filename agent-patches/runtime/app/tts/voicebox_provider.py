import asyncio
import contextlib
import json
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any, AsyncIterator, Callable

import numpy as np

from .provider import (
    DeviceVerificationError,
    EmptyOutputAudioError,
    EmptyReferenceTextError,
    InvalidReferenceAudioError,
    MLXOutOfMemoryError,
    MLXUnavailableError,
    ModelLoadError,
    ReferenceAudioNotFoundError,
    ReferenceTooShortError,
    StreamingTTSProvider,
    SynthesisError,
    TTSError,
    TTSProvider,
    VoiceCloningUnavailableError,
)
from .schemas import TTSAudioChunk, TTSResult
from .streaming import IncrementalSlicer


REFERENCE_MIN_DURATION_MS = 3_000.0
REFERENCE_MAX_DURATION_MS = 30_000.0
# Each profile pins the repo to load, the size key Voicebox's backend uses, and
# the repo that backend maps that size to. The last one is a drift guard: if
# Voicebox ever remaps a size to a different model family, loading fails loudly
# instead of quietly cloning with the wrong weights.
MODEL_PROFILES: dict[str, dict[str, str]] = {
    "quality": {
        "model": "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16",
        "size": "1.7B",
        "backend_model": "mlx-community/Qwen3-TTS-12Hz-1.7B-Base-bf16",
    },
    "fast": {
        "model": "mlx-community/Qwen3-TTS-12Hz-0.6B-Base-4bit",
        "size": "0.6B",
        # Voicebox only knows the bf16 build of this size. The 4-bit repo is the
        # same base model quantized, so the guard checks the family, not dtype.
        "backend_model": "mlx-community/Qwen3-TTS-12Hz-0.6B-Base-bf16",
    },
}
DEFAULT_PROFILE = "quality"
DEFAULT_MODEL = MODEL_PROFILES[DEFAULT_PROFILE]["model"]
DEFAULT_OUTPUT_DIR = Path("data/voices/output")
VOICEBOX_COMMIT = "51f49dea198384b4eb6087b72c17057c6eb1c1cd"
CPU_OPERATIONS = [
    "reference WAV decoding and text tokenization",
    "final MLX-to-NumPy transfer and WAV writing",
]
SAMPLING_PARAMS: dict[str, Any] = {
    "temperature": 0.7,
    "top_k": 50,
    "top_p": 0.95,
    "repetition_penalty": 1.5,
}
# mlx-audio turns this into `max(1, int(interval * 12.5))` codec tokens per
# chunk. 0.24 s is 3 tokens (~240 ms of audio): measured on this machine it
# reaches first audio in ~0.7 s while costing ~2% more total generation time,
# whereas 1 token per chunk reaches ~0.34 s but costs ~39% more.
DEFAULT_STREAMING_INTERVAL_S = 0.24
# mlx-audio 0.4.1 capped ICL generation at `max(75, text_tokens * 6)` codec
# tokens to stop a degenerate run from producing minutes of audio when EOS is
# suppressed. 0.4.8 removed that cap in favour of the caller's max_tokens, and a
# 4-bit model does sometimes run away, so the same bound is supplied from here.
# At 12.5 Hz, 6 tokens per text token is ~0.48 s of speech per token: generous
# for slow speech while still bounded.
MAX_TOKENS_PER_TEXT_TOKEN = 6
MIN_GENERATION_TOKENS = 75
_STREAM_DONE = object()


class VoiceboxProvider(TTSProvider, StreamingTTSProvider):
    """Voicebox-compatible Qwen3-TTS provider using its Apple MLX runtime."""

    def __init__(
        self,
        *,
        profile: str = DEFAULT_PROFILE,
        model_name: str | None = None,
        output_dir: Path = DEFAULT_OUTPUT_DIR,
        output_path: Path | None = None,
        language: str = "chinese",
        seed: int = 42,
    ) -> None:
        if profile not in MODEL_PROFILES:
            raise ValueError(
                f"Unknown profile {profile!r}; choose from {sorted(MODEL_PROFILES)}"
            )
        spec = MODEL_PROFILES[profile]
        # Fixed for the provider's lifetime: one instance loads one model once,
        # so quality and fast never swap weights inside a single process.
        self.profile = profile
        self.model_size = spec["size"]
        self._backend_model = spec["backend_model"]
        self.model_name = model_name or spec["model"]
        self.output_dir = Path(output_dir)
        self.output_path = Path(output_path) if output_path else None
        self.language = language
        self.seed = seed
        self.device = "mlx:gpu"
        self.voicebox_commit = VOICEBOX_COMMIT
        self._backend: Any | None = None
        self._model: Any | None = None
        self._model_load_ms: float | None = None
        self._last_peak_memory_mb: float | None = None
        self._load_lock = threading.Lock()
        self._inference_lock = threading.Lock()
        self._executor_lock = threading.Lock()
        self._executor: ThreadPoolExecutor | None = None
        self.last_tensor_devices: dict[str, str] = {}

    def _mlx_executor(self) -> ThreadPoolExecutor:
        """The single thread every MLX call has to run on.

        MLX streams are thread-local: a model loaded on one thread raises
        "There is no Stream(gpu, N) in current thread" when generation runs on
        another. Loading, synthesis and streaming therefore share one worker.
        """
        with self._executor_lock:
            if self._executor is None:
                self._executor = ThreadPoolExecutor(
                    max_workers=1, thread_name_prefix="voicebox-mlx"
                )
            return self._executor

    def close(self) -> None:
        """Wait for in-flight inference to stop, then release the thread.

        Blocking, so call it off the event loop — or after it has closed, which
        is what the CLIs do.
        """
        executor, self._executor = self._executor, None
        if executor is not None:
            executor.shutdown(wait=True)

    @property
    def model_load_ms(self) -> float | None:
        return self._model_load_ms

    @property
    def last_peak_memory_mb(self) -> float | None:
        return self._last_peak_memory_mb

    @property
    def model_sample_rate(self) -> int | None:
        """Output rate of the loaded model, or None before it is loaded."""
        if self._model is None:
            return None
        return int(self._model.sample_rate)

    def validate_reference(self, reference_audio: str | None, reference_text: str | None) -> str:
        """Check the reference up front; returns the voice mode it selects."""
        return self._validate_reference(reference_audio, reference_text)

    async def preload(self) -> float:
        """Load the model up front so latency measurements exclude the load."""
        loop = asyncio.get_running_loop()
        await loop.run_in_executor(self._mlx_executor(), self._ensure_model_loaded)
        return self._model_load_ms or 0.0

    async def synthesize(
        self,
        text: str,
        reference_audio: str | None = None,
        reference_text: str | None = None,
    ) -> TTSResult:
        if not text.strip():
            raise SynthesisError("Synthesis text cannot be blank")
        voice_mode = self._validate_reference(reference_audio, reference_text)
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(
            self._mlx_executor(),
            self._synthesize_sync,
            text.strip(),
            Path(reference_audio) if reference_audio else None,
            reference_text.strip() if reference_text else None,
            voice_mode,
        )

    async def stream_synthesize(
        self,
        text: str,
        reference_audio: str | None = None,
        reference_text: str | None = None,
        *,
        streaming_interval: float | None = None,
    ) -> AsyncIterator[TTSAudioChunk]:
        """Yield audio chunks as the model produces them.

        Inference runs on a worker thread so the event loop stays free; chunks
        cross back over an asyncio queue. Producer failures are re-raised in the
        consumer, and closing this generator stops the producer.
        """
        if not text.strip():
            raise SynthesisError("Synthesis text cannot be blank")
        interval = (
            DEFAULT_STREAMING_INTERVAL_S if streaming_interval is None else streaming_interval
        )
        if interval <= 0:
            raise SynthesisError("streaming_interval must be greater than zero")
        voice_mode = self._validate_reference(reference_audio, reference_text)

        loop = asyncio.get_running_loop()
        queue: asyncio.Queue = asyncio.Queue()
        stop = threading.Event()

        def post(item: Any) -> None:
            try:
                loop.call_soon_threadsafe(queue.put_nowait, item)
            except RuntimeError:
                # The loop is gone, so nothing will consume this stream.
                stop.set()

        self._mlx_executor().submit(
            self._produce_stream,
            text.strip(),
            Path(reference_audio) if reference_audio else None,
            reference_text.strip() if reference_text else None,
            voice_mode,
            interval,
            stop,
            post,
        )
        try:
            while True:
                item = await queue.get()
                if item is _STREAM_DONE:
                    return
                if isinstance(item, BaseException):
                    raise item
                yield item
        finally:
            # Signal only, never join. This runs during aclose(), which may
            # happen inside a cancelled task where awaiting is unsafe, so any
            # blocking wait here would stall the event loop. The producer stops
            # at its next chunk boundary; close() is what waits for it.
            stop.set()

    def _produce_stream(
        self,
        text: str,
        reference_audio: Path | None,
        reference_text: str | None,
        voice_mode: str,
        streaming_interval: float,
        stop: threading.Event,
        post: Callable[[Any], None],
    ) -> None:
        generator = None
        finished = False
        try:
            with self._inference_lock:
                self._ensure_model_loaded()
                if voice_mode == "clone":
                    self._assert_clone_capable()
                import mlx.core as mx

                mx.set_default_device(mx.gpu)
                mx.random.seed(self.seed)
                if hasattr(mx, "reset_peak_memory"):
                    mx.reset_peak_memory()

                kwargs = self._generation_kwargs(
                    text, reference_audio, reference_text, voice_mode
                )
                kwargs.update(stream=True, streaming_interval=streaming_interval)

                slicer = IncrementalSlicer()
                sample_rate: int | None = None
                sequence = 0
                generator = self._model.generate(**kwargs)
                for result in generator:
                    if stop.is_set():
                        finished = True
                        return
                    rate = int(result.sample_rate)
                    if sample_rate is None:
                        sample_rate = rate
                    elif rate != sample_rate:
                        raise SynthesisError(
                            f"Voicebox changed sample rate mid-stream: "
                            f"{sample_rate} then {rate}"
                        )
                    samples = np.asarray(result.audio, dtype=np.float32).reshape(-1)
                    if samples.size and not np.all(np.isfinite(samples)):
                        raise EmptyOutputAudioError(
                            f"Voicebox produced invalid audio in chunk {sequence}"
                        )
                    fresh = slicer.push(samples)
                    if fresh.size == 0:
                        continue
                    post(
                        TTSAudioChunk.from_samples(
                            fresh,
                            rate,
                            sequence,
                            is_final=bool(getattr(result, "is_final_chunk", False)),
                        )
                    )
                    sequence += 1

                if sequence == 0:
                    raise EmptyOutputAudioError("Voicebox generated no audio chunks")
                self.last_tensor_devices["generation"] = str(mx.default_device())
                self._last_peak_memory_mb = mx.get_peak_memory() / (1024 * 1024)
                post(_STREAM_DONE)
                finished = True
        except TTSError as exc:
            post(exc)
            finished = True
        except Exception as exc:
            post(self._map_runtime_error(exc, loading=False))
            finished = True
        finally:
            if generator is not None:
                with contextlib.suppress(Exception):
                    generator.close()
            if not finished:
                # A BaseException got out; the consumer must not wait forever.
                post(_STREAM_DONE)

    def _generation_kwargs(
        self,
        text: str,
        reference_audio: Path | None,
        reference_text: str | None,
        voice_mode: str,
    ) -> dict[str, Any]:
        kwargs: dict[str, Any] = {
            "text": text,
            "lang_code": self.language,
            "verbose": False,
            "max_tokens": self._max_tokens_for(text),
            **SAMPLING_PARAMS,
        }
        if voice_mode == "clone":
            kwargs.update(ref_audio=str(reference_audio), ref_text=reference_text)
        return kwargs

    def _max_tokens_for(self, text: str) -> int:
        """Bound generation so a degenerate run cannot emit minutes of audio."""
        tokenizer = getattr(self._model, "tokenizer", None)
        try:
            text_tokens = len(tokenizer.encode(text))
        except Exception:
            # No usable tokenizer (or a stand-in model): Mandarin runs close to
            # one token per character, which is accurate enough for a safety cap.
            text_tokens = len(text)
        return max(MIN_GENERATION_TOKENS, text_tokens * MAX_TOKENS_PER_TEXT_TOKEN)

    def _assert_clone_capable(self) -> None:
        """Refuse to synthesize if the reference would be silently ignored.

        mlx-audio only reaches its ICL voice-cloning path for a `base` model
        whose speech tokenizer carries an encoder. Every other route drops
        ref_audio/ref_text and returns a default voice, which must be an error
        here rather than an unnoticed substitution.
        """
        model_type = getattr(getattr(self._model, "config", None), "tts_model_type", None)
        if model_type != "base":
            raise VoiceCloningUnavailableError(
                f"Model type {model_type!r} ignores reference audio; "
                "voice cloning needs a 'base' Qwen3-TTS model"
            )
        tokenizer = getattr(self._model, "speech_tokenizer", None)
        if tokenizer is None or not getattr(tokenizer, "has_encoder", False):
            raise VoiceCloningUnavailableError(
                "Speech tokenizer has no encoder, so reference audio cannot be "
                "encoded for voice cloning"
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
                    "ffprobe",
                    "-v",
                    "error",
                    "-show_entries",
                    "stream=codec_name,channels:format=duration",
                    "-of",
                    "json",
                    str(path),
                ],
                check=True,
                capture_output=True,
                text=True,
            )
            metadata = json.loads(probe.stdout)
            duration_ms = float(metadata["format"]["duration"]) * 1000
            stream = metadata["streams"][0]
        except (
            FileNotFoundError,
            subprocess.CalledProcessError,
            KeyError,
            IndexError,
            ValueError,
            json.JSONDecodeError,
        ) as exc:
            raise InvalidReferenceAudioError(
                f"Reference WAV cannot be decoded: {path}"
            ) from exc

        if duration_ms < REFERENCE_MIN_DURATION_MS:
            raise ReferenceTooShortError(
                f"Reference is {duration_ms / 1000:.2f}s; minimum is "
                f"{REFERENCE_MIN_DURATION_MS / 1000:.0f}s"
            )
        if duration_ms > REFERENCE_MAX_DURATION_MS:
            raise InvalidReferenceAudioError(
                f"Reference is {duration_ms / 1000:.2f}s; maximum is "
                f"{REFERENCE_MAX_DURATION_MS / 1000:.0f}s"
            )
        if stream.get("codec_name") != "pcm_s16le" or int(stream.get("channels", 0)) != 1:
            raise InvalidReferenceAudioError("Reference WAV must be mono 16-bit PCM")
        return "clone"

    def _ensure_model_loaded(self) -> None:
        if self._model is not None:
            return
        with self._load_lock:
            if self._model is not None:
                return
            try:
                import mlx.core as mx
                from huggingface_hub import snapshot_download
                from external.voicebox.backend.backends.mlx_backend import (
                    MLXTTSBackend,
                )

                if not mx.metal.is_available():
                    raise MLXUnavailableError("MLX Metal is not available")
                mx.set_default_device(mx.gpu)
                self.last_tensor_devices["default"] = str(mx.default_device())
                if "gpu" not in str(mx.default_device()).lower():
                    raise DeviceVerificationError(
                        f"Expected MLX GPU, got {mx.default_device()}"
                    )

                local_model = snapshot_download(
                    self.model_name, local_files_only=True
                )
                backend = MLXTTSBackend(self.model_size)
                mapped = backend._get_model_path(self.model_size)
                if mapped != self._backend_model:
                    raise ModelLoadError(
                        f"Voicebox maps size {self.model_size} to {mapped}, but profile "
                        f"{self.profile!r} expects {self._backend_model}"
                    )
                # Keep inference strictly local after the one explicit cache check.
                # This preserves Voicebox's loader while preventing metadata calls
                # or accidental weight downloads during synthesis.
                backend._get_model_path = lambda _size: local_model
                started = time.perf_counter()
                backend._load_model_sync(self.model_size)
                self._backend = backend
                self._model = backend.model
                mx.eval(self._model.parameters())
                self._model_load_ms = (time.perf_counter() - started) * 1000
                self.last_tensor_devices["model"] = str(mx.default_device())
                self._restore_leaked_tqdm()
            except (DeviceVerificationError, MLXUnavailableError):
                raise
            except Exception as exc:
                raise self._map_runtime_error(exc, loading=True) from exc

    def _synthesize_sync(
        self,
        text: str,
        reference_audio: Path | None,
        reference_text: str | None,
        voice_mode: str,
    ) -> TTSResult:
        with self._inference_lock:
            self._ensure_model_loaded()
            # Before touching the GPU or any optional import, so a model that
            # would ignore the reference fails as itself rather than as
            # whatever the setup happens to raise first.
            if voice_mode == "clone":
                self._assert_clone_capable()
            try:
                import mlx.core as mx
                import soundfile as sf

                mx.set_default_device(mx.gpu)
                mx.random.seed(self.seed)
                if hasattr(mx, "reset_peak_memory"):
                    mx.reset_peak_memory()

                kwargs = self._generation_kwargs(
                    text, reference_audio, reference_text, voice_mode
                )

                started = time.perf_counter()
                chunks = list(self._model.generate(**kwargs))
                if not chunks:
                    raise EmptyOutputAudioError("Voicebox generated no audio chunks")

                sample_rates = {int(chunk.sample_rate) for chunk in chunks}
                if len(sample_rates) != 1:
                    raise SynthesisError(
                        f"Voicebox returned inconsistent sample rates: {sample_rates}"
                    )
                sample_rate = sample_rates.pop()
                samples = np.concatenate(
                    [np.asarray(chunk.audio, dtype=np.float32).reshape(-1) for chunk in chunks]
                )
                processing_ms = (time.perf_counter() - started) * 1000
                self.last_tensor_devices["generation"] = str(mx.default_device())

                if samples.size == 0 or not np.all(np.isfinite(samples)):
                    raise EmptyOutputAudioError("Voicebox generated invalid or empty audio")

                output_path = self._next_output_path()
                output_path.parent.mkdir(parents=True, exist_ok=True)
                sf.write(output_path, samples, sample_rate, subtype="PCM_16")
                if not output_path.is_file() or output_path.stat().st_size <= 44:
                    raise EmptyOutputAudioError(f"Generated WAV is empty: {output_path}")

                duration_ms = samples.size / sample_rate * 1000
                return TTSResult(
                    audio_path=output_path.resolve(),
                    model=self.model_name,
                    voice_mode=voice_mode,
                    device=self.device,
                    processing_ms=processing_ms,
                    audio_duration_ms=duration_ms,
                    rtf=processing_ms / duration_ms,
                    model_load_ms=self._model_load_ms,
                    peak_memory_mb=mx.get_peak_memory() / (1024 * 1024),
                    cpu_fallback=False,
                    cpu_operations=list(CPU_OPERATIONS),
                )
            except TTSError:
                raise
            except Exception as exc:
                raise self._map_runtime_error(exc, loading=False) from exc

    @staticmethod
    def _restore_leaked_tqdm() -> None:
        """Stop mlx-audio printing a per-token bar despite verbose=False.

        While Voicebox tracks model downloads it swaps in a tqdm subclass that
        force-sets ``disable=False``. mlx-audio's qwen3_tts module is imported
        inside that window, so its module-level ``tqdm`` name keeps pointing at
        the patched class; Voicebox only unpatches modules that already existed
        when the patch went in, so restore this one here.
        """
        try:
            import tqdm as tqdm_module
            from mlx_audio.tts.models.qwen3_tts import qwen3_tts as qwen3_module
        except ImportError:
            return
        if qwen3_module.tqdm is not tqdm_module.tqdm:
            qwen3_module.tqdm = tqdm_module.tqdm

    def _next_output_path(self) -> Path:
        if self.output_path is not None:
            return self.output_path
        stamp = time.strftime("%Y%m%d_%H%M%S")
        nonce = time.time_ns() % 1_000_000_000
        return self.output_dir / f"voicebox_{stamp}_{nonce:09d}.wav"

    @staticmethod
    def _map_runtime_error(exc: Exception, *, loading: bool):
        message = str(exc)
        lowered = message.lower()
        if "out of memory" in lowered or "resource exhausted" in lowered:
            return MLXOutOfMemoryError(f"MLX out of memory: {message}")
        if "metal" in lowered and ("unavailable" in lowered or "no metal" in lowered):
            return MLXUnavailableError(f"MLX Metal unavailable: {message}")
        if loading:
            return ModelLoadError(f"Failed to load Voicebox MLX model: {message}")
        return SynthesisError(f"Voicebox MLX inference failed: {message}")
