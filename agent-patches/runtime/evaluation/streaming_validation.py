"""Formal paired Sequential vs Streaming production voice validation.

The evaluator changes only the final-response delivery strategy. Both arms use
the same prerecorded WAV, hybrid STT, unified Safety/Router/Decision planner,
Agent executor, Groq model, Kokoro model, prompt settings and output device.
Every attempt is preserved, including route mismatches, invalid timelines and
runtime failures.
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import math
import os
import platform
import random
import statistics
import sys
import tempfile
import time
from collections import defaultdict
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Iterable, Sequence

import numpy as np

from app.agent import build_agent_executor, make_unified_agent_planner
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.experiments.voice_experiment import PrerecordedHybridListener
from app.llm.env import load_groq_env
from app.llm.groq_provider import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_MODEL as DEFAULT_GROQ_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    DEFAULT_TEMPERATURE,
    GroqLLMProvider,
)
from app.llm.provider import ConversationHistory
from app.memory.storage import MemoryStore
from app.personalization.storage import PersonalizationStore
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import RAGRetriever
from app.rag.storage import DEFAULT_RAG_INDEX, RAGIndexError, RAGStore
from app.reminders.storage import ReminderStore
from app.stt.funasr_streaming_provider import (
    DEFAULT_FUNASR_MODEL,
    DEFAULT_FUNASR_CPU_THREADS,
    DEFAULT_FUNASR_REVISION,
    FunASRStreamingProvider,
)
from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT, HybridStreamingRecognizer
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.vad import SpeechSegmenter
from app.tts.kokoro_provider import (
    DEFAULT_MODEL as DEFAULT_KOKORO_MODEL,
    DEFAULT_VOICE,
    KokoroProvider,
)

from .common import create_run_dir, iso_now, percentile, write_json, write_run_metadata
from .playback import MeasuredAudioStreamPlayer


DEFAULT_INPUT_MANIFEST = Path("evaluation/data/streaming_validation_inputs.json")
DEFAULT_OUTPUT_ROOT = Path("evaluation/results")
DEFAULT_REPEATS = 3
DEFAULT_WARMUPS = 4
DEFAULT_TIMEOUT_SECONDS = 120.0
BOOTSTRAP_RESAMPLES = 10_000
BOOTSTRAP_SEED = 20260928

TIMESTAMP_FIELDS = (
    "speech_end_ts",
    "final_stt_done_ts",
    "decision_done_ts",
    "first_llm_token_ts",
    "llm_done_ts",
    "first_sentence_ready_ts",
    "first_tts_ready_ts",
    "first_audio_playback_ts",
    "playback_done_ts",
)
METRIC_FIELDS = (
    "final_stt_ms",
    "decision_ms",
    "first_token_ms",
    "first_sentence_ms",
    "first_tts_ms",
    "playback_start_ms",
    "response_latency_ms",
    "total_turn_ms",
)
RAW_FIELDS = (
    "run_id",
    "pair_id",
    "input_id",
    "input_text",
    "audio_file",
    "audio_duration_ms",
    "mode",
    "repeat",
    "order_in_pair",
    "route",
    *TIMESTAMP_FIELDS,
    *METRIC_FIELDS,
    "llm_complete_ms",
    "plan_ready_ts",
    "planner_ms",
    "executor_prepare_ms",
    "streaming_requested",
    "streaming_applied",
    "assistant_text",
    "output_audio",
    "success",
    "status",
    "error",
    "notes",
    "recorded_at",
)


@dataclass(frozen=True, slots=True)
class InputCase:
    input_id: str
    audio_file: Path


@dataclass(frozen=True, slots=True)
class RunSpec:
    run_id: str
    pair_id: str
    case: InputCase
    mode: str
    repeat: int
    order_in_pair: int


def load_input_cases(path: Path = DEFAULT_INPUT_MANIFEST) -> tuple[str, list[InputCase]]:
    payload = json.loads(Path(path).read_text(encoding="utf-8"))
    cases = [
        InputCase(str(item["input_id"]), Path(item["audio_file"]))
        for item in payload.get("inputs", [])
    ]
    if not cases:
        raise ValueError("Input manifest contains no WAV files")
    if len({case.input_id for case in cases}) != len(cases):
        raise ValueError("Input IDs must be unique")
    missing = [str(case.audio_file) for case in cases if not case.audio_file.is_file()]
    if missing:
        raise FileNotFoundError(f"Missing input WAVs: {missing}")
    return str(payload.get("dataset") or Path(path).stem), cases


def validate_experiment_design(
    cases: Sequence[InputCase], repeats: int, warmups: int, *,
    manifest: Path, development_only: bool = False,
) -> None:
    """Keep formal requirements intact; explicitly isolate cheaper dev probes."""
    if development_only:
        if Path(manifest).resolve() == DEFAULT_INPUT_MANIFEST.resolve():
            raise ValueError("The formal manifest cannot be used for development")
        payload = json.loads(Path(manifest).read_text(encoding="utf-8"))
        if payload.get("status") != "DEVELOPMENT_ONLY":
            raise ValueError("Development requires explicitly labelled development data")
        if len(cases) < 20 or len({c.audio_file.resolve() for c in cases}) != len(cases):
            raise ValueError("Development requires at least 20 distinct WAVs")
        locked = json.loads(DEFAULT_INPUT_MANIFEST.read_text(encoding="utf-8"))
        locked_paths = {Path(row["audio_file"]).resolve() for row in locked["inputs"]}
        if locked_paths & {c.audio_file.resolve() for c in cases}:
            raise ValueError("Locked formal WAVs cannot be used for development")
        if repeats < 1:
            raise ValueError("Development requires at least one repeat per mode")
    else:
        if len(cases) < 10:
            raise ValueError("Formal validation requires at least 10 prerecorded WAVs")
        if repeats < 3:
            raise ValueError("Formal validation requires at least 3 repeats per mode")
    if not 3 <= warmups <= 5:
        raise ValueError("Formal validation requires 3-5 excluded warm-up runs")


def counterbalanced_schedule(cases: Sequence[InputCase], repeats: int) -> list[RunSpec]:
    """Return adjacent pairs with evenly alternating first-arm assignment."""
    if repeats < 1:
        raise ValueError("repeats must be at least 1")
    specs: list[RunSpec] = []
    pair_number = 0
    for repeat in range(1, repeats + 1):
        # Rotate input order between repeats to distribute slow drift across clips.
        rotated = list(cases[repeat - 1 :]) + list(cases[: repeat - 1])
        for case in rotated:
            pair_number += 1
            modes = (
                ("sequential", "streaming")
                if pair_number % 2
                else ("streaming", "sequential")
            )
            pair_id = f"{case.input_id}_r{repeat:02d}"
            for order, mode in enumerate(modes, start=1):
                specs.append(
                    RunSpec(
                        run_id=f"run_{len(specs) + 1:03d}",
                        pair_id=pair_id,
                        case=case,
                        mode=mode,
                        repeat=repeat,
                        order_in_pair=order,
                    )
                )
    return specs


def warmup_schedule(case: InputCase, count: int) -> list[RunSpec]:
    if count < 0:
        raise ValueError("warmups cannot be negative")
    base = ("sequential", "streaming", "streaming", "sequential")
    return [
        RunSpec(
            run_id=f"warmup_{index + 1:02d}",
            pair_id=f"warmup_{index // 2 + 1:02d}",
            case=case,
            mode=base[index % len(base)],
            repeat=index + 1,
            order_in_pair=index % 2 + 1,
        )
        for index in range(count)
    ]


def _difference_ms(later: Any, earlier: Any) -> float | None:
    if later is None or earlier is None:
        return None
    return (float(later) - float(earlier)) * 1000.0


def derive_metrics(row: dict[str, Any]) -> None:
    mode = row["mode"]
    row["final_stt_ms"] = _difference_ms(
        row.get("final_stt_done_ts"), row.get("speech_end_ts")
    )
    row["decision_ms"] = _difference_ms(
        row.get("decision_done_ts"), row.get("final_stt_done_ts")
    )
    row["first_token_ms"] = _difference_ms(
        row.get("first_llm_token_ts"), row.get("decision_done_ts")
    )
    row["first_sentence_ms"] = _difference_ms(
        row.get("first_sentence_ready_ts"), row.get("decision_done_ts")
    )
    tts_start = (
        row.get("llm_done_ts")
        if mode == "sequential"
        else row.get("first_sentence_ready_ts")
    )
    row["first_tts_ms"] = _difference_ms(row.get("first_tts_ready_ts"), tts_start)
    row["playback_start_ms"] = _difference_ms(
        row.get("first_audio_playback_ts"), row.get("first_tts_ready_ts")
    )
    row["response_latency_ms"] = _difference_ms(
        row.get("first_audio_playback_ts"), row.get("speech_end_ts")
    )
    row["total_turn_ms"] = _difference_ms(
        row.get("playback_done_ts"), row.get("speech_end_ts")
    )
    row["llm_complete_ms"] = _difference_ms(
        row.get("llm_done_ts"), row.get("decision_done_ts")
    )
    row["planner_ms"] = _difference_ms(
        row.get("plan_ready_ts"), row.get("final_stt_done_ts")
    )
    row["executor_prepare_ms"] = _difference_ms(
        row.get("decision_done_ts"), row.get("plan_ready_ts")
    )


def validate_timeline(row: dict[str, Any]) -> list[str]:
    """Validate causal order; Streaming LLM and playback overlap by design."""
    problems: list[str] = []
    required = (
        "speech_end_ts",
        "final_stt_done_ts",
        "decision_done_ts",
        "llm_done_ts",
        "first_sentence_ready_ts",
        "first_tts_ready_ts",
        "first_audio_playback_ts",
        "playback_done_ts",
    )
    for field in required:
        if row.get(field) is None:
            problems.append(f"missing {field}")

    def ordered(*fields: str) -> None:
        values = [row.get(field) for field in fields]
        if any(value is None for value in values):
            return
        if any(float(left) > float(right) for left, right in zip(values, values[1:])):
            problems.append("non-monotonic: " + " <= ".join(fields))

    ordered("speech_end_ts", "final_stt_done_ts", "decision_done_ts")
    if row.get("mode") == "streaming":
        if row.get("first_llm_token_ts") is None:
            problems.append("missing first_llm_token_ts for streaming")
        ordered(
            "decision_done_ts",
            "first_llm_token_ts",
            "first_sentence_ready_ts",
            "first_tts_ready_ts",
            "first_audio_playback_ts",
            "playback_done_ts",
        )
        ordered("first_llm_token_ts", "llm_done_ts", "playback_done_ts")
    else:
        ordered(
            "decision_done_ts",
            "llm_done_ts",
            "first_sentence_ready_ts",
            "first_tts_ready_ts",
            "first_audio_playback_ts",
            "playback_done_ts",
        )

    for field in METRIC_FIELDS + ("llm_complete_ms", "planner_ms", "executor_prepare_ms"):
        value = row.get(field)
        if value is not None and (not math.isfinite(float(value)) or float(value) < 0):
            problems.append(f"negative/non-finite {field}={value}")
    return problems


def distribution(values: Iterable[float]) -> dict[str, float | int | None]:
    samples = [float(value) for value in values]
    if not samples:
        return {
            "n": 0,
            "mean": None,
            "median": None,
            "stddev": None,
            "iqr": None,
            "min": None,
            "max": None,
            "p95": None,
        }
    return {
        "n": len(samples),
        "mean": statistics.fmean(samples),
        "median": statistics.median(samples),
        "stddev": statistics.stdev(samples) if len(samples) > 1 else 0.0,
        "iqr": float(percentile(samples, 0.75) - percentile(samples, 0.25)),
        "min": min(samples),
        "max": max(samples),
        "p95": percentile(samples, 0.95),
    }


def cluster_bootstrap_interval(
    clusters: dict[str, Sequence[float]],
    statistic: Callable[[Sequence[float]], float],
    *,
    seed: int = BOOTSTRAP_SEED,
    resamples: int = BOOTSTRAP_RESAMPLES,
) -> dict[str, Any]:
    prepared = {key: [float(value) for value in values] for key, values in clusters.items()}
    ids = sorted(key for key, values in prepared.items() if values)
    observed = [value for key in ids for value in prepared[key]]
    if not observed:
        return {
            "method": "cluster percentile bootstrap",
            "cluster_n": 0,
            "pair_n": 0,
            "estimate": None,
            "lower": None,
            "upper": None,
        }
    generator = random.Random(seed)
    estimates: list[float] = []
    for _ in range(resamples):
        selected = generator.choices(ids, k=len(ids))
        sample = [value for key in selected for value in prepared[key]]
        estimates.append(float(statistic(sample)))
    return {
        "method": "cluster percentile bootstrap",
        "resampling_unit": "input WAV",
        "confidence": 0.95,
        "resamples": resamples,
        "seed": seed,
        "cluster_n": len(ids),
        "pair_n": len(observed),
        "estimate": float(statistic(observed)),
        "lower": percentile(estimates, 0.025),
        "upper": percentile(estimates, 0.975),
    }


def paired_differences(rows: Sequence[dict[str, Any]]) -> list[dict[str, Any]]:
    grouped: dict[str, dict[str, dict[str, Any]]] = defaultdict(dict)
    for row in rows:
        if row.get("success"):
            grouped[str(row["pair_id"])][str(row["mode"])] = row
    output: list[dict[str, Any]] = []
    for pair_id in sorted(grouped):
        pair = grouped[pair_id]
        if set(pair) != {"sequential", "streaming"}:
            continue
        sequential = pair["sequential"]
        streaming = pair["streaming"]
        output.append(
            {
                "pair_id": pair_id,
                "input_id": sequential["input_id"],
                "repeat": sequential["repeat"],
                "sequential_ms": float(sequential["response_latency_ms"]),
                "streaming_ms": float(streaming["response_latency_ms"]),
                "delta_ms": float(streaming["response_latency_ms"])
                - float(sequential["response_latency_ms"]),
            }
        )
    return output


def _write_csv(path: Path, rows: Sequence[dict[str, Any]], fields: Sequence[str]) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields), extrasaction="ignore")
        writer.writeheader()
        writer.writerows(rows)


def _append_csv(path: Path, row: dict[str, Any], fields: Sequence[str]) -> None:
    new_file = not path.exists()
    with path.open("a", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(fields), extrasaction="ignore")
        if new_file:
            writer.writeheader()
        writer.writerow(row)
        handle.flush()


def _plot_results(
    run_dir: Path,
    valid_rows: Sequence[dict[str, Any]],
    pairs: Sequence[dict[str, Any]],
) -> list[Path]:
    os.environ.setdefault(
        "MPLCONFIGDIR", str(Path(tempfile.gettempdir()) / "ai-companion-matplotlib")
    )
    import matplotlib

    matplotlib.use("Agg")
    import matplotlib.pyplot as plt

    plt.rcParams.update(
        {
            "font.family": "DejaVu Sans",
            "font.size": 9.5,
            "axes.spines.top": False,
            "axes.spines.right": False,
            "savefig.dpi": 300,
            "savefig.facecolor": "white",
        }
    )
    colors = {"sequential": "#8A8A8A", "streaming": "#355C7D"}
    paths: list[Path] = []

    fig, ax = plt.subplots(figsize=(7.2, 4.4))
    for pair in pairs:
        ax.plot(
            (0, 1),
            (pair["sequential_ms"], pair["streaming_ms"]),
            color="#C8C8C8",
            linewidth=0.7,
            alpha=0.65,
            zorder=1,
        )
    for index, mode in enumerate(("sequential", "streaming")):
        values = [float(row["response_latency_ms"]) for row in valid_rows if row["mode"] == mode]
        jitter = np.random.default_rng(BOOTSTRAP_SEED + index).uniform(-0.045, 0.045, len(values))
        ax.scatter(
            np.full(len(values), index) + jitter,
            values,
            s=18,
            color=colors[mode],
            edgecolor="white",
            linewidth=0.35,
            alpha=0.82,
            zorder=2,
        )
        if values:
            ax.scatter(
                index,
                statistics.median(values),
                marker="D",
                s=55,
                color="#111111",
                zorder=3,
                label="Median" if index == 0 else None,
            )
    ax.set_xticks((0, 1), ("Sequential", "Streaming"))
    ax.set_ylabel("Speech End to First Audio (ms)")
    ax.set_title("Paired Production Voice-Pipeline Response Latency")
    ax.grid(axis="y", color="#D0D0D0", linewidth=0.6, alpha=0.8)
    ax.legend(frameon=False)
    fig.tight_layout()
    for suffix in ("png", "pdf"):
        path = run_dir / f"streaming_validation_response_latency.{suffix}"
        fig.savefig(path, dpi=300, bbox_inches="tight")
        paths.append(path)
    plt.close(fig)

    component_fields = (
        ("final_stt_ms", "Final STT"),
        ("decision_ms", "Planning + executor prep"),
        ("speakable_unit_ms", "Final LLM to TTS input"),
        ("first_tts_ms", "First TTS"),
        ("playback_start_ms", "Playback start"),
    )
    fig, ax = plt.subplots(figsize=(8.0, 3.8))
    left = np.zeros(2, dtype=float)
    palette = ("#B8C8D4", "#7896AA", "#355C7D", "#D39A5B", "#9B3A3A")
    for (field, label), color in zip(component_fields, palette, strict=True):
        medians = []
        for mode in ("sequential", "streaming"):
            resolved_field = (
                "llm_complete_ms"
                if field == "speakable_unit_ms" and mode == "sequential"
                else "first_sentence_ms"
                if field == "speakable_unit_ms"
                else field
            )
            values = [
                float(row[resolved_field])
                for row in valid_rows
                if row["mode"] == mode and row.get(resolved_field) is not None
            ]
            medians.append(statistics.median(values) if values else 0.0)
        ax.barh((0, 1), medians, left=left, label=label, color=color, edgecolor="white")
        left += np.asarray(medians)
    ax.set_yticks((0, 1), ("Sequential", "Streaming"))
    ax.invert_yaxis()
    ax.set_xlabel("Median component latency (ms)")
    ax.set_title("Latency Breakdown to First Audio")
    ax.grid(axis="x", color="#D0D0D0", linewidth=0.6, alpha=0.8)
    ax.legend(frameon=False, ncol=3, loc="upper center", bbox_to_anchor=(0.5, -0.23))
    fig.tight_layout()
    for suffix in ("png", "pdf"):
        path = run_dir / f"streaming_validation_breakdown.{suffix}"
        fig.savefig(path, dpi=300, bbox_inches="tight")
        paths.append(path)
    plt.close(fig)
    return paths


def _interpretation(median_delta: float | None, ci: dict[str, Any]) -> str:
    if median_delta is None or ci.get("lower") is None or ci.get("upper") is None:
        return "有效配對不足，無法判斷 Streaming 是否改善首音延遲。"
    if float(ci["upper"]) < 0:
        return "在本次固定測試集與實驗條件下，Streaming pipeline 能縮短首音等待時間。"
    if median_delta < 0:
        return "Streaming pipeline 顯示較低的首音延遲趨勢，但目前測試尚不足以支持穩定改善。"
    return "Streaming pipeline 已完成整合，但目前未觀察到首音延遲的穩定改善。"


async def evaluate(
    *,
    manifest: Path = DEFAULT_INPUT_MANIFEST,
    repeats: int = DEFAULT_REPEATS,
    warmups: int = DEFAULT_WARMUPS,
    timeout_seconds: float = DEFAULT_TIMEOUT_SECONDS,
    groq_model: str = DEFAULT_GROQ_MODEL,
    rag_index: Path = DEFAULT_RAG_INDEX,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    rag_device: str = "mps",
    voice: str = DEFAULT_VOICE,
    output_root: Path = DEFAULT_OUTPUT_ROOT,
    development_only: bool = False,
) -> tuple[Path, dict[str, Any]]:
    dataset_name, cases = load_input_cases(manifest)
    validate_experiment_design(cases, repeats, warmups, manifest=manifest,
                               development_only=development_only)
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")

    run_dir = create_run_dir("streaming_validation", output_root)
    raw_path = run_dir / "streaming_validation_raw.csv"
    warmup_path = run_dir / "warmup_raw.csv"
    audio_dir = run_dir / "audio"
    state_dir = run_dir / "databases"
    audio_dir.mkdir()
    state_dir.mkdir()
    specs = counterbalanced_schedule(cases, repeats)
    write_run_metadata(
        run_dir,
        metric="paired_sequential_vs_streaming_voice_latency",
        configuration={
            "validation_kind": "DEVELOPMENT_ONLY" if development_only else "FORMAL",
            "dataset": dataset_name,
            "manifest": str(Path(manifest).resolve()),
            "input_count": len(cases),
            "repeats_per_mode": repeats,
            "formal_run_count": len(specs),
            "excluded_warmup_count": warmups,
            "design": "paired, adjacent, counterbalanced and interleaved",
            "primary_metric": "VAD speech end to actual output callback first real samples",
            "route_scope": "chat only; route mismatches are invalid and retained",
            "same_context": "fresh empty history and fresh local state databases for every arm",
            "groq_model": groq_model,
            "groq_temperature": DEFAULT_TEMPERATURE,
            "groq_max_tokens": DEFAULT_MAX_TOKENS,
            "planner": "unified deterministic-rule gate plus one validated Groq JSON call",
            "whisper_model": MLXWhisperProvider.DEFAULT_MODEL,
            "funasr_model": DEFAULT_FUNASR_MODEL,
            "funasr_revision": DEFAULT_FUNASR_REVISION,
            "funasr_cpu_threads": DEFAULT_FUNASR_CPU_THREADS,
            "whisper_temperature": MLXWhisperProvider.DEFAULT_TEMPERATURE,
            "tts_model": DEFAULT_KOKORO_MODEL,
            "tts_voice": voice,
            "embedding_model": embedding_model,
            "rag_device": rag_device,
            "cache": "existing local model caches retained and reused",
            "remote_components": ["Groq unified planner", "Groq final response LLM"],
            "local_components": ["FunASR", "MLX Whisper", "Silero VAD", "Kokoro MLX", "playback"],
            "measurement_clock": "time.perf_counter",
            "physical_device_latency_excluded": True,
        },
    )

    load_groq_env()
    groq = GroqLLMProvider(model=groq_model)
    groq.validate_configuration()
    rag_store = RAGStore(rag_index)
    metadata = rag_store.metadata()
    if metadata.get("embedding_model") != embedding_model:
        raise RAGIndexError(
            f"RAG index uses {metadata.get('embedding_model')!r}, expected {embedding_model!r}"
        )
    embedder = MultilingualE5Embedder(embedding_model, device=rag_device)
    retriever = RAGRetriever(rag_store, embedder)
    recognizer = HybridStreamingRecognizer(
        streaming_provider=FunASRStreamingProvider(
            model=DEFAULT_FUNASR_MODEL,
            revision=DEFAULT_FUNASR_REVISION,
            device="cpu",
        ),
        final_provider=MLXWhisperProvider(
            language="zh",
            initial_prompt=TRADITIONAL_CHINESE_PROMPT,
            condition_on_previous_text=False,
            hallucination_silence_threshold=1.0,
        ),
    )
    listener = PrerecordedHybridListener(recognizer=recognizer, segmenter=SpeechSegmenter())
    tts = KokoroProvider(voice=voice)
    planner = make_unified_agent_planner(client=groq.sync_client(), model=groq_model)

    preload_started = time.perf_counter()
    load_timings = await listener.load()
    whisper_started = time.perf_counter()
    await recognizer.final_provider.transcribe_samples(
        np.zeros(TARGET_SAMPLE_RATE, dtype=np.float32), sample_rate=TARGET_SAMPLE_RATE
    )
    load_timings["whisper_warmup_ms"] = (time.perf_counter() - whisper_started) * 1000
    tts_started = time.perf_counter()
    await tts.preload()
    load_timings["tts_load_ms"] = (time.perf_counter() - tts_started) * 1000
    tts_warm_started = time.perf_counter()
    await tts.render_audio("你好。")
    load_timings["tts_warmup_ms"] = (time.perf_counter() - tts_warm_started) * 1000
    rag_started = time.perf_counter()
    await asyncio.to_thread(embedder.load)
    load_timings["rag_load_ms"] = (time.perf_counter() - rag_started) * 1000
    load_timings["total_preload_ms"] = (time.perf_counter() - preload_started) * 1000
    load_timings.update(
        {
            "funasr_device": recognizer.streaming_device,
            "whisper_device": recognizer.final_device,
            "rag_device": embedder.device,
            "tts_device": tts.device,
            "tts_tensor_devices": dict(tts.last_tensor_devices),
        }
    )
    write_json(run_dir / "preload.json", load_timings)

    async def run_one(spec: RunSpec, *, warmup: bool) -> dict[str, Any]:
        row: dict[str, Any] = {field: None for field in RAW_FIELDS}
        row.update(
            {
                "run_id": spec.run_id,
                "pair_id": spec.pair_id,
                "input_id": spec.case.input_id,
                "audio_file": str(spec.case.audio_file.resolve()),
                "mode": spec.mode,
                "repeat": spec.repeat,
                "order_in_pair": spec.order_in_pair,
                "streaming_requested": spec.mode == "streaming",
                "success": False,
                "status": "failed",
                "recorded_at": iso_now(),
            }
        )
        run_state = state_dir / ("warmup" if warmup else "formal") / spec.run_id
        run_state.mkdir(parents=True, exist_ok=True)
        memory_store = MemoryStore(run_state / "memory.sqlite3")
        memory_store.initialize()
        history = ConversationHistory(system_prompt=DEFAULT_SYSTEM_PROMPT)
        executor = build_agent_executor(
            llm=groq,
            memory_store=memory_store,
            rag_retriever=retriever,
            personalization_store=PersonalizationStore(run_state / "personalization.sqlite3"),
            reminder_store=ReminderStore(run_state / "reminders.sqlite3"),
            conversation_history=history,
        )
        players: list[MeasuredAudioStreamPlayer] = []

        def player_factory(sample_rate: int, *, prebuffer_ms: float = 0.0):
            player = MeasuredAudioStreamPlayer(sample_rate, prebuffer_ms=prebuffer_ms)
            players.append(player)
            return player

        pipeline = AgentVoicePipeline(
            listener=listener,
            executor=executor,
            tts=tts,
            history=history,
            memory=None,
            planner=planner,
            output_dir=audio_dir / ("warmup" if warmup else spec.run_id),
            playback_cooldown_ms=0,
            barge_in_enabled=False,
            player_factory=player_factory,
            stream_agent_response=spec.mode == "streaming",
        )
        try:
            listener.set_audio(spec.case.audio_file)
            row["audio_duration_ms"] = (
                listener.input_duration_s * 1000 if listener.input_duration_s is not None else None
            )
            result = await asyncio.wait_for(
                pipeline.run_turn(asyncio.Event()), timeout=timeout_seconds
            )
            if result is None or pipeline.last_turn is None:
                raise RuntimeError("Production pipeline produced no completed turn")
            timeline = pipeline.last_turn.timeline
            mapping = {
                "speech_end_ts": "speech_end",
                "final_stt_done_ts": "final_stt_done",
                "decision_done_ts": "decision_done",
                "first_llm_token_ts": "first_llm_token",
                "llm_done_ts": "llm_done",
                "first_sentence_ready_ts": "first_sentence_ready",
                "first_tts_ready_ts": "first_tts_audio_ready",
                "first_audio_playback_ts": "first_audio_playback",
                "playback_done_ts": "playback_done",
                "plan_ready_ts": "plan_ready",
            }
            for column, mark in mapping.items():
                row[column] = timeline.get(mark)
            row.update(
                {
                    "input_text": result.final_text,
                    "route": result.agent.route,
                    "assistant_text": result.agent.text,
                    "output_audio": str(result.audio_path.resolve()),
                }
            )
            decision = result.agent.decision or {}
            row["streaming_applied"] = bool(
                spec.mode == "streaming"
                and result.agent.route == "chat"
                and not decision.get("use_rag")
                and not decision.get("use_health_state")
                and decision.get("tool") is None
            )
            derive_metrics(row)
            problems = validate_timeline(row)
            if result.agent.route != "chat":
                problems.append(f"route mismatch: expected chat, got {result.agent.route}")
            if spec.mode == "streaming" and not row["streaming_applied"]:
                problems.append("streaming requested but production eligibility rejected it")
            if not players or players[-1].first_output_at is None:
                problems.append("actual output callback emitted no real audio")
            elif abs(float(players[-1].first_output_at) - float(row["first_audio_playback_ts"])) > 1e-6:
                problems.append("timeline first audio differs from output callback timestamp")
            if problems:
                row["status"] = "invalid"
                row["error"] = "; ".join(problems)
            else:
                row["success"] = True
                row["status"] = "ok"
            row["notes"] = (
                "Sequential uses non-streaming Final LLM; first_llm_token_ts is unavailable."
                if spec.mode == "sequential"
                else "Streaming Final LLM deltas feed the production sentence-level Kokoro queue."
            )
        except Exception as exc:
            row["error"] = f"{type(exc).__name__}: {exc}"
            if pipeline.last_turn is not None:
                timeline = pipeline.last_turn.timeline
                for column, mark in {
                    "speech_end_ts": "speech_end",
                    "final_stt_done_ts": "final_stt_done",
                    "decision_done_ts": "decision_done",
                    "first_llm_token_ts": "first_llm_token",
                    "llm_done_ts": "llm_done",
                    "first_sentence_ready_ts": "first_sentence_ready",
                    "first_tts_ready_ts": "first_tts_audio_ready",
                    "first_audio_playback_ts": "first_audio_playback",
                    "playback_done_ts": "playback_done",
                    "plan_ready_ts": "plan_ready",
                }.items():
                    row[column] = timeline.get(mark)
                derive_metrics(row)
        return row

    rows: list[dict[str, Any]] = []
    warmup_rows: list[dict[str, Any]] = []
    try:
        for spec in warmup_schedule(cases[0], warmups):
            row = await run_one(spec, warmup=True)
            warmup_rows.append(row)
            _append_csv(warmup_path, row, RAW_FIELDS)
            print(f"[warm-up] {spec.mode}: {row['status']}", flush=True)
        for index, spec in enumerate(specs, start=1):
            row = await run_one(spec, warmup=False)
            rows.append(row)
            _append_csv(raw_path, row, RAW_FIELDS)
            latency = row.get("response_latency_ms")
            latency_text = f"{float(latency):.1f} ms" if latency is not None else "n/a"
            print(
                f"[{index:02d}/{len(specs)}] {spec.case.input_id} r{spec.repeat} "
                f"{spec.mode}: {row['status']} ({latency_text})",
                flush=True,
            )
    finally:
        await listener.close()
        await groq.close()
        tts.close()

    valid_rows = [row for row in rows if row.get("success")]
    pairs = paired_differences(rows)
    clusters: dict[str, list[float]] = defaultdict(list)
    for pair in pairs:
        clusters[str(pair["input_id"])].append(float(pair["delta_ms"]))
    delta_values = [float(pair["delta_ms"]) for pair in pairs]
    delta_stats = distribution(delta_values)
    median_ci = cluster_bootstrap_interval(clusters, statistics.median)
    mean_ci = cluster_bootstrap_interval(clusters, statistics.fmean, seed=BOOTSTRAP_SEED + 1)

    by_mode: dict[str, Any] = {}
    for mode in ("sequential", "streaming"):
        arm = [row for row in valid_rows if row["mode"] == mode]
        by_mode[mode] = {
            "response_latency_ms": distribution(row["response_latency_ms"] for row in arm),
            "total_turn_ms": distribution(row["total_turn_ms"] for row in arm),
            "breakdown_ms": {
                field: distribution(row[field] for row in arm if row.get(field) is not None)
                for field in (
                    "final_stt_ms",
                    "decision_ms",
                    "first_token_ms",
                    "first_sentence_ms",
                    "first_tts_ms",
                    "playback_start_ms",
                    "llm_complete_ms",
                )
            },
        }

    per_input_rows: list[dict[str, Any]] = []
    for input_id in sorted(clusters):
        stats = distribution(clusters[input_id])
        per_input_rows.append(
            {
                "input_id": input_id,
                "pair_n": stats["n"],
                "mean_delta_ms": stats["mean"],
                "median_delta_ms": stats["median"],
                "min_delta_ms": stats["min"],
                "max_delta_ms": stats["max"],
                "interpretation": "streaming faster" if float(stats["median"]) < 0 else "streaming slower/equal",
            }
        )
    per_input_path = run_dir / "streaming_validation_per_input_delta.csv"
    _write_csv(
        per_input_path,
        per_input_rows,
        (
            "input_id",
            "pair_n",
            "mean_delta_ms",
            "median_delta_ms",
            "min_delta_ms",
            "max_delta_ms",
            "interpretation",
        ),
    )

    summary_rows: list[dict[str, Any]] = []
    for mode in ("sequential", "streaming"):
        stats = by_mode[mode]["response_latency_ms"]
        summary_rows.append({"group": mode, "metric": "response_latency_ms", **stats})
        for field, stats in by_mode[mode]["breakdown_ms"].items():
            summary_rows.append({"group": mode, "metric": field, **stats})
    summary_rows.append(
        {
            "group": "paired_streaming_minus_sequential",
            "metric": "response_latency_delta_ms",
            **delta_stats,
            "ci95_lower": median_ci["lower"],
            "ci95_upper": median_ci["upper"],
            "ci95_statistic": "median; input-cluster bootstrap",
        }
    )
    summary_path = run_dir / "streaming_validation_summary.csv"
    summary_fields = (
        "group",
        "metric",
        "n",
        "mean",
        "median",
        "stddev",
        "iqr",
        "min",
        "max",
        "p95",
        "ci95_lower",
        "ci95_upper",
        "ci95_statistic",
    )
    _write_csv(summary_path, summary_rows, summary_fields)

    invalid_rows = [row for row in rows if not row.get("success")]
    invalid_path = run_dir / "invalid_failed_runs.csv"
    _write_csv(invalid_path, invalid_rows, RAW_FIELDS)
    plot_paths = _plot_results(run_dir, valid_rows, pairs)
    interpretation = _interpretation(delta_stats["median"], median_ci)
    summary = {
        "metric": "paired_sequential_vs_streaming_voice_latency",
        "completed_at": iso_now(),
        "environment": {
            "machine": platform.machine(),
            "platform": platform.platform(),
            "macos": platform.mac_ver()[0],
            "python": sys.version,
            "groq_model": groq_model,
            "whisper_model": MLXWhisperProvider.DEFAULT_MODEL,
            "funasr_model": DEFAULT_FUNASR_MODEL,
            "tts_model": DEFAULT_KOKORO_MODEL,
            "funasr_cpu_threads": DEFAULT_FUNASR_CPU_THREADS,
            "whisper_temperature": MLXWhisperProvider.DEFAULT_TEMPERATURE,
            "tts_voice": voice,
            "devices": load_timings,
        },
        "design": {
            "validation_kind": "DEVELOPMENT_ONLY" if development_only else "FORMAL",
            "dataset": dataset_name,
            "input_count": len(cases),
            "repeats_per_mode": repeats,
            "attempted_runs": len(rows),
            "excluded_warmup_runs": len(warmup_rows),
            "valid_runs": len(valid_rows),
            "invalid_or_failed_runs": len(invalid_rows),
            "valid_pairs": len(pairs),
            "ordering": "adjacent paired, interleaved and counterbalanced",
            "route": "chat",
        },
        "timestamp_definitions": {
            "speech_end_ts": "Silero VAD end event",
            "final_stt_done_ts": "immediately after final MLX Whisper verify returns",
            "decision_done_ts": "unified planning and executor context preparation complete; immediately before final LLM call",
            "first_llm_token_ts": "first visible final-response token; unavailable for Sequential non-streaming API",
            "llm_done_ts": "final response LLM fully returned",
            "first_sentence_ready_ts": "first speakable clause entered the production TTS queue",
            "first_tts_ready_ts": "first Kokoro render completed",
            "first_audio_playback_ts": "first callback copied real samples to output device",
            "playback_done_ts": "callback consumed the final real sample",
        },
        "interval_definitions": {
            "final_stt_ms": "final_stt_done_ts - speech_end_ts",
            "decision_ms": "decision_done_ts - final_stt_done_ts",
            "first_token_ms": "first_llm_token_ts - decision_done_ts (Streaming only)",
            "first_sentence_ms": "first_sentence_ready_ts - decision_done_ts",
            "first_tts_ms": "Sequential: first_tts_ready_ts - llm_done_ts; Streaming: first_tts_ready_ts - first_sentence_ready_ts",
            "playback_start_ms": "first_audio_playback_ts - first_tts_ready_ts",
            "response_latency_ms": "first_audio_playback_ts - speech_end_ts",
            "total_turn_ms": "playback_done_ts - speech_end_ts",
        },
        "by_mode": by_mode,
        "paired_streaming_minus_sequential_ms": delta_stats,
        "paired_median_delta_ci95": median_ci,
        "paired_mean_delta_ci95": mean_ci,
        "interpretation": interpretation,
        "invalid_or_failed": [
            {"run_id": row["run_id"], "status": row["status"], "error": row["error"]}
            for row in invalid_rows
        ],
        "files": {
            "raw_csv": str(raw_path.resolve()),
            "summary_csv": str(summary_path.resolve()),
            "per_input_delta_csv": str(per_input_path.resolve()),
            "invalid_failed_csv": str(invalid_path.resolve()),
            "plots": [str(path.resolve()) for path in plot_paths],
        },
    }
    write_json(run_dir / "summary.json", summary)

    sequential = by_mode["sequential"]["response_latency_ms"]
    streaming = by_mode["streaming"]["response_latency_ms"]
    slower_pair_count = sum(1 for pair in pairs if float(pair["delta_ms"]) > 0)
    report = (
        "為評估串流輸出是否能縮短回應等待時間，本研究以固定中文語音輸入、"
        "相同 production pipeline 與交錯配對順序，比較 Sequential 與 Streaming "
        "pipeline，並以 Speech End 至 First Audio 作為主要指標。"
        f"共完成 {len(pairs)} 組有效配對測試。Sequential 的中位數延遲為 "
        f"{float(sequential['median']):.1f} ms，Streaming 為 {float(streaming['median']):.1f} ms；"
        f"配對差異（Streaming 減 Sequential）中位數為 {float(delta_stats['median']):.1f} ms，"
        f"95% input-cluster bootstrap CI 為 [{float(median_ci['lower']):.1f}, "
        f"{float(median_ci['upper']):.1f}] ms。{interpretation}"
        f"此結果僅代表本次 {len(cases)} 段 chat-route 固定音訊與目前軟硬體配置；"
        f"{len(pairs)} 組配對中仍有 {slower_pair_count} 組 Streaming 較慢，"
        "因此不應解讀為所有輸入皆會改善。"
    )
    (run_dir / "REPORT_TEXT.md").write_text(report + "\n", encoding="utf-8")
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--manifest", type=Path, default=DEFAULT_INPUT_MANIFEST)
    parser.add_argument("--repeats", type=int, default=DEFAULT_REPEATS)
    parser.add_argument("--warmups", type=int, default=DEFAULT_WARMUPS)
    parser.add_argument("--timeout", type=float, default=DEFAULT_TIMEOUT_SECONDS)
    parser.add_argument("--groq-model", default=DEFAULT_GROQ_MODEL)
    parser.add_argument("--rag-index", type=Path, default=DEFAULT_RAG_INDEX)
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--rag-device", choices=("cpu", "mps"), default="mps")
    parser.add_argument("--voice", default=DEFAULT_VOICE)
    parser.add_argument("--output-root", type=Path, default=DEFAULT_OUTPUT_ROOT)
    args = parser.parse_args()
    run_dir, summary = asyncio.run(
        evaluate(
            manifest=args.manifest,
            repeats=args.repeats,
            warmups=args.warmups,
            timeout_seconds=args.timeout,
            groq_model=args.groq_model,
            rag_index=args.rag_index,
            embedding_model=args.embedding_model,
            rag_device=args.rag_device,
            voice=args.voice,
            output_root=args.output_root,
        )
    )
    print(f"Results: {run_dir.resolve()}")
    print(json.dumps(summary["by_mode"], ensure_ascii=False, indent=2))
    print(json.dumps(summary["paired_streaming_minus_sequential_ms"], indent=2))
    print(summary["interpretation"])
    return 0 if summary["design"]["invalid_or_failed_runs"] == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
