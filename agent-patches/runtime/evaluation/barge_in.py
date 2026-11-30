"""Interactive Barge-in latency measurement against real playback teardown."""

from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path
from typing import Any

from app.audio.live_recorder import LiveAudioRecorder
from app.audio.macos_aec import (
    MacOSAECLiveAudioRecorder,
    MacOSAECStreamPlayer,
    MacOSVoiceIOClient,
)
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.stt.vad import SpeechSegmenter
from app.tts.kokoro_streaming import KokoroSentenceStream
from app.tts.schemas import RenderedAudio

from .audio import load_pcm16_mono_wav
from .common import (
    append_jsonl,
    bootstrap_median_interval,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)
from .playback import MeasuredAudioStreamPlayer, MeasuredPlayerProxy


async def _run_trial(
    playback_samples,
    playback_rate: int,
    *,
    segmenter: SpeechSegmenter,
    confirm_ms: float,
    timeout_seconds: float,
    device: int | str | None,
    speaker_aec: bool,
    interrupted_output_path: Path,
) -> dict[str, Any]:
    client = MacOSVoiceIOClient() if speaker_aec else None
    recorder = (
        MacOSAECLiveAudioRecorder(client, max_duration_seconds=timeout_seconds + 5)
        if client is not None
        else LiveAudioRecorder(device=device, max_duration_seconds=timeout_seconds + 5)
    )
    player: Any | None = None

    def player_factory(sample_rate: int, *, prebuffer_ms: float = 0.0):
        nonlocal player
        if client is not None:
            player = MeasuredPlayerProxy(
                MacOSAECStreamPlayer(
                    client, sample_rate, prebuffer_ms=prebuffer_ms
                )
            )
        else:
            player = MeasuredAudioStreamPlayer(
                sample_rate, prebuffer_ms=prebuffer_ms
            )
        return player

    class FixedAudioProvider:
        async def render_audio(self, _text: str) -> RenderedAudio:
            return RenderedAudio(
                samples=playback_samples,
                sample_rate=playback_rate,
                processing_ms=0.0,
            )

    speech_stream: KokoroSentenceStream | None = None
    speech_task: asyncio.Task | None = None

    segmenter.reset()
    capture_started_at: float | None = None
    speech_start_sample: int | None = None
    speech_start_at: float | None = None
    speech_detected_at: float | None = None
    confirmation_started_at: float | None = None
    processed = 0
    try:
        recorder.start()
        capture_started_at = time.perf_counter()
        speech_stream = KokoroSentenceStream(
            FixedAudioProvider(),
            interrupted_output_path,
            trusted=True,
            player_factory=player_factory,
        )
        speech_stream.feed_text("評估播放。")
        speech_task = asyncio.create_task(
            speech_stream.finish(), name="evaluation-barge-in-playback"
        )
        deadline = time.perf_counter() + timeout_seconds
        while time.perf_counter() < deadline:
            await asyncio.sleep(0.02)
            if speech_task.done():
                await speech_task
                raise TimeoutError("Playback finished before a confirmed Barge-in")
            snapshot = recorder.snapshot()
            if snapshot.size <= processed:
                continue
            events = segmenter.feed(snapshot[processed:].copy())
            processed = snapshot.size
            for event in events:
                if event.is_start and speech_start_sample is None:
                    speech_start_sample = event.sample
                    # Map Silero's start sample back to the capture clock. This
                    # is earlier and more faithful than stamping only when the
                    # model finally emits the start event.
                    speech_start_at = (
                        capture_started_at + event.sample / TARGET_SAMPLE_RATE
                    )
                    speech_detected_at = time.perf_counter()
                    confirmation_started_at = speech_detected_at
                elif (
                    not event.is_start
                    and confirmation_started_at is not None
                    and (player is None or player.playback_stopped_at is None)
                ):
                    # A sound shorter than the production confirmation window
                    # is not accepted as a Barge-in.
                    speech_start_sample = None
                    speech_start_at = None
                    speech_detected_at = None
                    confirmation_started_at = None
            if (
                confirmation_started_at is not None
                and segmenter.is_speaking
                and (time.perf_counter() - confirmation_started_at) * 1000
                >= confirm_ms
            ):
                if speech_stream is None or player is None:
                    raise RuntimeError("Playback had not started when Barge-in was confirmed")
                # This is the production cancellation path. abort() cancels the
                # stream task; its finally block then stops the real player.
                await speech_stream.abort()
                if speech_task is not None:
                    await asyncio.gather(speech_task, return_exceptions=True)
                if speech_start_at is None or player.playback_stopped_at is None:
                    raise RuntimeError("Barge-in timestamps were not captured")
                return {
                    "status": "ok",
                    "capture_started_at_perf_counter": capture_started_at,
                    "user_speech_start_sample": speech_start_sample,
                    "user_speech_start_at_perf_counter": speech_start_at,
                    "speech_start_detected_at_perf_counter": speech_detected_at,
                    "stop_requested_at_perf_counter": player.playback_stop_requested_at,
                    "playback_stopped_at_perf_counter": player.playback_stopped_at,
                    "speech_start_detection_ms": (
                        (speech_detected_at - speech_start_at) * 1000
                        if speech_detected_at is not None
                        else None
                    ),
                    "barge_in_latency_ms": (
                        player.playback_stopped_at - speech_start_at
                    )
                    * 1000,
                    "stop_teardown_ms": (
                        player.playback_stopped_at
                        - player.playback_stop_requested_at
                    )
                    * 1000,
                    "measurement": (
                        "VAD speech-start sample mapped to capture clock -> "
                        "playback abort/close completed"
                    ),
                }
        raise TimeoutError("No confirmed user speech occurred before the trial timeout")
    finally:
        if speech_stream is not None:
            await speech_stream.abort()
        if speech_task is not None:
            await asyncio.gather(speech_task, return_exceptions=True)
        if player is not None and player.playback_stopped_at is None:
            player.stop()
        recorder.abort()
        if client is not None:
            client.close()


async def evaluate_barge_in(
    playback_audio: Path,
    *,
    trials: int = 3,
    confirm_ms: float = 180,
    timeout_seconds: float = 20,
    device: int | str | None = None,
    speaker_aec: bool = False,
    output_root: Path = Path("evaluation/results"),
) -> tuple[Path, dict[str, Any]]:
    if trials < 1:
        raise ValueError("trials must be at least 1")
    samples, sample_rate = load_pcm16_mono_wav(playback_audio)
    if speaker_aec and sample_rate != 24_000:
        raise ValueError("--speaker-aec requires a 24 kHz playback WAV")
    run_dir = create_run_dir("barge_in", output_root)
    raw_path = run_dir / "raw.jsonl"
    write_run_metadata(
        run_dir,
        metric="barge_in_latency",
        configuration={
            "playback_audio": str(playback_audio.resolve()),
            "trials": trials,
            "confirm_ms": confirm_ms,
            "timeout_seconds": timeout_seconds,
            "device": device,
            "speaker_aec": speaker_aec,
            "definition": "VAD user-speech start sample to completed playback abort/close",
        },
    )
    segmenter = SpeechSegmenter()
    await asyncio.to_thread(segmenter.load)
    latencies: list[float] = []
    teardown_latencies: list[float] = []
    successes = 0
    for trial in range(1, trials + 1):
        print(
            f"Trial {trial}/{trials}: press Enter, wait for playback, then speak to interrupt.",
            flush=True,
        )
        await asyncio.to_thread(input)
        started = time.perf_counter()
        record: dict[str, Any] = {
            "trial": trial,
            "recorded_at": iso_now(),
            "trial_started_at_perf_counter": started,
        }
        try:
            result = await _run_trial(
                samples,
                sample_rate,
                segmenter=segmenter,
                confirm_ms=confirm_ms,
                timeout_seconds=timeout_seconds,
                device=device,
                speaker_aec=speaker_aec,
                interrupted_output_path=run_dir / f"trial_{trial:03d}.wav",
            )
            record.update(result)
            latencies.append(float(result["barge_in_latency_ms"]))
            teardown_latencies.append(float(result["stop_teardown_ms"]))
            successes += 1
            print(f"Barge-in latency: {result['barge_in_latency_ms']:.1f} ms")
        except Exception as exc:
            record.update(
                {
                    "status": "error",
                    "error_type": type(exc).__name__,
                    "error": str(exc),
                }
            )
            print(f"Trial failed: {exc}")
        record["trial_completed_at_perf_counter"] = time.perf_counter()
        append_jsonl(raw_path, record)

    summary = {
        "metric": "barge_in_latency",
        "completed_at": iso_now(),
        "trials": trials,
        "successes": successes,
        "failures": trials - successes,
        "barge_in_latency_ms": latency_statistics(latencies),
        "barge_in_median_ci95": bootstrap_median_interval(latencies),
        "playback_stop_teardown_ms": latency_statistics(teardown_latencies),
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("playback_audio", type=Path)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--confirm-ms", type=float, default=180)
    parser.add_argument("--timeout", type=float, default=20)
    parser.add_argument("--device")
    parser.add_argument(
        "--speaker-aec",
        action="store_true",
        help="Use the existing Apple Voice Processing AEC path (24 kHz WAV only)",
    )
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    device: int | str | None = args.device
    if isinstance(device, str) and device.isdigit():
        device = int(device)
    run_dir, summary = asyncio.run(
        evaluate_barge_in(
            args.playback_audio,
            trials=args.trials,
            confirm_ms=args.confirm_ms,
            timeout_seconds=args.timeout,
            device=device,
            speaker_aec=args.speaker_aec,
            output_root=args.output_root,
        )
    )
    print(f"Results: {run_dir.resolve()}")
    print(f"Barge-in latency (ms): {summary['barge_in_latency_ms']}")
    return 0 if summary["failures"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
