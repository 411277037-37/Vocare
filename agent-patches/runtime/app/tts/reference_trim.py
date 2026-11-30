"""Cut a shorter reference clip from the head of an existing reference WAV.

Frames are copied verbatim, so the result keeps the mono 16-bit PCM format that
VoiceboxProvider's reference validation requires. No resampling, no VAD.
"""

import wave
from pathlib import Path


def wav_duration_seconds(path: Path) -> float:
    with wave.open(str(path), "rb") as handle:
        return handle.getnframes() / handle.getframerate()


def trim_wav(source: Path, target: Path, seconds: float) -> float:
    """Write the first `seconds` of `source` to `target`.

    A request longer than the source is clamped to whatever exists, so callers
    must use the returned duration rather than the one they asked for.
    """
    if seconds <= 0:
        raise ValueError(f"Requested duration must be positive, got {seconds}")

    with wave.open(str(source), "rb") as reader:
        rate = reader.getframerate()
        wanted = min(int(seconds * rate), reader.getnframes())
        frames = reader.readframes(wanted)
        params = reader.getparams()

    target.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(target), "wb") as writer:
        writer.setnchannels(params.nchannels)
        writer.setsampwidth(params.sampwidth)
        writer.setframerate(rate)
        writer.writeframes(frames)
    return wanted / rate
