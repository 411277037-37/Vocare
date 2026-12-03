"""Tests for the Python side of the macOS Voice Processing bridge."""

from __future__ import annotations

import struct
import threading
import time

import numpy as np
import pytest

from app.audio.macos_aec import (
    PLAYBACK_SAMPLE_RATE,
    MacOSAECStreamPlayer,
    MacOSAECLiveAudioRecorder,
    MacOSVoiceIOClient,
)
from app.audio import macos_aec
from app.audio.stream_player import AudioPlaybackError


class FakeVoiceIOClient:
    input_sample_rate = 48_000

    def __init__(self):
        self.capture_callback = None
        self.capture_stops = []
        self.playback_writes = []
        self.playback_starts = []
        self.playback_ends = []
        self.playback_aborts = []
        self.closed = False

    def start(self):
        return {"aec": True, "input_sample_rate": self.input_sample_rate}

    def begin_capture(self, callback):
        self.capture_callback = callback
        return 11

    def emit_microphone(self, samples):
        assert self.capture_callback is not None
        self.capture_callback(
            np.asarray(samples, dtype=np.float32),
            self.input_sample_rate,
        )

    def end_capture(self, identifier):
        self.capture_stops.append(identifier)
        self.capture_callback = None

    def begin_playback(self, sample_rate):
        assert sample_rate == PLAYBACK_SAMPLE_RATE
        return 21

    def write_playback(self, identifier, samples):
        audio = np.asarray(samples, dtype=np.float32).copy()
        self.playback_writes.append((identifier, audio))
        return audio.size

    def start_playback(self, identifier):
        self.playback_starts.append(identifier)
        return time.perf_counter()

    def end_playback(self, identifier):
        self.playback_ends.append(identifier)

    def wait_playback_drained(self, identifier, timeout):
        return True

    def abort_playback(self, identifier):
        self.playback_aborts.append(identifier)

    def close(self):
        self.closed = True


def test_aec_recorder_exposes_resampled_live_snapshots() -> None:
    client = FakeVoiceIOClient()
    recorder = MacOSAECLiveAudioRecorder(client, max_duration_seconds=1)

    recorder.start()
    client.emit_microphone(np.full(4_800, 0.25, dtype=np.float32))

    snapshot = recorder.snapshot()
    assert snapshot.size == 1_600
    assert recorder.duration_seconds == pytest.approx(0.1)
    assert np.mean(snapshot) == pytest.approx(0.25, abs=0.01)
    assert recorder.release(800) == pytest.approx(800, abs=2)
    recorder.abort()
    assert client.capture_stops == [11]


def test_aec_recorder_close_releases_the_shared_native_engine() -> None:
    client = FakeVoiceIOClient()
    recorder = MacOSAECLiveAudioRecorder(client)
    recorder.start()

    recorder.close()

    assert client.capture_stops == [11]
    assert client.closed is True


def test_aec_player_uses_the_same_engine_and_clears_buffer_on_stop() -> None:
    client = FakeVoiceIOClient()
    player = MacOSAECStreamPlayer(client, PLAYBACK_SAMPLE_RATE)
    samples = np.full(2_400, 0.1, dtype=np.float32)

    assert player.write(samples) == samples.size
    assert player.buffered_samples == samples.size
    player.start()
    assert player.started is True
    assert player.first_output_at is not None
    player.mark_source_finished()
    assert player.wait_until_drained() is True
    assert player.buffered_samples == 0
    player.stop()

    assert client.playback_starts == [21]
    assert client.playback_ends == [21]
    assert client.playback_aborts == [21]
    assert player.buffered_samples == 0


def test_aec_player_rejects_non_kokoro_sample_rate() -> None:
    with pytest.raises(AudioPlaybackError, match="requires 24000 Hz"):
        MacOSAECStreamPlayer(FakeVoiceIOClient(), 16_000)


def test_aec_drained_event_releases_normal_and_barge_in_waiters(
    monkeypatch,
) -> None:
    client = MacOSVoiceIOClient(timeout_seconds=0.01)
    monkeypatch.setattr(client, "_raise_if_failed", lambda _action: None)
    identifier = 21
    normal_drain = client._register_waiter(
        macos_aec._PLAYBACK_DRAINED, identifier
    )
    barge_in_abort = client._register_waiter(
        macos_aec._PLAYBACK_DRAINED, identifier
    )

    client._dispatch(
        macos_aec._PLAYBACK_DRAINED,
        struct.pack("<Q", identifier),
    )

    assert normal_drain.is_set()
    assert barge_in_abort.is_set()
    client._wait(
        macos_aec._PLAYBACK_DRAINED,
        identifier,
        normal_drain,
        "finish normal drain",
    )
    client._wait(
        macos_aec._PLAYBACK_DRAINED,
        identifier,
        barge_in_abort,
        "finish Barge-in abort",
    )
    assert (macos_aec._PLAYBACK_DRAINED, identifier) not in client._waiters


def test_aec_concurrent_drain_and_abort_waiters_both_release_from_threads(
    monkeypatch,
) -> None:
    """Regression guard: neither waiter may be replaced by the other.

    The earlier implementation stored a single waiter per (event, playback_id),
    so a normal drain and a simultaneous Barge-in abort overwrote each other and
    left one `asyncio.to_thread` worker blocked until its timeout. This exercises
    the two waiters from real threads, the way the voice loop reaches them.
    """
    client = MacOSVoiceIOClient(timeout_seconds=2.0)
    monkeypatch.setattr(client, "_raise_if_failed", lambda _action: None)
    identifier = 42
    released: list[str] = []
    registered = threading.Barrier(3, timeout=5)

    def waiter(name: str) -> None:
        event = client._register_waiter(macos_aec._PLAYBACK_DRAINED, identifier)
        registered.wait()
        client._wait(macos_aec._PLAYBACK_DRAINED, identifier, event, name)
        released.append(name)

    threads = [
        threading.Thread(target=waiter, args=("normal drain",), daemon=True),
        threading.Thread(target=waiter, args=("barge-in abort",), daemon=True),
    ]
    for thread in threads:
        thread.start()
    registered.wait()

    client._dispatch(macos_aec._PLAYBACK_DRAINED, struct.pack("<Q", identifier))
    for thread in threads:
        thread.join(timeout=5)

    assert not any(thread.is_alive() for thread in threads)
    assert sorted(released) == ["barge-in abort", "normal drain"]
    assert (macos_aec._PLAYBACK_DRAINED, identifier) not in client._waiters


def test_aec_waiter_registered_after_the_event_does_not_block(monkeypatch) -> None:
    """A waiter that arrives late must see the already-completed event."""
    client = MacOSVoiceIOClient(timeout_seconds=2.0)
    monkeypatch.setattr(client, "_raise_if_failed", lambda _action: None)
    identifier = 43

    client._dispatch(macos_aec._PLAYBACK_DRAINED, struct.pack("<Q", identifier))
    late = client._register_waiter(macos_aec._PLAYBACK_DRAINED, identifier)

    assert late.is_set()
    client._wait(macos_aec._PLAYBACK_DRAINED, identifier, late, "late drain")
