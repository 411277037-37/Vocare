"""Run the complete Safety/Router/Agent AI Companion voice loop."""

from __future__ import annotations

import argparse
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any
import asyncio
import contextlib
import math
import signal
import sys
import time
from pathlib import Path

from app.agent import (
    AgentDecisionError,
    AgentExecutionError,
    RouterError,
    SafetyCheckError,
    build_agent_executor,
    make_unified_agent_planner,
)
from app.audio.live_recorder import LiveAudioRecorder
from app.audio.macos_aec import (
    MacOSAECError,
    MacOSAECStreamPlayer,
    MacOSAECLiveAudioRecorder,
    MacOSVoiceIOClient,
)
from app.audio.recorder import AudioRecordingError
from app.audio.stream_player import AudioPlaybackError
from app.decision_trace import (
    DEFAULT_DECISION_TRACE_DB,
    DecisionTraceRecorder,
    DecisionTraceStore,
)
from app.llm.env import load_groq_env
from app.llm.groq_provider import (
    DEFAULT_MODEL as DEFAULT_GROQ_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    GroqLLMProvider,
)
from app.llm.provider import ConversationHistory, LLMError
from app.memory.context import DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET
from app.memory.runtime import (
    DEFAULT_MEMORY_IDLE_SECONDS,
    PRODUCTION_MEMORY_IDLE_SECONDS,
    ConversationMemoryRuntime,
)
from app.memory.semantic import (
    DEFAULT_MEMORY_RELATION_MIN_SCORE,
    DEFAULT_MEMORY_RELATION_TOP_K,
    MemorySemanticRetriever,
)
from app.memory.storage import DEFAULT_MEMORY_DB, MemoryStore
from app.personalization.storage import (
    DEFAULT_PERSONALIZATION_DB,
    PersonalizationStore,
)
from app.rag.embedder import (
    DEFAULT_EMBEDDING_MODEL,
    EmbeddingError,
    MultilingualE5Embedder,
)
from app.rag.grounding import (
    USE_CHAT_ADVICE_CHECK,
    USE_RAG_ANSWER_CHECK,
    USE_RAG_ANSWER_REWRITE,
    ChatAdviceCheck,
    GroundingCheck,
)
from app.agent.loneliness import USE_LONELINESS_JUDGE, LonelinessJudge
from app.rag.rewrite import (
    USE_EVERYDAY_QUESTION_FALLBACK,
    USE_FOLLOWUP_PROPOSAL,
    USE_HEALTH_RAG_REWRITE,
    HealthQueryRewriter,
    HealthQuestionJudge,
)
from app.rag.retriever import (
    PRODUCTION_RERANKER_DTYPE,
    PRODUCTION_RERANKER_MAX_LENGTH,
    USE_HEALTH_RAG_RERANKER,
    build_health_rag_retriever,
)
from app.rag.corpus import active_index
from app.rag.storage import RAGIndexError, RAGStore
from app.reminders.notifier import MacOSNotificationNotifier
from app.reminders.scheduler import ReminderScheduler
from app.reminders.storage import DEFAULT_REMINDER_DB, ReminderStore
from app.reminders.tools import ReminderTools
from app.stt.funasr_streaming_provider import (
    DEFAULT_FUNASR_MODEL,
    DEFAULT_FUNASR_REVISION,
    FunASRStreamingProvider,
)
from app.stt.hybrid_streaming import (
    TRADITIONAL_CHINESE_PROMPT,
    HybridStreamingRecognizer,
)
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.provider import STTError
from app.stt.vad import (
    DEFAULT_SILENCE_DURATION_MS,
    DEFAULT_SPEECH_PAD_MS,
    DEFAULT_SPEECH_THRESHOLD,
    SpeechSegmenter,
    VADUnavailableError,
)
from app.tts.kokoro_provider import (
    DEFAULT_VOICE,
    MAX_SPEED,
    MIN_SPEED,
    KokoroProvider,
)
from app.tts.provider import TTSError

from .agent_voice_pipeline import (
    DEFAULT_BARGE_IN_CONFIRM_MS,
    DEFAULT_PLAYBACK_COOLDOWN_MS,
    AgentVoicePipeline,
)
from .echo_gate import DEFAULT_ECHO_GATE_MARGIN_DB, EchoAwareGate
from .hybrid_listener import HybridMicrophoneListener


def echo_gate_for(args: argparse.Namespace) -> EchoAwareGate | None:
    """The playback-aware gate applies only where echo can reach the microphone.

    With headphones there is no acoustic path from the speaker to the mic, so
    any sustained speech is the user and the original behaviour is kept.
    """
    if not getattr(args, "speaker_barge_in", False) or getattr(args, "no_echo_gate", False):
        return None
    return EchoAwareGate(margin_db=args.echo_gate_db)


def report_turn(result) -> None:
    agent = result.agent
    latency = result.latency
    decision = agent.decision or {}
    print("\nTurn result")
    print("--------------------------")
    print(f"STT source               {result.stt_source}")
    print(f"Agent status             {agent.status}")
    print(f"Route                    {agent.route or 'safety-stop'}")
    print(
        "Capabilities             "
        f"memory={decision.get('use_memory', False)}, "
        f"health={decision.get('use_health_state', False)}, "
        f"rag={decision.get('use_rag', False)}, "
        f"tool={decision.get('tool')}"
    )
    if agent.tool_result is not None:
        print(
            f"Tool                     {agent.tool_result.tool} "
            f"({'success' if agent.tool_result.success else 'failed'})"
        )
    if agent.personalization_selection is not None:
        print(
            "LinUCB strategy          "
            f"{agent.personalization_selection.action}"
        )
    print(f"Memory recalled          {agent.memory_count}")
    print(f"RAG sources              {len(agent.sources)}")
    print("\nLatency")
    print("--------------------------")
    print(f"Final MLX Whisper        {latency.final_stt_ms:.0f} ms")
    print(f"Safety/Router/Decision   {latency.planning_ms:.0f} ms")
    print(f"Agent execution          {latency.agent_execution_ms:.0f} ms")
    print(f"  RAG retrieval          {latency.retrieval_ms:.0f} ms")
    print(f"  Final LLM generation   {latency.llm_generation_ms:.0f} ms")
    print(f"Kokoro generation        {latency.tts_generation_ms:.0f} ms")
    print(f"Kokoro first playback    {latency.tts_first_audio_ms:.0f} ms")
    print(
        f"Speech end → first audio {latency.speech_end_to_first_audio_ms:.0f} ms"
    )
    print(f"Audio duration           {result.audio_duration_ms / 1000:.2f} s")
    print(f"TTS sentence chunks      {result.tts_sentence_count}")
    print(f"Barge-ins                {result.barge_in_count}")
    print(
        f"Playback underruns       {result.playback_underrun_count} "
        f"({result.playback_underrun_ms:.0f} ms)"
    )
    print(f"Audio path               {result.audio_path}")


def cleanup_turn_audio(audio_path: str | Path, *, keep_audio: bool) -> bool:
    """Delete a completed reply WAV unless the operator opted into retention."""
    if keep_audio:
        return False
    path = Path(audio_path)
    try:
        path.unlink()
    except FileNotFoundError:
        return False
    return True


@dataclass(slots=True)
class VoiceStack:
    """Every long-lived object one voice session needs.

    Extracted verbatim from `run()` so the hardware evaluation harness builds
    the *same* objects the product builds, rather than a look-alike copy that
    could drift away from what ships.
    """

    pipeline: AgentVoicePipeline
    history: ConversationHistory
    memory: ConversationMemoryRuntime
    memory_store: MemoryStore
    executor: Any
    reminder_store: ReminderStore
    reminder_scheduler: ReminderScheduler
    personalization_store: PersonalizationStore
    embedder: MultilingualE5Embedder
    recognizer: HybridStreamingRecognizer
    groq: GroqLLMProvider
    expired_at_startup: int
    recalled_count: int
    uses_speaker_aec: bool
    decision_trace_store: DecisionTraceStore | None = None
    decision_trace_recorder: DecisionTraceRecorder | None = None
    rag_reranker: Any | None = None


def build_voice_stack(
    args: argparse.Namespace,
    *,
    on_turn_event: Callable[[str], None] | None = None,
    on_turn_start: Callable[[Any], None] | None = None,
) -> VoiceStack:
    """Build the production voice stack from parsed CLI arguments."""
    load_groq_env()
    microphone: int | str | None = args.device
    if isinstance(microphone, str) and microphone.isdigit():
        microphone = int(microphone)

    groq = GroqLLMProvider(model=args.groq_model, require_explicit_finish_reason=True)
    groq.validate_configuration()
    history = ConversationHistory(system_prompt=args.system_prompt)
    memory_store = MemoryStore(args.memory_db)
    # Memory relation matching and Health RAG use the same multilingual-E5
    # checkpoint. Share one lazy-loaded instance so the full voice runtime does
    # not keep two copies of the model in unified memory.
    embedder = MultilingualE5Embedder(
        args.embedding_model,
        device=args.rag_device,
    )
    memory = ConversationMemoryRuntime(
        store=memory_store,
        history=history,
        base_system_prompt=args.system_prompt,
        idle_seconds=args.memory_idle_seconds,
        token_budget=args.memory_token_budget,
        retriever=(
            None
            if args.no_memory_semantic_retrieval
            else MemorySemanticRetriever(
                embedder,
                top_k=args.memory_relation_top_k,
                min_score=args.memory_relation_min_score,
            )
        ),
        on_status=lambda message: print(f"\n[Memory] {message}", flush=True),
    )
    expired_at_startup, recalled_count = memory.initialize()

    rag_store = RAGStore(args.rag_index)
    metadata = rag_store.metadata()
    if not metadata.get("embedding_model"):
        raise RAGIndexError(
            "RAG index is empty. Run `python -m app.rag.cli build --offline` first."
        )
    if metadata["embedding_model"] != args.embedding_model:
        raise RAGIndexError(
            f"RAG index uses {metadata['embedding_model']}, but the Voice Loop "
            f"requested {args.embedding_model}"
        )
    use_reranker = getattr(args, "rag_reranker", USE_HEALTH_RAG_RERANKER)
    reranker = None
    if use_reranker:
        from app.rag.reranker import CrossEncoderReranker

        reranker = CrossEncoderReranker(
            device=args.rag_device,
            dtype=PRODUCTION_RERANKER_DTYPE,
            max_length=PRODUCTION_RERANKER_MAX_LENGTH,
        )
    rag_retriever = build_health_rag_retriever(
        rag_store, embedder, use_reranker=use_reranker, reranker=reranker
    )
    reminder_store = ReminderStore(args.reminder_db)
    reminder_tools = ReminderTools(reminder_store)
    personalization_store = PersonalizationStore(args.personalization_db)
    decision_trace_store = DecisionTraceStore(
        getattr(args, "decision_trace_db", DEFAULT_DECISION_TRACE_DB)
    )
    decision_trace_recorder = DecisionTraceRecorder(decision_trace_store)
    # The same reply checks as the web and text entrypoints. A checked chat
    # reply is spoken whole after its check, so it is no longer streamed.
    check_client = groq.sync_client()
    chat_check = ChatAdviceCheck(check_client) if getattr(args, "chat_advice_check", USE_CHAT_ADVICE_CHECK) else None
    if callable(getattr(chat_check, "rewrite", None)):
        chat_check.rewrite_enabled = True
    executor = build_agent_executor(
        llm=groq,
        memory_store=memory_store,
        rag_retriever=rag_retriever,
        personalization_store=personalization_store,
        reminder_store=reminder_store,
        reminder_tools=reminder_tools,
        conversation_history=history,
        memory_token_budget=args.memory_token_budget,
        life_story_retriever=(
            None
            if args.no_memory_semantic_retrieval
            else MemorySemanticRetriever(embedder)
        ),
        rag_query_rewriter=(
            HealthQueryRewriter(check_client, model=args.groq_model)
            if getattr(args, "rag_rewrite", USE_HEALTH_RAG_REWRITE)
            else None
        ),
        rag_answer_check=(
            GroundingCheck(check_client)
            if getattr(args, "rag_answer_check", USE_RAG_ANSWER_CHECK)
            else None
        ),
        rag_answer_rewrite=getattr(args, "rag_answer_rewrite", USE_RAG_ANSWER_REWRITE),
        chat_advice_check=chat_check,
        health_question_judge=(
            HealthQuestionJudge(check_client)
            if getattr(args, "everyday_fallback", USE_EVERYDAY_QUESTION_FALLBACK)
            else None
        ),
        health_question_proposer=(
            HealthQueryRewriter(check_client, model=args.groq_model)
            if getattr(args, "followup_proposal", USE_FOLLOWUP_PROPOSAL)
            and not getattr(args, "rag_rewrite", USE_HEALTH_RAG_REWRITE)
            else None
        ),
        loneliness_judge=(
            LonelinessJudge(check_client) if getattr(args, "loneliness_judge", USE_LONELINESS_JUDGE) else None
        ),
    )

    recognizer = HybridStreamingRecognizer(
        streaming_provider=FunASRStreamingProvider(
            model=args.funasr_model,
            revision=args.funasr_revision,
            device="cpu",
        ),
        final_provider=MLXWhisperProvider(
            model=args.whisper_model,
            language="zh",
            initial_prompt=TRADITIONAL_CHINESE_PROMPT,
            condition_on_previous_text=False,
            hallucination_silence_threshold=1.0,
        ),
    )
    player_factory = None
    if args.speaker_barge_in:
        voice_io = MacOSVoiceIOClient()
        recorder = MacOSAECLiveAudioRecorder(
            voice_io,
            max_duration_seconds=args.max_duration,
        )

        def player_factory(sample_rate, *, prebuffer_ms=0.0):
            return MacOSAECStreamPlayer(
                voice_io,
                sample_rate,
                prebuffer_ms=prebuffer_ms,
            )

    else:
        recorder = LiveAudioRecorder(
            device=microphone,
            max_duration_seconds=args.max_duration,
        )

    listener = HybridMicrophoneListener(
        recognizer=recognizer,
        recorder=recorder,
        segmenter=SpeechSegmenter(
            threshold=args.vad_threshold,
            silence_duration_ms=args.silence_duration,
            speech_pad_ms=args.speech_pad,
        ),
    )
    pipeline = AgentVoicePipeline(
        listener=listener,
        executor=executor,
        tts=KokoroProvider(voice=args.voice, speed=args.speed),
        history=history,
        memory=memory,
        planner=make_unified_agent_planner(
            client=groq.sync_client(),
            model=args.groq_model,
            reminder_update_route_guard=reminder_tools.should_guard_update_route,
            reminder_confirmation_route_guard=reminder_tools.should_guard_cancel_answer,
            reminder_completion_guard=reminder_tools.can_complete_incomplete_request,
            conversation_history=history,
        ),
        output_dir=args.output_dir,
        playback_cooldown_ms=args.playback_cooldown_ms,
        barge_in_enabled=args.barge_in or args.speaker_barge_in,
        barge_in_confirm_ms=args.barge_in_confirm_ms,
        stream_agent_response=args.stream_response,
        on_turn_event=on_turn_event
        or (
            (lambda message: print(f"\n[Turn] {message}", flush=True))
            if args.log_turn_state
            else None
        ),
        on_turn_start=on_turn_start,
        player_factory=player_factory,
        echo_gate=echo_gate_for(args),
        trace_recorder=decision_trace_recorder,
    )
    reminder_scheduler = ReminderScheduler(
        reminder_store,
        MacOSNotificationNotifier(),
        poll_interval_seconds=args.reminder_poll_seconds,
        on_event=lambda message: print(f"\n[Reminder] {message}", flush=True),
    )

    return VoiceStack(
        pipeline=pipeline,
        history=history,
        memory=memory,
        memory_store=memory_store,
        executor=executor,
        reminder_store=reminder_store,
        reminder_scheduler=reminder_scheduler,
        personalization_store=personalization_store,
        embedder=embedder,
        rag_reranker=reranker,
        recognizer=recognizer,
        groq=groq,
        expired_at_startup=expired_at_startup,
        recalled_count=recalled_count,
        uses_speaker_aec=bool(args.speaker_barge_in),
        decision_trace_store=decision_trace_store,
        decision_trace_recorder=decision_trace_recorder,
    )


async def run(args: argparse.Namespace) -> int:
    stack = build_voice_stack(args)
    pipeline = stack.pipeline
    history = stack.history
    memory = stack.memory
    memory.resume_pending()
    reminder_store = stack.reminder_store
    reminder_scheduler = stack.reminder_scheduler
    embedder = stack.embedder
    recognizer = stack.recognizer
    groq = stack.groq
    expired_at_startup = stack.expired_at_startup
    recalled_count = stack.recalled_count

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    command_tasks: set[asyncio.Task] = set()
    stdin_reader_installed = False
    scheduler_task: asyncio.Task | None = None

    async def extract_for_debug() -> None:
        try:
            summary = await memory.extract_now(reason="/extract")
            if summary is None:
                print("\n[Memory] No pending conversation to extract.", flush=True)
        except Exception as exc:
            print(f"\n[Memory] Manual extraction failed: {exc}", file=sys.stderr)

    def read_debug_command() -> None:
        command = sys.stdin.readline().strip().lower()
        if command == "/extract":
            task = asyncio.create_task(
                extract_for_debug(),
                name="memory-manual-extraction",
            )
            command_tasks.add(task)
            task.add_done_callback(command_tasks.discard)
        elif command in {"/quit", "/exit"}:
            stop_event.set()

    with contextlib.suppress(NotImplementedError, OSError, ValueError):
        loop.add_reader(sys.stdin.fileno(), read_debug_command)
        stdin_reader_installed = True

    try:
        print(
            "Loading FunASR, MLX Whisper, Silero VAD, Health RAG and Kokoro...",
            flush=True,
        )
        timings = await pipeline.preload()
        rag_started = time.perf_counter()
        await asyncio.to_thread(embedder.load)
        rag_reranker = getattr(stack, "rag_reranker", None)
        if rag_reranker is not None:
            # Load and warm the reranker now, so the first health question is
            # not delayed by a multi-second model load.
            await asyncio.to_thread(rag_reranker.load)
            await asyncio.to_thread(rag_reranker.score, "暖機", ["暖機"])
        rag_load_ms = (time.perf_counter() - rag_started) * 1000
        print(
            f"Recognizer {timings['recognizer_ms'] / 1000:.2f} s | "
            f"VAD {timings['vad_ms'] / 1000:.2f} s | "
            f"Whisper warm-up {timings['whisper_warmup_ms'] / 1000:.2f} s | "
            f"RAG embedder{'+reranker' if rag_reranker is not None else ''} "
            f"{rag_load_ms / 1000:.2f} s | "
            f"Kokoro {timings['tts_load_ms'] / 1000:.2f} s "
            f"(warm-up {timings['tts_warmup_ms'] / 1000:.2f} s)",
            flush=True,
        )
        print(f"FunASR device: {recognizer.streaming_device}")
        print(f"MLX Whisper device: {recognizer.final_device}")
        print(f"RAG embedding device: {embedder.device}")
        if rag_reranker is not None:
            print(
                f"RAG reranker: {rag_reranker.model_name} | device {rag_reranker.device} "
                f"| {rag_reranker.dtype} | max_length {rag_reranker.max_length}"
            )
        print(f"Groq model: {groq.model}")
        print(f"Kokoro device: {pipeline.tts.device} | voice: {args.voice}")
        print(
            f"Memory: {recalled_count} active recalled, "
            f"{expired_at_startup} expired at startup"
        )
        if args.speaker_barge_in:
            print(
                "Barge-in: speaker mode with Apple Voice Processing AEC | "
                f"confirmation {args.barge_in_confirm_ms:g} ms | "
                "default Mac input/output devices"
            )
        elif args.barge_in:
            print(
                "Barge-in: enabled while speaking | "
                f"confirmation {args.barge_in_confirm_ms:g} ms | "
                "headphones required (acoustic echo cancellation is not enabled)"
            )
        else:
            print(
                f"Microphone guard: paused during processing/playback + "
                f"{args.playback_cooldown_ms:g} ms cooldown"
            )
        if args.preload_only:
            print("\nPreflight complete; microphone was not opened.", flush=True)
            return 0

        scheduler_task = asyncio.create_task(
            reminder_scheduler.run_forever(),
            name="voice-reminder-scheduler",
        )
        print(f"Reminder Scheduler: active | {args.reminder_db}")
        print(
            "Decision Trace: active | "
            f"{getattr(args, 'decision_trace_db', DEFAULT_DECISION_TRACE_DB)} | "
            f"conversation={pipeline.conversation_id}"
        )
        print(
            "\nReady. Speak naturally; type /extract for memory extraction; "
            "Ctrl+C to stop.",
            flush=True,
        )

        while not stop_event.is_set():
            if args.turns and len(pipeline.turns) >= args.turns:
                break
            print("\n🎤 Listening...", flush=True)
            partial_visible = False

            def show_partial(text: str) -> None:
                nonlocal partial_visible
                partial_visible = True
                print(f"\rFunASR partial: {text}", end="", flush=True)

            def show_fast(text: str) -> None:
                prefix = "\n" if partial_visible else ""
                print(f"{prefix}FunASR preview: {text}", flush=True)

            def show_final(text: str, verification) -> None:
                fallback = (
                    f" | fallback: {verification.fallback_reason}"
                    if verification.fallback_reason
                    else ""
                )
                print(
                    f"Final STT ({verification.source}): {text}{fallback}",
                    flush=True,
                )

            def show_plan(plan) -> None:
                if plan["status"] == "blocked_by_safety":
                    print(
                        "Agent: Safety Gate stopped normal routing | "
                        f"planner={plan.get('planning_mode', 'legacy')} | "
                        f"API calls={plan.get('api_call_count', 'n/a')}",
                        flush=True,
                    )
                else:
                    print(
                        f"Agent: route={plan['route']} | "
                        f"decision={plan['decision']} | "
                        f"planner={plan.get('planning_mode', 'legacy')} | "
                        f"API calls={plan.get('api_call_count', 'n/a')}",
                        flush=True,
                    )

            def show_agent(agent) -> None:
                print(f"\nAssistant:\n{agent.text}\n", flush=True)
                print("🔊 Speaking...", flush=True)

            def show_barge_partial(text: str) -> None:
                print(f"\rBarge-in partial: {text}", end="", flush=True)

            def show_barge_in(interrupted_agent, utterance) -> None:
                print(
                    "\n⏹ Barge-in confirmed: playback stopped, queue cleared, "
                    "remaining TTS cancelled.",
                    flush=True,
                )
                if interrupted_agent is None:
                    # Cancelled while the reply was still streaming, so this
                    # turn never produced a result to report.
                    print(
                        "Generation was cancelled before the reply completed.",
                        flush=True,
                    )
                    return
                tool_result = interrupted_agent.tool_result
                if tool_result is not None and tool_result.success:
                    print(
                        f"Tool already committed: {tool_result.tool}; only its "
                        "spoken confirmation was interrupted.",
                        flush=True,
                    )
                print(
                    f"🎤 Interruption captured ({utterance.duration_ms / 1000:.2f} s); "
                    "processing as the next turn...",
                    flush=True,
                )

            try:
                result = await pipeline.run_turn(
                    stop_event,
                    on_speech_start=lambda: print("Speech detected", flush=True),
                    on_partial=show_partial,
                    on_fast_commit=show_fast,
                    on_final=show_final,
                    on_plan=show_plan,
                    on_agent_result=show_agent,
                    on_barge_partial=show_barge_partial,
                    on_barge_in=show_barge_in,
                )
            except (
                AgentDecisionError,
                AgentExecutionError,
                RouterError,
                SafetyCheckError,
                RAGIndexError,
                EmbeddingError,
                LLMError,
                TTSError,
                MacOSAECError,
                AudioPlaybackError,
            ) as exc:
                print(f"\nTurn failed safely: {exc}", file=sys.stderr, flush=True)
                continue
            if result is not None:
                print("Playback complete.")
                report_turn(result)
                if cleanup_turn_audio(result.audio_path, keep_audio=args.keep_audio):
                    print("Temporary reply audio cleaned up.")

        print(f"\nStopped after {len(pipeline.turns)} turn(s).")
        return 0
    except (
        AudioRecordingError,
        VADUnavailableError,
        STTError,
        AgentDecisionError,
        AgentExecutionError,
        RouterError,
        SafetyCheckError,
        RAGIndexError,
        EmbeddingError,
        LLMError,
        TTSError,
        MacOSAECError,
        AudioPlaybackError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if stdin_reader_installed:
            loop.remove_reader(sys.stdin.fileno())
        reminder_scheduler.stop()
        if scheduler_task is not None:
            await asyncio.gather(scheduler_task, return_exceptions=True)
        if command_tasks:
            await asyncio.gather(*tuple(command_tasks), return_exceptions=True)
        await pipeline.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", help="microphone index or name")
    parser.add_argument("--funasr-model", default=DEFAULT_FUNASR_MODEL)
    parser.add_argument("--funasr-revision", default=DEFAULT_FUNASR_REVISION)
    parser.add_argument("--whisper-model", default=MLXWhisperProvider.DEFAULT_MODEL)
    parser.add_argument("--groq-model", default=DEFAULT_GROQ_MODEL)
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--max-duration", type=float, default=30.0)
    parser.add_argument("--vad-threshold", type=float, default=DEFAULT_SPEECH_THRESHOLD)
    parser.add_argument(
        "--silence-duration",
        type=float,
        default=DEFAULT_SILENCE_DURATION_MS,
    )
    parser.add_argument("--speech-pad", type=float, default=DEFAULT_SPEECH_PAD_MS)
    parser.add_argument("--system-prompt", default=DEFAULT_SYSTEM_PROMPT)
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/agent_voice"))
    parser.add_argument(
        "--keep-audio",
        action="store_true",
        help="retain completed reply WAV files for debugging (default: delete)",
    )
    parser.add_argument("--memory-db", type=Path, default=DEFAULT_MEMORY_DB)
    parser.add_argument(
        "--personalization-db",
        type=Path,
        default=DEFAULT_PERSONALIZATION_DB,
    )
    parser.add_argument("--reminder-db", type=Path, default=DEFAULT_REMINDER_DB)
    parser.add_argument(
        "--decision-trace-db",
        type=Path,
        default=DEFAULT_DECISION_TRACE_DB,
        help="privacy-minimised per-turn Decision Trace SQLite database",
    )
    parser.add_argument("--rag-index", type=Path, default=active_index()[0])  # licensed default (app/rag/corpus.py)
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--rag-device", choices=("mps", "cpu"), default="mps")
    parser.add_argument(
        "--rag-reranker",
        action=argparse.BooleanOptionalAction,
        default=USE_HEALTH_RAG_RERANKER,
        help="Health RAG cross-encoder reranker + evidence gate (default: on)",
    )
    parser.add_argument(
        "--rag-rewrite",
        action=argparse.BooleanOptionalAction,
        default=USE_HEALTH_RAG_REWRITE,
        help="retry unanswered health questions with recent conversation context (default: off since 2026-11-13)",
    )
    parser.add_argument(
        "--rag-answer-check",
        action=argparse.BooleanOptionalAction,
        default=USE_RAG_ANSWER_CHECK,
        help="remove health-answer fragments the retrieved passages do not support (default: on)",
    )
    parser.add_argument(
        "--rag-answer-rewrite",
        action=argparse.BooleanOptionalAction,
        default=USE_RAG_ANSWER_REWRITE,
        help="rewrite a checked health answer once before deleting fragments (default: on)",
    )
    parser.add_argument(
        "--everyday-fallback",
        action=argparse.BooleanOptionalAction,
        default=USE_EVERYDAY_QUESTION_FALLBACK,
        help="answer as chat when a planned health question finds no evidence and is not a health question (default: on)",
    )
    parser.add_argument(
        "--followup-proposal",
        action=argparse.BooleanOptionalAction,
        default=USE_FOLLOWUP_PROPOSAL,
        help="with the rewrite off, offer a full question for a health follow-up without a topic and answer it after a yes (default: on)",
    )
    parser.add_argument(
        "--loneliness-judge",
        action=argparse.BooleanOptionalAction,
        default=USE_LONELINESS_JUDGE,
        help="judge loneliness with a second model beside the planner when the word list does not match (default: on)",
    )
    parser.add_argument(
        "--chat-advice-check",
        action=argparse.BooleanOptionalAction,
        default=USE_CHAT_ADVICE_CHECK,
        help=(
            "check chat replies for unsupported health advice and capability claims (default: on); "
            "a checked chat reply is spoken after the check, not streamed"
        ),
    )
    parser.add_argument(
        "--memory-token-budget",
        type=int,
        default=DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
    )
    parser.add_argument(
        "--memory-idle-seconds",
        type=float,
        default=DEFAULT_MEMORY_IDLE_SECONDS,
        help=(
            "idle delay before extraction; default is 2 minutes for testing, "
            f"use {PRODUCTION_MEMORY_IDLE_SECONDS:g} for production"
        ),
    )
    parser.add_argument(
        "--memory-relation-top-k",
        type=int,
        default=DEFAULT_MEMORY_RELATION_TOP_K,
        help="how many semantically retrieved memories the relation judge sees",
    )
    parser.add_argument(
        "--memory-relation-min-score",
        type=float,
        default=DEFAULT_MEMORY_RELATION_MIN_SCORE,
        help="cosine floor below which an existing memory is treated as unrelated",
    )
    parser.add_argument(
        "--no-memory-semantic-retrieval",
        action="store_true",
        help="compare against the bounded recency window instead of Top-K retrieval",
    )
    parser.add_argument(
        "--playback-cooldown-ms",
        type=float,
        default=DEFAULT_PLAYBACK_COOLDOWN_MS,
    )
    barge_group = parser.add_mutually_exclusive_group()
    barge_group.add_argument(
        "--barge-in",
        action="store_true",
        help=(
            "listen for spoken interruption during playback; use headphones "
            "because acoustic echo cancellation is not implemented"
        ),
    )
    barge_group.add_argument(
        "--speaker-barge-in",
        action="store_true",
        help=(
            "use the default Mac microphone and speaker through Apple Voice "
            "Processing acoustic echo cancellation"
        ),
    )
    parser.add_argument(
        "--stream-response",
        action="store_true",
        help=(
            "speak each finished clause while the reply is still generating; "
            "works together with --barge-in"
        ),
    )
    parser.add_argument(
        "--log-turn-state",
        action="store_true",
        help="print turn state transitions and cancellation reasons",
    )
    parser.add_argument(
        "--barge-in-confirm-ms",
        type=float,
        default=DEFAULT_BARGE_IN_CONFIRM_MS,
        help="continuous speech required before interrupting assistant playback",
    )
    parser.add_argument(
        "--echo-gate-db",
        type=float,
        default=DEFAULT_ECHO_GATE_MARGIN_DB,
        help=(
            "speaker mode: how much louder than the echo floor speech must be "
            "to count as an interruption"
        ),
    )
    parser.add_argument(
        "--no-echo-gate",
        action="store_true",
        help="speaker mode: accept any sustained speech, as with headphones",
    )
    parser.add_argument("--reminder-poll-seconds", type=float, default=1.0)
    parser.add_argument(
        "--turns",
        type=int,
        default=0,
        help="stop after N turns (0 = until Ctrl+C)",
    )
    parser.add_argument(
        "--preload-only",
        action="store_true",
        help="load every local model and exit without opening the microphone",
    )
    return parser


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.max_duration <= 0:
        parser.error("--max-duration must be positive")
    if not 0 < args.vad_threshold < 1:
        parser.error("--vad-threshold must be between 0 and 1")
    if args.silence_duration <= 0:
        parser.error("--silence-duration must be positive")
    if args.speech_pad < 0:
        parser.error("--speech-pad cannot be negative")
    if not MIN_SPEED <= args.speed <= MAX_SPEED:
        parser.error(f"--speed must be between {MIN_SPEED} and {MAX_SPEED}")
    if not math.isfinite(args.memory_idle_seconds) or args.memory_idle_seconds <= 0:
        parser.error("--memory-idle-seconds must be finite and positive")
    if args.memory_token_budget < 1:
        parser.error("--memory-token-budget must be at least 1")
    if args.memory_relation_top_k < 1:
        parser.error("--memory-relation-top-k must be at least 1")
    if not -1.0 <= args.memory_relation_min_score <= 1.0:
        parser.error("--memory-relation-min-score must be between -1 and 1")
    if args.playback_cooldown_ms < 0:
        parser.error("--playback-cooldown-ms cannot be negative")
    if args.barge_in_confirm_ms < 0:
        parser.error("--barge-in-confirm-ms cannot be negative")
    if args.echo_gate_db < 0:
        parser.error("--echo-gate-db cannot be negative")
    if args.speaker_barge_in and args.device is not None:
        parser.error("--device is not supported with --speaker-barge-in yet")
    if args.reminder_poll_seconds <= 0:
        parser.error("--reminder-poll-seconds must be positive")
    if args.turns < 0:
        parser.error("--turns cannot be negative")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    _validate_args(parser, args)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130
    except (
        AudioRecordingError,
        VADUnavailableError,
        STTError,
        AgentDecisionError,
        AgentExecutionError,
        RouterError,
        SafetyCheckError,
        RAGIndexError,
        EmbeddingError,
        LLMError,
        TTSError,
        MacOSAECError,
        AudioPlaybackError,
        OSError,
        ValueError,
    ) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
