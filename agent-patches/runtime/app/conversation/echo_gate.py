"""Playback-aware barge-in gate for loudspeaker use.

With headphones, any sustained speech the microphone hears while the assistant
talks is the user. On a laptop speaker it is not: Apple Voice Processing
removes most of the assistant's own voice, but the residue is still speech, and
a neural VAD such as Silero reports it as speech whatever its level.

Commercial voice assistants handle this by knowing when they are talking and
demanding more evidence then. This gate does the same with one measurement:
the microphone level just *before* the detected speech — which, during
playback, is the echo residue plus room noise — against the level *of* the
speech. The assistant's own residue arrives at roughly the level it already had;
a person speaking to the laptop is far louder. The floor is measured per
detection, so it follows the speaker volume without calibration.
"""

from __future__ import annotations

from dataclasses import dataclass

import numpy as np

from app.audio.recorder import TARGET_SAMPLE_RATE


# Calibrated on this Mac (built-in speaker, Apple Voice Processing) from three
# loudspeaker smoke runs, output volume 19–38/100:
#   operator interruptions: 33.8 … 45.7 dB above the floor (n=9)
#   echo / noise candidates: at most 18.2 dB (n≈190; the 18.2 came from long
#   replies at volume 38, 1.8 dB under the previous 20 dB margin)
#   runs: voice_hardware_smoke_20260925_232606_869298, _20260925_235522_185738,
#         _20260926_002429_745678, _20260926_002622_296923
# An earlier 10 dB margin let an 11.8 dB echo cut off a reply. 25 dB leaves
# ~7 dB above the largest echo seen and ~9 dB below the quietest interruption.
# Single operator, single machine: check the `echo_gate` section of each run's
# summary before relying on it elsewhere.
DEFAULT_ECHO_GATE_MARGIN_DB = 25.0
# The floor window ends before the detected start: Silero reports a start some
# frames after speech really begins, so audio right before the callback may
# already contain the speech being judged.
DEFAULT_FLOOR_GAP_MS = 350.0
DEFAULT_FLOOR_WINDOW_MS = 1200.0
# A high percentile tracks the echo level while it is present instead of being
# pulled down by the gaps between the assistant's words.
DEFAULT_FLOOR_PERCENTILE = 80.0
FRAME_SAMPLES = 512
_SILENCE_DB = -120.0


def frame_levels_db(samples: np.ndarray) -> np.ndarray:
    """RMS level of each 32 ms frame, in dBFS."""
    audio = np.asarray(samples, dtype=np.float64).reshape(-1)
    count = audio.size // FRAME_SAMPLES
    if count == 0:
        return np.empty(0, dtype=np.float64)
    frames = audio[: count * FRAME_SAMPLES].reshape(count, FRAME_SAMPLES)
    rms = np.sqrt(np.mean(np.square(frames), axis=1))
    return np.where(rms > 1e-6, 20 * np.log10(np.maximum(rms, 1e-12)), _SILENCE_DB)


def level_db(samples: np.ndarray) -> float:
    audio = np.asarray(samples, dtype=np.float64).reshape(-1)
    if audio.size == 0:
        return _SILENCE_DB
    rms = float(np.sqrt(np.mean(np.square(audio))))
    return 20 * np.log10(rms) if rms > 1e-6 else _SILENCE_DB


@dataclass(frozen=True, slots=True)
class GateDecision:
    passed: bool
    speech_db: float
    floor_db: float
    margin_db: float

    @property
    def excess_db(self) -> float:
        return self.speech_db - self.floor_db


@dataclass(frozen=True, slots=True)
class EchoAwareGate:
    margin_db: float = DEFAULT_ECHO_GATE_MARGIN_DB
    floor_gap_ms: float = DEFAULT_FLOOR_GAP_MS
    floor_window_ms: float = DEFAULT_FLOOR_WINDOW_MS
    floor_percentile: float = DEFAULT_FLOOR_PERCENTILE
    sample_rate: int = TARGET_SAMPLE_RATE

    def __post_init__(self) -> None:
        if self.margin_db < 0:
            raise ValueError("margin_db cannot be negative")
        if self.floor_window_ms <= 0:
            raise ValueError("floor_window_ms must be positive")

    def evaluate(
        self,
        audio: np.ndarray,
        *,
        speech_start_index: int,
        speech_window_ms: float,
    ) -> GateDecision:
        """Judge the most recent `speech_window_ms` against the pre-speech floor.

        `speech_start_index` is where the recorder buffer ended when the VAD
        reported speech; the floor is taken from before that point.
        """
        audio = np.asarray(audio, dtype=np.float32).reshape(-1)
        to_samples = lambda ms: int(self.sample_rate * ms / 1000)  # noqa: E731

        speech = audio[max(0, audio.size - to_samples(speech_window_ms)) :]
        speech_db = level_db(speech)

        floor_end = max(0, min(speech_start_index, audio.size) - to_samples(self.floor_gap_ms))
        floor_start = max(0, floor_end - to_samples(self.floor_window_ms))
        levels = frame_levels_db(audio[floor_start:floor_end])
        # With no usable history the floor is silence, so the gate reduces to
        # "was there speech at all": it never blocks a user it cannot judge.
        floor_db = (
            float(np.percentile(levels, self.floor_percentile))
            if levels.size
            else _SILENCE_DB
        )
        # Plain Python types: numpy scalars serialise to JSON as strings, and
        # the string "False" is truthy when the record is read back.
        return GateDecision(
            passed=bool(speech_db - floor_db >= self.margin_db),
            speech_db=float(speech_db),
            floor_db=float(floor_db),
            margin_db=float(self.margin_db),
        )
