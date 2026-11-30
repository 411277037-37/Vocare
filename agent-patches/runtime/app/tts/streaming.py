"""Helpers shared by streaming TTS providers."""

import numpy as np


class IncrementalSlicer:
    """Turn a model's streamed audio into strictly new samples.

    mlx-audio 0.4.1 decodes ICL chunks with
    ``speech_tokenizer.decoder.streaming_step()``, so every yield already holds
    only the newly decoded samples — verified against the installed package.
    That is not a documented guarantee though, and a model that yields the
    audio accumulated so far would otherwise be replayed on every chunk, so
    detect that shape and hand back just the tail that has not been emitted.
    """

    def __init__(self) -> None:
        self._emitted: list[np.ndarray] = []
        self._emitted_samples = 0

    @property
    def emitted_samples(self) -> int:
        return self._emitted_samples

    def push(self, samples: np.ndarray) -> np.ndarray:
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if audio.size == 0:
            return audio

        fresh = audio[self._emitted_samples :] if self._is_cumulative(audio) else audio
        if fresh.size:
            self._emitted.append(fresh)
            self._emitted_samples += fresh.size
        return fresh

    def _is_cumulative(self, audio: np.ndarray) -> bool:
        """Does this yield restate everything emitted so far, plus new audio?

        The first-sample comparison keeps the common incremental case O(1); the
        full comparison only runs when a chunk actually looks like a replay.
        """
        if self._emitted_samples == 0 or audio.size <= self._emitted_samples:
            return False
        if audio[0] != self._emitted[0][0]:
            return False
        return bool(
            np.array_equal(
                audio[: self._emitted_samples], np.concatenate(self._emitted)
            )
        )
