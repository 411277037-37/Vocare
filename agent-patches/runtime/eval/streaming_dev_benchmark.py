"""DEVELOPMENT ONLY: run one Streaming candidate on the dev set.

Uses the formal harness unchanged (``evaluation.streaming_validation.evaluate``:
same counterbalanced paired schedule, timeline marks, validity checks and
bootstrap) and the production wiring of ``eval/streaming_current_sha.py``, but
with the DEVELOPMENT manifest ``eval/data/streaming_dev_inputs.json``. Results
go under ``eval/results/streaming_dev/<candidate>/`` and are never paper
results. The locked formal manifest is refused.

On top of the harness's own checks, every turn's speech stream is recorded so
ordering, missing / duplicated text and missing audio can be verified:
queued clause order, rendered order, samples rendered vs. handed to the player
vs. actually consumed by the output callback, players per turn, underruns.

    .venv-companion/bin/python -m eval.streaming_dev_benchmark --candidate baseline
    .venv-companion/bin/python -m eval.streaming_dev_benchmark --candidate clause+prime+keepalive
"""

from __future__ import annotations

import argparse
import asyncio
import json
import re
import time
from datetime import datetime
from pathlib import Path
from typing import Any

import evaluation.streaming_validation as sv
import app.conversation.agent_voice_pipeline as avp
from app.tts.kokoro_streaming import KokoroSentenceStream
from app.tts.kokoro_provider import KokoroProvider
from app.llm.groq_provider import GroqLLMProvider

from . import streaming_dev_candidates as candidates_module
from .final_validation_common import provenance, write_json
from .streaming_current_sha import install_production_wiring, select_output_device

DEV_MANIFEST = Path("eval/data/streaming_dev_inputs.json")
FORMAL_MANIFEST = Path("evaluation/data/streaming_validation_inputs.json")
OUTPUT_ROOT = Path("eval/results/streaming_dev")
KNOWN = {"clause", "prime", "keepalive", "core_clause"}

_TURN: dict[str, Any] = {}
_TURNS: list[dict[str, Any]] = []


class _RecordingQueue(asyncio.Queue):
    def put_nowait(self, item: Any) -> None:
        if isinstance(item, str):
            _TURN.setdefault("queued", []).append(item)
            _TURN.setdefault("queue_events", []).append({"text": item, "at": time.perf_counter()})
        super().put_nowait(item)


class _RecordingProvider:
    def __init__(self, provider: Any) -> None:
        self._provider = provider

    def __getattr__(self, name: str) -> Any:
        return getattr(self._provider, name)

    async def render_audio(self, text: str, **kwargs: Any) -> Any:
        event = {"text": text, "request_at": time.perf_counter()}
        _TURN.setdefault("render_requests", []).append(event)
        rendered = await self._provider.render_audio(text, **kwargs)
        event["ready_at"] = time.perf_counter()
        _TURN.setdefault("rendered", []).append(
            {"text": text, "samples": int(rendered.samples.size), "processing_ms": rendered.processing_ms}
        )
        return rendered


class RecordingSentenceStream(KokoroSentenceStream):
    def __init__(self, provider: Any, *args: Any, **kwargs: Any) -> None:
        super().__init__(_RecordingProvider(provider), *args, **kwargs)
        # The _run task has not started yet, so swapping the queue is safe.
        self._queue = _RecordingQueue()
        _TURN["streams"] = _TURN.get("streams", 0) + 1

    def feed_text(self, text: str) -> None:
        _TURN.setdefault("delta_events", []).append({"text": text, "at": time.perf_counter()})
        super().feed_text(text)


class ProfiledGroq(GroqLLMProvider):
    async def generate(self, messages: Any) -> Any:
        _TURN["final_llm_request_at"] = time.perf_counter()
        return await super().generate(messages)

    async def _stream_generate(self, messages: Any):
        _TURN["final_llm_request_at"] = time.perf_counter()
        async for chunk in super()._stream_generate(messages):
            yield chunk


class RecordingPlayer(sv.MeasuredAudioStreamPlayer):
    def __init__(self, *args: Any, **kwargs: Any) -> None:
        super().__init__(*args, **kwargs)
        _TURN["players"] = _TURN.get("players", 0) + 1
        self._written = 0

    def write(self, samples: Any) -> int:
        count = super().write(samples)
        self._written += count
        _TURN["player_written_samples"] = _TURN.get("player_written_samples", 0) + count
        return count

    def stop(self) -> None:
        if not getattr(self, "_recorded_stop", False):
            self._recorded_stop = True
            _TURN["player_played_samples"] = _TURN.get("player_played_samples", 0) + self.played_samples
            _TURN["underrun_count"] = _TURN.get("underrun_count", 0) + self.underrun_count
            _TURN["underrun_ms"] = _TURN.get("underrun_ms", 0.0) + self.underrun_ms
        super().stop()


def _normalise(text: str) -> str:
    # Sequential speaks build_spoken_text(reply), which drops ** / __ markers and
    # folds whitespace; compare content, not those markers.
    return "".join(re.sub(r"\*\*|__", "", text).split())


def check_turn(row: dict[str, Any], turn: dict[str, Any]) -> dict[str, Any]:
    queued = turn.get("queued", [])
    rendered = [item["text"] for item in turn.get("rendered", [])]
    rendered_samples = sum(item["samples"] for item in turn.get("rendered", []))
    problems = []
    if rendered != queued:
        problems.append("rendered order differs from queued clause order")
    if _normalise("".join(queued)) != _normalise(row.get("assistant_text") or ""):
        problems.append("queued clauses do not reproduce the reply text (missing or duplicated text)")
    if turn.get("player_written_samples", 0) != rendered_samples:
        problems.append("samples handed to the player differ from samples rendered")
    if turn.get("player_played_samples", 0) != rendered_samples:
        problems.append("output callback did not consume exactly the rendered samples")
    if turn.get("players", 0) != 1 or turn.get("streams", 0) != 1:
        problems.append(f"players={turn.get('players', 0)} streams={turn.get('streams', 0)} (expected 1/1)")
    return {
        "run_id": row["run_id"],
        "pair_id": row["pair_id"],
        "mode": row["mode"],
        "status": row["status"],
        "first_chunk": queued[0] if queued else None,
        "first_chunk_chars": len(queued[0]) if queued else None,
        "first_render_ms": turn["rendered"][0]["processing_ms"] if turn.get("rendered") else None,
        "chunks": len(queued),
        "queued": queued,
        "timeline": {key: value for key, value in row.items() if key.endswith("_ts")},
        "final_llm_request_at": turn.get("final_llm_request_at"),
        "delta_events": turn.get("delta_events", []),
        "queue_events": turn.get("queue_events", []),
        "render_requests": turn.get("render_requests", []),
        "tts_worker_events": turn.get("tts_worker_events", []),
        "rendered_samples": rendered_samples,
        "player_written_samples": turn.get("player_written_samples", 0),
        "player_played_samples": turn.get("player_played_samples", 0),
        "players": turn.get("players", 0),
        "underrun_count": turn.get("underrun_count", 0),
        "underrun_ms": turn.get("underrun_ms", 0.0),
        "correct": not problems,
        "problems": problems,
    }


def install_recorders(checks_path: Path) -> None:
    avp.KokoroSentenceStream = RecordingSentenceStream  # type: ignore[misc]
    sv.MeasuredAudioStreamPlayer = RecordingPlayer  # type: ignore[misc]
    sv.GroqLLMProvider = ProfiledGroq  # type: ignore[misc]
    original_render = KokoroProvider._render_audio_sync

    def profiled_render(self: Any, text: str, voice: str, speed: float) -> Any:
        # Includes throw-away rewarm renders. Keep their text and separate them
        # from queued speech; never pretend they were first response audio.
        event = {"text": text, "start_at": time.perf_counter()}
        _TURN.setdefault("tts_worker_events", []).append(event)
        try:
            return original_render(self, text, voice, speed)
        finally:
            event["done_at"] = time.perf_counter()

    KokoroProvider._render_audio_sync = profiled_render  # type: ignore[method-assign]
    original_append = sv._append_csv

    def append_and_check(path: Path, row: dict[str, Any], fields: Any) -> None:
        original_append(path, row, fields)
        record = check_turn(row, dict(_TURN))
        record["warmup"] = path.name.startswith("warmup")
        _TURNS.append(record)
        with checks_path.open("a", encoding="utf-8") as handle:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
        _TURN.clear()

    sv._append_csv = append_and_check


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--candidate", required=True, help="baseline, or '+'-joined subset of clause/prime/keepalive")
    parser.add_argument("--manifest", type=Path, default=DEV_MANIFEST)
    parser.add_argument("--repeats", type=int, default=3)
    parser.add_argument("--warmups", type=int, default=4)
    parser.add_argument("--output-device", choices=("builtin", "default"), default="builtin")
    parser.add_argument("--output-root", type=Path, default=OUTPUT_ROOT)
    args = parser.parse_args()
    _, cases = sv.load_input_cases(args.manifest)
    sv.validate_experiment_design(cases, args.repeats, args.warmups,
                                  manifest=args.manifest, development_only=True)
    chosen = set() if args.candidate == "baseline" else set(args.candidate.split("+"))
    if chosen - KNOWN:
        raise SystemExit(f"Unknown candidate parts: {sorted(chosen - KNOWN)}")

    output_root = args.output_root / args.candidate
    output_root.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    checks_path = output_root / f"turn_checks_{stamp}.jsonl"
    before = provenance()
    device = select_output_device(args.output_device)
    wiring_notes = install_production_wiring(output_root / f"wiring_{stamp}", rag_device="mps")
    candidate_notes = candidates_module.install(chosen - {"core_clause"}, sv)
    if "core_clause" in chosen:
        if "clause" in chosen:
            raise ValueError("Select one first-clause implementation, not both")
        from .core_streaming_candidate import install
        candidate_notes["core_clause"] = install()
    write_json(output_root / f"development_start_{stamp}.json", {
        "status": "DEVELOPMENT_ONLY", "candidate": args.candidate,
        "manifest": str(args.manifest), "attempted_design_turns": len(cases) * args.repeats * 2,
        "warmups": args.warmups, "candidate_notes": candidate_notes,
        "provenance_before": before, "wiring_notes": wiring_notes, "output_device": device,
    })
    install_recorders(checks_path)
    run_dir, summary = asyncio.run(
        sv.evaluate(
            manifest=args.manifest,
            repeats=args.repeats,
            warmups=args.warmups,
            timeout_seconds=sv.DEFAULT_TIMEOUT_SECONDS,
            groq_model=sv.DEFAULT_GROQ_MODEL,
            rag_index=sv.DEFAULT_RAG_INDEX,
            embedding_model=sv.DEFAULT_EMBEDDING_MODEL,
            rag_device="mps",
            voice=sv.DEFAULT_VOICE,
            output_root=output_root,
            development_only=True,
        )
    )
    after = provenance()
    formal_checks = [t for t in _TURNS if not t["warmup"]]
    record = {
        "experiment": "streaming_dev_candidate",
        "status": "DEVELOPMENT_ONLY",
        "candidate": args.candidate,
        "candidate_notes": candidate_notes,
        "manifest": str(args.manifest),
        "turn_checks": str(checks_path),
        "turn_checks_correct": sum(t["correct"] for t in formal_checks),
        "turn_checks_total": len(formal_checks),
        "provenance_before": before,
        "provenance_after": after,
        "wiring_notes": wiring_notes,
        "output_device": device,
    }
    write_json(Path(run_dir) / "dev_candidate.json", record)
    print(json.dumps({"run_dir": str(run_dir), "candidate": args.candidate, "checks_ok": f"{record['turn_checks_correct']}/{record['turn_checks_total']}", "valid_pairs": summary["design"]["valid_pairs"]}, ensure_ascii=False))
    return 0 if formal_checks and all(t["correct"] and t["status"] == "ok" for t in formal_checks) else 1


if __name__ == "__main__":
    raise SystemExit(main())
