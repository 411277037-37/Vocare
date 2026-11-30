import math
import threading
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

import numpy as np
from scipy.signal import resample_poly

from .schemas import RecordedAudio


TARGET_SAMPLE_RATE = 16_000
TARGET_CHANNELS = 1
SAMPLE_WIDTH_BYTES = 2
MIN_DURATION_MS = 300.0
MAX_DURATION_SECONDS = 60.0
SILENCE_RMS_THRESHOLD = 1e-4
DEFAULT_TEMP_DIR = Path("data/audio/tmp")

MICROPHONE_SETTINGS_HELP = (
    "Open System Settings → Privacy & Security → Microphone and allow access "
    "for the app running Python (Terminal, VS Code, or Codex)."
)


class AudioRecordingError(RuntimeError):
    pass


class NoMicrophoneError(AudioRecordingError):
    pass


class MicrophonePermissionError(AudioRecordingError):
    pass


class DeviceBusyError(AudioRecordingError):
    pass


class RecordingFailedError(AudioRecordingError):
    pass


class AudioWriteError(AudioRecordingError):
    pass


class RecordingTooShortError(AudioRecordingError):
    pass


class NoSpeechDetectedError(AudioRecordingError):
    pass


def create_recording_path(directory: Path = DEFAULT_TEMP_DIR) -> Path:
    directory.mkdir(parents=True, exist_ok=True)
    timestamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")
    return directory / f"mic_{timestamp}.wav"


def input_devices() -> tuple[dict[str, Any] | None, list[dict[str, Any]]]:
    import sounddevice as sd

    devices = [dict(device) | {"index": index} for index, device in enumerate(sd.query_devices())]
    inputs = [device for device in devices if device["max_input_channels"] > 0]
    default_index = sd.default.device[0]
    default = next((device for device in inputs if device["index"] == default_index), None)
    return default, inputs


class AudioRecorder:
    def __init__(
        self,
        *,
        device: int | str | None = None,
        output_dir: Path = DEFAULT_TEMP_DIR,
    ) -> None:
        self.device = device
        self.output_dir = Path(output_dir)
        self._stream: Any | None = None
        self._chunks: list[np.ndarray] = []
        self._lock = threading.Lock()
        self._stopped = threading.Event()
        self._native_sample_rate: int | None = None
        self._max_input_frames = 0
        self._input_frames = 0
        self._path: Path | None = None

    @property
    def is_recording(self) -> bool:
        return self._stream is not None and not self._stopped.is_set()

    @property
    def stopped_event(self) -> threading.Event:
        return self._stopped

    def start(self) -> None:
        if self._stream is not None:
            raise RecordingFailedError("A recording is already active")

        import sounddevice as sd

        try:
            device_info = sd.query_devices(self.device, "input")
        except (sd.PortAudioError, ValueError) as exc:
            raise self._map_device_error(exc) from exc
        if int(device_info["max_input_channels"]) < TARGET_CHANNELS:
            raise NoMicrophoneError("No usable microphone input device was found")

        native_rate = int(round(float(device_info["default_samplerate"])))
        if native_rate <= 0:
            raise RecordingFailedError("The microphone reported an invalid sample rate")

        self._chunks = []
        self._stopped.clear()
        self._native_sample_rate = native_rate
        self._max_input_frames = int(native_rate * MAX_DURATION_SECONDS)
        self._input_frames = 0
        self._path = create_recording_path(self.output_dir)

        try:
            self._stream = sd.InputStream(
                device=self.device,
                samplerate=native_rate,
                channels=TARGET_CHANNELS,
                dtype="float32",
                callback=self._audio_callback,
            )
            self._stream.start()
        except sd.PortAudioError as exc:
            self._stream = None
            self._path.unlink(missing_ok=True)
            raise self._map_device_error(exc) from exc
        except Exception as exc:
            self._stream = None
            self._path.unlink(missing_ok=True)
            raise RecordingFailedError(f"Unable to start microphone recording: {exc}") from exc

    def _audio_callback(self, indata, frames, _time_info, status) -> None:
        if status and getattr(status, "input_overflow", False):
            self._stopped.set()
            return
        remaining = self._max_input_frames - self._input_frames
        if remaining <= 0:
            self._stopped.set()
            return
        chunk = np.array(indata[:remaining, :TARGET_CHANNELS], dtype=np.float32, copy=True)
        with self._lock:
            self._chunks.append(chunk)
            self._input_frames += len(chunk)
        if self._input_frames >= self._max_input_frames:
            self._stopped.set()

    def stop(self) -> RecordedAudio:
        if self._stream is None or self._native_sample_rate is None or self._path is None:
            raise RecordingFailedError("No recording is active")
        try:
            self._close_stream()
            with self._lock:
                audio = (
                    np.concatenate(self._chunks, axis=0).reshape(-1)
                    if self._chunks
                    else np.empty(0, dtype=np.float32)
                )
            duration_ms = len(audio) / self._native_sample_rate * 1000
            self._validate_audio(audio, duration_ms)
            converted = self._resample(audio, self._native_sample_rate)
            self._write_wav(self._path, converted)
            return RecordedAudio(
                audio_path=self._path,
                duration_ms=duration_ms,
                sample_rate=TARGET_SAMPLE_RATE,
                channels=TARGET_CHANNELS,
            )
        except Exception:
            self._path.unlink(missing_ok=True)
            raise
        finally:
            self._stream = None
            self._stopped.set()

    def record_until_stopped(self, stop_event: threading.Event | None = None) -> RecordedAudio:
        self.start()
        event = stop_event or self._stopped
        event.wait(MAX_DURATION_SECONDS)
        return self.stop()

    def abort(self) -> None:
        try:
            self._close_stream()
        except Exception:
            pass
        finally:
            if self._path is not None:
                self._path.unlink(missing_ok=True)
            self._stream = None
            self._stopped.set()

    def _close_stream(self) -> None:
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            finally:
                stream.close()

    @staticmethod
    def _validate_audio(audio: np.ndarray, duration_ms: float) -> None:
        if duration_ms < MIN_DURATION_MS:
            raise RecordingTooShortError(
                f"Recording is too short ({duration_ms:.0f} ms); minimum is {MIN_DURATION_MS:.0f} ms"
            )
        if audio.size == 0:
            raise RecordingTooShortError("Recording contains no audio samples")
        rms = float(np.sqrt(np.mean(np.square(audio.astype(np.float64)))))
        if not math.isfinite(rms) or rms < SILENCE_RMS_THRESHOLD:
            raise NoSpeechDetectedError(
                "No speech was detected. Check the microphone and its permission. "
                + MICROPHONE_SETTINGS_HELP
            )

    @staticmethod
    def _resample(audio: np.ndarray, source_rate: int) -> np.ndarray:
        if source_rate == TARGET_SAMPLE_RATE:
            return audio
        divisor = math.gcd(source_rate, TARGET_SAMPLE_RATE)
        return resample_poly(
            audio,
            TARGET_SAMPLE_RATE // divisor,
            source_rate // divisor,
        ).astype(np.float32)

    @staticmethod
    def _write_wav(path: Path, audio: np.ndarray) -> None:
        pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
        try:
            with wave.open(str(path), "wb") as output:
                output.setnchannels(TARGET_CHANNELS)
                output.setsampwidth(SAMPLE_WIDTH_BYTES)
                output.setframerate(TARGET_SAMPLE_RATE)
                output.writeframes(pcm.tobytes())
        except (OSError, wave.Error) as exc:
            raise AudioWriteError(f"Unable to write WAV file: {path}") from exc

    @staticmethod
    def _map_device_error(exc: Exception) -> AudioRecordingError:
        message = str(exc)
        lowered = message.lower()
        if "permission" in lowered or "not authorized" in lowered:
            return MicrophonePermissionError(f"Microphone permission was denied. {MICROPHONE_SETTINGS_HELP}")
        if "unavailable" in lowered or "busy" in lowered or "-9985" in lowered:
            return DeviceBusyError(f"The microphone is busy or unavailable: {message}")
        if "no default" in lowered or "invalid device" in lowered or "-9996" in lowered:
            return NoMicrophoneError(f"No usable microphone was found: {message}")
        return RecordingFailedError(f"Microphone recording failed: {message}. {MICROPHONE_SETTINGS_HELP}")
