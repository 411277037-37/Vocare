"""A5: STT RTF on the same 14 clips x 3, with the production recognizer settings.

The earlier RTF 0.099 (`evaluation/results/stt_20260922_115607_170647`) ran
`MLXWhisperProvider(model, language)` alone, with the provider defaults
(no initial prompt, condition_on_previous_text=True, no hallucination
threshold) and no FunASR. The voice runtime (`app/conversation/agent_voice_cli.py`)
builds a `HybridStreamingRecognizer` with FunASR paraformer-zh-streaming on CPU
and MLX Whisper with a Traditional-Chinese prompt, condition_on_previous_text
False and hallucination_silence_threshold 1.0. This script builds exactly that.

Per run, as in production: the VAD utterance is fed to FunASR (stride chunks),
flushed, then verified once by MLX Whisper via `recognizer.verify()`.
- whisper_rtf: Whisper processing_ms / utterance duration (same definition as
  the earlier 0.099). Read from Whisper's own result on every call, because a
  run that production rejects as a hallucination (FunASR fallback) reports no
  timing in the final HybridSTTResult although Whisper did run.
- funasr_rtf: summed FunASR chunk processing_ms / utterance duration.
Model loading is excluded, as before.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m eval.a5_stt
"""

from __future__ import annotations

import asyncio
import json
import platform
import statistics
from datetime import datetime
from pathlib import Path

from app.stt.funasr_streaming_provider import (
    DEFAULT_FUNASR_MODEL,
    DEFAULT_FUNASR_CPU_THREADS,
    DEFAULT_FUNASR_REVISION,
    FunASRStreamingProvider,
)
from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT, HybridStreamingRecognizer
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.vad import (
    DEFAULT_SILENCE_DURATION_MS,
    DEFAULT_SPEECH_PAD_MS,
    DEFAULT_SPEECH_THRESHOLD,
    SpeechSegmenter,
)
from evaluation.audio import find_first_utterance, load_pcm16_mono_wav

PREVIOUS_CONFIG = Path("evaluation/results/stt_20260922_115607_170647/config.json")
REPEATS = 3


async def run() -> Path:
    clips = json.loads(PREVIOUS_CONFIG.read_text(encoding="utf-8"))["configuration"][
        "audio_paths"
    ]
    recognizer = HybridStreamingRecognizer(
        streaming_provider=FunASRStreamingProvider(
            model=DEFAULT_FUNASR_MODEL, revision=DEFAULT_FUNASR_REVISION, device="cpu"
        ),
        final_provider=MLXWhisperProvider(
            model=MLXWhisperProvider.DEFAULT_MODEL,
            language="zh",
            initial_prompt=TRADITIONAL_CHINESE_PROMPT,
            condition_on_previous_text=False,
            hallucination_silence_threshold=1.0,
        ),
    )
    segmenter = SpeechSegmenter(
        threshold=DEFAULT_SPEECH_THRESHOLD,
        silence_duration_ms=DEFAULT_SILENCE_DURATION_MS,
        speech_pad_ms=DEFAULT_SPEECH_PAD_MS,
    )
    await recognizer.load()
    await asyncio.to_thread(segmenter.load)

    # A fallback HybridSTTResult carries no timing although Whisper did run.
    # Record Whisper's own processing_ms for every call, without changing it.
    whisper_calls: list[float] = []
    original_transcribe = recognizer.final_provider.transcribe_samples

    async def timed_transcribe(*args, **kwargs):
        result = await original_transcribe(*args, **kwargs)
        whisper_calls.append(result.processing_ms)
        return result

    recognizer.final_provider.transcribe_samples = timed_transcribe

    run_dir = Path("eval/results") / f"a5_stt_{datetime.now():%Y%m%d_%H%M%S}"
    run_dir.mkdir(parents=True)
    records = []
    for clip in clips:
        samples, rate = load_pcm16_mono_wav(clip, expected_sample_rate=16_000)
        for repeat in range(1, REPEATS + 1):
            utterance, start, end, _speech_end_at = find_first_utterance(
                samples, segmenter, sample_rate=rate
            )
            await recognizer.reset()
            await recognizer.feed(utterance, is_final=True)
            funasr_ms = recognizer.streaming_processing_ms
            partial = recognizer.partial_text
            calls_before = len(whisper_calls)
            result = await recognizer.verify(
                utterance, partial_text=partial, sample_rate=rate
            )
            duration_ms = utterance.size / rate * 1000
            whisper_ms = (
                whisper_calls[-1] if len(whisper_calls) > calls_before else None
            )
            records.append(
                {
                    "audio_path": clip,
                    "repeat": repeat,
                    "utterance_ms": duration_ms,
                    "funasr_processing_ms": funasr_ms,
                    "funasr_rtf": funasr_ms / duration_ms,
                    "whisper_processing_ms": whisper_ms,
                    "whisper_rtf": whisper_ms / duration_ms if whisper_ms is not None else None,
                    "result_rtf_reported": result.rtf,
                    "source": result.source,
                    "fallback_reason": result.fallback_reason,
                    "partial_text": partial,
                    "final_text": result.text,
                }
            )
            print(clip, repeat, result.source, records[-1]["whisper_rtf"], flush=True)

    whisper = [r["whisper_rtf"] for r in records if r["whisper_rtf"] is not None]
    funasr = [r["funasr_rtf"] for r in records]
    summary = {
        "config": {
            "clips": clips,
            "clip_list_source": str(PREVIOUS_CONFIG),
            "repeats": REPEATS,
            "funasr_model": DEFAULT_FUNASR_MODEL,
            "funasr_revision": DEFAULT_FUNASR_REVISION,
            "funasr_device": recognizer.streaming_device,
            "funasr_cpu_threads": DEFAULT_FUNASR_CPU_THREADS,
            "whisper_model": MLXWhisperProvider.DEFAULT_MODEL,
            "whisper_device": recognizer.final_device,
            "whisper_options": {
                "temperature": MLXWhisperProvider.DEFAULT_TEMPERATURE,
                "language": "zh",
                "initial_prompt": TRADITIONAL_CHINESE_PROMPT,
                "condition_on_previous_text": False,
                "hallucination_silence_threshold": 1.0,
            },
            "vad": {
                "threshold": DEFAULT_SPEECH_THRESHOLD,
                "silence_duration_ms": DEFAULT_SILENCE_DURATION_MS,
                "speech_pad_ms": DEFAULT_SPEECH_PAD_MS,
            },
            "python": platform.python_version(),
            "platform": platform.platform(),
        },
        "runs": len(records),
        "whisper_rtf_n": len(whisper),
        "whisper_rtf_median": statistics.median(whisper) if whisper else None,
        "whisper_rtf_min": min(whisper) if whisper else None,
        "whisper_rtf_max": max(whisper) if whisper else None,
        "funasr_rtf_median": statistics.median(funasr),
        "funasr_fallback_runs": [
            (r["audio_path"], r["repeat"], r["fallback_reason"])
            for r in records
            if r["source"] != "mlx_whisper"
        ],
    }
    (run_dir / "raw.json").write_text(json.dumps(records, ensure_ascii=False, indent=2), encoding="utf-8")
    (run_dir / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=2), encoding="utf-8")
    await recognizer.close()
    print(json.dumps({k: v for k, v in summary.items() if k != "config"}, ensure_ascii=False))
    print(f"Results: {run_dir.resolve()}")
    return run_dir


if __name__ == "__main__":
    asyncio.run(run())
