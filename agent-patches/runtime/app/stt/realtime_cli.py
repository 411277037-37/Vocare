"""Microphone transcription with rolling MLX Whisper updates and Silero VAD.

Silero VAD marks where each sentence begins and ends while rolling Whisper
passes keep updating a partial transcript inside it. When the speaker pauses
long enough, the whole utterance is transcribed once more as the final text and
the loop returns to listening.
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
    AudioRecordingError,
    AudioRecorder,
    create_recording_path,
)

from .mlx_whisper_provider import MLXWhisperProvider
from .provider import STTError
from .vad import (
    DEFAULT_SILENCE_DURATION_MS,
    DEFAULT_SPEECH_PAD_MS,
    DEFAULT_SPEECH_THRESHOLD,
    SpeechEvent,
    SpeechSegmenter,
    VADUnavailableError,
)


PARTIAL_INTERVAL_SECONDS = 2.0
MIN_PARTIAL_SECONDS = 1.2
DEFAULT_MAX_DURATION_SECONDS = 30.0
# How often the loop drains the microphone into the VAD. Well under the silence
# window, so a sentence end is noticed almost as soon as Silero reports it.
VAD_POLL_SECONDS = 0.1
# Anything shorter than this is a cough or a door, not a sentence worth sending
# to Whisper.
MIN_UTTERANCE_SECONDS = 0.3
# While nobody is speaking the buffer is trimmed back to a short tail, so idle
# room tone cannot fill it up to --max-duration.
IDLE_TRIM_SECONDS = 5.0
IDLE_KEEP_SECONDS = 1.0
CHINESE_PROMPT = "以下是繁體中文口語錄音，請忠實辨識，不要重複沒有說過的內容。"


def collapse_repeated_text(text: str) -> str:
    """Collapse obvious consecutive sentence hallucinations."""
    compact = re.sub(r"\s+", "", text).strip()
    if not compact:
        return ""
    sentences = [item for item in re.split(r"(?<=[。！？!?])", compact) if item]
    collapsed: list[str] = []
    for sentence in sentences:
        if not collapsed or sentence != collapsed[-1]:
            collapsed.append(sentence)
    return "".join(collapsed)


def write_debug_wav(samples: np.ndarray, directory: Path = Path("data/audio/tmp")) -> Path:
    path = create_recording_path(directory)
    AudioRecorder._write_wav(path, samples)
    return path


async def run(args: argparse.Namespace) -> int:
    device: int | str | None = args.device
    if isinstance(device, str) and device.isdigit():
        device = int(device)
    provider = MLXWhisperProvider(
        language=args.language,
        initial_prompt=CHINESE_PROMPT if args.language == "zh" else None,
        condition_on_previous_text=False,
        hallucination_silence_threshold=1.0,
    )
    segmenter = SpeechSegmenter(
        threshold=args.vad_threshold,
        silence_duration_ms=args.silence_duration,
        speech_pad_ms=args.speech_pad,
    )
    recorder = LiveAudioRecorder(device=device, max_duration_seconds=args.max_duration)
    stop_event = asyncio.Event()
    loop = asyncio.get_running_loop()
    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, stop_event.set)
        except NotImplementedError:
            pass

    # Whisper runs on a worker thread; one call at a time, so a rolling partial
    # and a final transcription never overlap on the model.
    whisper_lock = asyncio.Lock()
    utterance_id = 0
    last_partial_text = ""
    partial_task: asyncio.Task | None = None

    async def emit_partial(samples: np.ndarray, uid: int) -> None:
        nonlocal last_partial_text
        try:
            async with whisper_lock:
                if uid != utterance_id:
                    return  # the sentence ended while this partial was queued
                result = await provider.transcribe_samples(samples)
        except STTError as exc:
            # A partial is a preview; losing one must not end the session, and
            # the final transcription of this sentence still runs.
            print(f"\n(partial transcription failed: {exc})", flush=True)
            return
        text = collapse_repeated_text(result.text)
        if text and text != last_partial_text and uid == utterance_id:
            last_partial_text = text
            print(f"\nPartial:\n{text}\n", flush=True)

    try:
        print("Loading MLX Whisper...", flush=True)
        await provider.load()
        print("Loading Silero VAD...", flush=True)
        await asyncio.to_thread(segmenter.load)
        print("Ready.\n", flush=True)

        recorder.start()
        print("Listening... Press Ctrl+C to finish.\n", flush=True)

        speech_start: int | None = None
        fed_samples = 0
        last_partial_at = 0.0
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

            # A speaker who never pauses would grow the buffer without bound, so
            # treat the cap as the end of the sentence.
            if speech_start is not None and recorder.reached_limit:
                events = [*events, SpeechEvent("end", audio.size)]

            for event in events:
                if event.is_start:
                    speech_start = event.sample
                    last_partial_text = ""
                    last_partial_at = time.perf_counter()
                    print("Speech started", flush=True)
                    continue
                if speech_start is None:
                    continue

                print("\nSpeech ended", flush=True)
                utterance = audio[speech_start : min(event.sample, audio.size)].copy()
                utterance_id += 1  # retires any partial still in flight
                if partial_task is not None and not partial_task.done():
                    await partial_task
                partial_task = None

                await _finalise(
                    utterance, provider, whisper_lock, args=args, language=args.language
                )
                completed += 1

                segmenter.reset()
                recorder.release(event.sample)
                fed_samples = 0
                speech_start = None
                print("\nListening...\n", flush=True)
                break  # indices just moved; re-read the buffer next poll

            if speech_start is None:
                # Nobody is talking, so drop the accumulated room tone. Without
                # this the buffer would reach its cap during a long silence and
                # the recorder would stop accepting audio altogether. A short
                # tail is kept and re-fed so a word starting mid-trim survives.
                if audio.size > int(TARGET_SAMPLE_RATE * IDLE_TRIM_SECONDS):
                    segmenter.reset()
                    recorder.release(audio.size - int(TARGET_SAMPLE_RATE * IDLE_KEEP_SECONDS))
                    fed_samples = 0
                continue
            if stop_event.is_set():
                continue

            spoken = audio.size - speech_start
            due = time.perf_counter() - last_partial_at >= args.interval
            idle = partial_task is None or partial_task.done()
            if due and idle and spoken >= int(TARGET_SAMPLE_RATE * MIN_PARTIAL_SECONDS):
                last_partial_at = time.perf_counter()
                partial_task = asyncio.create_task(
                    emit_partial(audio[speech_start:].copy(), utterance_id)
                )

        if partial_task is not None and not partial_task.done():
            utterance_id += 1
            await asyncio.gather(partial_task, return_exceptions=True)
        print(f"\nStopped after {completed} utterance(s).")
        return 0
    except VADUnavailableError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except (AudioRecordingError, STTError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        recorder.abort()


async def _finalise(
    utterance: np.ndarray,
    provider: MLXWhisperProvider,
    whisper_lock: asyncio.Lock,
    *,
    args: argparse.Namespace,
    language: str,
) -> None:
    """Transcribe one complete sentence and report it."""
    duration = utterance.size / TARGET_SAMPLE_RATE
    if utterance.size < int(TARGET_SAMPLE_RATE * MIN_UTTERANCE_SECONDS):
        print(f"\n(ignored {duration:.2f} s of sound, too short to be speech)", flush=True)
        return

    async with whisper_lock:
        result = await provider.transcribe_samples(utterance)
    text = collapse_repeated_text(result.text)
    print(f"\nFinal:\n{text or '(no speech detected)'}", flush=True)
    print(
        f"  [{result.language or language} · {duration:.2f} s audio · "
        f"{result.processing_ms / 1000:.2f} s transcription"
        + (f" · RTF {result.rtf:.3f}]" if result.rtf is not None else "]"),
        flush=True,
    )
    if args.keep_audio:
        print(f"  Audio kept at: {write_debug_wav(utterance)}", flush=True)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--device", help="Input device index or name")
    parser.add_argument("--language", default="zh")
    parser.add_argument(
        "--interval",
        type=float,
        default=PARTIAL_INTERVAL_SECONDS,
        help="seconds between rolling partial transcriptions (default: %(default)s)",
    )
    parser.add_argument(
        "--max-duration",
        type=float,
        default=DEFAULT_MAX_DURATION_SECONDS,
        help="longest single utterance before it is cut and finalised "
        "(default: %(default)s)",
    )
    parser.add_argument(
        "--keep-audio",
        action="store_true",
        help="save each VAD-segmented sentence as a WAV for debugging",
    )
    parser.add_argument(
        "--vad-threshold",
        type=float,
        default=DEFAULT_SPEECH_THRESHOLD,
        help="Silero speech probability above which audio counts as speech "
        "(default: %(default)s)",
    )
    parser.add_argument(
        "--silence-duration",
        type=float,
        default=DEFAULT_SILENCE_DURATION_MS,
        help="milliseconds of silence that end a sentence; raise it if natural "
        "pauses cut you off (default: %(default)s)",
    )
    parser.add_argument(
        "--speech-pad",
        type=float,
        default=DEFAULT_SPEECH_PAD_MS,
        help="milliseconds kept either side of detected speech so the first and "
        "last syllable survive (default: %(default)s)",
    )
    return parser


def main() -> int:
    parser = build_parser()
    args = parser.parse_args()
    if args.interval < MIN_PARTIAL_SECONDS:
        parser.error(f"--interval must be at least {MIN_PARTIAL_SECONDS}")
    if args.max_duration <= 0:
        parser.error("--max-duration must be positive")
    if not 0.0 < args.vad_threshold < 1.0:
        parser.error("--vad-threshold must be between 0 and 1")
    if args.silence_duration <= 0:
        parser.error("--silence-duration must be positive")
    if args.speech_pad < 0:
        parser.error("--speech-pad cannot be negative")
    return asyncio.run(run(args))


if __name__ == "__main__":
    raise SystemExit(main())
