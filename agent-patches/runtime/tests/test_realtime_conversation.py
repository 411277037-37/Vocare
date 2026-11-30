import asyncio
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np

from app.conversation.hybrid_listener import (
    FastPathUtterance,
    HybridMicrophoneListener,
)
from app.conversation.realtime_cli import build_parser
from app.conversation.realtime_pipeline import RealtimeConversationPipeline
from app.llm.groq_provider import DEFAULT_MODEL as DEFAULT_GROQ_MODEL
from app.llm.provider import ConversationHistory, LLMChunk, LLMReply, StreamingLLMProvider
from app.stt.funasr_streaming_provider import DEFAULT_FUNASR_MODEL
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.schemas import HybridSTTResult
from app.stt.vad import SpeechEvent
from app.tts.schemas import TTSResult
from app.tts.schemas import RenderedAudio


class FakeRecognizer:
    streaming_device = "cpu"
    final_device = "Device(gpu, 0)"

    def __init__(self, events=None, verified_text="我今天有一點累", delay=0.02):
        self.events = events if events is not None else []
        self.verified_text = verified_text
        self.delay = delay
        self.partial_text = ""
        self.streaming_processing_ms = 0.0
        self.closed = False

    async def verify(self, audio, *, partial_text, sample_rate=16_000):
        self.events.append("verify-start")
        await asyncio.sleep(self.delay)
        self.events.append("verify-done")
        return HybridSTTResult(
            text=self.verified_text,
            partial_text=partial_text,
            source="mlx_whisper",
            language="zh",
            model="fake-whisper",
            device=self.final_device,
            audio_duration_ms=len(audio) / sample_rate * 1000,
            processing_ms=20.0,
        )

    async def load(self):
        return 1.0

    async def feed(self, samples, *, is_final=False):
        return []

    async def flush(self, samples):
        self.partial_text = "你好"
        self.streaming_processing_ms = 12.0
        return []

    async def reset(self):
        self.partial_text = ""
        self.streaming_processing_ms = 0.0

    async def close(self):
        self.closed = True


class FakeListener:
    def __init__(self, utterance, recognizer):
        self.utterance = utterance
        self.recognizer = recognizer
        self.closed = False
        self.stop_count = 0

    async def listen(self, stop_event, **callbacks):
        return self.utterance

    def stop(self):
        self.stop_count += 1
        self.recognizer.events.append("mic-stop")

    async def close(self):
        self.closed = True


class FakeStreamingLLM(StreamingLLMProvider):
    def __init__(self, events):
        self.events = events
        self.messages = []
        self.closed = False

    def stream_generate(self, messages):
        self.messages.append([dict(item) for item in messages])
        user_text = messages[-1]["content"]
        parts = (
            ("校正後，", "今天辛苦了。")
            if "一點" in user_text
            else ("今天", "辛苦了。")
        )

        async def stream():
            self.events.append("llm-start")
            yield LLMChunk(parts[0], "fake-groq", 0, False, 5.0, 5.0)
            yield LLMChunk(parts[1], "fake-groq", 1, False, 8.0, 5.0)
            yield LLMChunk("", "fake-groq", 2, True, 9.0, 5.0, 10, 6, finish_reason="stop")
            self.events.append("llm-done")

        return stream()

    async def generate(self, messages):
        return LLMReply("unused", "fake", 0.0)

    async def close(self):
        self.closed = True


class FakeTTS:
    model_name = "fake-kokoro"

    def __init__(self, tmp_path):
        self.output_path = None
        self.tmp_path = tmp_path
        self.spoken = []
        self.closed = False

    async def synthesize(self, text, **_kwargs):
        self.spoken.append(text)
        path = Path(self.output_path or self.tmp_path / "out.wav")
        path.parent.mkdir(parents=True, exist_ok=True)
        with wave.open(str(path), "wb") as handle:
            handle.setnchannels(1)
            handle.setsampwidth(2)
            handle.setframerate(24_000)
            handle.writeframes(b"\x01\x00" * 2_400)
        return TTSResult(path, self.model_name, "preset", "gpu", 2, 100, 0.02)

    async def render_audio(self, text, **_kwargs):
        self.spoken.append(text)
        return RenderedAudio(
            samples=np.full(2_400, 0.1, dtype=np.float32),
            sample_rate=24_000,
            processing_ms=2.0,
            peak_memory_mb=100.0,
        )

    def close(self):
        self.closed = True


class FakePlayer:
    def __init__(self, sample_rate, prebuffer_ms=0.0):
        self.first_output_at = None
        self.started = False
        self.underrun_count = 0
        self.underrun_ms = 0.0

    def write(self, samples):
        pass

    def start(self):
        self.started = True
        self.first_output_at = time.perf_counter()

    def mark_source_finished(self):
        pass

    def wait_until_drained(self):
        return True

    def stop(self):
        pass


class FakeMemoryRuntime:
    def __init__(self):
        self.turns = []
        self.shutdown_called = False

    def refresh_context(self):
        return 0

    async def add_turn(self, user_text, assistant_text):
        self.turns.append((user_text, assistant_text))

    async def shutdown(self):
        self.shutdown_called = True


def _utterance(text="我今天有點累"):
    return FastPathUtterance(
        samples=np.ones(16_000, dtype=np.float32),
        sample_rate=16_000,
        speech_end_at=time.perf_counter(),
        fast_text=text,
        fast_commit_ms=42.0,
        funasr_processing_ms=100.0,
    )


def test_fast_path_starts_groq_before_background_whisper_finishes(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer
    )
    events = []
    recognizer = FakeRecognizer(events)
    listener = FakeListener(_utterance(), recognizer)
    llm = FakeStreamingLLM(events)
    tts = FakeTTS(tmp_path)
    pipeline = RealtimeConversationPipeline(
        listener=listener,
        llm=llm,
        tts=tts,
        history=ConversationHistory(system_prompt="sys"),
        output_dir=tmp_path,
        playback_cooldown_ms=0,
    )
    chunks = []
    verification = []

    result = asyncio.run(
        pipeline.run_turn(
            asyncio.Event(),
            on_reply_chunk=lambda chunk: chunks.append(chunk.text),
            on_verification=lambda value, changed, error: verification.append(
                (value.text, changed, error)
            ),
        )
    )

    assert events.index("llm-start") < events.index("verify-done")
    assert events.index("mic-stop") < events.index("llm-start")
    assert chunks == ["今天", "辛苦了。", "校正後，", "今天辛苦了。"]
    assert result.fast_text == "我今天有點累"
    assert result.assistant_text == "校正後，今天辛苦了。"
    assert result.verified_text == "我今天有一點累"
    assert result.verification_changed is True
    assert result.verification_applied is True
    assert result.verification_late is False
    assert verification == [("我今天有一點累", True, None)]
    assert tts.spoken == ["校正後，今天辛苦了。"]
    assert listener.stop_count == 1
    assert llm.messages[0][-1] == {"role": "user", "content": "我今天有點累"}
    assert llm.messages[1][-1] == {"role": "user", "content": "我今天有一點累"}
    assert pipeline.history.turns[-2:] == [
        {"role": "user", "content": "我今天有一點累"},
        {"role": "assistant", "content": "校正後，今天辛苦了。"},
    ]


def test_late_whisper_correction_is_recorded_without_interrupting_speech(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer
    )
    events = []
    recognizer = FakeRecognizer(events, delay=0.02)
    llm = FakeStreamingLLM(events)
    tts = FakeTTS(tmp_path)
    pipeline = RealtimeConversationPipeline(
        listener=FakeListener(_utterance(), recognizer),
        llm=llm,
        tts=tts,
        history=ConversationHistory(system_prompt="sys"),
        output_dir=tmp_path,
        verification_grace_ms=1,
        playback_cooldown_ms=0,
    )
    late = []

    result = asyncio.run(
        pipeline.run_turn(
            asyncio.Event(),
            on_late_verification=lambda value, changed, error: late.append(
                (value.text, changed, error)
            ),
        )
    )

    assert result.assistant_text == "今天辛苦了。"
    assert result.verified_text == "我今天有一點累"
    assert result.verification_changed is True
    assert result.verification_applied is False
    assert result.verification_late is True
    assert late == [("我今天有一點累", True, None)]
    assert tts.spoken == ["今天辛苦了。"]
    assert len(llm.messages) == 1


def test_blank_funasr_commit_waits_for_whisper_instead_of_calling_llm_with_blank(
    tmp_path, monkeypatch
):
    monkeypatch.setattr(
        "app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer
    )
    events = []
    recognizer = FakeRecognizer(events, verified_text="Whisper 找回的文字")
    llm = FakeStreamingLLM(events)
    pipeline = RealtimeConversationPipeline(
        listener=FakeListener(_utterance(""), recognizer),
        llm=llm,
        tts=FakeTTS(tmp_path),
        history=ConversationHistory(system_prompt="sys"),
        output_dir=tmp_path,
        playback_cooldown_ms=0,
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))
    assert result.fast_text == "Whisper 找回的文字"
    assert llm.messages[0][-1]["content"] == "Whisper 找回的文字"


def test_final_stt_and_assistant_reply_are_buffered_for_memory(tmp_path, monkeypatch):
    monkeypatch.setattr(
        "app.tts.kokoro_streaming.AudioStreamPlayer", FakePlayer
    )
    events = []
    recognizer = FakeRecognizer(events, verified_text="最後確認的文字")
    memory = FakeMemoryRuntime()
    pipeline = RealtimeConversationPipeline(
        listener=FakeListener(_utterance("快速文字"), recognizer),
        llm=FakeStreamingLLM(events),
        tts=FakeTTS(tmp_path),
        history=ConversationHistory(system_prompt="sys"),
        output_dir=tmp_path,
        playback_cooldown_ms=0,
        memory=memory,
    )

    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result.verified_text == "最後確認的文字"
    assert memory.turns == [("最後確認的文字", result.assistant_text)]


def test_pipeline_close_flushes_memory_runtime(tmp_path):
    recognizer = FakeRecognizer()
    memory = FakeMemoryRuntime()
    pipeline = RealtimeConversationPipeline(
        listener=FakeListener(None, recognizer),
        llm=FakeStreamingLLM([]),
        tts=FakeTTS(tmp_path),
        history=ConversationHistory(system_prompt="sys"),
        output_dir=tmp_path,
        playback_cooldown_ms=0,
        memory=memory,
    )

    asyncio.run(pipeline.close())

    assert memory.shutdown_called is True
    assert pipeline.listener.closed is True


class FakeRecorder:
    reached_limit = False

    def __init__(self):
        self.audio = np.ones(16_000, dtype=np.float32)
        self.started = False
        self.released = []

    def start(self):
        self.started = True

    def snapshot(self):
        return self.audio.copy()

    def release(self, samples):
        self.released.append(samples)
        return samples

    def abort(self):
        self.started = False


class FakeSegmenter:
    def __init__(self):
        self.emitted = False

    def load(self):
        return 1.0

    def reset(self):
        pass

    def feed(self, samples):
        if self.emitted:
            return []
        self.emitted = True
        return [SpeechEvent("start", 0), SpeechEvent("end", 16_000)]


def test_hybrid_listener_returns_funasr_commit_without_running_whisper(monkeypatch):
    monkeypatch.setattr("app.conversation.hybrid_listener.VAD_POLL_SECONDS", 0.001)
    recognizer = FakeRecognizer(verified_text="should not be used")
    recorder = FakeRecorder()
    listener = HybridMicrophoneListener(
        recognizer=recognizer,
        recorder=recorder,
        segmenter=FakeSegmenter(),
    )

    result = asyncio.run(listener.listen(asyncio.Event()))
    assert result.fast_text == "你好"
    assert result.duration_ms == 1_000
    assert result.funasr_processing_ms == 12.0
    assert "verify-start" not in recognizer.events


def test_realtime_cli_defaults_to_all_selected_models():
    args = build_parser().parse_args([])
    assert args.funasr_model == DEFAULT_FUNASR_MODEL
    assert args.whisper_model == MLXWhisperProvider.DEFAULT_MODEL
    assert args.groq_model == DEFAULT_GROQ_MODEL
    assert args.voice == "zf_xiaoxiao"
    assert args.verification_grace_ms == 600.0
    assert args.playback_cooldown_ms == 750.0
