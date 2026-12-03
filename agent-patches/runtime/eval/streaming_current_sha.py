"""C: current-SHA paired Sequential vs Streaming rerun (chat route only).

This reuses ``evaluation.streaming_validation.evaluate`` unchanged -- the same
input manifest, counterbalanced schedule, timeline marks, validity checks and
input-cluster bootstrap as the 2026-09-28 study -- so the two runs are measured
the same way. Only three constructors inside that module are substituted, so
the pipeline is wired like ``app/conversation/agent_voice_cli.py`` today:

1. ``RAGRetriever`` -> ``build_health_rag_retriever`` (production reranker path;
   the reranker is loaded and warmed like the CLI does).
2. ``AgentVoicePipeline`` -> same class with a ``DecisionTraceRecorder``
   (the production CLI records a trace every turn, inside the latency path).
3. ``make_unified_agent_planner`` -> same factory with the Reminder Route Guard
   wired to a fresh per-run reminder store (as a fresh CLI session has).

Nothing else changes: no production file, threshold, model or prompt. Memory
extraction is not attached (as in 2026-09-28): it runs after playback and is not
in the Speech End -> First Audio window.

Run from the project root (plays audio on the default output device):
    .venv-companion/bin/python -m eval.streaming_current_sha
"""

from __future__ import annotations

import argparse
import asyncio
import functools
import json
from datetime import datetime
from pathlib import Path
from typing import Any

import evaluation.streaming_validation as sv
from app.agent import make_unified_agent_planner
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.decision_trace import DecisionTraceRecorder, DecisionTraceStore
from app.rag.reranker import CrossEncoderReranker
from app.rag.retriever import (
    PRODUCTION_RERANKER_DTYPE,
    PRODUCTION_RERANKER_MAX_LENGTH,
    build_health_rag_retriever,
)
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools

from .final_validation_common import production_config, provenance, write_json

OUTPUT_ROOT = Path("eval/results")
SUBSTITUTIONS = {
    "RAGRetriever": "build_health_rag_retriever (production reranker path, warmed)",
    "AgentVoicePipeline": "AgentVoicePipeline + DecisionTraceRecorder (per-run SQLite)",
    "make_unified_agent_planner": "make_unified_agent_planner + Reminder Route Guard",
}


BUILTIN_OUTPUT_HINTS = ("揚聲器", "macbook", "built-in", "speakers")


def select_output_device(choice: str) -> dict[str, Any]:
    """Pick the output device for this process only (no system setting changes).

    ``default`` keeps macOS's default. ``builtin`` selects the Mac's own speaker,
    the device used by the 2026-09-26 hardware runs; on 2026-09-30 the system
    default was an external display ("LCDTV") that PortAudio could not open at
    24 kHz mono, which failed every turn of the first attempt.
    """
    import sounddevice as sd
    from evaluation.voice_hardware_validation import _output_muted, _output_volume

    if choice == "builtin":
        matches = [
            index
            for index, info in enumerate(sd.query_devices())
            if info["max_output_channels"] > 0
            and any(hint in info["name"].lower() for hint in BUILTIN_OUTPUT_HINTS)
        ]
        if not matches:
            raise SystemExit("No built-in output device found; pass --output-device default")
        sd.default.device = (sd.default.device[0], matches[0])
    index = sd.default.device[1]
    info = sd.query_devices(index)
    return {
        "selection": choice,
        "index": index,
        "name": info["name"],
        "default_samplerate": info["default_samplerate"],
        "system_output_muted": _output_muted(),
        "system_output_volume": _output_volume(),
        "scope": "process-local sounddevice default; macOS default output unchanged",
    }


def install_production_wiring(state_dir: Path, *, rag_device: str) -> dict[str, Any]:
    """Patch the three constructors inside ``evaluation.streaming_validation``."""
    state_dir.mkdir(parents=True, exist_ok=True)
    notes: dict[str, Any] = {}

    def production_retriever(store, embedder):
        reranker = CrossEncoderReranker(
            device=rag_device,
            dtype=PRODUCTION_RERANKER_DTYPE,
            max_length=PRODUCTION_RERANKER_MAX_LENGTH,
        )
        reranker.load()
        reranker.score("暖機", ["暖機"])  # same warm-up as agent_voice_cli.py:454-455
        notes["reranker_device"] = reranker.device
        return build_health_rag_retriever(store, embedder, reranker=reranker)

    trace_store = DecisionTraceStore(state_dir / "decision_traces.sqlite3")

    class TracedPipeline(AgentVoicePipeline):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.setdefault("trace_recorder", DecisionTraceRecorder(trace_store))
            super().__init__(*args, **kwargs)

    guard_tools = ReminderTools(ReminderStore(state_dir / "route_guard_reminders.sqlite3"))
    planner_factory = functools.partial(
        make_unified_agent_planner,
        reminder_update_route_guard=guard_tools.should_guard_update_route,
    )

    sv.RAGRetriever = production_retriever  # type: ignore[assignment]
    sv.AgentVoicePipeline = TracedPipeline  # type: ignore[assignment]
    sv.make_unified_agent_planner = planner_factory  # type: ignore[assignment]
    notes["decision_trace_db"] = str(state_dir / "decision_traces.sqlite3")
    return notes


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=sv.DEFAULT_INPUT_MANIFEST)
    parser.add_argument("--repeats", type=int, default=sv.DEFAULT_REPEATS)
    parser.add_argument("--warmups", type=int, default=sv.DEFAULT_WARMUPS)
    parser.add_argument("--timeout", type=float, default=sv.DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--rag-device", choices=("cpu", "mps"), default="mps")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT)
    parser.add_argument("--output-device", choices=("builtin", "default"), default="builtin")
    args = parser.parse_args()

    before = provenance()
    device = select_output_device(args.output_device)
    wiring_dir = args.output_root / f"streaming_current_sha_wiring_{datetime.now():%Y%m%d_%H%M%S}"
    notes = install_production_wiring(wiring_dir, rag_device=args.rag_device)
    run_dir, summary = asyncio.run(
        sv.evaluate(
            manifest=args.manifest,
            repeats=args.repeats,
            warmups=args.warmups,
            timeout_seconds=args.timeout,
            groq_model=sv.DEFAULT_GROQ_MODEL,
            rag_index=sv.DEFAULT_RAG_INDEX,
            embedding_model=sv.DEFAULT_EMBEDDING_MODEL,
            rag_device=args.rag_device,
            voice=sv.DEFAULT_VOICE,
            output_root=args.output_root,
        )
    )
    after = provenance()
    pairs = summary.get("design", {}).get("valid_pairs", 0)
    record = {
        "experiment": "C_streaming_current_sha",
        "status": "VERIFIED_EXPERIMENTAL_CURRENT_SHA" if pairs else "NOT_COMPLETED",
        "provenance_before": before,
        "provenance_after": after,
        "app_code_unchanged_during_run": before["app_tree_sha256"] == after["app_tree_sha256"],
        "production_config": production_config(),
        "wiring_substitutions": SUBSTITUTIONS,
        "wiring_notes": notes,
        "output_device": device,
        "comparison_note": (
            "Same harness code and input manifest as "
            "evaluation/results/streaming_validation_20260928_115535_885554; "
            "differences: current SHA, production RAG/trace/guard wiring, and the "
            "output device recorded above."
        ),
    }
    write_json(Path(run_dir) / "current_sha_provenance.json", record)
    print(json.dumps({"run_dir": str(run_dir), "valid_pairs": pairs, "status": record["status"]}, ensure_ascii=False))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
