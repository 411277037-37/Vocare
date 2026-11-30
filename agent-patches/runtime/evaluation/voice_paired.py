"""Run paired/interleaved Sequential vs Streaming Voice E2E trials."""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path

from app.llm.groq_provider import DEFAULT_MODEL as DEFAULT_GROQ_MODEL
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL
from app.rag.storage import DEFAULT_RAG_INDEX
from app.tts.kokoro_provider import DEFAULT_VOICE

from .voice import evaluate_voice_latency


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("audio", type=Path, help="mono PCM16 16 kHz WAV")
    parser.add_argument("--pairs", type=int, default=10)
    parser.add_argument("--timeout", type=float, default=120)
    parser.add_argument("--groq-model", default=DEFAULT_GROQ_MODEL)
    parser.add_argument("--rag-index", type=Path, default=DEFAULT_RAG_INDEX)
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--rag-device", choices=("cpu", "mps"), default="cpu")
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    if args.pairs < 1:
        parser.error("--pairs must be at least 1")

    schedule = tuple(mode for _ in range(args.pairs) for mode in (False, True))
    run_dir, summary = asyncio.run(
        evaluate_voice_latency(
            [args.audio],
            repeats=args.pairs * 2,
            timeout_seconds=args.timeout,
            groq_model=args.groq_model,
            rag_index=args.rag_index,
            embedding_model=args.embedding_model,
            rag_device=args.rag_device,
            voice=args.voice,
            mode_schedule=schedule,
            output_root=args.output_root,
        )
    )
    print(f"Results: {run_dir.resolve()}")
    print(
        json.dumps(
            {
                "by_mode": summary["by_mode"],
                "paired_difference_streaming_minus_sequential_ms": summary[
                    "paired_difference_streaming_minus_sequential_ms"
                ],
                "paired_difference_median_ci95": summary[
                    "paired_difference_median_ci95"
                ],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0 if summary["failures"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
