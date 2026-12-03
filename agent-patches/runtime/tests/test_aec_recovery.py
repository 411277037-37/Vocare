"""AEC adapter lifecycle contracts without microphone/native bridge access."""

import threading

import numpy as np
import pytest

from app.audio.macos_aec import MacOSAECLiveAudioRecorder, MacOSAECStreamPlayer
from app.audio.stream_player import AudioPlaybackError
from tests.test_macos_aec import FakeVoiceIOClient


def test_stopped_aec_player_rejects_late_audio_without_reopening_playback():
    client = FakeVoiceIOClient()
    player = MacOSAECStreamPlayer(client, 24_000)
    player.write(np.ones(8, dtype=np.float32))
    player.stop()
    with pytest.raises(AudioPlaybackError, match="stopped"):
        player.write(np.ones(8, dtype=np.float32))
    assert len(client.playback_writes) == 1
    assert player.buffered_samples == 0


def test_stopped_aec_player_cannot_start_again():
    player = MacOSAECStreamPlayer(FakeVoiceIOClient(), 24_000)
    player.write(np.ones(8, dtype=np.float32))
    player.stop()
    with pytest.raises(AudioPlaybackError, match="stopped"):
        player.start()


def test_failed_native_abort_still_closes_aec_player_state():
    class Client(FakeVoiceIOClient):
        def abort_playback(self, identifier):
            raise RuntimeError("native abort failed")

    player = MacOSAECStreamPlayer(Client(), 24_000)
    player.write(np.ones(8, dtype=np.float32))
    player.start()
    with pytest.raises(RuntimeError, match="native abort failed"):
        player.stop()
    assert not player.started
    assert player.buffered_samples == 0
    with pytest.raises(AudioPlaybackError, match="stopped"):
        player.write(np.ones(8, dtype=np.float32))


def test_abort_waking_native_drain_waiter_is_not_completed_delivery():
    started, stopped = threading.Event(), threading.Event()

    class Client(FakeVoiceIOClient):
        def wait_playback_drained(self, identifier, timeout):
            started.set()
            assert stopped.wait(1)
            return True  # Native teardown wakes its completion event.

        def abort_playback(self, identifier):
            super().abort_playback(identifier)
            stopped.set()

    player = MacOSAECStreamPlayer(Client(), 24_000)
    player.write(np.ones(8, dtype=np.float32))
    player.start()
    player.mark_source_finished()
    outcomes = []
    waiter = threading.Thread(target=lambda: outcomes.append(player.wait_until_drained()))
    waiter.start()
    try:
        assert started.wait(1)
    finally:
        player.stop()
        waiter.join(timeout=1)
    assert not waiter.is_alive()
    assert outcomes == [False]


def test_recorder_abort_failure_does_not_leak_shared_native_engine():
    class Client(FakeVoiceIOClient):
        def end_capture(self, identifier):
            raise RuntimeError("native capture stop failed")

    client = Client()
    recorder = MacOSAECLiveAudioRecorder(client)
    recorder.start()
    with pytest.raises(RuntimeError, match="native capture stop failed"):
        recorder.close()
    assert client.closed
