import asyncio
from pathlib import Path

import pytest

from app.agent.executor import AgentExecutor
from app.llm.provider import LLMReply
from evaluation.streaming_validation import (
    InputCase,
    counterbalanced_schedule,
    derive_metrics,
    distribution,
    paired_differences,
    validate_timeline,
)


class ObservedLLM:
    def __init__(self, events):
        self.events = events

    async def generate(self, messages):
        self.events.append("generate")
        return LLMReply(text="好的。", model="fake", processing_ms=12.0)


def _chat_plan():
    return {
        "status": "ready",
        "route": "chat",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": None,
            "reason": "test",
        },
    }


def test_executor_lifecycle_hooks_bound_the_real_final_llm_call():
    events = []
    executor = AgentExecutor(llm=ObservedLLM(events), personalization_provider=None)

    async def scenario():
        return await executor.execute(
            "你好",
            _chat_plan(),
            on_llm_start=lambda: events.append("start"),
            on_llm_done=lambda: events.append("done"),
        )

    result = asyncio.run(scenario())
    assert result.text == "好的。"
    assert events == ["start", "generate", "done"]


def test_counterbalanced_schedule_has_adjacent_complete_pairs():
    cases = [InputCase("a", Path("a.wav")), InputCase("b", Path("b.wav"))]
    schedule = counterbalanced_schedule(cases, 3)
    assert len(schedule) == 12
    assert sum(item.mode == "sequential" for item in schedule) == 6
    assert sum(item.mode == "streaming" for item in schedule) == 6
    for index in range(0, len(schedule), 2):
        pair = schedule[index : index + 2]
        assert pair[0].pair_id == pair[1].pair_id
        assert {item.mode for item in pair} == {"sequential", "streaming"}
    assert schedule[0].mode != schedule[2].mode


def _row(mode="streaming"):
    row = {
        "mode": mode,
        "speech_end_ts": 1.0,
        "final_stt_done_ts": 1.5,
        "decision_done_ts": 2.0,
        "first_llm_token_ts": 2.2 if mode == "streaming" else None,
        "llm_done_ts": 3.0,
        "first_sentence_ready_ts": 2.4 if mode == "streaming" else 3.1,
        "first_tts_ready_ts": 2.7 if mode == "streaming" else 3.4,
        "first_audio_playback_ts": 2.8 if mode == "streaming" else 3.5,
        "playback_done_ts": 4.0,
        "plan_ready_ts": 1.8,
    }
    derive_metrics(row)
    return row


def test_timeline_validation_allows_streaming_llm_to_finish_after_first_audio():
    row = _row("streaming")
    assert row["response_latency_ms"] == pytest.approx(1800.0)
    assert validate_timeline(row) == []


def test_timeline_validation_rejects_negative_or_noncausal_measurements():
    row = _row("streaming")
    row["first_tts_ready_ts"] = 2.1
    derive_metrics(row)
    problems = validate_timeline(row)
    assert any("non-monotonic" in problem for problem in problems)
    assert any("first_tts_ms" in problem for problem in problems)


def test_paired_difference_is_streaming_minus_sequential():
    sequential = {
        "success": True,
        "pair_id": "a_r01",
        "input_id": "a",
        "repeat": 1,
        "mode": "sequential",
        "response_latency_ms": 2000.0,
    }
    streaming = {
        **sequential,
        "mode": "streaming",
        "response_latency_ms": 1500.0,
    }
    pairs = paired_differences([streaming, sequential])
    assert pairs[0]["delta_ms"] == -500.0


def test_distribution_includes_required_statistics():
    result = distribution([1, 2, 3, 4])
    assert result["n"] == 4
    assert result["median"] == 2.5
    assert result["mean"] == 2.5
    assert result["stddev"] is not None
    assert result["iqr"] is not None
    assert result["p95"] is not None
