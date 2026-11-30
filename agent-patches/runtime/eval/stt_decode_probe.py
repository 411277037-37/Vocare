"""Local engineering comparison of Whisper's fallback ladder vs one decode.

Uses existing WAVs and unchanged model weights. Does not modify production
defaults or assert accuracy without human-confirmed references.
"""

import argparse
import asyncio
import json
from pathlib import Path

from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.vad import SpeechSegmenter
from eval.final_validation_common import provenance
from evaluation.audio import find_first_utterance, load_pcm16_mono_wav
from evaluation.common import append_jsonl, create_run_dir, write_json


async def run(output_root):
    source = Path("evaluation/results/stt_20260922_115607_170647/config.json")
    clips = json.loads(source.read_text())["configuration"]["audio_paths"]
    run_dir = create_run_dir("stt_decode_probe", output_root)
    provider = MLXWhisperProvider(language="zh", initial_prompt=TRADITIONAL_CHINESE_PROMPT,
                                  condition_on_previous_text=False, hallucination_silence_threshold=1.0)
    segmenter = SpeechSegmenter()
    await provider.load()
    await asyncio.to_thread(segmenter.load)
    original = provider._decode_options
    rows = []
    for index, clip in enumerate(clips):
        audio, rate = load_pcm16_mono_wav(clip, expected_sample_rate=16000)
        utterance, *_ = find_first_utterance(audio, segmenter, sample_rate=rate)
        modes = ("ladder", "single") if index % 2 == 0 else ("single", "ladder")
        for mode in modes:
            provider._decode_options = lambda: {**original(), "temperature": 0.0 if mode == "single" else (0.0, 0.2, 0.4, 0.6, 0.8, 1.0)}
            result = await provider.transcribe_samples(utterance, sample_rate=rate)
            row = {"clip": clip, "mode": mode, "processing_ms": result.processing_ms,
                   "audio_ms": result.duration_ms, "text": result.text,
                   "segments": [{key: segment.get(key) for key in
                                 ("text", "temperature", "avg_logprob", "compression_ratio", "no_speech_prob")}
                                for segment in result.segments]}
            rows.append(row)
            append_jsonl(run_dir / "raw.jsonl", row)
            print(f"{clip} {mode}: {result.processing_ms:.0f} ms {result.text[:50]!r}", flush=True)
    provider._decode_options = original
    summary = {"scope": "engineering probe; not CER/WER or independent accuracy",
               "provenance": provenance(), "clip_count": len(clips), "runs": len(rows),
               "per_clip": [{"clip": clip, **{mode: next(row for row in rows if row["clip"] == clip and row["mode"] == mode)
                            for mode in ("ladder", "single")}} for clip in clips]}
    write_json(run_dir / "summary.json", summary)
    print(f"Results: {run_dir}", flush=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output-root", type=Path, default=Path("eval/results"))
    args = parser.parse_args()
    asyncio.run(run(args.output_root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
