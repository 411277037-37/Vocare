import argparse
import asyncio
import contextlib
import signal
import sys
import time
from pathlib import Path

from ..audio.stream_player import (
    DEFAULT_PREBUFFER_MS,
    AudioPlaybackError,
    AudioStreamPlayer,
)
from ..audio.wav_writer import StreamingWavWriter, WavWriteError
from .provider import SynthesisError, TTSError
from .schemas import StreamingTTSResult
from .voicebox_provider import (
    CPU_OPERATIONS,
    DEFAULT_PROFILE,
    DEFAULT_STREAMING_INTERVAL_S,
    MODEL_PROFILES,
    VoiceboxProvider,
)


DEFAULT_OUTPUT = Path("data/voices/output/voicebox_stream_test.wav")


async def stream_to_file(
    provider: VoiceboxProvider,
    *,
    text: str,
    reference_audio: str,
    reference_text: str,
    output: Path | str,
    streaming_interval: float = DEFAULT_STREAMING_INTERVAL_S,
    prebuffer_ms: float = DEFAULT_PREBUFFER_MS,
    verbose: bool = True,
) -> StreamingTTSResult:
    """Play each chunk as it is generated while saving the whole utterance."""
    # Validate before loading, so bad input fails in milliseconds not seconds.
    if not text.strip():
        raise SynthesisError("Synthesis text cannot be blank")
    voice_mode = provider.validate_reference(reference_audio, reference_text)

    if verbose:
        print("Loading model...", flush=True)
    model_load_ms = await provider.preload()
    sample_rate = provider.model_sample_rate
    if sample_rate is None:
        raise SynthesisError("Model reported no sample rate after loading")

    output_path = Path(output)
    player = AudioStreamPlayer(sample_rate, prebuffer_ms=prebuffer_ms)
    writer = StreamingWavWriter(output_path, sample_rate)
    chunks = provider.stream_synthesize(
        text,
        reference_audio=reference_audio,
        reference_text=reference_text,
        streaming_interval=streaming_interval,
    )

    time_to_first_chunk_ms: float | None = None
    playback_announced = False
    chunk_count = 0

    if verbose:
        print("Generating...", flush=True)
        print()
    try:
        player.start()
        with writer:
            started = time.perf_counter()
            async for chunk in chunks:
                if chunk.sample_rate != sample_rate:
                    raise SynthesisError(
                        f"Chunk {chunk.sequence} is {chunk.sample_rate} Hz but the "
                        f"device is open at {sample_rate} Hz"
                    )
                if time_to_first_chunk_ms is None:
                    time_to_first_chunk_ms = (time.perf_counter() - started) * 1000
                    if verbose:
                        # Flushed: this progress is only useful as it happens.
                        print(f"First chunk: {time_to_first_chunk_ms:.0f} ms", flush=True)
                player.write(chunk.samples)
                writer.append(chunk.samples)
                chunk_count += 1
                if verbose:
                    print(f"Chunk {chunk_count}", flush=True)
                    # The callback records this, so it is noticed on the next
                    # chunk; the reported time is still the exact one.
                    if not playback_announced and player.first_output_at is not None:
                        started_ms = (player.first_output_at - started) * 1000
                        print(f"Playing: first audio out at {started_ms:.0f} ms", flush=True)
                        playback_announced = True

            generation_ms = (time.perf_counter() - started) * 1000
            if time_to_first_chunk_ms is None:
                raise SynthesisError("Voicebox produced no audio")

            player.mark_source_finished()
            # Off the event loop, so Ctrl+C still lands while audio drains.
            await asyncio.to_thread(player.wait_until_drained)
            first_output_at = player.first_output_at
            time_to_first_playback_ms = (
                None if first_output_at is None else (first_output_at - started) * 1000
            )
            playback_ms = (
                0.0 if first_output_at is None else (time.perf_counter() - first_output_at) * 1000
            )
            audio_path = writer.finalize()
    finally:
        # aclose() stops the producer thread; the generator's cleanup is
        # synchronous, so this stays safe even when the task was cancelled.
        with contextlib.suppress(Exception):
            await chunks.aclose()
        player.stop()

    audio_duration_ms = writer.duration_ms
    return StreamingTTSResult(
        audio_path=audio_path.resolve(),
        model=provider.model_name,
        voice_mode=voice_mode,
        device=provider.device,
        time_to_first_chunk_ms=time_to_first_chunk_ms,
        time_to_first_playback_ms=time_to_first_playback_ms,
        generation_ms=generation_ms,
        playback_ms=playback_ms,
        audio_duration_ms=audio_duration_ms,
        rtf=generation_ms / audio_duration_ms if audio_duration_ms else 0.0,
        chunk_count=chunk_count,
        underrun_count=player.underrun_count,
        underrun_ms=player.underrun_ms,
        device_underflow_count=player.device_underflow_count,
        model_load_ms=model_load_ms,
        peak_memory_mb=provider.last_peak_memory_mb,
        cpu_fallback=False,
        cpu_operations=list(CPU_OPERATIONS),
    )


def report(args: argparse.Namespace, result: StreamingTTSResult, provider: VoiceboxProvider) -> None:
    print()
    print(f"Text: {args.text}")
    print(f"Reference: {args.reference_audio}")
    print(f"Profile: {provider.profile}")
    print(f"Model: {result.model}")
    print(f"Device: {result.device}")
    print(f"Output: {result.audio_path}")
    print(f"Model load: {(result.model_load_ms or 0) / 1000:.3f} s")
    print(f"Time to first chunk: {result.time_to_first_chunk_ms:.0f} ms")
    playback = result.time_to_first_playback_ms
    print(
        "Time to first playback: "
        + ("never played" if playback is None else f"{playback:.0f} ms")
        + " (audio handed to the device, excluding output-device latency)"
    )
    print(f"Chunk count: {result.chunk_count}")
    print(f"Generation time: {result.generation_ms / 1000:.3f} s")
    print(f"Playback time: {result.playback_ms / 1000:.3f} s")
    print(f"Audio duration: {result.audio_duration_ms / 1000:.3f} s")
    print(f"RTF: {result.rtf:.4f}")
    print(
        f"Playback underruns: {result.underrun_count} "
        f"({result.underrun_ms / 1000:.3f} s of inserted silence, "
        f"{result.device_underflow_count} device underflows)"
    )
    print(f"Peak MLX memory: {(result.peak_memory_mb or 0):.1f} MB")
    print(f"CPU fallback: {result.cpu_fallback}")
    print(f"Expected CPU operations: {', '.join(result.cpu_operations)}")
    print(f"MLX devices: {provider.last_tensor_devices}")


async def run(args: argparse.Namespace, provider: VoiceboxProvider) -> int:
    transcript_path = Path(args.reference_text)
    if not transcript_path.is_file():
        print(f"Error: Reference transcript not found: {transcript_path}", file=sys.stderr)
        return 1

    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    handled_sigint = False
    if task is not None:
        with contextlib.suppress(NotImplementedError):
            loop.add_signal_handler(signal.SIGINT, task.cancel)
            handled_sigint = True

    try:
        result = await stream_to_file(
            provider,
            text=args.text,
            reference_audio=args.reference_audio,
            reference_text=transcript_path.read_text(encoding="utf-8").strip(),
            output=args.output,
            streaming_interval=args.streaming_interval,
            prebuffer_ms=args.prebuffer_ms,
        )
    except asyncio.CancelledError:
        print("\nInterrupted: playback stopped and the partial WAV was discarded.")
        return 130
    except (TTSError, AudioPlaybackError, WavWriteError) as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    except OSError as exc:
        print(f"Error: {exc}", file=sys.stderr)
        return 1
    finally:
        if handled_sigint:
            with contextlib.suppress(NotImplementedError, RuntimeError):
                loop.remove_signal_handler(signal.SIGINT)

    report(args, result, provider)
    return 0


def main() -> int:
    parser = argparse.ArgumentParser(
        description="Stream cloned speech from Voicebox Qwen3-TTS on Apple MLX, "
        "playing each chunk as it is generated"
    )
    parser.add_argument("--text", required=True)
    parser.add_argument("--reference-audio", required=True)
    parser.add_argument("--reference-text", required=True)
    parser.add_argument("--output", default=str(DEFAULT_OUTPUT))
    parser.add_argument("--seed", type=int, default=42)
    parser.add_argument(
        "--streaming-interval",
        type=float,
        default=DEFAULT_STREAMING_INTERVAL_S,
        help="seconds of audio per generated chunk (default: %(default)s)",
    )
    parser.add_argument(
        "--prebuffer-ms",
        type=float,
        default=DEFAULT_PREBUFFER_MS,
        help="audio buffered before playback starts (default: %(default)s)",
    )
    parser.add_argument(
        "--profile",
        choices=sorted(MODEL_PROFILES),
        default=DEFAULT_PROFILE,
        help="quality is the 1.7B bf16 model, fast is the 0.6B 4-bit model "
        "(default: %(default)s)",
    )
    args = parser.parse_args()
    print(f"Voicebox model: {MODEL_PROFILES[args.profile]['model']}")
    provider = VoiceboxProvider(profile=args.profile, seed=args.seed)
    try:
        return asyncio.run(run(args, provider))
    except KeyboardInterrupt:
        return 130
    finally:
        # Joins the inference thread. Done here, with no event loop running,
        # so waiting for it can never stall one.
        provider.close()


if __name__ == "__main__":
    raise SystemExit(main())
