"""True stateful microphone streaming ASR with FunASR Paraformer and Silero VAD.

Unlike ``app.stt.realtime_cli``, this command sends only each new 600 ms audio
chunk to the recogniser. FunASR retains its encoder/decoder cache until Silero
VAD marks the utterance complete.
"""

from __future__ import annotations

import argparse
import asyncio
import re
import signal
import sys
import time
from pathlib import Path

import numpy as np

from app.audio.live_recorder import LiveAudioRecorder
from app.audio.recorder import (
    TARGET_SAMPLE_RATE,
    AudioRecorder,
    AudioRecordingError,
    create_recording_path,
)

from .funasr_streaming_provider import (
    DEFAULT_FUNASR_MODEL,
    DEFAULT_FUNASR_REVISION,
    FunASRStreamingProvider,
)
from .hybrid_streaming import HybridStreamingRecognizer, TRADITIONAL_CHINESE_PROMPT
from .mlx_whisper_provider import MLXWhisperProvider
from .provider import STTError
from .schemas import StreamingSTTResult
from .vad import (
    DEFAULT_SILENCE_DURATION_MS,
    DEFAULT_SPEECH_PAD_MS,
    DEFAULT_SPEECH_THRESHOLD,
    SpeechEvent,
    SpeechSegmenter,
    VADUnavailableError,
)


VAD_POLL_SECONDS = 0.1
DEFAULT_MAX_DURATION_SECONDS = 30.0
MIN_UTTERANCE_SECONDS = 0.3
IDLE_TRIM_SECONDS = 5.0
IDLE_KEEP_SECONDS = 1.0


def _normalise_for_comparison(text: str) -> str:
    """Ignore script-neutral spacing and punctuation when checking corrections."""
    return re.sub(r"[\s，,。.!！?？、]", "", text).casefold()


def write_debug_wav(
    samples: np.ndarray, directory: Path = Path("data/audio/tmp")
) -> Path:
    path = create_recording_path(directory)
    AudioRecorder._write_wav(path, samples)
    return path


def _print_chunks(
    results: list[StreamingSTTResult],
    fragments: list[str],
    *,
    first_text_at: float | None,
) -> float | None:
    for result in results:
        if not result.text:
            continue
        fragments.append(result.text)
        if first_text_at is None:
            first_text_at = time.perf_counter()
        print(f"\rPartial: {''.join(fragments)}", end="", flush=True)
    return first_text_at


async def run(args: argparse.Namespace) -> int:
    microphone: int | str | None = args.device
    if isinstance(microphone, str) and microphone.isdigit():
        microphone = int(microphone)

    streaming_provider = FunASRStreamingProvider(
        model=args.model,
        revision=args.revision,
        device="cpu",
    )
    hybrid: HybridStreamingRecognizer | None = None
    if args.final_whisper:
        hybrid = HybridStreamingRecognizer(
            streaming_provider=streaming_provider,
            final_provider=MLXWhisperProvider(
                model=args.whisper_model,
                language="zh",
                initial_prompt=TRADITIONAL_CHINESE_PROMPT,
                condition_on_previous_text=False,
                hallucination_silence_threshold=1.0,
            ),
        )
    provider = hybrid or streaming_provider
    segmenter = SpeechSegmenter(
        threshold=args.vad_threshold,
        silence_duration_ms=args.silence_duration,
        speech_pad_ms=args.speech_pad,
    )
    recorder = LiveAudioRecorder(
        device=microphone,
        max_duration_seconds=args.max_duration,
    )
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    verification_tasks: set[asyncio.Task] = set()

    async def verify_in_background(
        utterance_id: int,
        utterance: np.ndarray,
        partial_text: str,
    ) -> None:
        if hybrid is None:
            return
        try:
            result = await hybrid.verify(
                utterance,
                partial_text=partial_text,
            )
        except Exception as exc:
            print(
                f"\nWhisper confirmation #{utterance_id} failed: {exc}\n",
                file=sys.stderr,
                flush=True,
            )
            return

        if result.fallback_reason:
            print(
                f"\nWhisper confirmation #{utterance_id}: unavailable; "
                f"FunASR text kept ({result.fallback_reason}).\n",
                flush=True,
            )
            return

        same = _normalise_for_comparison(result.text) == _normalise_for_comparison(
            partial_text
        )
        heading = "Verified" if same else "Correction"
        print(
            f"\n{heading} #{utterance_id} (MLX Whisper):\n{result.text}\n"
            f"  [{result.processing_ms / 1000:.2f} s · "
            f"RTF {result.rtf:.3f} · {result.device}]\n",
            flush=True,
        )

    try:
        print(f"Loading FunASR: {args.model}", flush=True)
        load_ms = await provider.load()
        import torch

        print(f"FunASR model load: {load_ms / 1000:.2f} s", flush=True)
        print(f"Actual ASR tensor device: {provider.actual_device}", flush=True)
        print(f"PyTorch MPS available: {torch.backends.mps.is_available()}", flush=True)
        print("Note: this FunASR model is explicitly using CPU, not MPS.", flush=True)
        if hybrid is not None:
            print(f"MLX Whisper: {args.whisper_model}", flush=True)
            print(
                f"MLX Whisper load: {(hybrid.final_model_load_ms or 0) / 1000:.2f} s",
                flush=True,
            )
            print(f"MLX Whisper actual device: {hybrid.final_device}", flush=True)

        print("Loading Silero VAD...", flush=True)
        await asyncio.to_thread(segmenter.load)
        recorder.start()
        print("Ready. Listening... Press Ctrl+C to finish.\n", flush=True)

        speech_start: int | None = None
        streamed_until: int | None = None
        speech_detected_at: float | None = None
        first_text_at: float | None = None
        fragments: list[str] = []
        chunk_results: list[StreamingSTTResult] = []
        fed_samples = 0
        completed = 0

        while not stop_event.is_set():
            try:
                await asyncio.wait_for(stop_event.wait(), timeout=VAD_POLL_SECONDS)
                break
            except asyncio.TimeoutError:
                pass

            audio = recorder.snapshot()
            events = segmenter.feed(audio[fed_samples:])
            fed_samples = audio.size
            if speech_start is not None and recorder.reached_limit:
                events = [*events, SpeechEvent("end", audio.size)]

            ended = False
            for event in events:
                if event.is_start and speech_start is None:
                    speech_start = min(event.sample, audio.size)
                    streamed_until = speech_start
                    speech_detected_at = time.perf_counter()
                    first_text_at = None
                    fragments = []
                    chunk_results = []
                    print("Speech started", flush=True)
                    continue
                if event.is_start or speech_start is None or streamed_until is None:
                    continue

                utterance_end = min(event.sample, audio.size)
                if utterance_end > streamed_until:
                    final_samples = audio[streamed_until:utterance_end].copy()
                else:
                    final_samples = np.empty(0, dtype=np.float32)
                utterance = audio[speech_start:utterance_end].copy()
                duration_ms = utterance.size / TARGET_SAMPLE_RATE * 1000
                print("\nSpeech ended", flush=True)
                hybrid_final = None
                background_confirmation = (
                    hybrid is not None
                    and args.confirmation_mode == "background"
                    and duration_ms >= MIN_UTTERANCE_SECONDS * 1000
                )
                if background_confirmation:
                    results = await hybrid.flush(final_samples)
                elif hybrid is not None and duration_ms >= MIN_UTTERANCE_SECONDS * 1000:
                    print("Confirming final text with MLX Whisper...", flush=True)
                    results, hybrid_final = await hybrid.finalize(
                        final_samples, utterance
                    )
                else:
                    results = await provider.feed(final_samples, is_final=True)
                chunk_results.extend(results)
                first_text_at = _print_chunks(
                    results, fragments, first_text_at=first_text_at
                )

                if duration_ms < MIN_UTTERANCE_SECONDS * 1000:
                    print(f"(ignored {duration_ms / 1000:.2f} s; too short)", flush=True)
                else:
                    text = "".join(fragments).strip()
                    processing_ms = sum(item.processing_ms for item in chunk_results)
                    rtf = processing_ms / duration_ms if duration_ms > 0 else None
                    latency_ms = (
                        (first_text_at - speech_detected_at) * 1000
                        if first_text_at is not None and speech_detected_at is not None
                        else None
                    )
                    final_text = hybrid_final.text if hybrid_final is not None else text
                    final_source = (
                        hybrid_final.source
                        if hybrid_final is not None
                        else (
                            "funasr_fast_path"
                            if background_confirmation
                            else "funasr"
                        )
                    )
                    print(
                        f"\nFinal ({final_source}):\n"
                        f"{final_text or '(no text recognised)'}",
                        flush=True,
                    )
                    if hybrid_final is not None:
                        print(f"  Model: {hybrid_final.model}", flush=True)
                        print(f"  Device: {hybrid_final.device}", flush=True)
                        if hybrid_final.processing_ms is not None:
                            print(
                                f"  Whisper final: "
                                f"{hybrid_final.processing_ms / 1000:.2f} s",
                                flush=True,
                            )
                            print(
                                f"  Whisper RTF: {hybrid_final.rtf:.3f}"
                                if hybrid_final.rtf is not None
                                else "  Whisper RTF: n/a",
                                flush=True,
                            )
                        if hybrid_final.fallback_reason:
                            print(
                                f"  Warning: {hybrid_final.fallback_reason}; "
                                "using visible FunASR fallback",
                                flush=True,
                            )
                    else:
                        print(f"  Model: {args.model}", flush=True)
                        print(f"  Device: {provider.actual_device}", flush=True)
                    print(f"  Audio: {duration_ms / 1000:.2f} s", flush=True)
                    print(
                        f"  FunASR streaming compute: {processing_ms / 1000:.2f} s",
                        flush=True,
                    )
                    print(
                        f"  FunASR RTF: {rtf:.3f}"
                        if rtf is not None
                        else "  FunASR RTF: n/a",
                        flush=True,
                    )
                    print(
                        f"  First text latency: {latency_ms:.0f} ms"
                        if latency_ms is not None
                        else "  First text latency: n/a",
                        flush=True,
                    )
                    if args.keep_audio:
                        print(f"  Audio kept at: {write_debug_wav(utterance)}", flush=True)
                    if background_confirmation:
                        utterance_id = completed + 1
                        task = asyncio.create_task(
                            verify_in_background(
                                utterance_id,
                                utterance.copy(),
                                text,
                            ),
                            name=f"whisper-confirm-{utterance_id}",
                        )
                        verification_tasks.add(task)
                        task.add_done_callback(verification_tasks.discard)
                        print(
                            f"  Whisper confirmation #{utterance_id}: queued in background",
                            flush=True,
                        )
                    completed += 1

                await provider.reset()
                segmenter.reset()
                recorder.release(utterance_end)
                fed_samples = 0
                speech_start = None
                streamed_until = None
                ended = True
                print("\nListening...\n", flush=True)
                break

            if ended:
                continue
            if speech_start is None or streamed_until is None:
                if audio.size > int(TARGET_SAMPLE_RATE * IDLE_TRIM_SECONDS):
                    segmenter.reset()
                    recorder.release(
                        audio.size - int(TARGET_SAMPLE_RATE * IDLE_KEEP_SECONDS)
                    )
                    fed_samples = 0
                continue

            if audio.size > streamed_until:
                results = await provider.feed(audio[streamed_until:].copy())
                streamed_until = audio.size
                chunk_results.extend(results)
                first_text_at = _print_chunks(
                    results, fragments, first_text_at=first_text_at
                )

        if verification_tasks:
            print(
                f"\nWaiting for {len(verification_tasks)} background confirmation(s)...",
                flush=True,
            )
            await asyncio.gather(*list(verification_tasks), return_exceptions=True)
        print(f"\nStopped after {completed} utterance(s).")
        return 0
    except (AudioRecordingError, VADUnavailableError, STTError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        recorder.abort()
        if verification_tasks:
            await asyncio.gather(*list(verification_tasks), return_exceptions=True)
        await provider.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", help="macOS input device index or name")
    parser.add_argument("--model", default=DEFAULT_FUNASR_MODEL)
    parser.add_argument("--revision", default=DEFAULT_FUNASR_REVISION)
    parser.add_argument(
        "--final-whisper",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="replace the FunASR preview with one MLX Whisper pass at sentence end",
    )
    parser.add_argument(
        "--whisper-model",
        default=MLXWhisperProvider.DEFAULT_MODEL,
        help="MLX Whisper model used only for final text (default: %(default)s)",
    )
    parser.add_argument(
        "--confirmation-mode",
        choices=("blocking", "background"),
        default="blocking",
        help="wait for Whisper or keep listening while it verifies "
        "(default: %(default)s)",
    )
    parser.add_argument(
        "--max-duration",
        type=float,
        default=DEFAULT_MAX_DURATION_SECONDS,
        help="maximum seconds in one utterance (default: %(default)s)",
    )
    parser.add_argument("--keep-audio", action="store_true")
    parser.add_argument(
        "--vad-threshold", type=float, default=DEFAULT_SPEECH_THRESHOLD
    )
    parser.add_argument(
        "--silence-duration", type=float, default=DEFAULT_SILENCE_DURATION_MS
    )
    parser.add_argument("--speech-pad", type=float, default=DEFAULT_SPEECH_PAD_MS)
    return parser


def _validate_args(parser: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.max_duration <= 0:
        parser.error("--max-duration must be positive")
    if not 0.0 < args.vad_threshold < 1.0:
        parser.error("--vad-threshold must be between 0 and 1")
    if args.silence_duration <= 0:
        parser.error("--silence-duration must be positive")
    if args.speech_pad < 0:
        parser.error("--speech-pad cannot be negative")


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    _validate_args(parser, args)
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
