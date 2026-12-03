"""macOS AVAudioEngine Voice Processing bridge for speaker-safe Barge-in."""

from __future__ import annotations

import json
import os
import platform
import struct
import subprocess
import threading
import time
from pathlib import Path
from typing import BinaryIO, Callable

import numpy as np

from .recorder import (
    MAX_DURATION_SECONDS,
    TARGET_SAMPLE_RATE,
    AudioRecorder,
    RecordingFailedError,
)
from .stream_player import AudioPlaybackError


PROJECT_ROOT = Path(__file__).resolve().parents[2]
DEFAULT_HELPER_SOURCE = PROJECT_ROOT / "native/macos_aec/MacOSVoiceIO.swift"
DEFAULT_HELPER_BINARY = PROJECT_ROOT / "data/cache/macos_aec/macos-voice-io"
PROTOCOL_TIMEOUT_SECONDS = 8.0
PLAYBACK_SAMPLE_RATE = 24_000

_START_CAPTURE = 0x10
_STOP_CAPTURE = 0x11
_BEGIN_PLAYBACK = 0x20
_PLAYBACK_AUDIO = 0x21
_START_PLAYBACK = 0x22
_END_PLAYBACK = 0x23
_ABORT_PLAYBACK = 0x24
_SHUTDOWN = 0x7F

_READY = 0x01
_MICROPHONE_AUDIO = 0x02
_CAPTURE_STARTED = 0x03
_CAPTURE_STOPPED = 0x04
_PLAYBACK_READY = 0x05
_PLAYBACK_STARTED = 0x06
_PLAYBACK_DRAINED = 0x07
_FAILURE = 0x7E


class MacOSAECError(RuntimeError):
    """Apple Voice Processing could not provide safe speaker Barge-in."""


class MacOSAECBuildError(MacOSAECError):
    """The native AVAudioEngine helper could not be compiled."""


class MacOSAECUnavailableError(MacOSAECError):
    """The native helper or configured audio hardware could not enable AEC."""


def build_macos_aec_helper(
    *,
    source: Path = DEFAULT_HELPER_SOURCE,
    binary: Path = DEFAULT_HELPER_BINARY,
    force: bool = False,
) -> Path:
    """Compile the small arm64 Swift helper only when missing or out of date."""

    if platform.system() != "Darwin" or platform.machine() != "arm64":
        raise MacOSAECBuildError("Speaker AEC requires an Apple Silicon Mac")
    source = Path(source)
    binary = Path(binary)
    if not source.is_file():
        raise MacOSAECBuildError(f"AEC helper source is missing: {source}")
    if (
        not force
        and binary.is_file()
        and binary.stat().st_mtime >= source.stat().st_mtime
    ):
        return binary.resolve()

    binary.parent.mkdir(parents=True, exist_ok=True)
    module_cache = binary.parent / "module-cache"
    module_cache.mkdir(parents=True, exist_ok=True)
    environment = os.environ.copy()
    environment["CLANG_MODULE_CACHE_PATH"] = str(module_cache)
    environment["SWIFT_MODULECACHE_PATH"] = str(module_cache)
    command = [
        "xcrun",
        "swiftc",
        "-swift-version",
        "5",
        "-O",
        "-parse-as-library",
        str(source),
        "-o",
        str(binary),
        "-framework",
        "AVFAudio",
        "-framework",
        "Foundation",
    ]
    try:
        completed = subprocess.run(
            command,
            check=False,
            capture_output=True,
            text=True,
            env=environment,
        )
    except OSError as exc:
        raise MacOSAECBuildError(f"Cannot run Apple Swift compiler: {exc}") from exc
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout).strip()
        raise MacOSAECBuildError(
            f"Failed to compile macOS AEC helper: {detail or 'swiftc failed'}"
        )
    if not binary.is_file():
        raise MacOSAECBuildError("swiftc reported success but produced no AEC helper")
    return binary.resolve()


def _read_exact(stream: BinaryIO, size: int) -> bytes | None:
    parts = bytearray()
    while len(parts) < size:
        chunk = stream.read(size - len(parts))
        if not chunk:
            return None
        parts.extend(chunk)
    return bytes(parts)


class MacOSVoiceIOClient:
    """Own one native duplex engine shared by the recorder and player."""

    def __init__(
        self,
        *,
        helper_binary: Path = DEFAULT_HELPER_BINARY,
        helper_source: Path = DEFAULT_HELPER_SOURCE,
        timeout_seconds: float = PROTOCOL_TIMEOUT_SECONDS,
    ) -> None:
        self.helper_binary = Path(helper_binary)
        self.helper_source = Path(helper_source)
        self.timeout_seconds = float(timeout_seconds)
        self._process: subprocess.Popen[bytes] | None = None
        self._reader: threading.Thread | None = None
        self._stderr_reader: threading.Thread | None = None
        self._send_lock = threading.Lock()
        self._state_lock = threading.Lock()
        self._ready = threading.Event()
        self._dead = threading.Event()
        # A playback-drained event can be awaited by the normal drain path and
        # the concurrent Barge-in abort path. Keep every waiter: replacing the
        # first one leaves its asyncio.to_thread worker blocked until timeout.
        self._waiters: dict[tuple[int, int], set[threading.Event]] = {}
        self._completed_events: set[tuple[int, int]] = set()
        self._playback_started_at: dict[int, float] = {}
        self._metadata: dict[str, object] = {}
        self._error: str | None = None
        self._stderr = ""
        self._capture_callback: Callable[[np.ndarray, int], None] | None = None
        self._active_capture_id: int | None = None
        self._active_playback_id: int | None = None
        self._next_capture_id = 0
        self._next_playback_id = 0

    @property
    def metadata(self) -> dict[str, object]:
        return dict(self._metadata)

    @property
    def input_sample_rate(self) -> int:
        rate = int(self._metadata.get("input_sample_rate", 0))
        if rate <= 0:
            raise MacOSAECUnavailableError("AEC helper reported no input sample rate")
        return rate

    @property
    def is_running(self) -> bool:
        return self._process is not None and self._process.poll() is None

    def start(self) -> dict[str, object]:
        if self.is_running:
            return self.metadata
        binary = build_macos_aec_helper(
            source=self.helper_source,
            binary=self.helper_binary,
        )
        try:
            process = subprocess.Popen(
                [str(binary)],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                bufsize=0,
            )
        except OSError as exc:
            raise MacOSAECUnavailableError(
                f"Cannot launch macOS AEC helper: {exc}"
            ) from exc
        self._process = process
        self._ready.clear()
        self._dead.clear()
        self._error = None
        self._stderr = ""
        self._reader = threading.Thread(
            target=self._read_loop,
            name="macos-aec-events",
            daemon=True,
        )
        self._stderr_reader = threading.Thread(
            target=self._read_stderr,
            name="macos-aec-stderr",
            daemon=True,
        )
        self._reader.start()
        self._stderr_reader.start()
        if not self._ready.wait(self.timeout_seconds):
            detail = self._error or self._stderr.strip() or "startup timed out"
            self.close()
            raise MacOSAECUnavailableError(
                "Cannot enable Apple Voice Processing AEC. Check System Settings "
                f"→ Privacy & Security → Microphone. Detail: {detail}"
            )
        self._raise_if_failed("start Apple Voice Processing")
        if self._metadata.get("aec") is not True:
            self.close()
            raise MacOSAECUnavailableError(
                "Native helper started without confirming that AEC is enabled"
            )
        return self.metadata

    def _read_stderr(self) -> None:
        process = self._process
        if process is None or process.stderr is None:
            return
        try:
            self._stderr = process.stderr.read().decode("utf-8", errors="replace")
        except Exception:
            return

    def _read_loop(self) -> None:
        process = self._process
        if process is None or process.stdout is None:
            return
        try:
            while True:
                header = _read_exact(process.stdout, 5)
                if header is None:
                    break
                event, payload_size = struct.unpack("<BI", header)
                payload = _read_exact(process.stdout, payload_size)
                if payload is None:
                    raise EOFError("AEC helper ended in the middle of a frame")
                self._dispatch(event, payload)
        except Exception as exc:
            if self._error is None:
                self._error = f"AEC protocol failed: {exc}"
        finally:
            self._dead.set()
            self._ready.set()
            with self._state_lock:
                waiters = tuple(
                    waiter
                    for group in self._waiters.values()
                    for waiter in group
                )
            for waiter in waiters:
                waiter.set()

    def _dispatch(self, event: int, payload: bytes) -> None:
        if event == _READY:
            try:
                metadata = json.loads(payload.decode("utf-8"))
            except (UnicodeDecodeError, json.JSONDecodeError) as exc:
                self._error = f"AEC helper returned invalid metadata: {exc}"
            else:
                if not isinstance(metadata, dict):
                    self._error = "AEC helper metadata is not an object"
                else:
                    self._metadata = metadata
            self._ready.set()
            return
        if event == _FAILURE:
            self._error = payload.decode("utf-8", errors="replace")
            self._dead.set()
            self._ready.set()
            return
        if event == _MICROPHONE_AUDIO:
            if len(payload) < 12 or (len(payload) - 12) % 4:
                self._error = "AEC helper returned malformed microphone audio"
                self._dead.set()
                return
            capture_id, sample_rate = struct.unpack_from("<QI", payload)
            with self._state_lock:
                callback = (
                    self._capture_callback
                    if capture_id == self._active_capture_id
                    else None
                )
            if callback is not None:
                samples = np.frombuffer(payload, dtype="<f4", offset=12).copy()
                callback(samples, sample_rate)
            return
        if len(payload) < 8:
            self._error = f"AEC helper returned malformed event 0x{event:02x}"
            self._dead.set()
            return
        identifier = struct.unpack_from("<Q", payload)[0]
        if event == _PLAYBACK_STARTED:
            with self._state_lock:
                self._playback_started_at[identifier] = time.perf_counter()
        with self._state_lock:
            waiters = tuple(self._waiters.get((event, identifier), ()))
            if not waiters:
                self._completed_events.add((event, identifier))
        for waiter in waiters:
            waiter.set()

    def _register_waiter(self, event: int, identifier: int) -> threading.Event:
        waiter = threading.Event()
        with self._state_lock:
            key = (event, identifier)
            if key in self._completed_events:
                self._completed_events.remove(key)
                waiter.set()
            else:
                self._waiters.setdefault(key, set()).add(waiter)
        return waiter

    def _wait(
        self,
        event: int,
        identifier: int,
        waiter: threading.Event,
        action: str,
        *,
        timeout: float | None = None,
    ) -> None:
        completed = waiter.wait(self.timeout_seconds if timeout is None else timeout)
        with self._state_lock:
            key = (event, identifier)
            waiters = self._waiters.get(key)
            if waiters is not None:
                waiters.discard(waiter)
                if not waiters:
                    self._waiters.pop(key, None)
        if not completed:
            raise MacOSAECUnavailableError(f"AEC helper timed out while trying to {action}")
        self._raise_if_failed(action)

    def _raise_if_failed(self, action: str) -> None:
        process = self._process
        if self._error:
            raise MacOSAECUnavailableError(f"Cannot {action}: {self._error}")
        if process is None or process.poll() is not None:
            detail = self._stderr.strip()
            raise MacOSAECUnavailableError(
                f"Cannot {action}: AEC helper exited"
                + (f" ({detail})" if detail else "")
            )

    def _send(self, command: int, payload: bytes = b"") -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise MacOSAECUnavailableError("AEC helper is not running")
        frame = struct.pack("<BI", command, len(payload)) + payload
        try:
            with self._send_lock:
                process.stdin.write(frame)
                process.stdin.flush()
        except (BrokenPipeError, OSError) as exc:
            raise MacOSAECUnavailableError(
                f"Lost connection to macOS AEC helper: {exc}"
            ) from exc

    def begin_capture(self, callback: Callable[[np.ndarray, int], None]) -> int:
        self.start()
        with self._state_lock:
            self._next_capture_id += 1
            identifier = self._next_capture_id
            self._active_capture_id = identifier
            self._capture_callback = callback
        waiter = self._register_waiter(_CAPTURE_STARTED, identifier)
        self._send(_START_CAPTURE, struct.pack("<Q", identifier))
        try:
            self._wait(_CAPTURE_STARTED, identifier, waiter, "start microphone capture")
        except BaseException:
            with self._state_lock:
                self._active_capture_id = None
                self._capture_callback = None
            raise
        return identifier

    def end_capture(self, identifier: int) -> None:
        if not self.is_running:
            return
        waiter = self._register_waiter(_CAPTURE_STOPPED, identifier)
        self._send(_STOP_CAPTURE, struct.pack("<Q", identifier))
        try:
            self._wait(_CAPTURE_STOPPED, identifier, waiter, "stop microphone capture")
        finally:
            with self._state_lock:
                if self._active_capture_id == identifier:
                    self._active_capture_id = None
                    self._capture_callback = None

    def begin_playback(self, sample_rate: int) -> int:
        self.start()
        if sample_rate != PLAYBACK_SAMPLE_RATE:
            raise AudioPlaybackError(
                f"Apple AEC playback requires {PLAYBACK_SAMPLE_RATE} Hz, got {sample_rate}"
            )
        with self._state_lock:
            self._next_playback_id += 1
            identifier = self._next_playback_id
            self._active_playback_id = identifier
        waiter = self._register_waiter(_PLAYBACK_READY, identifier)
        self._send(_BEGIN_PLAYBACK, struct.pack("<QI", identifier, sample_rate))
        self._wait(_PLAYBACK_READY, identifier, waiter, "prepare speaker playback")
        return identifier

    def write_playback(self, identifier: int, samples: np.ndarray) -> int:
        audio = np.asarray(samples, dtype="<f4").reshape(-1)
        if audio.size == 0:
            return 0
        self._send(
            _PLAYBACK_AUDIO,
            struct.pack("<Q", identifier) + audio.tobytes(),
        )
        return int(audio.size)

    def start_playback(self, identifier: int) -> float:
        waiter = self._register_waiter(_PLAYBACK_STARTED, identifier)
        self._send(_START_PLAYBACK, struct.pack("<Q", identifier))
        self._wait(_PLAYBACK_STARTED, identifier, waiter, "start speaker playback")
        with self._state_lock:
            return self._playback_started_at[identifier]

    def end_playback(self, identifier: int) -> None:
        self._send(_END_PLAYBACK, struct.pack("<Q", identifier))

    def wait_playback_drained(self, identifier: int, timeout: float) -> bool:
        waiter = self._register_waiter(_PLAYBACK_DRAINED, identifier)
        try:
            self._wait(
                _PLAYBACK_DRAINED,
                identifier,
                waiter,
                "drain speaker playback",
                timeout=timeout,
            )
        except MacOSAECUnavailableError as exc:
            if "timed out" in str(exc):
                return False
            raise
        return True

    def abort_playback(self, identifier: int) -> None:
        if not self.is_running:
            return
        waiter = self._register_waiter(_PLAYBACK_DRAINED, identifier)
        self._send(_ABORT_PLAYBACK, struct.pack("<Q", identifier))
        self._wait(_PLAYBACK_DRAINED, identifier, waiter, "abort speaker playback")
        with self._state_lock:
            if self._active_playback_id == identifier:
                self._active_playback_id = None

    def close(self) -> None:
        process, self._process = self._process, None
        if process is None:
            return
        if process.poll() is None and process.stdin is not None:
            try:
                frame = struct.pack("<BI", _SHUTDOWN, 0)
                with self._send_lock:
                    process.stdin.write(frame)
                    process.stdin.flush()
                    process.stdin.close()
            except (BrokenPipeError, OSError):
                pass
            try:
                process.wait(timeout=3)
            except subprocess.TimeoutExpired:
                process.terminate()
                try:
                    process.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    process.kill()
                    process.wait(timeout=2)
        for thread in (self._reader, self._stderr_reader):
            if thread is not None and thread.is_alive():
                thread.join(timeout=1)
        self._dead.set()


class MacOSAECLiveAudioRecorder:
    """LiveAudioRecorder-compatible input sourced after Apple AEC."""

    def __init__(
        self,
        client: MacOSVoiceIOClient,
        *,
        max_duration_seconds: float = MAX_DURATION_SECONDS,
    ) -> None:
        self.client = client
        self.max_duration_seconds = float(max_duration_seconds)
        self._capture_id: int | None = None
        self._native_sample_rate: int | None = None
        self._max_frames = 0
        self._chunks: list[np.ndarray] = []
        self._frames = 0
        self._lock = threading.Lock()

    @property
    def duration_seconds(self) -> float:
        if not self._native_sample_rate:
            return 0.0
        with self._lock:
            return self._frames / self._native_sample_rate

    @property
    def reached_limit(self) -> bool:
        with self._lock:
            return self._frames >= self._max_frames > 0

    def start(self) -> None:
        if self._capture_id is not None:
            raise RecordingFailedError("An AEC live recording is already active")
        self.client.start()
        self._native_sample_rate = self.client.input_sample_rate
        self._max_frames = int(
            self._native_sample_rate * self.max_duration_seconds
        )
        self._chunks = []
        self._frames = 0
        self._capture_id = self.client.begin_capture(self._append)

    def _append(self, samples: np.ndarray, sample_rate: int) -> None:
        if sample_rate != self._native_sample_rate:
            return
        with self._lock:
            remaining = self._max_frames - self._frames
            if remaining <= 0:
                return
            chunk = np.asarray(samples[:remaining], dtype=np.float32).copy()
            self._chunks.append(chunk)
            self._frames += chunk.size

    def snapshot(self) -> np.ndarray:
        if self._native_sample_rate is None:
            raise RecordingFailedError("AEC live recording has not started")
        with self._lock:
            native = (
                np.concatenate(self._chunks)
                if self._chunks
                else np.empty(0, dtype=np.float32)
            )
        return AudioRecorder._resample(native, self._native_sample_rate)

    def release(self, samples: int) -> int:
        if self._native_sample_rate is None:
            raise RecordingFailedError("AEC live recording has not started")
        if samples <= 0:
            return 0
        before = self.snapshot().size
        native_target = int(samples * self._native_sample_rate / TARGET_SAMPLE_RATE)
        with self._lock:
            remaining = native_target
            while remaining > 0 and self._chunks:
                head = self._chunks[0]
                if head.size <= remaining:
                    remaining -= head.size
                    self._frames -= head.size
                    self._chunks.pop(0)
                else:
                    self._chunks[0] = head[remaining:]
                    self._frames -= remaining
                    remaining = 0
        return before - self.snapshot().size

    def stop(self) -> np.ndarray:
        capture_id, self._capture_id = self._capture_id, None
        if capture_id is not None:
            self.client.end_capture(capture_id)
        return self.snapshot()

    def abort(self) -> None:
        capture_id, self._capture_id = self._capture_id, None
        if capture_id is not None:
            self.client.end_capture(capture_id)

    def close(self) -> None:
        try:
            self.abort()
        finally:
            self.client.close()


class MacOSAECStreamPlayer:
    """AudioStreamPlayer-compatible output routed through the AEC engine."""

    def __init__(
        self,
        client: MacOSVoiceIOClient,
        sample_rate: int,
        *,
        prebuffer_ms: float = 0.0,
    ) -> None:
        del prebuffer_ms
        if sample_rate != PLAYBACK_SAMPLE_RATE:
            raise AudioPlaybackError(
                f"Apple AEC playback requires {PLAYBACK_SAMPLE_RATE} Hz, got {sample_rate}"
            )
        self.client = client
        self.sample_rate = sample_rate
        self._playback_id: int | None = None
        self._started = False
        self._source_finished = False
        self._first_output_at: float | None = None
        self._buffered_samples = 0
        self._closed = False
        self._delivery_drained = False
        self._lock = threading.Lock()

    @property
    def started(self) -> bool:
        return self._started

    @property
    def first_output_at(self) -> float | None:
        return self._first_output_at

    @property
    def underrun_count(self) -> int:
        return 0

    @property
    def underrun_ms(self) -> float:
        return 0.0

    @property
    def buffered_samples(self) -> int:
        return self._buffered_samples

    def write(self, samples: np.ndarray) -> int:
        with self._lock:
            if self._closed:
                raise AudioPlaybackError("Cannot write to a stopped AEC player")
            if self._source_finished:
                raise AudioPlaybackError("Cannot write after the AEC source finished")
            if self._playback_id is None:
                self._playback_id = self.client.begin_playback(self.sample_rate)
            written = self.client.write_playback(self._playback_id, samples)
            self._buffered_samples += written
        return written

    def start(self) -> None:
        with self._lock:
            if self._closed:
                raise AudioPlaybackError("Cannot start a stopped AEC player")
            if self._started:
                return
            if self._playback_id is None:
                raise AudioPlaybackError("Cannot start AEC playback without audio")
            self._first_output_at = self.client.start_playback(self._playback_id)
            self._started = True

    def mark_source_finished(self) -> None:
        with self._lock:
            playback_id = self._playback_id
            if playback_id is None or self._source_finished:
                return
            self._source_finished = True
        self.client.end_playback(playback_id)

    def wait_until_drained(self, timeout: float = 300.0) -> bool:
        with self._lock:
            playback_id = self._playback_id
            if self._closed:
                return self._delivery_drained
            if playback_id is None:
                return True
        drained = self.client.wait_playback_drained(playback_id, timeout)
        with self._lock:
            if self._closed:
                return self._delivery_drained
            if drained:
                self._buffered_samples = 0
                self._delivery_drained = True
        return drained

    def stop(self) -> None:
        with self._lock:
            playback_id, self._playback_id = self._playback_id, None
            self._closed = True
            self._buffered_samples = 0
            self._started = False
        if playback_id is not None:
            self.client.abort_playback(playback_id)
