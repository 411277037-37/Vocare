"""Playback-aware barge-in gate for loudspeaker use."""

from __future__ import annotations

import argparse
import asyncio

import numpy as np
import pytest

from app.conversation.agent_voice_cli import echo_gate_for
from app.conversation.echo_gate import EchoAwareGate, frame_levels_db, level_db
from app.conversation.turn_cancellation import CANCELLED, COMPLETED
from app.llm.provider import ConversationHistory, LLMProvider, LLMReply
from tests.test_voice_turn_cancellation import (
    CountingTTS,
    ScriptedRecognizer,
    TrackingPlayer,
    _chat_plan,
    _pipeline,
    _utterance,
)

RATE = 16_000


def _tone(db: float, seconds: float, *, seed: int = 0) -> np.ndarray:
    """Noise at a given RMS level in dBFS."""
    rng = np.random.default_rng(seed)
    noise = rng.standard_normal(int(RATE * seconds)).astype(np.float32)
    noise /= np.sqrt(np.mean(noise**2))
    return noise * (10 ** (db / 20))


# --------------------------------------------------------------------------
# The gate itself
# --------------------------------------------------------------------------


def test_level_helpers_report_dbfs():
    assert level_db(_tone(-30.0, 1.0)) == pytest.approx(-30.0, abs=0.2)
    levels = frame_levels_db(_tone(-40.0, 1.0))
    assert levels.size == RATE // 512
    assert np.median(levels) == pytest.approx(-40.0, abs=1.0)


def test_speech_far_above_the_echo_floor_passes():
    audio = np.concatenate([_tone(-52.0, 1.6), _tone(-25.0, 0.3, seed=1)])
    decision = EchoAwareGate().evaluate(
        audio, speech_start_index=audio.size, speech_window_ms=180
    )
    assert decision.passed
    assert decision.excess_db == pytest.approx(27.0, abs=1.5)


def test_speech_at_the_echo_level_is_blocked():
    """The measured failure: residual echo sustains long enough to trip Silero."""
    audio = np.concatenate([_tone(-51.0, 1.6), _tone(-47.0, 0.3, seed=1)])
    decision = EchoAwareGate().evaluate(
        audio, speech_start_index=audio.size, speech_window_ms=180
    )
    assert not decision.passed
    # The largest excess actually recorded from echo on this Mac was 5.5 dB.
    assert decision.excess_db < 10.0


def test_floor_ignores_the_speech_being_judged():
    """Silero reports a start late; the gap keeps that onset out of the floor."""
    floor = _tone(-52.0, 1.6)
    onset = _tone(-25.0, 0.2, seed=1)
    audio = np.concatenate([floor, onset])
    decision = EchoAwareGate().evaluate(
        audio, speech_start_index=audio.size, speech_window_ms=180
    )
    assert decision.floor_db == pytest.approx(-52.0, abs=2.0)


def test_no_history_never_blocks_a_user():
    audio = _tone(-45.0, 0.2)
    decision = EchoAwareGate().evaluate(
        audio, speech_start_index=audio.size, speech_window_ms=180
    )
    assert decision.passed


def test_negative_margin_is_rejected():
    with pytest.raises(ValueError):
        EchoAwareGate(margin_db=-1.0)


# --------------------------------------------------------------------------
# CLI wiring: the gate applies only where echo reaches the microphone
# --------------------------------------------------------------------------


def _args(**overrides) -> argparse.Namespace:
    values = {"speaker_barge_in": False, "no_echo_gate": False, "echo_gate_db": 10.0}
    values.update(overrides)
    return argparse.Namespace(**values)


def test_headphone_mode_keeps_the_original_behaviour():
    assert echo_gate_for(_args()) is None


def test_speaker_mode_enables_the_gate_with_the_configured_margin():
    gate = echo_gate_for(_args(speaker_barge_in=True, echo_gate_db=12.0))
    assert isinstance(gate, EchoAwareGate)
    assert gate.margin_db == 12.0


def test_speaker_mode_gate_can_be_disabled_explicitly():
    assert echo_gate_for(_args(speaker_barge_in=True, no_echo_gate=True)) is None


# --------------------------------------------------------------------------
# Pipeline: echo is ignored, a real interruption later in the reply still works
# --------------------------------------------------------------------------


class FakeRecorder:
    def __init__(self) -> None:
        self.buffer = np.empty(0, dtype=np.float32)

    def snapshot(self) -> np.ndarray:
        return self.buffer.copy()


class EchoThenUserListener:
    """Listen #1 returns the user turn; during playback it hears echo, then a person."""

    def __init__(self, recognizer, cue, *, user_db: float, echo_db: float = -51.0):
        self.recognizer = recognizer
        self.recorder = FakeRecorder()
        self.cue = cue
        self.user_db = user_db
        self.echo_db = echo_db
        self.listen_count = 0
        self.closed = False

    async def _speech(self, callbacks, speech: np.ndarray, *, seconds: float):
        self.recorder.buffer = np.concatenate([_tone(self.echo_db, 1.6), speech])
        callbacks["on_speech_start"]()
        await asyncio.sleep(seconds)
        callbacks["on_speech_end"]()

    async def listen(self, stop_event, **callbacks):
        self.listen_count += 1
        if self.listen_count == 1:
            return _utterance("原句")
        if self.listen_count == 2:
            await self.cue.wait()
            # Echo: sustained well past the confirmation window, at echo level.
            await self._speech(callbacks, _tone(self.echo_db + 3, 0.3, seed=2), seconds=0.3)
            return _utterance("回音")
        if self.listen_count == 3:
            await self._speech(callbacks, _tone(self.user_db, 0.3, seed=3), seconds=0.3)
            return _utterance("插話")
        await stop_event.wait()
        return None

    def stop(self):
        pass

    async def close(self):
        self.closed = True


class TwoClauseLLM(LLMProvider):
    def __init__(self):
        self.count = 0

    async def generate(self, messages):
        self.count += 1
        text = "第一句。第二句要講很久。" if self.count == 1 else "好，你說。"
        return LLMReply(text, "fake", 5.0)


def _gated_pipeline(tmp_path, monkeypatch, *, user_db: float, gate=True):
    cue = asyncio.Event()
    gate_release = asyncio.Event()
    tts = CountingTTS(
        ready=cue, ready_on="第一句。", block_on="第二句要講很久。", gate=gate_release
    )
    listener = EchoThenUserListener(
        ScriptedRecognizer(
            {"原句": "你好", "插話": "等等，我想先問別的事情", "回音": "好的"}
        ),
        cue,
        user_db=user_db,
    )
    history = ConversationHistory(system_prompt="sys")
    pipeline = _pipeline(
        tmp_path,
        llm=TwoClauseLLM(),
        tts=tts,
        listener=listener,
        history=history,
        monkeypatch=monkeypatch,
        planner=_chat_plan,
        barge_in_enabled=True,
        barge_in_confirm_ms=20,
        echo_gate=EchoAwareGate() if gate else None,
    )
    turns = []
    pipeline.on_turn_start = turns.append
    return pipeline, listener, gate_release, turns


def test_echo_is_ignored_and_the_later_real_interruption_still_cancels(
    tmp_path, monkeypatch
):
    async def scenario():
        pipeline, listener, release, turns = _gated_pipeline(
            tmp_path, monkeypatch, user_db=-15.0
        )
        task = asyncio.create_task(pipeline.run_turn(asyncio.Event()))
        result = await asyncio.wait_for(task, timeout=10)
        release.set()
        return result, listener, turns

    result, listener, turns = asyncio.run(scenario())

    # The echo did not end monitoring: a third listen heard the person.
    assert listener.listen_count >= 3
    assert result is not None
    assert result.final_text == "等等，我想先問別的事情"
    assert turns[0].state == CANCELLED
    decisions = turns[0].gate_decisions
    assert any(not d["passed"] for d in decisions), "echo should have been blocked"
    assert decisions[-1]["passed"], "the real interruption should have passed"
    assert decisions[-1]["excess_db"] > 20


def test_speech_as_quiet_as_the_echo_does_not_interrupt(tmp_path, monkeypatch):
    """A 'person' no louder than the echo is indistinguishable from it."""

    async def scenario():
        pipeline, listener, release, turns = _gated_pipeline(
            tmp_path, monkeypatch, user_db=-50.0
        )
        task = asyncio.create_task(pipeline.run_turn(asyncio.Event()))
        # Let both candidates be judged, then allow playback to finish.
        while listener.listen_count < 4:
            await asyncio.sleep(0.01)
        release.set()
        return await asyncio.wait_for(task, timeout=10), turns

    result, turns = asyncio.run(scenario())

    assert result is not None
    assert result.barge_in_count == 0
    assert turns[0].state == COMPLETED
    assert all(not d["passed"] for d in turns[0].gate_decisions)


def test_without_the_gate_echo_interrupts_exactly_as_before(tmp_path, monkeypatch):
    """Headphone behaviour is unchanged: sustained speech is always the user."""

    async def scenario():
        pipeline, listener, release, turns = _gated_pipeline(
            tmp_path, monkeypatch, user_db=-15.0, gate=False
        )
        finals = []
        task = asyncio.create_task(
            pipeline.run_turn(
                asyncio.Event(), on_final=lambda text, _v: finals.append(text)
            )
        )
        result = await asyncio.wait_for(task, timeout=10)
        release.set()
        return result, finals, turns

    result, finals, turns = asyncio.run(scenario())

    # The first sustained speech — the echo — cancelled the turn, and its
    # transcript became the next "user" input, exactly as before the gate.
    assert turns[0].state == CANCELLED
    assert turns[0].gate_decisions == []
    assert finals[:2] == ["你好", "好的"]


# --------------------------------------------------------------------------
# Onset and capture when echo precedes the person (smoke run 2026-09-25)
# --------------------------------------------------------------------------


def test_onset_is_the_confirmed_candidate_not_an_earlier_rejected_echo(
    tmp_path, monkeypatch
):
    """Regression: a rejected echo 6 s earlier defined `user_speech_start`.

    That reported 6.5 s from "speech start" to confirmation for an interruption
    that was actually confirmed ~180 ms after the person began speaking.
    """

    async def scenario():
        pipeline, listener, release, turns = _gated_pipeline(
            tmp_path, monkeypatch, user_db=-15.0
        )
        result = await asyncio.wait_for(pipeline.run_turn(asyncio.Event()), timeout=10)
        release.set()
        return result, turns

    result, turns = asyncio.run(scenario())

    turn = turns[0]
    onset_to_confirmed = turn.elapsed_ms("user_speech_start", "barge_in_confirmed")
    # The echo segment alone lasted 300 ms; the person's candidate was
    # confirmed within the 20 ms window plus scheduling.
    assert onset_to_confirmed is not None and onset_to_confirmed < 200
    # Echo and person were separate VAD segments, so no estimate was needed.
    assert turn.estimated_onset_lead_s is None


class EchoIntoUserListener(EchoThenUserListener):
    """One VAD segment that starts on echo and turns into a person speaking."""

    async def listen(self, stop_event, **callbacks):
        self.listen_count += 1
        if self.listen_count == 1:
            return _utterance("原句")
        if self.listen_count == 2:
            await self.cue.wait()
            self.recorder.buffer = np.concatenate(
                [_tone(self.echo_db, 1.6), _tone(self.echo_db + 3, 0.1, seed=2)]
            )
            callbacks["on_speech_start"]()
            # Echo keeps the segment open for 0.8 s before the person speaks.
            for _ in range(8):
                await asyncio.sleep(0.1)
                self.recorder.buffer = np.concatenate(
                    [self.recorder.buffer, _tone(self.echo_db + 3, 0.1, seed=4)]
                )
            self.recorder.buffer = np.concatenate(
                [self.recorder.buffer, _tone(self.user_db, 0.3, seed=3)]
            )
            await asyncio.sleep(0.3)
            callbacks["on_speech_end"]()
            return _utterance("插話")
        await stop_event.wait()
        return None


def test_echo_leading_into_speech_is_trimmed_and_onset_is_estimated(
    tmp_path, monkeypatch
):
    """Regression: echo inside the interruption segment garbled Final STT."""
    seen_lengths = []

    class RecordingRecognizer(ScriptedRecognizer):
        async def verify(self, audio, *, partial_text, sample_rate):
            seen_lengths.append((partial_text, len(audio)))
            return await super().verify(
                audio, partial_text=partial_text, sample_rate=sample_rate
            )

    async def scenario():
        pipeline, listener, release, turns = _gated_pipeline(
            tmp_path, monkeypatch, user_db=-15.0
        )
        cue = listener.cue
        pipeline.listener = EchoIntoUserListener(
            RecordingRecognizer({"原句": "你好", "插話": "等等，我想先問別的事情"}),
            cue,
            user_db=-15.0,
        )
        result = await asyncio.wait_for(pipeline.run_turn(asyncio.Event()), timeout=10)
        release.set()
        return result, turns

    result, turns = asyncio.run(scenario())

    turn = turns[0]
    assert turn.state == CANCELLED
    # The onset is an estimate, placed after the echo, not at the segment start.
    assert turn.estimated_onset_lead_s is not None
    assert 0.5 < turn.estimated_onset_lead_s < 1.3
    # The echo lead was cut off the captured interruption before Final STT.
    interruption_length = dict(seen_lengths)["插話"]
    assert 0 < interruption_length < 16_000


def test_trim_keeps_a_guard_and_never_empties_the_utterance():
    from app.conversation.agent_voice_pipeline import ECHO_TRIM_GUARD_S, _trim_echo_lead

    utterance = _utterance("插話")  # 1 s at 16 kHz
    assert _trim_echo_lead(utterance, 0.0) is utterance
    # A lead shorter than the guard is left alone.
    assert _trim_echo_lead(utterance, ECHO_TRIM_GUARD_S).samples.size == 16_000
    trimmed = _trim_echo_lead(utterance, 0.8)
    assert trimmed.samples.size == 16_000 - int((0.8 - ECHO_TRIM_GUARD_S) * 16_000)
    # A lead longer than the audio cannot trim it to nothing.
    assert _trim_echo_lead(utterance, 5.0).samples.size == 16_000
    assert _trim_echo_lead(None, 1.0) is None
