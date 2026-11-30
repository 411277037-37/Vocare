"""Streaming voice path after the 2026-10-01 latency work.

Covers the three production changes -- the TTS re-warm after Final STT, the
Groq keep-alive, the clause guards and the streamed-markdown filter -- and the
streaming invariants they must not disturb: clause order, no duplicated or
missing audio, barge-in dropping queued audio, interrupted replies staying out
of memory, committed tools not rolling back, TTS failures and shutdown.
"""

from __future__ import annotations

import asyncio
import logging
import threading

import numpy as np
import pytest

import test_voice_turn_cancellation as fixtures
from app.llm.groq_provider import CONNECTION_KEEPALIVE_S, GroqLLMProvider, connection_limits
from app.llm.provider import ConversationHistory, LLMProvider, LLMReply
from app.rag.context import build_spoken_text
from app.tts.kokoro_provider import REWARM_TEXT, KokoroProvider
from app.tts.kokoro_streaming import IncrementalSentenceChunker, KokoroSentenceStream
from app.tts.provider import SynthesisError
from app.tts.schemas import RenderedAudio


def _rendered(value: float, samples: int = 2_400) -> RenderedAudio:
    return RenderedAudio(
        samples=np.full(samples, value, dtype=np.float32),
        sample_rate=24_000,
        processing_ms=1.0,
        peak_memory_mb=1.0,
    )


class ScriptedKokoro:
    """Each clause renders to a distinct constant so playback order is visible."""

    def __init__(self, *, delays: dict[str, float] | None = None, fail_on: str | None = None):
        self.texts: list[str] = []
        self.delays = delays or {}
        self.fail_on = fail_on

    async def render_audio(self, text):
        self.texts.append(text)
        await asyncio.sleep(self.delays.get(text, 0.0))
        if text == self.fail_on:
            raise SynthesisError("scripted failure")
        return _rendered(float(len(self.texts)))


class RecordingPlayer(fixtures.TrackingPlayer):
    def stop(self):
        # Keep what was written so the test can inspect it after teardown.
        self.stop_count += 1


def _chunks(text: str, **kwargs) -> list[str]:
    chunker = IncrementalSentenceChunker(**kwargs)
    ready: list[str] = []
    for char in text:  # one character per delta, the worst case for a buffer
        ready += chunker.feed(char)
    return ready + chunker.finish()


# ==========================================================================
# 9. Punctuation segmentation
# ==========================================================================


def test_soft_pause_never_splits_a_clock_time_or_a_number():
    for text in ("好的，我們明天下午3:30在公園門口見面喔。", "這一趟總共要花3,000元左右，記得先準備好。"):
        clauses = _chunks(text, soft_split_chars=10)
        assert "".join(clauses) == text
        assert not any(clause[-1] in ":,：，" and clause[-2].isdigit() for clause in clauses)


def test_soft_pause_inside_brackets_waits_for_the_closing_mark():
    text = "可以試試鄧麗君的《小城故事，月亮代表我的心》，旋律很溫柔。"
    clauses = _chunks(text, soft_split_chars=10)
    assert "".join(clauses) == text
    for clause in clauses:
        assert clause.count("《") == clause.count("》")


def test_url_scheme_colon_is_not_a_pause():
    text = "相關說明可以參考網站https://example.org/help，有圖片很清楚。"
    clauses = _chunks(text, soft_split_chars=10)
    assert "".join(clauses) == text
    assert not any(clause.endswith("https:") for clause in clauses)


def test_production_sentence_and_comma_rules_are_unchanged():
    assert _chunks("你好，今天過得好嗎？我很好") == ["你好，今天過得好嗎？", "我很好"]
    assert _chunks("今天天氣真的非常不錯，下午出去走走。", soft_split_chars=10) == [
        "今天天氣真的非常不錯，",
        "下午出去走走。",
    ]
    # A comma between ordinary words still ends a long clause.
    assert _chunks("我今年已經八十歲了，身體還算硬朗。", soft_split_chars=10) == [
        "我今年已經八十歲了，",
        "身體還算硬朗。",
    ]


# ==========================================================================
# 8. Empty / very short LLM chunks
# ==========================================================================


def test_empty_and_whitespace_deltas_produce_no_clause():
    chunker = IncrementalSentenceChunker()
    assert chunker.feed("") == []
    assert chunker.feed("   ") == []
    assert chunker.finish() == []


def test_a_one_word_reply_is_still_spoken(tmp_path):
    async def scenario():
        provider = ScriptedKokoro()
        stream = KokoroSentenceStream(
            provider, tmp_path / "short.wav", trusted=True, player_factory=RecordingPlayer
        )
        for char in "嗯。":
            stream.feed_text(char)
        result = await stream.finish()
        return provider, result

    provider, result = asyncio.run(scenario())
    assert provider.texts == ["嗯。"]
    assert result.sentence_count == 1


# ==========================================================================
# 1-3. Ordering, no duplicated audio, no missing chunk
# ==========================================================================


def test_clauses_play_in_order_even_when_later_renders_finish_faster(tmp_path):
    clauses = ["第一句比較長要慢慢合成。", "第二句。", "第三句。"]

    async def scenario():
        provider = ScriptedKokoro(delays={clauses[0]: 0.03, clauses[1]: 0.01, clauses[2]: 0.0})
        RecordingPlayer.instances = []
        stream = KokoroSentenceStream(
            provider, tmp_path / "order.wav", trusted=True, player_factory=RecordingPlayer
        )
        stream.feed_text("".join(clauses))
        result = await stream.finish()
        return provider, result

    provider, result = asyncio.run(scenario())
    (player,) = RecordingPlayer.instances
    assert provider.texts == clauses
    # Render n produced the constant n, so the played order is 1, 2, 3.
    assert [float(part[0]) for part in player.parts] == [1.0, 2.0, 3.0]
    assert result.sentence_count == 3


def test_every_clause_is_rendered_and_written_exactly_once(tmp_path):
    reply = "好的。我們來聊聊今天的天氣，外面陽光很好，適合出門走走。記得帶水"

    async def scenario():
        provider = ScriptedKokoro()
        RecordingPlayer.instances = []
        stream = KokoroSentenceStream(
            provider, tmp_path / "once.wav", trusted=True, player_factory=RecordingPlayer
        )
        for index in range(0, len(reply), 3):
            stream.feed_text(reply[index : index + 3])
        result = await stream.finish()
        return provider, result

    provider, result = asyncio.run(scenario())
    (player,) = RecordingPlayer.instances
    # Nothing missing (including the unpunctuated tail) and nothing repeated.
    assert "".join(provider.texts) == reply
    assert len(provider.texts) == len(set(provider.texts))
    assert len(player.parts) == len(provider.texts) == result.sentence_count
    assert result.audio_duration_ms == pytest.approx(len(provider.texts) * 100.0)


# ==========================================================================
# Streamed markdown is spoken like the complete reply
# ==========================================================================


def test_streamed_markdown_is_spoken_like_the_complete_reply(tmp_path):
    reply = "當然可以！**《月亮代表我的心》**很好聽，__慢慢聽__就好。"

    async def scenario():
        provider = ScriptedKokoro()
        stream = KokoroSentenceStream(
            provider,
            tmp_path / "md.wav",
            trusted=True,
            player_factory=RecordingPlayer,
            clause_filter=build_spoken_text,
        )
        for index in range(0, len(reply), 2):
            stream.feed_text(reply[index : index + 2])
        await stream.finish()
        return provider

    provider = asyncio.run(scenario())
    assert "".join(provider.texts) == build_spoken_text(reply)
    assert not any("**" in text or "__" in text for text in provider.texts)


def test_a_clause_emptied_by_the_filter_is_not_synthesized(tmp_path):
    async def scenario():
        provider = ScriptedKokoro()
        stream = KokoroSentenceStream(
            provider,
            tmp_path / "skip.wav",
            trusted=True,
            player_factory=RecordingPlayer,
            clause_filter=lambda clause: "" if clause == "**" else clause,
        )
        stream.feed_text("好。\n**\n你呢？")
        await stream.finish()
        return provider

    provider = asyncio.run(scenario())
    assert provider.texts == ["好。", "你呢？"]


# ==========================================================================
# 7. TTS worker exception handling
# ==========================================================================


def test_render_failure_stops_playback_and_leaves_no_partial_wav(tmp_path):
    async def scenario():
        provider = ScriptedKokoro(fail_on="第二句。")
        RecordingPlayer.instances = []
        stream = KokoroSentenceStream(
            provider, tmp_path / "fail.wav", trusted=True, player_factory=RecordingPlayer
        )
        stream.feed_text("第一句。第二句。第三句。")
        with pytest.raises(SynthesisError):
            await stream.finish()
        return provider

    provider = asyncio.run(scenario())
    (player,) = RecordingPlayer.instances
    assert player.stop_count == 1
    assert "第三句。" not in provider.texts
    assert not (tmp_path / "fail.wav").exists()


# ==========================================================================
# TTS re-warm after Final STT
# ==========================================================================


class RewarmTTS(fixtures.CountingTTS):
    """CountingTTS plus a re-warm hook that records when it ran."""

    def __init__(self, *, fail: bool = False, block: asyncio.Event | None = None, **kwargs):
        super().__init__(**kwargs)
        self.rewarms = 0
        self.rewarm_started = threading.Event()
        self.fail = fail
        self.block = block
        self.rewarm_cancelled = False

    async def rewarm(self):
        self.rewarms += 1
        self.rewarm_started.set()
        if self.block is not None:
            try:
                await self.block.wait()
            except asyncio.CancelledError:
                self.rewarm_cancelled = True
                raise
        if self.fail:
            raise SynthesisError("re-warm failed")
        return 1.0


class CompleteReplyLLM(LLMProvider):
    async def generate(self, messages):
        return LLMReply("好的，我們聊聊天。", "fake-groq", 5.0)


def _single_turn_pipeline(tmp_path, monkeypatch, tts, *, planner=fixtures._chat_plan, stream=True):
    llm = fixtures.ChunkedStreamingLLM(["好的，", "我們聊聊天。"]) if stream else CompleteReplyLLM()
    recognizer = fixtures.ScriptedRecognizer({"原句": "陪我聊聊天"})
    listener = fixtures.ScriptedListener(recognizer, fixtures._utterance("原句"), None)
    history = ConversationHistory(system_prompt="sys")
    pipeline = fixtures._pipeline(
        tmp_path,
        llm=llm,
        tts=tts,
        listener=listener,
        history=history,
        monkeypatch=monkeypatch,
        planner=planner,
        stream_agent_response=stream,
    )
    return pipeline, history


@pytest.mark.parametrize("stream", [True, False])
def test_rewarm_runs_while_the_planner_is_still_working(tmp_path, monkeypatch, stream):
    tts = RewarmTTS()

    def planner(text):
        # The planner runs in a worker thread; it only returns once the re-warm
        # has started, so a re-warm scheduled after planning fails the test.
        assert tts.rewarm_started.wait(timeout=2.0), "re-warm did not overlap planning"
        return fixtures._chat_plan(text)

    async def scenario():
        pipeline, history = _single_turn_pipeline(tmp_path, monkeypatch, tts, planner=planner, stream=stream)
        result = await pipeline.run_turn(asyncio.Event())
        await pipeline.close()
        return result

    result = asyncio.run(scenario())
    assert result is not None
    assert tts.rewarms == 1


def test_rewarm_audio_never_reaches_the_player_or_the_saved_reply(tmp_path, monkeypatch):
    tts = RewarmTTS()

    async def scenario():
        pipeline, history = _single_turn_pipeline(tmp_path, monkeypatch, tts)
        result = await pipeline.run_turn(asyncio.Event())
        await pipeline.close()
        return result

    result = asyncio.run(scenario())
    assert tts.rewarms == 1
    # Only the reply's own clauses went through the speech stream.
    assert tts.spoken == ["好的，我們聊聊天。"]
    assert REWARM_TEXT not in tts.spoken
    (player,) = fixtures.TrackingPlayer.instances
    assert player.started
    assert result.agent.text == "好的，我們聊聊天。"


def test_failed_rewarm_does_not_affect_the_turn(tmp_path, monkeypatch, caplog):
    tts = RewarmTTS(fail=True)

    async def scenario():
        pipeline, history = _single_turn_pipeline(tmp_path, monkeypatch, tts)
        result = await pipeline.run_turn(asyncio.Event())
        await asyncio.sleep(0)
        await pipeline.close()
        return result, history

    with caplog.at_level(logging.WARNING, logger="app.conversation.agent_voice_pipeline"):
        result, history = asyncio.run(scenario())
    assert result is not None
    assert tts.spoken == ["好的，我們聊聊天。"]
    assert [turn["content"] for turn in history.turns] == ["陪我聊聊天", "好的，我們聊聊天。"]
    assert "TTS re-warm failed" in caplog.text


def test_close_cancels_an_unfinished_rewarm_without_leaking_tasks(tmp_path, monkeypatch):
    """10. Shutdown cleanup."""
    async def scenario():
        tts = RewarmTTS(block=asyncio.Event())
        pipeline, _ = _single_turn_pipeline(tmp_path, monkeypatch, tts)
        await pipeline.run_turn(asyncio.Event())
        await pipeline.close()
        pending = [
            task for task in asyncio.all_tasks() if task is not asyncio.current_task() and not task.done()
        ]
        return tts, pending

    tts, pending = asyncio.run(scenario())
    assert tts.rewarm_cancelled is True
    assert tts.closed is True
    assert pending == []


def test_providers_without_rewarm_are_left_alone(tmp_path, monkeypatch):
    tts = fixtures.CountingTTS()

    async def scenario():
        pipeline, _ = _single_turn_pipeline(tmp_path, monkeypatch, tts)
        result = await pipeline.run_turn(asyncio.Event())
        await pipeline.close()
        return result

    assert asyncio.run(scenario()) is not None
    assert tts.spoken == ["好的，我們聊聊天。"]


def test_kokoro_rewarm_renders_once_on_the_inference_thread_and_returns_nothing_audible(monkeypatch):
    provider = KokoroProvider()
    calls: list[tuple[str, str]] = []

    def fake_render(text, voice, speed):
        calls.append((text, threading.current_thread().name))
        return _rendered(0.5)

    monkeypatch.setattr(provider, "_render_audio_sync", fake_render)
    try:
        elapsed = asyncio.run(provider.rewarm())
    finally:
        provider.close()
    assert len(calls) == 1
    assert calls[0][0] == REWARM_TEXT
    assert calls[0][1].startswith("kokoro-mlx")
    assert elapsed >= 0.0


# ==========================================================================
# 4-6. Barge-in with the re-warm in place
# ==========================================================================


def _rewarm_barge_in_scenario(tmp_path, monkeypatch):
    scenario = fixtures._barge_in_scenario(tmp_path, monkeypatch)
    pipeline, llm, tts = scenario[0], scenario[1], scenario[2]
    tts.rewarms = 0

    async def rewarm():
        tts.rewarms += 1
        return 1.0

    tts.rewarm = rewarm
    return scenario


def test_barge_in_still_drops_queued_audio_with_rewarm(tmp_path, monkeypatch):
    """4. A confirmed interruption cancels the clauses still waiting for TTS."""

    async def scenario():
        pipeline, llm, tts, listener, history, memory, personalization, gate = _rewarm_barge_in_scenario(
            tmp_path, monkeypatch
        )
        result = await pipeline.run_turn(asyncio.Event())
        gate.set()
        await asyncio.sleep(0)
        await pipeline.close()
        return result, llm, tts

    result, llm, tts = asyncio.run(scenario())
    assert result.barge_in_count == 1
    assert llm.cancelled is True
    assert "我可以幫你。" not in tts.spoken
    interrupted = fixtures.TrackingPlayer.instances[0]
    assert interrupted.stop_count >= 1 and interrupted.parts == []
    # One re-warm per Final STT: the original utterance and the interruption.
    assert tts.rewarms == 2


def test_interrupted_reply_stays_out_of_history_and_memory_with_rewarm(tmp_path, monkeypatch):
    """5. Only the delivered reply is committed."""

    async def scenario():
        pipeline, llm, tts, listener, history, memory, personalization, gate = _rewarm_barge_in_scenario(
            tmp_path, monkeypatch
        )
        await pipeline.run_turn(asyncio.Event())
        await pipeline.close()
        return history, memory

    history, memory = asyncio.run(scenario())
    assert [turn["content"] for turn in history.turns if turn["role"] == "user"] == ["等等，我想改一下"]
    assert all("好的，我知道了" not in turn["content"] for turn in history.turns)
    assert memory.turns == [("等等，我想改一下", "我在聽，你接著說。")]


def test_committed_tool_is_not_rolled_back_by_a_barge_in_with_rewarm(tmp_path, monkeypatch):
    """6. Re-runs the existing reminder scenario with a re-warm-capable TTS."""
    original = fixtures.CountingTTS

    class WithRewarm(original):
        async def rewarm(self):
            return 1.0

    monkeypatch.setattr(fixtures, "CountingTTS", WithRewarm)
    fixtures.test_committed_reminder_survives_a_barge_in(tmp_path, monkeypatch)


# ==========================================================================
# Groq keep-alive
# ==========================================================================


def test_groq_pools_keep_idle_connections_longer_than_a_voice_turn():
    limits = connection_limits()
    assert limits.keepalive_expiry == CONNECTION_KEEPALIVE_S
    assert CONNECTION_KEEPALIVE_S >= 60.0


def test_both_groq_clients_are_built_with_the_keepalive_limits(monkeypatch):
    import groq

    seen: dict[str, object] = {}

    def capture(name):
        def build(*, limits, **kwargs):
            seen[name] = limits
            return object()

        return build

    class FakeClient:
        def __init__(self, *, api_key, http_client):
            self.http_client = http_client

    monkeypatch.setattr(groq, "DefaultHttpxClient", capture("sync"))
    monkeypatch.setattr(groq, "DefaultAsyncHttpxClient", capture("async"))
    monkeypatch.setattr(groq, "Groq", FakeClient)
    monkeypatch.setattr(groq, "AsyncGroq", FakeClient)
    provider = GroqLLMProvider(api_key="test-key")
    provider.sync_client()
    provider._ensure_async_client()
    assert seen["sync"].keepalive_expiry == CONNECTION_KEEPALIVE_S
    assert seen["async"].keepalive_expiry == CONNECTION_KEEPALIVE_S


def test_injected_groq_clients_are_used_as_given():
    sentinel_sync, sentinel_async = object(), object()
    provider = GroqLLMProvider(api_key="k", client=sentinel_sync, async_client=sentinel_async)
    assert provider.sync_client() is sentinel_sync
    assert provider._ensure_async_client() is sentinel_async
