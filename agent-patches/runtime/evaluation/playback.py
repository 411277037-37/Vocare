"""Playback probes that timestamp real callback output and completed teardown."""

from __future__ import annotations

import time
from typing import Any, Callable

from app.audio.stream_player import AudioStreamPlayer


class MeasuredAudioStreamPlayer(AudioStreamPlayer):
    """Production player plus an actual-stop timestamp.

    ``playback_stopped_at`` is set only after the parent has called the output
    stream's abort and close methods and cleared its queue. It deliberately does
    not measure when a stop command was requested.
    """

    def __init__(self, *args: Any, on_stopped: Callable[[float], None] | None = None, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        self.playback_stop_requested_at: float | None = None
        self.playback_stopped_at: float | None = None
        self._on_stopped = on_stopped

    def stop(self) -> None:
        if self.playback_stop_requested_at is None:
            self.playback_stop_requested_at = time.perf_counter()
        super().stop()
        if self.playback_stopped_at is None:
            stopped = time.perf_counter()
            self.playback_stopped_at = stopped
            if self._on_stopped is not None:
                self._on_stopped(stopped)


class MeasuredPlayerProxy:
    """Add completed-stop measurement to AudioStreamPlayer-compatible objects."""

    def __init__(
        self,
        player: Any,
        *,
        on_stopped: Callable[[float], None] | None = None,
    ) -> None:
        self._player = player
        self.playback_stop_requested_at: float | None = None
        self.playback_stopped_at: float | None = None
        self._on_stopped = on_stopped

    def __getattr__(self, name: str) -> Any:
        return getattr(self._player, name)

    def stop(self) -> None:
        if self.playback_stop_requested_at is None:
            self.playback_stop_requested_at = time.perf_counter()
        self._player.stop()
        if self.playback_stopped_at is None:
            stopped = time.perf_counter()
            self.playback_stopped_at = stopped
            if self._on_stopped is not None:
                self._on_stopped(stopped)
