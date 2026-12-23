import asyncio
from pathlib import Path

import pytest

from app.avatar import AvatarProvider, AvatarResult, Wav2LipProvider
from app.avatar.joyvasa_provider import JoyVASAProvider
from app.avatar.provider import (
    AudioNotFoundError,
    BaseVideoNotFoundError,
    EmptyOutputVideoError,
    UnsupportedMediaError,
)


def test_avatar_result_schema():
    result = AvatarResult(
        Path("talking.mp4"), "Wav2Lip-256", "mps", 500, 1_000, 1_000, 25, 25, 0.5, True
    )
    assert result.device == "mps"
    assert result.cache_hit is True
    assert result.rtf == 0.5


def test_provider_interface():
    assert issubclass(Wav2LipProvider, AvatarProvider)


def test_joyvasa_accepts_portrait_and_audio(tmp_path):
    source = tmp_path / "portrait.jpg"
    audio = tmp_path / "voice.wav"
    source.write_bytes(b"image")
    audio.write_bytes(b"audio")
    provider = JoyVASAProvider(runtime_root=tmp_path)
    assert provider._validate_inputs(str(source), str(audio)) == (source, audio)


def test_joyvasa_rejects_video_source(tmp_path):
    source = tmp_path / "portrait.mp4"
    audio = tmp_path / "voice.wav"
    source.write_bytes(b"video")
    audio.write_bytes(b"audio")
    with pytest.raises(UnsupportedMediaError):
        JoyVASAProvider(runtime_root=tmp_path)._validate_inputs(str(source), str(audio))


def test_joyvasa_output_paths_are_unique(tmp_path):
    provider = JoyVASAProvider(runtime_root=tmp_path, output_dir=tmp_path)
    first, second = provider._next_output_path(), provider._next_output_path()
    assert first != second


def test_joyvasa_result_parser():
    parsed = JoyVASAProvider._parse_result('log\nJOYVASA_RESULT={"device":"Device(gpu, 0)"}\n')
    assert parsed == {"device": "Device(gpu, 0)"}


def test_missing_base_video(tmp_path):
    audio = tmp_path / "voice.wav"
    audio.write_bytes(b"wav")
    with pytest.raises(BaseVideoNotFoundError):
        Wav2LipProvider()._validate_inputs(str(tmp_path / "missing.mp4"), str(audio))


def test_missing_audio(tmp_path):
    video = tmp_path / "base.mp4"
    video.write_bytes(b"mp4")
    with pytest.raises(AudioNotFoundError):
        Wav2LipProvider()._validate_inputs(str(video), str(tmp_path / "missing.wav"))


def test_unsupported_media(tmp_path):
    video = tmp_path / "base.txt"
    audio = tmp_path / "voice.wav"
    video.write_bytes(b"video")
    audio.write_bytes(b"audio")
    with pytest.raises(UnsupportedMediaError):
        Wav2LipProvider()._validate_inputs(str(video), str(audio))


def test_cache_key_changes_with_source(tmp_path):
    video = tmp_path / "base.mp4"
    video.write_bytes(b"one")
    provider = Wav2LipProvider(cache_root=tmp_path / "cache")
    first = provider._cache_dir_for(video)
    video.write_bytes(b"a different video")
    second = provider._cache_dir_for(video)
    assert first != second


def test_output_paths_are_unique(tmp_path):
    provider = Wav2LipProvider(output_dir=tmp_path)
    first, second = provider._next_output_path(), provider._next_output_path()
    assert first != second


def test_model_name_follows_checkpoint(tmp_path):
    gan = Wav2LipProvider(checkpoint_path=tmp_path / "Wav2Lip-SD-GAN.pt")
    no_gan = Wav2LipProvider(checkpoint_path=tmp_path / "Wav2Lip-SD-NOGAN.pt")
    assert gan.model_name == "Wav2Lip-SD-GAN"
    assert no_gan.model_name == "Wav2Lip-SD-NOGAN"


def test_result_parser():
    parsed = Wav2LipProvider._parse_result('status\nWAV2LIP_RESULT={"device":"mps"}\n')
    assert parsed == {"device": "mps"}


def test_empty_output_is_rejected(tmp_path, monkeypatch):
    video = tmp_path / "base.mp4"
    audio = tmp_path / "voice.wav"
    output = tmp_path / "out.mp4"
    video.write_bytes(b"video")
    audio.write_bytes(b"audio")
    provider = Wav2LipProvider(cache_root=tmp_path / "cache")

    async def fake_worker(*args):
        if args[0] == "prepare":
            return {"cache_hit": False}, 10.0
        return {
            "device": "mps",
            "audio_duration_ms": 1_000,
            "video_duration_ms": 1_000,
            "fps": 25,
            "frames": 25,
            "model_load_ms": 1,
            "inference_ms": 2,
            "peak_memory_mb": 3,
        }, 20.0

    monkeypatch.setattr(provider, "_run_worker", fake_worker)
    with pytest.raises(EmptyOutputVideoError):
        asyncio.run(provider.render_speaking(str(video), str(audio), str(output)))
