"""MLX Whisper RTF and speech-end-to-final-transcript evaluation."""

from __future__ import annotations

import argparse
import asyncio
import time
from pathlib import Path
from typing import Any, Sequence

from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.vad import SpeechSegmenter

from .audio import find_first_utterance, load_pcm16_mono_wav
from .common import (
    append_jsonl,
    bootstrap_median_interval,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)


async def evaluate_stt(
    audio_paths: Sequence[Path],
    *,
    repeats: int = 1,
    model: str = MLXWhisperProvider.DEFAULT_MODEL,
    language: str | None = "zh",
    output_root: Path = Path("evaluation/results"),
    provider: Any | None = None,
    segmenter: SpeechSegmenter | None = None,
) -> tuple[Path, dict[str, Any]]:
    """Run both STT metrics and preserve one JSONL record per attempt."""
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    if not audio_paths:
        raise ValueError("at least one audio path is required")
    run_dir = create_run_dir("stt", output_root)
    raw_path = run_dir / "raw.jsonl"
    resolved_provider = provider or MLXWhisperProvider(model=model, language=language)
    resolved_segmenter = segmenter or SpeechSegmenter()
    write_run_metadata(
        run_dir,
        metric="stt_rtf_and_final_latency",
        configuration={
            "audio_paths": [str(Path(path)) for path in audio_paths],
            "repeats": repeats,
            "model": model,
            "language": language,
            "rtf_definition": "MLX Whisper inference time / utterance audio duration",
            "final_latency_definition": "Silero VAD speech-end event to final transcript available",
        },
    )

    load_started = time.perf_counter()
    await resolved_provider.load()
    model_ready_at = time.perf_counter()
    vad_load_started = time.perf_counter()
    await asyncio.to_thread(resolved_segmenter.load)
    vad_ready_at = time.perf_counter()

    rtf_values: list[float] = []
    final_latency_values: list[float] = []
    success_count = 0
    attempt = 0
    for path in (Path(value) for value in audio_paths):
        samples, sample_rate = load_pcm16_mono_wav(
            path, expected_sample_rate=16_000
        )
        for repeat in range(1, repeats + 1):
            attempt += 1
            record: dict[str, Any] = {
                "attempt": attempt,
                "audio_path": str(path.resolve()),
                "repeat": repeat,
                "status": "ok",
                "recorded_at": iso_now(),
            }
            try:
                utterance, start_sample, end_sample, speech_end_at = (
                    find_first_utterance(
                        samples,
                        resolved_segmenter,
                        sample_rate=sample_rate,
                    )
                )
                result = await resolved_provider.transcribe_samples(
                    utterance, sample_rate=sample_rate
                )
                final_transcript_at = time.perf_counter()
                final_latency_ms = (final_transcript_at - speech_end_at) * 1000
                rtf = result.rtf
                record.update(
                    {
                        "speech_start_sample": start_sample,
                        "speech_end_sample": end_sample,
                        "speech_end_at_perf_counter": speech_end_at,
                        "final_transcript_at_perf_counter": final_transcript_at,
                        "final_stt_latency_ms": final_latency_ms,
                        "audio_duration_ms": result.duration_ms,
                        "inference_ms": result.processing_ms,
                        "rtf": rtf,
                        "text": result.text,
                        "language": result.language,
                        "model": result.model,
                        "device": resolved_provider.actual_device,
                    }
                )
                final_latency_values.append(final_latency_ms)
                if rtf is not None:
                    rtf_values.append(rtf)
                success_count += 1
            except Exception as exc:
                record.update(
                    {
                        "status": "error",
                        "error_type": type(exc).__name__,
                        "error": str(exc),
                    }
                )
            append_jsonl(raw_path, record)

    summary = {
        "metric": "stt_rtf_and_final_latency",
        "completed_at": iso_now(),
        "attempts": attempt,
        "successes": success_count,
        "failures": attempt - success_count,
        "model_load_ms": (model_ready_at - load_started) * 1000,
        "vad_load_ms": (vad_ready_at - vad_load_started) * 1000,
        "device": resolved_provider.actual_device,
        "rtf": latency_statistics(rtf_values),
        "rtf_median_ci95": bootstrap_median_interval(rtf_values),
        "final_stt_latency_ms": latency_statistics(final_latency_values),
        "raw_results": str(raw_path.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", nargs="+", type=Path, help="mono PCM16 16 kHz WAV")
    parser.add_argument("--repeat", type=int, default=1)
    parser.add_argument("--model", default=MLXWhisperProvider.DEFAULT_MODEL)
    parser.add_argument("--language", default="zh")
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    return parser


def main() -> int:
    args = build_parser().parse_args()
    run_dir, summary = asyncio.run(
        evaluate_stt(
            args.audio,
            repeats=args.repeat,
            model=args.model,
            language=args.language,
            output_root=args.output_root,
        )
    )
    print(f"Results: {run_dir.resolve()}")
    print(f"STT RTF: {summary['rtf']}")
    print(f"Final STT latency (ms): {summary['final_stt_latency_ms']}")
    return 0 if summary["failures"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
