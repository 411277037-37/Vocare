from abc import ABC, abstractmethod
from typing import AsyncIterator

from .schemas import TTSAudioChunk, TTSResult


class TTSError(RuntimeError):
    """Base error for text-to-speech synthesis."""


class ReferenceAudioNotFoundError(TTSError):
    pass


class EmptyReferenceTextError(TTSError):
    pass


class ReferenceTooShortError(TTSError):
    pass


class InvalidReferenceAudioError(TTSError):
    pass


class ModelLoadError(TTSError):
    pass


class MPSOutOfMemoryError(TTSError):
    pass


class UnsupportedMPSOperationError(TTSError):
    pass


class SynthesisError(TTSError):
    pass


class EmptyOutputAudioError(TTSError):
    pass


class DeviceVerificationError(TTSError):
    pass


class MLXUnavailableError(TTSError):
    pass


class MLXOutOfMemoryError(TTSError):
    pass


class VoiceCloningUnavailableError(TTSError):
    """The loaded model would ignore the reference and emit a default voice."""


class StreamInterruptedError(TTSError):
    pass


class TTSProvider(ABC):
    @abstractmethod
    async def synthesize(
        self,
        text: str,
        reference_audio: str | None = None,
        reference_text: str | None = None,
    ) -> TTSResult:
        raise NotImplementedError


class StreamingTTSProvider(ABC):
    """Providers that can emit audio while the rest is still being generated.

    Kept separate from TTSProvider so existing providers stay valid without
    growing a streaming implementation.
    """

    @abstractmethod
    def stream_synthesize(
        self,
        text: str,
        reference_audio: str | None = None,
        reference_text: str | None = None,
        *,
        streaming_interval: float | None = None,
    ) -> AsyncIterator[TTSAudioChunk]:
        raise NotImplementedError
