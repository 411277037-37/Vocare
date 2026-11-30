"""Controlled comparison of the three voice-response modes, with mocked models.

This is an **architecture** measurement, not a latency benchmark. The LLM and
TTS are deterministic simulators with fixed per-token and per-clause delays, so
the numbers below describe *when the pipeline is able to start speaking* given
identical model speed — they say nothing about real Groq or Kokoro latency and
must never be quoted as human-perceived latency.

Modes compared on identical input:
  A. sequential          — whole reply generated, then synthesized
  B. streaming           — clause-level synthesis, barge-in disabled
  C. streaming_barge_in  — clause-level synthesis with barge-in armed

Plus repeated barge-in trials measuring cancellation behaviour and cleanup.
"""

from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path
from typing import Any

import numpy as np

from app.agent.executor import AgentExecutor
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.conversation.hybrid_listener import FastPathUtterance
from app.conversation.turn_cancellation import latency_summary
from app.llm.provider import (
    ConversationHistory,
    LLMChunk,
    LLMReply,
    StreamingLLMProvider,
)
from app.stt.schemas import HybridSTTResult
from app.tts.schemas import RenderedAudio

from .common import (
    append_jsonl,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)


# One fixed reply, split into the clauses a real chunker would produce.
SCRIPT = ("好的，我知道了。", "我可以幫你安排。", "這件事情我會記得。")
# The follow-up turn after a barge-in must say something distinguishable, or a
# legitimate re-answer looks identical to leaked audio from the cancelled turn.
FOLLOW_UP_SCRIPT = ("我在聽，你接著說。",)
TOKEN_DELAY_MS = 40.0
RENDER_DELAY_MS = 60.0
DEFAULT_BARGE_IN_TRIALS = 20


def _audio() -> RenderedAudio:
    return RenderedAudio(
        samples=np.full(2_400, 0.1, dtype=np.float32),
        sample_rate=24_000,
        processing_ms=RENDER_DELAY_MS,
        peak_memory_mb=20.0,
    )


class SimulatedStreamingLLM(StreamingLLMProvider):
    """Emits each clause after a fixed delay, optionally pausing mid-reply."""

    def __init__(self, *, gate=None, gate_after=None, released=None):
        self.gate = gate
        self.gate_after = gate_after
        self.released = released
        self.streams: list[list[str]] = []
        self.closed = 0
        self.cancelled = 0

    async def generate(self, messages):
        # Sequential baseline: nothing can be spoken until the whole reply exists.
        await asyncio.sleep(len(SCRIPT) * TOKEN_DELAY_MS / 1000)
        return LLMReply("".join(SCRIPT), "simulated", len(SCRIPT) * TOKEN_DELAY_MS)

    def stream_generate(self, messages):
        gated = len(self.streams) == 0
        script = SCRIPT if gated else FOLLOW_UP_SCRIPT
        emitted: list[str] = []
        self.streams.append(emitted)

        async def chunks():
            try:
                for index, text in enumerate(script):
                    if gated and self.gate_after is not None and index == self.gate_after:
                        if self.released is not None:
                            self.released.set()
                        if self.gate is not None:
                            await self.gate.wait()
                    await asyncio.sleep(TOKEN_DELAY_MS / 1000)
                    emitted.append(text)
                    yield LLMChunk(
                        text=text,
                        model="simulated",
                        sequence=index,
                        is_final=False,
                        processing_ms=TOKEN_DELAY_MS * (index + 1),
                        time_to_first_token_ms=TOKEN_DELAY_MS,
                    )
                yield LLMChunk(
                    text="",
                    model="simulated",
                    sequence=len(script),
                    is_final=True,
                    processing_ms=TOKEN_DELAY_MS * len(script),
                    time_to_first_token_ms=TOKEN_DELAY_MS,
                    completion_tokens=len(script),
                    finish_reason="stop",
                )
            except asyncio.CancelledError:
                self.cancelled += 1
                raise
            finally:
                self.closed += 1

        return chunks()


class SimulatedTTS:
    device = "simulated"

    def __init__(self, *, ready=None, ready_on=None):
        self.spoken: list[str] = []
        self.ready = ready
        self.ready_on = ready_on
        self.closed = False

    async def render_audio(self, text):
        await asyncio.sleep(RENDER_DELAY_MS / 1000)
        self.spoken.append(text)
        if self.ready is not None and (self.ready_on is None or text == self.ready_on):
            self.ready.set()
        return _audio()

    def close(self):
        self.closed = True


class SimulatedPlayer:
    instances: list["SimulatedPlayer"] = []

    def __init__(self, sample_rate, prebuffer_ms=0.0):
        self.sample_rate = sample_rate
        self.parts: list[Any] = []
        self.started = False
        self.stop_count = 0
        self.first_output_at = None
        self.underrun_count = 0
        self.underrun_ms = 0.0
        type(self).instances.append(self)

    def write(self, samples):
        self.parts.append(np.asarray(samples).copy())

    def start(self):
        self.started = True
        self.first_output_at = time.perf_counter()

    def mark_source_finished(self):
        pass

    def wait_until_drained(self):
        return True

    def stop(self):
        self.stop_count += 1
        self.parts.clear()


class SimulatedRecognizer:
    def __init__(self, mapping):
        self.mapping = mapping

    async def verify(self, audio, *, partial_text, sample_rate):
        return HybridSTTResult(
            text=self.mapping[partial_text],
            partial_text=partial_text,
            source="mlx_whisper",
            language="zh",
            model="simulated",
            device="cpu",
            audio_duration_ms=1000.0,
            processing_ms=10.0,
        )

    async def close(self):
        return None


class SimulatedListener:
    def __init__(self, recognizer, first, interruption=None, *, cue=None):
        self.recognizer = recognizer
        self.first = first
        self.interruption = interruption
        self.cue = cue
        self.listen_count = 0

    async def listen(self, stop_event, **callbacks):
        self.listen_count += 1
        if self.listen_count == 1:
            return self.first
        if self.listen_count == 2 and self.interruption is not None:
            if self.cue is not None:
                await self.cue.wait()
            if callbacks.get("on_speech_start"):
                callbacks["on_speech_start"]()
            await asyncio.sleep(0.005)
            if callbacks.get("on_speech_end"):
                callbacks["on_speech_end"]()
            return self.interruption
        await stop_event.wait()
        return None

    def stop(self):
        return None

    async def close(self):
        await self.recognizer.close()


def _utterance(text: str) -> FastPathUtterance:
    return FastPathUtterance(
        samples=np.ones(16_000, dtype=np.float32),
        sample_rate=16_000,
        speech_end_at=time.perf_counter(),
        fast_text=text,
        fast_commit_ms=20.0,
        funasr_processing_ms=30.0,
    )


def _chat_plan(_text: str) -> dict:
    return {
        "status": "ready",
        "safety": {"triggered": False},
        "route": "chat",
        "router_reason": "evaluation",
        "decision": {
            "use_memory": False,
            "use_health_state": False,
            "use_rag": False,
            "tool": None,
            "reason": "evaluation",
        },
    }


async def _run_mode(mode: str, output_dir: Path) -> dict[str, Any]:
    import app.tts.kokoro_streaming as streaming_module

    original_player = streaming_module.AudioStreamPlayer
    streaming_module.AudioStreamPlayer = SimulatedPlayer
    SimulatedPlayer.instances = []
    try:
        llm = SimulatedStreamingLLM()
        tts = SimulatedTTS()
        listener = SimulatedListener(
            SimulatedRecognizer({"原句": "你可以幫我嗎"}), _utterance("原句")
        )
        history = ConversationHistory(system_prompt="sys")
        pipeline = AgentVoicePipeline(
            listener=listener,
            executor=AgentExecutor(llm=llm, conversation_history=history),
            tts=tts,
            history=history,
            planner=_chat_plan,
            output_dir=output_dir,
            playback_cooldown_ms=0,
            stream_agent_response=mode != "sequential",
            barge_in_enabled=mode == "streaming_barge_in",
            barge_in_confirm_ms=180.0,
        )
        started = time.perf_counter()
        result = await pipeline.run_turn(asyncio.Event())
        wall_ms = (time.perf_counter() - started) * 1000
        turn = pipeline.last_turn
        return {
            "mode": mode,
            "completed": result is not None,
            "turn_state": turn.state if turn else None,
            "wall_ms": wall_ms,
            "speech_end_to_first_audio_ms": (
                result.latency.speech_end_to_first_audio_ms if result else None
            ),
            "first_sentence_ready_ms": (
                latency_summary(turn)["first_sentence_ready_ms"] if turn else None
            ),
            "clauses_spoken": list(tts.spoken),
            "history_committed": len(history.turns),
            "streams_closed": llm.closed,
        }
    finally:
        streaming_module.AudioStreamPlayer = original_player


async def _run_barge_in_trial(index: int, output_dir: Path) -> dict[str, Any]:
    import app.tts.kokoro_streaming as streaming_module

    original_player = streaming_module.AudioStreamPlayer
    streaming_module.AudioStreamPlayer = SimulatedPlayer
    SimulatedPlayer.instances = []
    try:
        gate = asyncio.Event()
        released = asyncio.Event()
        audio_ready = asyncio.Event()
        llm = SimulatedStreamingLLM(gate=gate, gate_after=1, released=released)
        tts = SimulatedTTS(ready=audio_ready, ready_on=SCRIPT[0])
        listener = SimulatedListener(
            SimulatedRecognizer({"原句": "你可以幫我嗎", "插話": "等一下"}),
            _utterance("原句"),
            _utterance("插話"),
            cue=audio_ready,
        )
        history = ConversationHistory(system_prompt="sys")
        pipeline = AgentVoicePipeline(
            listener=listener,
            executor=AgentExecutor(llm=llm, conversation_history=history),
            tts=tts,
            history=history,
            planner=_chat_plan,
            output_dir=output_dir,
            playback_cooldown_ms=0,
            stream_agent_response=True,
            barge_in_enabled=True,
            barge_in_confirm_ms=0.0,
        )
        result = await pipeline.run_turn(asyncio.Event())
        gate.set()
        await asyncio.sleep(0)
        turn = pipeline.turns[0] if pipeline.turns else None
        # The interrupted turn is the one whose player was torn down first.
        interrupted_player = SimulatedPlayer.instances[0]
        leaked = [
            task
            for task in asyncio.all_tasks()
            if task is not asyncio.current_task() and not task.done()
        ]
        return {
            "trial": index,
            "interruption_became_next_turn": bool(
                result is not None and result.final_text == "等一下"
            ),
            "barge_in_count": result.barge_in_count if result else 0,
            "interrupted_stream_clauses": len(llm.streams[0]),
            "clauses_after_cancellation": [
                clause for clause in tts.spoken if clause in SCRIPT[1:]
            ],
            "playback_stopped": interrupted_player.stop_count >= 1,
            "playback_queue_cleared": interrupted_player.parts == [],
            "streams_closed": llm.closed,
            "pending_tasks": len(leaked),
            "history_rows": len(history.turns),
        }
    finally:
        streaming_module.AudioStreamPlayer = original_player


def evaluate_voice_cancellation(
    *,
    output_root: Path = Path("evaluation/results"),
    barge_in_trials: int = DEFAULT_BARGE_IN_TRIALS,
) -> tuple[Path, dict[str, Any]]:
    run_dir = create_run_dir("voice_cancellation", output_root)
    raw_path = run_dir / "raw.jsonl"
    audio_dir = run_dir / "audio"
    audio_dir.mkdir()
    write_run_metadata(
        run_dir,
        metric="voice_cancellation_architecture",
        configuration={
            "modes": ["sequential", "streaming", "streaming_barge_in"],
            "script_clauses": list(SCRIPT),
            "simulated_token_delay_ms": TOKEN_DELAY_MS,
            "simulated_render_delay_ms": RENDER_DELAY_MS,
            "barge_in_trials": barge_in_trials,
            "claim": (
                "architecture comparison with simulated LLM/TTS delays; not a "
                "latency benchmark and not human-perceived latency"
            ),
        },
    )

    modes: list[dict[str, Any]] = []
    for mode in ("sequential", "streaming", "streaming_barge_in"):
        record = asyncio.run(_run_mode(mode, audio_dir))
        record["recorded_at"] = iso_now()
        append_jsonl(raw_path, record)
        modes.append(record)

    trials: list[dict[str, Any]] = []
    for index in range(1, barge_in_trials + 1):
        record = asyncio.run(_run_barge_in_trial(index, audio_dir))
        record["recorded_at"] = iso_now()
        append_jsonl(raw_path, record)
        trials.append(record)

    by_mode = {record["mode"]: record for record in modes}
    successes = sum(trial["interruption_became_next_turn"] for trial in trials)
    summary = {
        "metric": "voice_cancellation_architecture",
        "completed_at": iso_now(),
        "interpretation": (
            "Mocked LLM and TTS with fixed delays. These numbers compare when "
            "each architecture can begin speaking under identical simulated "
            "model speed. They are not Groq or Kokoro latency and are not a "
            "human-perceived latency claim."
        ),
        "modes": {
            name: {
                "completed": record["completed"],
                "turn_state": record["turn_state"],
                "speech_end_to_first_audio_ms": record["speech_end_to_first_audio_ms"],
                "clauses_spoken": len(record["clauses_spoken"]),
                "history_committed": record["history_committed"],
            }
            for name, record in by_mode.items()
        },
        "streaming_vs_sequential_first_audio_ms": (
            by_mode["sequential"]["speech_end_to_first_audio_ms"]
            - by_mode["streaming"]["speech_end_to_first_audio_ms"]
            if by_mode["sequential"]["speech_end_to_first_audio_ms"] is not None
            and by_mode["streaming"]["speech_end_to_first_audio_ms"] is not None
            else None
        ),
        "barge_in": {
            "trials": len(trials),
            "interruption_became_next_turn": successes,
            "success_rate": round(successes / len(trials), 4) if trials else None,
            "trials_with_clauses_played_after_cancellation": sum(
                bool(trial["clauses_after_cancellation"]) for trial in trials
            ),
            "trials_with_playback_stopped": sum(
                trial["playback_stopped"] for trial in trials
            ),
            "trials_with_queue_cleared": sum(
                trial["playback_queue_cleared"] for trial in trials
            ),
            "trials_with_pending_tasks": sum(
                bool(trial["pending_tasks"]) for trial in trials
            ),
            "interrupted_stream_clause_count": latency_statistics(
                [trial["interrupted_stream_clauses"] for trial in trials]
            ),
            "history_rows_per_trial": sorted(
                {trial["history_rows"] for trial in trials}
            ),
        },
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    parser.add_argument("--trials", type=int, default=DEFAULT_BARGE_IN_TRIALS)
    args = parser.parse_args()
    run_dir, summary = evaluate_voice_cancellation(
        output_root=args.output_root,
        barge_in_trials=args.trials,
    )
    print(f"Results: {run_dir.resolve()}")
    for name, record in summary["modes"].items():
        print(
            f"  {name:20} first audio "
            f"{record['speech_end_to_first_audio_ms']:.0f} ms "
            f"(simulated), clauses={record['clauses_spoken']}"
        )
    barge_in = summary["barge_in"]
    print(
        f"  barge-in: {barge_in['interruption_became_next_turn']}/"
        f"{barge_in['trials']} became the next turn, "
        f"{barge_in['trials_with_clauses_played_after_cancellation']} leaked audio, "
        f"{barge_in['trials_with_pending_tasks']} left pending tasks"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
