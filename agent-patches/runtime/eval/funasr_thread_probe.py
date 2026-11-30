"""Counterbalanced CPU-thread probe on the existing 14 STT recordings.

Changes only the loaded AutoModel's in-process ncpu configuration, not the
production provider or model files. Text agreement is not CER/WER accuracy.
"""

import argparse
import asyncio
import json
import statistics
from pathlib import Path

from app.stt.funasr_streaming_provider import FunASRStreamingProvider
from app.stt.vad import SpeechSegmenter
from eval.final_validation_common import provenance
from evaluation.audio import find_first_utterance, load_pcm16_mono_wav
from evaluation.common import append_jsonl, create_run_dir, write_json


def select_threads(provider, count):
    model = provider._model
    model._base_kwargs_map["kwargs"]["ncpu"] = count
    model.kwargs["ncpu"] = count


async def run(root):
    source = Path("evaluation/results/stt_20260922_115607_170647/config.json")
    clips = json.loads(source.read_text())["configuration"]["audio_paths"]
    run_dir = create_run_dir("funasr_thread_probe", root)
    before = provenance()
    provider, segmenter = FunASRStreamingProvider(), SpeechSegmenter()
    await provider.load()
    await asyncio.to_thread(segmenter.load)
    baseline = provider._model._base_kwargs_map["kwargs"]["ncpu"]
    rows = []
    try:
        # Exclude one warm-up per configuration.
        samples, rate = load_pcm16_mono_wav(clips[0], expected_sample_rate=16000)
        warm, *_ = find_first_utterance(samples, segmenter, sample_rate=rate)
        for count in (4, 1, 2):
            select_threads(provider, count)
            await provider.reset()
            await provider.feed(warm, is_final=True)
        for index, clip in enumerate(clips):
            samples, rate = load_pcm16_mono_wav(clip, expected_sample_rate=16000)
            utterance, *_ = find_first_utterance(samples, segmenter, sample_rate=rate)
            order = (4, 1, 2)
            order = order[index % 3:] + order[:index % 3]
            for count in order:
                select_threads(provider, count)
                await provider.reset()
                chunks = await provider.feed(utterance, is_final=True)
                processing_ms = sum(chunk.processing_ms for chunk in chunks)
                audio_ms = utterance.size / rate * 1000
                row = {"clip": clip, "ncpu": count, "processing_ms": processing_ms,
                       "audio_ms": audio_ms, "rtf": processing_ms / audio_ms,
                       "text": "".join(chunk.text for chunk in chunks),
                       "chunk_count": len(chunks)}
                rows.append(row)
                append_jsonl(run_dir / "raw.jsonl", row)
                print(f"{clip} ncpu={count}: RTF={row['rtf']:.3f}", flush=True)
    finally:
        select_threads(provider, baseline)
        await provider.close()
    after = provenance()
    summary = {"scope": "local engineering probe; not accuracy",
               "provenance_before": before, "provenance_after": after,
               "app_code_unchanged_during_run": before["app_tree_sha256"] == after["app_tree_sha256"],
               "clips": len(clips), "runs": len(rows), "baseline_ncpu": baseline,
               "conditions": {str(count): {
                   "median_rtf": statistics.median(row["rtf"] for row in rows if row["ncpu"] == count),
                   "max_rtf": max(row["rtf"] for row in rows if row["ncpu"] == count),
                   "exact_text_agreement_with_4": sum(
                       next(row["text"] for row in rows if row["clip"] == clip and row["ncpu"] == count)
                       == next(row["text"] for row in rows if row["clip"] == clip and row["ncpu"] == 4)
                       for clip in clips),
               } for count in (4, 1, 2)}}
    write_json(run_dir / "summary.json", summary)
    print(json.dumps(summary["conditions"], ensure_ascii=False, indent=2), flush=True)
    print(f"Results: {run_dir}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=Path("eval/results/system_validation_20261003"))
    args = parser.parse_args()
    asyncio.run(run(args.output_root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
