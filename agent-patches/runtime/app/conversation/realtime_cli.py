"""Run the integrated streaming AI Companion on a Mac microphone."""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import signal
import sys
from pathlib import Path

from app.audio.live_recorder import LiveAudioRecorder
from app.audio.recorder import AudioRecordingError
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
    create_memory_semantic_retriever,
)
from app.memory.storage import DEFAULT_MEMORY_DB, MemoryStore
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL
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
from app.tts.kokoro_provider import DEFAULT_VOICE, KokoroProvider
from app.tts.provider import TTSError

from .hybrid_listener import HybridMicrophoneListener
from .realtime_pipeline import (
    DEFAULT_PLAYBACK_COOLDOWN_MS,
    DEFAULT_VERIFICATION_GRACE_MS,
    RealtimeConversationPipeline,
)


def report_turn(result) -> None:
    latency = result.latency
    print("\nLatency")
    print("--------------------------")
    print(f"FunASR fast commit       {latency.fast_stt_ms:.0f} ms")
    if latency.llm_first_token_ms is not None:
        print(f"Groq first token         {latency.llm_first_token_ms:.0f} ms")
    print(f"Groq complete            {latency.llm_total_ms:.0f} ms")
    print(f"Kokoro total compute    {latency.tts_ms:.0f} ms")
    print(f"Kokoro first playback   {latency.tts_first_audio_ms:.0f} ms")
    if latency.speech_end_to_first_token_ms is not None:
        print(
            f"Speech end → first text  "
            f"{latency.speech_end_to_first_token_ms:.0f} ms"
        )
    print(
        f"Speech end → first audio {latency.speech_end_to_first_audio_ms:.0f} ms"
    )
    print(f"Audio duration           {result.audio_duration_ms / 1000:.2f} s")
    print(f"TTS sentence chunks      {result.tts_sentence_count}")
    print(
        f"Playback underruns       {result.playback_underrun_count} "
        f"({result.playback_underrun_ms:.0f} ms)"
    )
    print(f"Audio path               {result.audio_path}")


async def run(args: argparse.Namespace) -> int:
    load_groq_env()
    microphone: int | str | None = args.device
    if isinstance(microphone, str) and microphone.isdigit():
        microphone = int(microphone)

    groq = GroqLLMProvider(model=args.groq_model, require_explicit_finish_reason=True)
    groq.validate_configuration()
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
    listener = HybridMicrophoneListener(
        recognizer=recognizer,
        recorder=LiveAudioRecorder(
            device=microphone,
            max_duration_seconds=args.max_duration,
        ),
        segmenter=SpeechSegmenter(
            threshold=args.vad_threshold,
            silence_duration_ms=args.silence_duration,
            speech_pad_ms=args.speech_pad,
        ),
    )
    history = ConversationHistory(system_prompt=args.system_prompt)
    memory = ConversationMemoryRuntime(
        store=MemoryStore(args.memory_db),
        history=history,
        base_system_prompt=args.system_prompt,
        idle_seconds=args.memory_idle_seconds,
        token_budget=args.memory_token_budget,
        retriever=(
            None
            if args.no_memory_semantic_retrieval
            else create_memory_semantic_retriever(
                model_name=args.memory_embedding_model,
                device=args.memory_embedding_device,
                top_k=args.memory_relation_top_k,
                min_score=args.memory_relation_min_score,
            )
        ),
        on_status=lambda message: print(f"\n[Memory] {message}", flush=True),
    )
    expired_at_startup, recalled_count = memory.initialize()
    pipeline = RealtimeConversationPipeline(
        listener=listener,
        llm=groq,
        tts=KokoroProvider(voice=args.voice, speed=args.speed),
        history=history,
        output_dir=args.output_dir,
        verification_grace_ms=args.verification_grace_ms,
        playback_cooldown_ms=args.playback_cooldown_ms,
        memory=memory,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    command_tasks: set[asyncio.Task] = set()
    stdin_reader_installed = False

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

    def show_verification(verification, changed, error) -> None:
        if error:
            print(f"\nWhisper verification failed: {error}", file=sys.stderr)
        elif verification is not None and verification.fallback_reason:
            print(
                f"\nWhisper verification rejected; FunASR kept: "
                f"{verification.fallback_reason}"
            )
        elif verification is not None and changed:
            print(
                f"\nWhisper correction: {verification.text}"
                "\nRestarting assistant: ",
                end="",
                flush=True,
            )
        elif verification is not None:
            print("\nWhisper verification: matched")

    def show_late_verification(verification, changed, error) -> None:
        if error:
            print(f"\nLate Whisper verification failed: {error}", file=sys.stderr)
        elif verification is not None and verification.fallback_reason:
            print(
                f"\nLate Whisper verification rejected; FunASR kept: "
                f"{verification.fallback_reason}"
            )
        elif verification is not None and changed:
            print(
                f"\nLate Whisper correction (not applied to current speech): "
                f"{verification.text}"
            )
        elif verification is not None:
            print("\nLate Whisper verification: matched")

    try:
        print("Loading FunASR, MLX Whisper, Silero VAD and Kokoro...", flush=True)
        timings = await pipeline.preload()
        print(
            f"Recognizer load {timings['recognizer_ms'] / 1000:.2f} s | "
            f"VAD load {timings['vad_ms'] / 1000:.2f} s | "
            f"Whisper warm-up {timings['whisper_warmup_ms'] / 1000:.2f} s | "
            f"Kokoro load {timings['tts_load_ms'] / 1000:.2f} s "
            f"(warm-up {timings['tts_warmup_ms'] / 1000:.2f} s)",
            flush=True,
        )
        print(f"FunASR device: {recognizer.streaming_device}")
        print(f"MLX Whisper device: {recognizer.final_device}")
        print(f"Groq model: {groq.model}")
        print(f"Kokoro voice: {args.voice}")
        print(
            f"Microphone guard: paused during reply + "
            f"{args.playback_cooldown_ms:g} ms cooldown"
        )
        print(
            f"Memory: {recalled_count} active recalled, "
            f"{expired_at_startup} expired at startup | "
            f"idle {args.memory_idle_seconds:g} s | "
            f"context budget {args.memory_token_budget} tokens"
        )
        print(
            "\nReady. Speak naturally; type /extract for a debug extraction; "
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
                print(f"\rPartial: {text}", end="", flush=True)

            def show_fast(text: str) -> None:
                prefix = "\n" if partial_visible else ""
                print(f"{prefix}Fast STT: {text}\n\nAssistant: ", end="", flush=True)

            result = await pipeline.run_turn(
                stop_event,
                on_speech_start=lambda: print("Speech detected", flush=True),
                on_partial=show_partial,
                on_fast_commit=show_fast,
                on_reply_chunk=lambda chunk: print(
                    chunk.text, end="", flush=True
                ),
                on_verification=show_verification,
                on_late_verification=show_late_verification,
            )
            if result is not None:
                print("\n🔊 Playback complete.")
                report_turn(result)
        print(f"\nStopped after {len(pipeline.turns)} turn(s).")
        return 0
    except (AudioRecordingError, VADUnavailableError, STTError, LLMError, TTSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if stdin_reader_installed:
            loop.remove_reader(sys.stdin.fileno())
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
        "--silence-duration", type=float, default=DEFAULT_SILENCE_DURATION_MS
    )
    parser.add_argument("--speech-pad", type=float, default=DEFAULT_SPEECH_PAD_MS)
    parser.add_argument("--system-prompt", default=DEFAULT_SYSTEM_PROMPT)
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/realtime"))
    parser.add_argument("--memory-db", type=Path, default=DEFAULT_MEMORY_DB)
    parser.add_argument("--memory-embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument(
        "--memory-embedding-device", choices=("mps", "cpu"), default="mps"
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
        "--memory-token-budget",
        type=int,
        default=DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
        help="maximum estimated tokens used by active memory context",
    )
    parser.add_argument(
        "--memory-idle-seconds",
        type=float,
        default=DEFAULT_MEMORY_IDLE_SECONDS,
        help=(
            "idle delay before background extraction; default is the 2-minute "
            f"test setting, use {PRODUCTION_MEMORY_IDLE_SECONDS:g} in production"
        ),
    )
    parser.add_argument(
        "--verification-grace-ms",
        type=float,
        default=DEFAULT_VERIFICATION_GRACE_MS,
        help="wait this long for Whisper before allowing fast-path speech",
    )
    parser.add_argument(
        "--playback-cooldown-ms",
        type=float,
        default=DEFAULT_PLAYBACK_COOLDOWN_MS,
        help="keep microphone paused briefly after assistant playback",
    )
    parser.add_argument(
        "--turns", type=int, default=0, help="stop after N turns (0 = until Ctrl+C)"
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
    if args.turns < 0:
        parser.error("--turns cannot be negative")
    if args.verification_grace_ms < 0:
        parser.error("--verification-grace-ms cannot be negative")
    if args.playback_cooldown_ms < 0:
        parser.error("--playback-cooldown-ms cannot be negative")
    if args.memory_idle_seconds <= 0:
        parser.error("--memory-idle-seconds must be positive")
    if args.memory_token_budget < 1:
        parser.error("--memory-token-budget must be at least 1")
    if args.memory_relation_top_k < 1:
        parser.error("--memory-relation-top-k must be at least 1")
    if not -1.0 <= args.memory_relation_min_score <= 1.0:
        parser.error("--memory-relation-min-score must be between -1 and 1")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    _validate_args(parser, args)
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
