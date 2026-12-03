"""Day 05: talk to the companion. Ctrl+C to stop."""

import argparse
import asyncio
import contextlib
import json
import signal
import sys
from pathlib import Path

from app.audio.live_recorder import LiveAudioRecorder
from app.audio.recorder import AudioRecordingError
from app.llm.groq_provider import (
    DEFAULT_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    GroqLLMProvider,
)
from app.llm.env import load_groq_env
from app.llm.provider import ConversationHistory, LLMError
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.provider import STTError
from app.stt.realtime_cli import CHINESE_PROMPT
from app.stt.vad import (
    DEFAULT_SILENCE_DURATION_MS,
    DEFAULT_SPEECH_PAD_MS,
    DEFAULT_SPEECH_THRESHOLD,
    SpeechSegmenter,
    VADUnavailableError,
)
from app.tts.kokoro_provider import DEFAULT_VOICE, KokoroProvider
from app.tts.provider import TTSError

from .listener import MicrophoneListener
from .pipeline import ConversationPipeline


def report_turn(result) -> None:
    latency = result.latency
    print(f"\n🔊 Playing... ({result.audio_duration_ms / 1000:.2f} s)")
    print("\nLatency")
    print("--------------------------")
    print(f"Final STT            {latency.final_stt_ms / 1000:.2f} s")
    print(f"LLM                  {latency.llm_ms / 1000:.2f} s")
    print(f"TTS                  {latency.tts_ms / 1000:.2f} s")
    print(f"Speech End → Audio   {latency.speech_end_to_first_audio_ms / 1000:.2f} s")
    print(
        f"\nSpeech End → First Audio: "
        f"{latency.speech_end_to_first_audio_ms / 1000:.2f} s"
    )


async def run(args: argparse.Namespace) -> int:
    load_groq_env()
    device = args.device
    if isinstance(device, str) and device.isdigit():
        device = int(device)

    stt = MLXWhisperProvider(
        language=args.language,
        initial_prompt=CHINESE_PROMPT if args.language == "zh" else None,
        condition_on_previous_text=False,
        hallucination_silence_threshold=1.0,
    )
    listener = MicrophoneListener(
        stt=stt,
        recorder=LiveAudioRecorder(device=device, max_duration_seconds=args.max_duration),
        segmenter=SpeechSegmenter(
            threshold=args.vad_threshold,
            silence_duration_ms=args.silence_duration,
            speech_pad_ms=DEFAULT_SPEECH_PAD_MS,
        ),
        partial_interval=args.interval,
    )
    pipeline = ConversationPipeline(
        listener=listener,
        stt=stt,
        llm=GroqLLMProvider(model=args.model, require_explicit_finish_reason=True),
        tts=KokoroProvider(voice=args.voice, speed=args.speed),
        history=ConversationHistory(system_prompt=args.system_prompt),
        output_dir=args.output_dir,
    )

    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(sig, stop_event.set)

    try:
        print("Loading and warming Whisper + Kokoro...", flush=True)
        timings = await pipeline.preload()
        print(
            f"VAD load {timings['vad_load_s']:.2f} s | "
            f"STT load {timings['stt_load_s']:.2f} s (warm-up "
            f"{timings['stt_warmup_s']:.2f} s) | "
            f"TTS load {timings['tts_load_s']:.2f} s (warm-up "
            f"{timings['tts_warmup_s']:.2f} s)",
            flush=True,
        )
        print(f"LLM: {args.model} (Groq) | TTS voice: {args.voice}", flush=True)
        print("\nAI Companion ready", flush=True)

        while not stop_event.is_set():
            if args.turns and len(pipeline.turns) >= args.turns:
                break
            print("\n🎤 Listening...", flush=True)
            try:
                result = await pipeline.run_turn(
                    stop_event,
                    on_speech_start=lambda: print("(speech detected)", flush=True),
                    on_partial=lambda text: print(f"\nPartial:\n{text}", flush=True),
                    on_final=lambda text: print(
                        f"\nFinal:\n{text}\n\nAssistant:\n", end="", flush=True
                    ),
                    on_reply_chunk=lambda chunk: print(
                        chunk.text, end="", flush=True
                    ),
                    on_reply=lambda _text: print(flush=True),
                )
            except LLMError as exc:
                print(f"\nLLM error: {exc}", file=sys.stderr, flush=True)
                continue
            except TTSError as exc:
                print(f"\nTTS error: {exc}", file=sys.stderr, flush=True)
                continue
            if result is not None:
                report_turn(result)

        summary = pipeline.summary()
        if summary:
            print("\n" + "=" * 40)
            print("Speech End → First Audio")
            for turn in pipeline.turns:
                print(
                    f"Turn {turn.index}: "
                    f"{turn.latency.speech_end_to_first_audio_ms / 1000:.2f} s"
                )
            print(f"\nmin:     {summary['min_s']:.2f} s")
            print(f"max:     {summary['max_s']:.2f} s")
            print(f"average: {summary['average_s']:.2f} s")

            report = args.output_dir / "results.json"
            report.parent.mkdir(parents=True, exist_ok=True)
            report.write_text(
                json.dumps(
                    {
                        "day": 5,
                        "llm_model": args.model,
                        "stt_model": stt.model,
                        "tts_model": pipeline.tts.model_name,
                        "tts_voice": args.voice,
                        "summary": summary,
                        "turns": [
                            {
                                "index": t.index,
                                "user": t.user_text,
                                "assistant": t.assistant_text,
                                "final_stt_s": round(t.latency.final_stt_ms / 1000, 3),
                                "llm_s": round(t.latency.llm_ms / 1000, 3),
                                "tts_s": round(t.latency.tts_ms / 1000, 3),
                                "speech_end_to_first_audio_s": round(
                                    t.latency.speech_end_to_first_audio_ms / 1000, 3
                                ),
                                "audio": str(t.audio_path),
                            }
                            for t in pipeline.turns
                        ],
                    },
                    ensure_ascii=False,
                    indent=2,
                ),
                encoding="utf-8",
            )
            print(f"\nresults.json: {report}")
        else:
            print("\nNo complete turns were recorded.")
        return 0
    except (VADUnavailableError, AudioRecordingError, STTError, LLMError, TTSError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        pipeline.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", help="microphone index or name")
    parser.add_argument("--language", default="zh")
    parser.add_argument("--model", default=DEFAULT_MODEL, help="Groq model")
    parser.add_argument("--voice", default=DEFAULT_VOICE, help="Kokoro voice")
    parser.add_argument("--speed", type=float, default=1.0)
    parser.add_argument("--interval", type=float, default=2.0, help="partial subtitle interval")
    parser.add_argument("--max-duration", type=float, default=30.0)
    parser.add_argument("--vad-threshold", type=float, default=DEFAULT_SPEECH_THRESHOLD)
    parser.add_argument("--silence-duration", type=float, default=DEFAULT_SILENCE_DURATION_MS)
    parser.add_argument("--system-prompt", default=DEFAULT_SYSTEM_PROMPT)
    parser.add_argument("--output-dir", type=Path, default=Path("outputs/day05"))
    parser.add_argument(
        "--turns", type=int, default=0, help="stop after N turns (0 = until Ctrl+C)"
    )
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
