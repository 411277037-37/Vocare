from abc import ABC, abstractmethod

from .schemas import AvatarResult


class AvatarError(RuntimeError):
    """Base error for avatar rendering."""


class BaseVideoNotFoundError(AvatarError):
    pass


class AudioNotFoundError(AvatarError):
    pass


class UnsupportedMediaError(AvatarError):
    pass


class Wav2LipEnvironmentError(AvatarError):
    pass


class FaceDetectionError(AvatarError):
    pass


class ModelLoadError(AvatarError):
    pass


class RenderError(AvatarError):
    pass


class EmptyOutputVideoError(AvatarError):
    pass


class AvatarProvider(ABC):
    @abstractmethod
    async def render_speaking(
        self,
        base_video: str,
        audio_path: str,
        output_path: str | None = None,
    ) -> AvatarResult:
        raise NotImplementedError
