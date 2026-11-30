import asyncio
import time
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.conversation.cli import build_parser
from app.conversation.listener import Utterance
from app.conversation.pipeline import ConversationPipeline
from app.conversation.schemas import TurnLatency, TurnResult
from app.llm.groq_provider import (
    API_KEY_ENV,
    DEFAULT_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    GroqLLMProvider,
)
from app.llm.provider import (
    ConversationHistory,
    LLMChunk,
    LLMProvider,
    LLMReply,
    MissingAPIKeyError,
    StreamingLLMProvider,
)


SR = 16_000


# --- history ---------------------------------------------------------------


def test_history_starts_with_the_system_prompt():
    history = ConversationHistory(system_prompt="be kind")
    assert history.messages() == [{"role": "system", "content": "be kind"}]


def test_history_alternates_across_multiple_turns():
    history = ConversationHistory(system_prompt="sys")
    history.add_user("今天有點累")
    history.add_assistant("今天事情很多嗎？")
    history.add_user("對啊，下午上了很多課")
    history.add_assistant("那要好好休息。")

    assert [m["role"] for m in history.messages()] == [
        "system", "user", "assistant", "user", "assistant",
    ]
    assert len(history) == 4
    assert history.messages()[1]["content"] == "今天有點累"
    assert history.messages()[3]["content"] == "對啊，下午上了很多課"


def test_history_drops_an_unanswered_user_turn():
    """A failed LLM call must not leave two user turns in a row."""
    history = ConversationHistory(system_prompt="sys")
    history.add_user("hello")
    history.drop_last_user()
    assert len(history) == 0

    history.add_user("a")
    history.add_assistant("b")
    history.drop_last_user()  # last is an assistant turn, so nothing happens
    assert len(history) == 2


# --- Groq provider ---------------------------------------------------------


def test_api_key_comes_from_the_environment(monkeypatch):
    monkeypatch.delenv(API_KEY_ENV, raising=False)
    with pytest.raises(MissingAPIKeyError, match=API_KEY_ENV):
        GroqLLMProvider()._resolve_api_key()

    monkeypatch.setenv(API_KEY_ENV, "from-env")
    assert GroqLLMProvider()._resolve_api_key() == "from-env"


def test_no_api_key_is_hardcoded_anywhere_in_the_source():
    for path in Path("app").rglob("*.py"):
        source = path.read_text(encoding="utf-8")
        assert "gsk_" not in source, f"a Groq key literal is committed in {path}"


def test_blank_environment_key_is_treated_as_missing(monkeypatch):
    monkeypatch.setenv(API_KEY_ENV, "   ")
    with pytest.raises(MissingAPIKeyError):
        GroqLLMProvider()._resolve_api_key()


def test_default_model_is_a_low_latency_chat_model():
    assert GroqLLMProvider().model == DEFAULT_MODEL == "openai/gpt-oss-20b"


def test_reasoning_blocks_never_reach_the_speaker():
    """Some models emit <think>...</think>; speaking it aloud would be wrong."""
    from app.llm.groq_provider import _THINK_BLOCK

    raw = "<think>internal reasoning\nmore</think>你好，今天過得好嗎？"
    assert _THINK_BLOCK.sub("", raw).strip() == "你好，今天過得好嗎？"


def test_system_prompt_asks_for_short_traditional_chinese():
    assert "繁體中文" in DEFAULT_SYSTEM_PROMPT
    assert "1～3 句" in DEFAULT_SYSTEM_PROMPT


# --- latency ---------------------------------------------------------------


def test_latency_overhead_is_what_the_stages_do_not_explain():
    latency = TurnLatency(
        final_stt_ms=200.0, llm_ms=500.0, tts_ms=300.0,
        speech_end_to_first_audio_ms=1_100.0,
    )
    assert latency.accounted_ms == 1_000.0
    assert latency.overhead_ms == pytest.approx(100.0)


# --- pipeline --------------------------------------------------------------


class FakeSTT:
    """Returns a fixed final transcript; records what it was asked to transcribe."""

    model = "fake-whisper"

    def __init__(self, text="我今天有點累"):
        self.text = text
        self.calls: list[int] = []

    async def load(self):
        return None

    async def transcribe_samples(self, audio, sample_rate=SR):
        self.calls.append(np.asarray(audio).size)
        return SimpleNamespace(text=self.text, language="zh")


class FakeLLM(LLMProvider):
    def __init__(self, text="今天事情很多嗎？"):
        self.text = text
        self.seen: list[list[dict]] = []

    async def generate(self, messages):
        self.seen.append([dict(m) for m in messages])
        return LLMReply(text=self.text, model="fake-llm", processing_ms=1.0)


class FakeStreamingLLM(StreamingLLMProvider):
    def stream_generate(self, messages):
        async def stream():
            yield LLMChunk("今天", "fake-groq", 0, False, 1.0, 1.0)
            yield LLMChunk("辛苦了。", "fake-groq", 1, False, 2.0, 1.0)
            yield LLMChunk("", "fake-groq", 2, True, 2.1, 1.0, 5, 4, finish_reason="stop")

        return stream()

    async def generate(self, messages):
        raise AssertionError("the pipeline should consume stream_generate")


class FakeTTS:
    model_name = "fake-kokoro"

    def __init__(self, tmp_path, voice="zf_xiaoxiao"):
        self.voice = voice
        self.output_path = None
        self.tmp_path = tmp_path
        self.spoken: list[str] = []
        self.closed = False

    async def preload(self):
        return 0.0

    async def synthesize(self, text, **kwargs):
        self.spoken.append(text)
        path = Path(self.output_path or (self.tmp_path / "out.wav"))
        path.parent.mkdir(parents=True, exist_ok=True)
        _write_wav(path, 0.2)
        return SimpleNamespace(audio_path=path, audio_duration_ms=200.0)

    def close(self):
        self.closed = True


class FakeListener:
    def __init__(self, utterances):
        self.utterances = list(utterances)
        self.stopped = False
        self.loaded = False

    async def load(self):
        self.loaded = True
        return 0.0

    def start(self):
        pass

    def stop(self):
        self.stopped = True

    async def listen(self, stop_event, on_partial=None, on_speech_start=None):
        if not self.utterances:
            stop_event.set()
            return None
        return self.utterances.pop(0)


class FakePlayer:
    """Stands in for AudioStreamPlayer; stamps first output like the real one."""

    instances: list["FakePlayer"] = []

    def __init__(self, sample_rate, prebuffer_ms=0.0):
        self.sample_rate = sample_rate
        self.written = 0
        self.first_output_at = None
        self.underrun_count = 0
        self.order: list[str] = []
        FakePlayer.instances.append(self)

    def write(self, samples):
        self.order.append("write")
        self.written += np.asarray(samples).size

    def start(self):
        self.order.append("start")
        self.first_output_at = time.perf_counter()

    def mark_source_finished(self):
        self.order.append("finish")

    def wait_until_drained(self, timeout=None):
        return True

    def stop(self):
        self.order.append("stop")


def _write_wav(path: Path, seconds: float, rate: int = 24_000) -> None:
    import wave

    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(rate)
        out.writeframes(b"\x01\x00" * int(rate * seconds))


def _pipeline(tmp_path, monkeypatch, utterances, stt=None, llm=None):
    monkeypatch.setattr("app.conversation.pipeline.AudioStreamPlayer", FakePlayer)
    FakePlayer.instances.clear()
    stt = stt or FakeSTT()
    llm = llm or FakeLLM()
    tts = FakeTTS(tmp_path)
    pipeline = ConversationPipeline(
        listener=FakeListener(utterances),
        stt=stt,
        llm=llm,
        tts=tts,
        history=ConversationHistory(system_prompt="sys"),
        output_dir=tmp_path / "day05",
    )
    return pipeline, stt, llm, tts


def _utterance(seconds=1.0):
    return Utterance(
        np.zeros(int(SR * seconds), dtype=np.float32), SR, time.perf_counter()
    )


def test_turn_runs_stt_then_llm_then_tts(tmp_path, monkeypatch):
    pipeline, stt, llm, tts = _pipeline(tmp_path, monkeypatch, [_utterance()])
    result = asyncio.run(pipeline.run_turn(asyncio.Event()))

    assert result is not None
    assert result.user_text == "我今天有點累"
    assert result.assistant_text == "今天事情很多嗎？"
    assert tts.spoken == ["今天事情很多嗎？"]


def test_turn_displays_groq_chunks_before_sending_complete_reply_to_tts(
    tmp_path, monkeypatch
):
    pipeline, _, _, tts = _pipeline(
        tmp_path, monkeypatch, [_utterance()], llm=FakeStreamingLLM()
    )
    visible = []
    result = asyncio.run(
        pipeline.run_turn(
            asyncio.Event(), on_reply_chunk=lambda chunk: visible.append(chunk.text)
        )
    )

    assert visible == ["今天", "辛苦了。"]
    assert result.assistant_text == "今天辛苦了。"
    assert tts.spoken == ["今天辛苦了。"]
    assert [item["role"] for item in pipeline.history.turns] == ["user", "assistant"]


def test_llm_receives_the_final_transcript_not_a_partial(tmp_path, monkeypatch):
    """The whole utterance is transcribed once; that text is what the LLM sees."""
    utterance = _utterance(seconds=3.0)
    pipeline, stt, llm, _ = _pipeline(tmp_path, monkeypatch, [utterance])
    asyncio.run(pipeline.run_turn(asyncio.Event()))

    # Exactly one transcription in the turn, over the full utterance.
    assert stt.calls == [utterance.samples.size]
    user_messages = [m for m in llm.seen[0] if m["role"] == "user"]
    assert user_messages[-1]["content"] == "我今天有點累"


def test_history_grows_across_turns(tmp_path, monkeypatch):
    pipeline, _, llm, _ = _pipeline(
        tmp_path, monkeypatch, [_utterance(), _utterance(), _utterance()]
    )
    stop = asyncio.Event()

    async def three():
        for _ in range(3):
            await pipeline.run_turn(stop)

    asyncio.run(three())
    assert len(pipeline.turns) == 3
    assert [m["role"] for m in pipeline.history.messages()] == [
        "system", "user", "assistant", "user", "assistant", "user", "assistant"
    ]
    # The third request already carries the first two exchanges.
    assert len(llm.seen[2]) == 6


def test_speech_end_to_first_audio_is_measured_from_the_vad_to_the_speaker(
    tmp_path, monkeypatch
):
    utterance = _utterance()
    utterance = Utterance(utterance.samples, SR, time.perf_counter())
    pipeline, _, _, _ = _pipeline(tmp_path, monkeypatch, [utterance])

    before = time.perf_counter()
    result = asyncio.run(pipeline.run_turn(asyncio.Event()))
    after = time.perf_counter()

    measured = result.latency.speech_end_to_first_audio_ms / 1000
    assert 0 < measured <= (after - utterance.speech_end_at)
    player = FakePlayer.instances[0]
    assert measured == pytest.approx(player.first_output_at - utterance.speech_end_at)


def test_audio_is_queued_before_the_device_opens(tmp_path, monkeypatch):
    """Otherwise the first callback emits silence and the timestamp is late."""
    pipeline, _, _, _ = _pipeline(tmp_path, monkeypatch, [_utterance()])
    asyncio.run(pipeline.run_turn(asyncio.Event()))

    order = FakePlayer.instances[0].order
    assert order.index("write") < order.index("start")


def test_a_failed_llm_call_leaves_history_paired(tmp_path, monkeypatch):
    class BrokenLLM(LLMProvider):
        async def generate(self, messages):
            raise RuntimeError("groq down")

    pipeline, _, _, _ = _pipeline(
        tmp_path, monkeypatch, [_utterance()], llm=BrokenLLM()
    )
    with pytest.raises(RuntimeError, match="groq down"):
        asyncio.run(pipeline.run_turn(asyncio.Event()))
    assert len(pipeline.history) == 0


def test_unintelligible_audio_does_not_reach_the_llm(tmp_path, monkeypatch):
    pipeline, _, llm, tts = _pipeline(
        tmp_path, monkeypatch, [_utterance()], stt=FakeSTT(text="   ")
    )
    assert asyncio.run(pipeline.run_turn(asyncio.Event())) is None
    assert llm.seen == []
    assert tts.spoken == []


def test_listener_returning_nothing_ends_the_turn(tmp_path, monkeypatch):
    pipeline, _, llm, _ = _pipeline(tmp_path, monkeypatch, [])
    assert asyncio.run(pipeline.run_turn(asyncio.Event())) is None
    assert llm.seen == []


def test_summary_reports_min_max_average(tmp_path, monkeypatch):
    pipeline, _, _, _ = _pipeline(tmp_path, monkeypatch, [])
    assert pipeline.summary() is None

    for index, value in enumerate([1000.0, 3000.0, 2000.0], start=1):
        pipeline.turns.append(
            TurnResult(
                index=index, user_text="u", assistant_text="a",
                latency=TurnLatency(0, 0, 0, value),
                audio_path=Path("x.wav"), audio_duration_ms=100.0,
            )
        )
    summary = pipeline.summary()
    assert summary["min_s"] == 1.0
    assert summary["max_s"] == 3.0
    assert summary["average_s"] == pytest.approx(2.0)


def test_close_releases_the_microphone_and_tts(tmp_path, monkeypatch):
    pipeline, _, _, tts = _pipeline(tmp_path, monkeypatch, [])
    pipeline.close()
    assert pipeline.listener.stopped is True
    assert tts.closed is True


# --- CLI -------------------------------------------------------------------


def test_cli_defaults_to_the_fixed_kokoro_voice_and_groq_model():
    args = build_parser().parse_args([])
    assert args.voice == "zf_xiaoxiao"
    assert args.model == DEFAULT_MODEL
    assert args.language == "zh"
    assert args.turns == 0  # run until Ctrl+C


def test_cli_can_stop_after_a_fixed_number_of_turns():
    args = build_parser().parse_args(["--turns", "3", "--device", "4"])
    assert args.turns == 3
    assert args.device == "4"


def test_cli_does_not_expose_voice_cloning_today():
    source = Path("app/conversation/cli.py").read_text(encoding="utf-8")
    assert "reference" not in source.lower()
    assert "Voicebox" not in source


def test_preload_loads_the_vad_too(tmp_path, monkeypatch):
    """A missing VAD load only surfaces on a real microphone, so pin it here."""
    pipeline, _, _, _ = _pipeline(tmp_path, monkeypatch, [])
    timings = asyncio.run(pipeline.preload())
    assert pipeline.listener.loaded is True
    assert "vad_load_s" in timings
