from abc import ABC, abstractmethod
from typing import TYPE_CHECKING

from .schemas import STTResult, StreamingSTTResult

if TYPE_CHECKING:
    import numpy as np


class STTError(RuntimeError):
    """Base error for speech transcription."""


class AudioNotFoundError(STTError):
    pass


class EmptyAudioError(STTError):
    pass


class UnsupportedAudioFormatError(STTError):
    pass


class ModelLoadError(STTError):
    pass


class TranscriptionError(STTError):
    pass


class STTProvider(ABC):
    @abstractmethod
    async def transcribe(self, audio_path: str) -> STTResult:
        raise NotImplementedError


class StreamingSTTProvider(ABC):
    """Stateful interface for recognisers that retain context across chunks."""

    @abstractmethod
    async def load(self) -> float:
        """Load the recogniser once and return model load time in milliseconds."""
        raise NotImplementedError

    @abstractmethod
    async def feed(
        self, samples: "np.ndarray", *, is_final: bool = False
    ) -> list[StreamingSTTResult]:
        """Feed new 16 kHz mono float samples without retranscribing old audio."""
        raise NotImplementedError

    @abstractmethod
    async def reset(self) -> None:
        """Clear one utterance's decoder cache while keeping the model loaded."""
        raise NotImplementedError

    @abstractmethod
    async def close(self) -> None:
        """Release provider-owned worker resources."""
        raise NotImplementedError
