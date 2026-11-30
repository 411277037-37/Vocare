"""Play mono float32 audio on the default output device while it is produced."""

import logging
import threading
import time
from collections import deque
from contextlib import suppress
from typing import Any, Callable

import numpy as np


# All playback tuning lives here rather than at the call sites.
DEFAULT_PREBUFFER_MS = 300.0
DEFAULT_BLOCKSIZE = 512  # ~21 ms at 24 kHz
DEFAULT_DRAIN_TIMEOUT_S = 300.0
CHANNELS = 1
DTYPE = "float32"
logger = logging.getLogger(__name__)


class AudioPlaybackError(RuntimeError):
    """Raised for output-device and stream problems, in plain language."""


def open_output_stream(
    *, samplerate: int, blocksize: int, channels: int, dtype: str, callback: Callable
) -> Any:
    """Open a sounddevice OutputStream on the system default output device."""
    try:
        import sounddevice as sd
    except OSError as exc:  # PortAudio missing
        raise AudioPlaybackError(f"Audio playback is unavailable: {exc}") from exc

    try:
        default_output = sd.query_devices(kind="output")
    except Exception as exc:
        raise AudioPlaybackError(
            f"No usable audio output device was found: {exc}"
        ) from exc
    if default_output is None:
        raise AudioPlaybackError("macOS reports no default audio output device")

    try:
        return sd.OutputStream(
            samplerate=samplerate,
            blocksize=blocksize,
            channels=channels,
            dtype=dtype,
            callback=callback,
        )
    except Exception as exc:
        name = (
            default_output.get("name", "unknown")
            if isinstance(default_output, dict)
            else "unknown"
        )
        raise AudioPlaybackError(
            f"Cannot open output device {name!r} at {samplerate} Hz "
            f"{channels}-channel float32: {exc}"
        ) from exc


class AudioStreamPlayer:
    """A queue feeding the audio callback, so producing never blocks playback.

    The callback only copies already-decoded samples out of a buffer — no
    inference, no file I/O. Playback starts once ``prebuffer_ms`` of audio is
    queued (or the source ends first); after that, any block the producer fails
    to keep up with is filled with silence and counted as an underrun.
    """

    def __init__(
        self,
        sample_rate: int,
        *,
        prebuffer_ms: float = DEFAULT_PREBUFFER_MS,
        blocksize: int = DEFAULT_BLOCKSIZE,
        stream_factory: Callable[..., Any] = open_output_stream,
    ) -> None:
        if sample_rate <= 0:
            raise AudioPlaybackError(f"Invalid playback sample rate: {sample_rate}")
        self.sample_rate = int(sample_rate)
        self.prebuffer_ms = float(prebuffer_ms)
        self.blocksize = int(blocksize)
        self._stream_factory = stream_factory
        self._prebuffer_samples = int(self.sample_rate * self.prebuffer_ms / 1000)

        self._lock = threading.Lock()
        self._queue: deque[np.ndarray] = deque()
        self._offset = 0
        self._buffered = 0
        self._played = 0
        self._underruns = 0
        self._underrun_samples = 0
        self._device_underflows = 0
        self._starved = False
        self._playing = False
        self._source_finished = False
        self._drained = threading.Event()
        self._first_output_at: float | None = None
        self._on_first_output: Callable[[float], None] | None = None
        self._drained_at: float | None = None
        self._stream: Any | None = None
        self._closed = False

    @property
    def first_output_at(self) -> float | None:
        """perf_counter reading of the first callback that emitted real audio.

        This is when audio was handed to the device, which is what "the user
        starts hearing it" means minus the output device's own latency —
        noticeable on Bluetooth, negligible on wired or built-in outputs. Blocks
        of silence emitted while the prebuffer fills are not counted.
        """
        with self._lock:
            return self._first_output_at

    @property
    def drained_at(self) -> float | None:
        """perf_counter reading when the last real sample reached the callback."""
        with self._lock:
            return self._drained_at

    @property
    def underrun_count(self) -> int:
        """How many times playback ran dry, counting a run of starved blocks once."""
        with self._lock:
            return self._underruns

    @property
    def underrun_ms(self) -> float:
        """Total silence inserted because audio had not been generated yet."""
        with self._lock:
            return self._underrun_samples / self.sample_rate * 1000

    @property
    def device_underflow_count(self) -> int:
        """Underflows PortAudio reported, which our own gaps normally cause."""
        with self._lock:
            return self._device_underflows

    @property
    def played_samples(self) -> int:
        with self._lock:
            return self._played

    @property
    def buffered_samples(self) -> int:
        with self._lock:
            return self._buffered

    @property
    def started(self) -> bool:
        return self._stream is not None

    def set_first_output_callback(
        self,
        callback: Callable[[float], None] | None,
    ) -> None:
        """Observe the first real output block at callback precision."""
        with self._lock:
            self._on_first_output = callback

    def __enter__(self) -> "AudioStreamPlayer":
        self.start()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        self.stop()

    def start(self) -> None:
        """Open the device before generation so its cost is off the hot path."""
        if self._stream is not None:
            return
        if self._closed:
            raise AudioPlaybackError("This player has already been stopped")
        stream = self._stream_factory(
            samplerate=self.sample_rate,
            blocksize=self.blocksize,
            channels=CHANNELS,
            dtype=DTYPE,
            callback=self._callback,
        )
        try:
            stream.start()
        except Exception as exc:
            with suppress(Exception):
                stream.close()
            raise AudioPlaybackError(f"Cannot start audio playback: {exc}") from exc
        with self._lock:
            closed = self._closed
            if not closed:
                self._stream = stream
        if closed:
            with suppress(Exception):
                stream.abort()
            with suppress(Exception):
                stream.close()
            raise AudioPlaybackError("This player was stopped while opening the device")

    def write(self, samples: np.ndarray) -> int:
        """Queue newly generated samples for playback. Safe from any thread."""
        # The producer may reuse its render buffer while the callback consumes
        # this chunk. Own a snapshot rather than borrowing mutable samples.
        audio = np.array(samples, dtype=np.float32, copy=True).reshape(-1)
        if audio.size == 0:
            return 0
        with self._lock:
            if self._closed:
                raise AudioPlaybackError("Cannot write to a stopped player")
            if self._source_finished:
                raise AudioPlaybackError("Cannot write after the source finished")
            self._queue.append(audio)
            self._buffered += audio.size
            self._drained.clear()
        return audio.size

    def mark_source_finished(self) -> None:
        """Tell the player no more audio is coming, so it can drain and stop."""
        with self._lock:
            self._source_finished = True
            if self._buffered == 0:
                self._drained.set()

    def wait_until_drained(self, timeout: float = DEFAULT_DRAIN_TIMEOUT_S) -> bool:
        """Block until every queued sample has been handed to the device."""
        with self._lock:
            if self._closed:
                return self._drained_at is not None
        if self._stream is None:
            # Nothing was ever played; treat the queue itself as the truth.
            return self.buffered_samples == 0
        if not self._drained.wait(timeout):
            return False
        with self._lock:
            # stop() wakes a blocked drain waiter too, but discarding queued
            # audio is not successful delivery of that audio.
            return not self._closed or self._drained_at is not None

    def stop(self) -> None:
        """Stop playback and release the device. Safe to call more than once."""
        with self._lock:
            stream = self._stream
            self._stream = None
            self._closed = True
            self._queue.clear()
            self._offset = 0
            self._buffered = 0
            self._drained.set()
        if stream is not None:
            # Best-effort teardown: device close failures must not mask the
            # error that triggered the stop.
            with suppress(Exception):
                stream.abort()
            with suppress(Exception):
                stream.close()

    def _callback(self, outdata, frames, time_info, status) -> None:
        observer = None
        stamp = None
        with self._lock:
            if self._closed:
                outdata[:] = 0
                return
            if status is not None and getattr(status, "output_underflow", False):
                self._device_underflows += 1
            if not self._playing:
                if self._buffered >= self._prebuffer_samples or self._source_finished:
                    self._playing = True
                else:
                    outdata[:] = 0
                    return
            written = self._fill(outdata, frames)
            if written and self._first_output_at is None:
                stamp = time.perf_counter()
                self._first_output_at = stamp
                observer = self._on_first_output
            self._played += written
            if written < frames:
                outdata[written:] = 0
                if not self._source_finished:
                    # A run of starved blocks is one gap the listener hears, so
                    # count the gap once and track how long it lasted.
                    if not self._starved:
                        self._underruns += 1
                        self._starved = True
                    self._underrun_samples += frames - written
            else:
                self._starved = False
            if self._source_finished and self._buffered == 0:
                if self._drained_at is None:
                    self._drained_at = time.perf_counter()
                self._drained.set()
        # An observer may read player properties (which also acquire the lock).
        # Complete accounting first; diagnostics must not stall or kill audio.
        if observer is not None:
            try:
                observer(stamp)
            except Exception:
                logger.warning("First-output observer failed", exc_info=True)

    def _fill(self, outdata, frames: int) -> int:
        """Copy up to `frames` buffered samples into the device buffer."""
        written = 0
        while written < frames and self._queue:
            head = self._queue[0]
            take = min(frames - written, head.size - self._offset)
            outdata[written : written + take, 0] = head[self._offset : self._offset + take]
            written += take
            self._offset += take
            self._buffered -= take
            if self._offset >= head.size:
                self._queue.popleft()
                self._offset = 0
        return written
