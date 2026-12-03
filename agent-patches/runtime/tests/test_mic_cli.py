from pathlib import Path
import asyncio
from unittest.mock import AsyncMock

from app.audio.schemas import RecordedAudio
from app.stt.mic_cli import transcribe_recording
from app.stt.schemas import STTResult


def test_provider_is_called_and_audio_is_cleaned(tmp_path):
    path = tmp_path / "mic.wav"
    path.write_bytes(b"wav")
    recording = RecordedAudio(path, 1_000, 16_000, 1)
    provider = AsyncMock()
    expected = STTResult("你好", "zh", "mock", 1_000, 100, [])
    provider.transcribe.return_value = expected

    result = asyncio.run(transcribe_recording(recording, provider, keep_audio=False))

    provider.transcribe.assert_awaited_once_with(str(path))
    assert result is expected
    assert not path.exists()


def test_keep_audio(tmp_path):
    path = tmp_path / "mic.wav"
    path.write_bytes(b"wav")
    recording = RecordedAudio(path, 1_000, 16_000, 1)
    provider = AsyncMock()
    provider.transcribe.return_value = STTResult("你好", "zh", "mock", 1_000, 100, [])

    asyncio.run(transcribe_recording(recording, provider, keep_audio=True))

    assert path.exists()
