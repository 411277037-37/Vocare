"""Warm end-to-end speech-end to actual first-playback evaluation."""

from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path
from typing import Any, Sequence

import numpy as np

from app.agent import build_agent_executor, build_agent_plan
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.experiments.voice_experiment import PrerecordedHybridListener
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL as DEFAULT_GROQ_MODEL
from app.llm.groq_provider import DEFAULT_SYSTEM_PROMPT, GroqLLMProvider
from app.llm.provider import ConversationHistory
from app.memory.semantic import MemorySemanticRetriever
from app.memory.storage import MemoryStore
from app.personalization.storage import PersonalizationStore
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.grounding import (
    USE_CHAT_ADVICE_CHECK,
    USE_RAG_ANSWER_CHECK,
    USE_RAG_ANSWER_REWRITE,
    ChatAdviceCheck,
    GroundingCheck,
)
from app.rag.retriever import (
    PRODUCTION_RERANKER_DTYPE,
    PRODUCTION_RERANKER_MAX_LENGTH,
    USE_HEALTH_RAG_RERANKER,
    build_health_rag_retriever,
)
from app.rag.storage import DEFAULT_RAG_INDEX, RAGIndexError, RAGStore
from app.reminders.storage import ReminderStore
from app.stt.funasr_streaming_provider import (
    DEFAULT_FUNASR_MODEL,
    DEFAULT_FUNASR_REVISION,
    FunASRStreamingProvider,
)
from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT, HybridStreamingRecognizer
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.vad import SpeechSegmenter
from app.tts.kokoro_provider import DEFAULT_VOICE, KokoroProvider

from .common import (
    append_jsonl,
    bootstrap_median_interval,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)
from .playback import MeasuredAudioStreamPlayer


VOICE_BREAKDOWN_FIELDS = (
    "final_stt_latency_ms",
    "router_decision_ms",
    "agent_context_and_llm_ms",
    "agent_non_llm_ms",
    "llm_generation_ms",
    "agent_complete_to_first_audio_ms",
    "tts_first_audio_ms",
    "speech_end_to_first_audio_ms",
)


def summarize_voice_rows(rows: Sequence[dict[str, Any]]) -> dict[str, Any]:
    return {
        field: latency_statistics(
            row[field] for row in rows if row.get(field) is not None
        )
        for field in VOICE_BREAKDOWN_FIELDS
    }


def paired_voice_differences(rows: Sequence[dict[str, Any]]) -> list[float]:
    differences: list[float] = []
    for pair_index in sorted(
        {int(row["pair_index"]) for row in rows if row.get("pair_index") is not None}
    ):
        pair = {
            str(row["mode"]): row
            for row in rows
            if row.get("pair_index") == pair_index
        }
        if {"sequential", "streaming"}.issubset(pair):
            differences.append(
                float(pair["streaming"]["speech_end_to_first_audio_ms"])
                - float(pair["sequential"]["speech_end_to_first_audio_ms"])
            )
    return differences


async def evaluate_voice_latency(
    audio_paths: Sequence[Path],
    *,
    repeats: int = 1,
    timeout_seconds: float = 120,
    groq_model: str = DEFAULT_GROQ_MODEL,
    rag_index: Path = DEFAULT_RAG_INDEX,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    rag_device: str = "cpu",
    voice: str = DEFAULT_VOICE,
    stream_agent_response: bool = False,
    mode_schedule: Sequence[bool] | None = None,
    output_root: Path = Path("evaluation/results"),
) -> tuple[Path, dict[str, Any]]:
    """Run the real pipeline from a fixed WAV through actual device playback."""
    if not audio_paths:
        raise ValueError("at least one input WAV is required")
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    expected_attempts = len(audio_paths) * repeats
    if mode_schedule is not None and len(mode_schedule) != expected_attempts:
        raise ValueError(
            "mode_schedule length must equal len(audio_paths) * repeats"
        )

    run_dir = create_run_dir(
        (
            "voice_paired_e2e"
            if mode_schedule is not None
            else "voice_streaming_e2e"
            if stream_agent_response
            else "voice_e2e"
        ),
        output_root,
    )
    raw_path = run_dir / "raw.jsonl"
    audio_dir = run_dir / "audio"
    state_dir = run_dir / "databases"
    audio_dir.mkdir()
    state_dir.mkdir()
    write_run_metadata(
        run_dir,
        metric="end_to_end_voice_latency",
        configuration={
            "input_audio": [str(Path(path)) for path in audio_paths],
            "repeats": repeats,
            "timeout_seconds": timeout_seconds,
            "groq_model": groq_model,
            "rag_index": str(rag_index),
            "embedding_model": embedding_model,
            "rag_device": rag_device,
            "voice": voice,
            "stream_agent_response": stream_agent_response,
            "mode_schedule": (
                ["streaming" if mode else "sequential" for mode in mode_schedule]
                if mode_schedule is not None
                else None
            ),
            "comparison_design": (
                "paired/interleaved S1,T1,S2,T2,..."
                if mode_schedule is not None
                else "single mode"
            ),
            "streaming_scope": (
                "paired/interleaved sequential and chat-route final-response streaming"
                if mode_schedule is not None
                else
                "chat route final LLM deltas to sentence-level Kokoro; all "
                "Safety/Router/Decision/Memory stages remain enabled"
                if stream_agent_response
                else "sequential final Agent reply followed by Kokoro"
            ),
            "definition": "Silero VAD speech-end event to first real samples copied by the output callback",
            "excludes": "physical output-device latency after callback submission",
            # Same retrieval and reply checks as app.conversation.agent_voice_cli.
            "health_rag_reranker": USE_HEALTH_RAG_RERANKER,
            "rag_answer_check": USE_RAG_ANSWER_CHECK,
            "rag_answer_rewrite": USE_RAG_ANSWER_REWRITE,
            "chat_advice_check": USE_CHAT_ADVICE_CHECK,
        },
    )

    load_groq_env()
    groq = GroqLLMProvider(model=groq_model)
    groq.validate_configuration()
    store = RAGStore(rag_index)
    metadata = store.metadata()
    if metadata.get("embedding_model") != embedding_model:
        raise RAGIndexError(
            f"RAG index uses {metadata.get('embedding_model')!r}, expected {embedding_model!r}"
        )
    embedder = MultilingualE5Embedder(embedding_model, device=rag_device)
    reranker = None
    if USE_HEALTH_RAG_RERANKER:
        from app.rag.reranker import CrossEncoderReranker

        reranker = CrossEncoderReranker(
            device=rag_device,
            dtype=PRODUCTION_RERANKER_DTYPE,
            max_length=PRODUCTION_RERANKER_MAX_LENGTH,
        )
    retriever = build_health_rag_retriever(
        store, embedder, use_reranker=USE_HEALTH_RAG_RERANKER, reranker=reranker
    )
    check_client = groq.sync_client()
    recognizer = HybridStreamingRecognizer(
        streaming_provider=FunASRStreamingProvider(
            model=DEFAULT_FUNASR_MODEL,
            revision=DEFAULT_FUNASR_REVISION,
            device="cpu",
        ),
        final_provider=MLXWhisperProvider(
            language="zh",
            initial_prompt=TRADITIONAL_CHINESE_PROMPT,
            condition_on_previous_text=False,
            hallucination_silence_threshold=1.0,
        ),
    )
    listener = PrerecordedHybridListener(
        recognizer=recognizer,
        segmenter=SpeechSegmenter(),
    )
    tts = KokoroProvider(voice=voice)

    warm_started = time.perf_counter()
    await listener.load()
    await recognizer.final_provider.transcribe_samples(
        np.zeros(TARGET_SAMPLE_RATE, dtype=np.float32),
        sample_rate=TARGET_SAMPLE_RATE,
    )
    await tts.preload()
    await tts.render_audio("你好。")
    await asyncio.to_thread(embedder.load)
    if reranker is not None:
        await asyncio.to_thread(reranker.load)
    warm_completed = time.perf_counter()
    write_json(
        run_dir / "warmup.json",
        {
            "excluded_from_latency_statistics": True,
            "started_at_perf_counter": warm_started,
            "completed_at_perf_counter": warm_completed,
            "wall_ms": (warm_completed - warm_started) * 1000,
            "funasr_device": recognizer.streaming_device,
            "whisper_device": recognizer.final_device,
            "rag_device": embedder.device,
            "tts_device": tts.device,
        },
    )

    latencies: list[float] = []
    final_latencies: list[float] = []
    streaming_applied_count = 0
    successful_records: list[dict[str, Any]] = []
    attempts = 0
    successes = 0
    try:
        for input_path in (Path(value) for value in audio_paths):
            for repeat in range(1, repeats + 1):
                attempts += 1
                attempt_streaming = (
                    bool(mode_schedule[attempts - 1])
                    if mode_schedule is not None
                    else stream_agent_response
                )
                run_started = time.perf_counter()
                timestamps: dict[str, float] = {}
                record: dict[str, Any] = {
                    "attempt": attempts,
                    "input_audio": str(input_path.resolve()),
                    "repeat": repeat,
                    "status": "ok",
                    "recorded_at": iso_now(),
                    "run_started_at_perf_counter": run_started,
                    "mode": "streaming" if attempt_streaming else "sequential",
                    "pair_index": (
                        (attempts + 1) // 2 if mode_schedule is not None else None
                    ),
                }
                run_state = state_dir / f"run_{attempts:03d}"
                memory_store = MemoryStore(run_state / "memory.sqlite3")
                memory_store.initialize()
                history = ConversationHistory(system_prompt=DEFAULT_SYSTEM_PROMPT)
                executor = build_agent_executor(
                    llm=groq,
                    memory_store=memory_store,
                    rag_retriever=retriever,
                    personalization_store=PersonalizationStore(
                        run_state / "personalization.sqlite3"
                    ),
                    reminder_store=ReminderStore(run_state / "reminders.sqlite3"),
                    conversation_history=history,
                    life_story_retriever=MemorySemanticRetriever(embedder),
                    rag_answer_check=(
                        GroundingCheck(check_client) if USE_RAG_ANSWER_CHECK else None
                    ),
                    rag_answer_rewrite=USE_RAG_ANSWER_REWRITE,
                    chat_advice_check=(
                        ChatAdviceCheck(check_client) if USE_CHAT_ADVICE_CHECK else None
                    ),
                )
                players: list[MeasuredAudioStreamPlayer] = []

                def player_factory(sample_rate: int, *, prebuffer_ms: float = 0.0):
                    player = MeasuredAudioStreamPlayer(
                        sample_rate,
                        prebuffer_ms=prebuffer_ms,
                    )
                    players.append(player)
                    return player

                pipeline = AgentVoicePipeline(
                    listener=listener,
                    executor=executor,
                    tts=tts,
                    history=history,
                    memory=None,
                    planner=build_agent_plan,
                    output_dir=audio_dir / f"run_{attempts:03d}",
                    playback_cooldown_ms=0,
                    barge_in_enabled=False,
                    player_factory=player_factory,
                    stream_agent_response=attempt_streaming,
                )
                try:
                    listener.set_audio(input_path)

                    def on_final(_text: str, _verification: Any) -> None:
                        timestamps["final_transcript_at"] = time.perf_counter()

                    def on_plan(_plan: dict[str, Any]) -> None:
                        timestamps["plan_ready_at"] = time.perf_counter()

                    def on_agent_result(_result: Any) -> None:
                        timestamps["agent_result_at"] = time.perf_counter()

                    result = await asyncio.wait_for(
                        pipeline.run_turn(
                            asyncio.Event(),
                            on_final=on_final,
                            on_plan=on_plan,
                            on_agent_result=on_agent_result,
                        ),
                        timeout=timeout_seconds,
                    )
                    if result is None or listener.vad_end_at is None:
                        raise RuntimeError("Voice pipeline produced no completed turn")
                    if not players or players[-1].first_output_at is None:
                        raise RuntimeError("Output callback emitted no real audio")
                    first_audio_at = players[-1].first_output_at
                    final_at = timestamps.get("final_transcript_at")
                    plan_at = timestamps.get("plan_ready_at")
                    agent_at = timestamps.get("agent_result_at")
                    e2e_ms = (first_audio_at - listener.vad_end_at) * 1000
                    final_ms = (
                        (final_at - listener.vad_end_at) * 1000
                        if final_at is not None
                        else None
                    )
                    latencies.append(e2e_ms)
                    if final_ms is not None:
                        final_latencies.append(final_ms)
                    successes += 1
                    decision = result.agent.decision or {}
                    streaming_applied = bool(
                        attempt_streaming
                        and result.agent.route == "chat"
                        and not decision.get("use_rag")
                        and not decision.get("use_health_state")
                        and decision.get("tool") is None
                    )
                    streaming_applied_count += int(streaming_applied)
                    record.update(
                        {
                            "speech_end_at_perf_counter": listener.vad_end_at,
                            "final_transcript_at_perf_counter": final_at,
                            "plan_ready_at_perf_counter": plan_at,
                            "agent_result_at_perf_counter": agent_at,
                            "first_audio_at_perf_counter": first_audio_at,
                            "final_stt_latency_ms": final_ms,
                            "speech_end_to_first_audio_ms": e2e_ms,
                            "first_audio_measurement": "sounddevice output callback copied real samples",
                            "final_text": result.final_text,
                            "route": result.agent.route,
                            "streaming_requested": attempt_streaming,
                            "streaming_applied": streaming_applied,
                            "assistant_text": result.agent.text,
                            "planning_ms": result.latency.planning_ms,
                            "agent_execution_ms": result.latency.agent_execution_ms,
                            "retrieval_ms": result.latency.retrieval_ms,
                            "llm_generation_ms": result.latency.llm_generation_ms,
                            "tts_generation_ms": result.latency.tts_generation_ms,
                            "tts_first_audio_ms": result.latency.tts_first_audio_ms,
                            "output_audio": str(result.audio_path.resolve()),
                            "audio_duration_ms": result.audio_duration_ms,
                            "router_decision_ms": (
                                (plan_at - final_at) * 1000
                                if plan_at is not None and final_at is not None
                                else None
                            ),
                            "agent_context_and_llm_ms": (
                                (agent_at - plan_at) * 1000
                                if agent_at is not None and plan_at is not None
                                else None
                            ),
                            "agent_non_llm_ms": (
                                max(
                                    0.0,
                                    (agent_at - plan_at) * 1000
                                    - result.latency.llm_generation_ms,
                                )
                                if agent_at is not None and plan_at is not None
                                else None
                            ),
                            "agent_complete_to_first_audio_ms": (
                                (first_audio_at - agent_at) * 1000
                                if agent_at is not None
                                else None
                            ),
                            "first_audio_before_agent_complete": (
                                first_audio_at < agent_at
                                if agent_at is not None
                                else None
                            ),
                        }
                    )
                    successful_records.append(record)
                except Exception as exc:
                    record.update(
                        {
                            "status": "error",
                            "error_type": type(exc).__name__,
                            "error": str(exc),
                        }
                    )
                finally:
                    record["run_completed_at_perf_counter"] = time.perf_counter()
                    append_jsonl(raw_path, record)
    finally:
        await listener.close()
        await groq.close()
        tts.close()

    by_mode = {
        mode: {
            "n": len(rows),
            "latency_breakdown_ms": summarize_voice_rows(rows),
            "speech_end_to_first_audio_median_ci95": bootstrap_median_interval(
                row["speech_end_to_first_audio_ms"] for row in rows
            ),
        }
        for mode in ("sequential", "streaming")
        if (rows := [row for row in successful_records if row["mode"] == mode])
    }
    paired_differences = (
        paired_voice_differences(successful_records)
        if mode_schedule is not None
        else []
    )

    summary = {
        "metric": "end_to_end_voice_latency",
        "completed_at": iso_now(),
        "attempts": attempts,
        "successes": successes,
        "failures": attempts - successes,
        "stream_agent_response": (
            stream_agent_response if mode_schedule is None else None
        ),
        "comparison_design": (
            "paired/interleaved" if mode_schedule is not None else "single mode"
        ),
        "streaming_applied_count": streaming_applied_count,
        "speech_end_to_first_audio_ms": latency_statistics(latencies),
        "speech_end_to_first_audio_median_ci95": bootstrap_median_interval(
            latencies
        ),
        "final_stt_latency_ms": latency_statistics(final_latencies),
        "latency_breakdown_ms": summarize_voice_rows(successful_records),
        "by_mode": by_mode,
        "paired_difference_streaming_minus_sequential_ms": (
            latency_statistics(paired_differences)
            if mode_schedule is not None
            else None
        ),
        "paired_difference_median_ci95": (
            bootstrap_median_interval(paired_differences)
            if mode_schedule is not None
            else None
        ),
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", nargs="+", type=Path, help="mono PCM16 16 kHz WAV")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--groq-model", default=DEFAULT_GROQ_MODEL)
    parser.add_argument("--rag-index", type=Path, default=DEFAULT_RAG_INDEX)
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--rag-device", choices=("cpu", "mps"), default="cpu")
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument(
        "--stream-agent-response",
        action="store_true",
        help=(
            "stream chat-route final Agent LLM deltas into sentence-level Kokoro; "
            "other routes retain the sequential path"
        ),
    )
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = asyncio.run(
        evaluate_voice_latency(
            args.audio,
            repeats=args.repeat,
            timeout_seconds=args.timeout,
            groq_model=args.groq_model,
            rag_index=args.rag_index,
            embedding_model=args.embedding_model,
            rag_device=args.rag_device,
            voice=args.voice,
            stream_agent_response=args.stream_agent_response,
            output_root=args.output_root,
        )
    )
    print(f"Results: {run_dir.resolve()}")
    print(f"Speech end -> first audio (ms): {summary['speech_end_to_first_audio_ms']}")
    return 0 if summary["failures"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
