"""Run the frozen end-to-end voice cases from prerecorded WAV files.

The production microphone loop is intentionally not changed. This adapter feeds
the same VAD, hybrid recognizer, Agent stack, and Kokoro TTS from fixed files so
that five repeated runs per case are reproducible and never touch user data.
"""

from __future__ import annotations

import asyncio
import csv
import hashlib
import json
import random
import time
import wave
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import numpy as np

from app.agent import build_agent_executor, build_agent_plan
from app.audio.recorder import TARGET_SAMPLE_RATE
from app.conversation.agent_voice_pipeline import AgentVoicePipeline
from app.conversation.hybrid_listener import FastPathUtterance
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL as DEFAULT_GROQ_MODEL
from app.llm.groq_provider import DEFAULT_SYSTEM_PROMPT, GroqLLMProvider
from app.llm.provider import ConversationHistory
from app.memory.storage import MemoryStore
from app.personalization.storage import PersonalizationStore
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.retriever import RAGRetriever
from app.rag.storage import RAGIndexError, RAGStore
from app.reminders.storage import ReminderStore
from app.stt.funasr_streaming_provider import (
    DEFAULT_FUNASR_MODEL,
    DEFAULT_FUNASR_REVISION,
    FunASRStreamingProvider,
)
from app.stt.hybrid_streaming import (
    TRADITIONAL_CHINESE_PROMPT,
    HybridStreamingRecognizer,
)
from app.stt.mlx_whisper_provider import MLXWhisperProvider
from app.stt.realtime_cli import collapse_repeated_text
from app.stt.vad import (
    DEFAULT_SILENCE_DURATION_MS,
    DEFAULT_SPEECH_PAD_MS,
    DEFAULT_SPEECH_THRESHOLD,
    SpeechSegmenter,
    VAD_FRAME_SAMPLES,
)
from app.tts.kokoro_provider import DEFAULT_VOICE, KokoroProvider

from .first_batch import (
    DEFAULT_ROOT,
    FormalRunBlockedError,
    _read_jsonl,
    validate,
)


VOICE_COLUMNS = (
    "run_id",
    "case_id",
    "intent",
    "length_group",
    "repeat",
    "status",
    "error_type",
    "error_note",
    "input_audio_s",
    "speech_end_ms",
    "speech_end_source",
    "vad_end_ms",
    "asr_final_ms",
    "router_start_ms",
    "router_end_ms",
    "router_stage_scope",
    "executor_start_ms",
    "executor_end_ms",
    "llm_first_token_ms",
    "llm_first_token_missing_reason",
    "tts_start_ms",
    "first_audio_ready_ms",
    "first_audio_submit_ms",
    "playback_measurement",
    "run_end_ms",
    "expected_transcript",
    "funasr_text",
    "final_text",
    "stt_source",
    "predicted_route",
    "assistant_text",
    "output_audio_path",
)


def _iso_now() -> str:
    from datetime import datetime

    return datetime.now().astimezone().isoformat()


def _sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def _require_approved(root: Path) -> None:
    status = validate(root)
    if not status["formal_run_allowed"]:
        raise FormalRunBlockedError(
            "formal run is blocked: annotations are unapproved or their hashes changed"
        )


def _new_output(path: Path) -> None:
    if path.exists():
        raise FormalRunBlockedError(f"refusing to overwrite formal output: {path}")
    path.parent.mkdir(parents=True, exist_ok=True)


def _record_run_manifest(root: Path, *, seed: int) -> None:
    approval = json.loads(
        (root / "annotation_approval.json").read_text(encoding="utf-8")
    )
    source_paths = (
        Path("app/agent/router.py"),
        Path("app/agent/safety.py"),
        Path("app/agent/decision.py"),
        Path("app/agent/executor.py"),
        Path("app/conversation/agent_voice_pipeline.py"),
        Path("app/stt/vad.py"),
        Path("app/stt/hybrid_streaming.py"),
        Path("app/tts/kokoro_streaming.py"),
        Path(__file__),
    )
    record = {
        "task": "voice",
        "started_at": _iso_now(),
        "seed": seed,
        "approved_by": approval["reviewer"],
        "approved_at": approval["approved_at"],
        "case_hashes": approval["approved_case_hashes"],
        "code_hashes": {
            str(path): _sha256(path) for path in source_paths if path.is_file()
        },
        "production_data_used": False,
        "playback_measurement": "software_submit_no_acoustic_output",
    }
    with (root / "run_manifest.jsonl").open("a", encoding="utf-8") as handle:
        handle.write(json.dumps(record, ensure_ascii=False) + "\n")


def _elapsed_ms(started: float, value: float | None = None) -> float:
    return ((value if value is not None else time.perf_counter()) - started) * 1000


def _percentile(values: list[float], probability: float) -> float | None:
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * probability
    lower = int(position)
    upper = min(lower + 1, len(ordered) - 1)
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def load_pcm16_mono_16k(path: Path) -> tuple[np.ndarray, float]:
    """Load the frozen input format without hidden resampling or conversion."""
    try:
        with wave.open(str(path), "rb") as handle:
            channels = handle.getnchannels()
            sample_width = handle.getsampwidth()
            sample_rate = handle.getframerate()
            frame_count = handle.getnframes()
            compression = handle.getcomptype()
            raw = handle.readframes(frame_count)
    except (OSError, wave.Error) as exc:
        raise ValueError(f"Invalid WAV {path}: {exc}") from exc
    if channels != 1 or sample_width != 2 or sample_rate != TARGET_SAMPLE_RATE:
        raise ValueError(
            f"{path} must be mono PCM16 at {TARGET_SAMPLE_RATE} Hz; got "
            f"channels={channels}, sample_width={sample_width}, sample_rate={sample_rate}"
        )
    if compression != "NONE":
        raise ValueError(f"{path} must be uncompressed PCM WAV")
    samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768.0
    if samples.size == 0:
        raise ValueError(f"{path} contains no audio frames")
    if not np.all(np.isfinite(samples)):
        raise ValueError(f"{path} contains non-finite audio")
    return np.ascontiguousarray(samples), samples.size / sample_rate


class PrerecordedHybridListener:
    """File-backed equivalent of ``HybridMicrophoneListener`` for experiments."""

    def __init__(
        self,
        *,
        recognizer: HybridStreamingRecognizer,
        segmenter: SpeechSegmenter,
    ) -> None:
        self.recognizer = recognizer
        self.segmenter = segmenter
        self._samples: np.ndarray | None = None
        self.input_duration_s: float | None = None
        self.vad_end_at: float | None = None
        self._cache: dict[Path, tuple[np.ndarray, float]] = {}

    async def load(self) -> dict[str, float]:
        started = time.perf_counter()
        await self.recognizer.load()
        recognizer_ms = _elapsed_ms(started)
        started = time.perf_counter()
        await asyncio.to_thread(self.segmenter.load)
        return {"recognizer_ms": recognizer_ms, "vad_ms": _elapsed_ms(started)}

    def set_audio(self, path: Path) -> None:
        resolved = path.resolve()
        if resolved not in self._cache:
            self._cache[resolved] = load_pcm16_mono_16k(resolved)
        samples, duration = self._cache[resolved]
        self._samples = samples.copy()
        self.input_duration_s = duration
        self.vad_end_at = None

    def stop(self) -> None:
        """Match the microphone listener API; there is no live stream to close."""

    async def close(self) -> None:
        await self.recognizer.close()

    async def listen(
        self,
        stop_event: asyncio.Event,
        *,
        on_partial=None,
        on_speech_start=None,
        on_speech_end=None,
    ) -> FastPathUtterance | None:
        if self._samples is None:
            raise RuntimeError("No prerecorded WAV was selected")
        if stop_event.is_set():
            return None
        self.segmenter.reset()
        await self.recognizer.reset()
        # The frozen file's measured duration is not changed. Padding exists
        # only inside the detector so a file with a short quiet tail can still
        # close the VAD state deterministically.
        pad_seconds = (
            self.segmenter.silence_duration_ms
            + self.segmenter.speech_pad_ms
            + 300.0
        ) / 1000
        audio = np.concatenate(
            (
                self._samples,
                np.zeros(int(TARGET_SAMPLE_RATE * pad_seconds), dtype=np.float32),
            )
        )
        speech_start: int | None = None
        streamed_until: int | None = None
        last_partial = ""

        def emit_partial() -> None:
            nonlocal last_partial
            text = collapse_repeated_text(self.recognizer.partial_text)
            if text and text != last_partial:
                last_partial = text
                if on_partial is not None:
                    on_partial(text)

        for offset in range(0, audio.size, VAD_FRAME_SAMPLES):
            frame = audio[offset : offset + VAD_FRAME_SAMPLES]
            events = self.segmenter.feed(frame)
            frame_end = min(offset + frame.size, audio.size)
            end_event = None
            for event in events:
                if event.is_start and speech_start is None:
                    speech_start = min(event.sample, frame_end)
                    streamed_until = speech_start
                    if on_speech_start is not None:
                        on_speech_start()
                elif not event.is_start and speech_start is not None:
                    end_event = event
                    break

            if speech_start is None or streamed_until is None:
                continue
            if end_event is None:
                if frame_end > streamed_until:
                    await self.recognizer.feed(audio[streamed_until:frame_end].copy())
                    streamed_until = frame_end
                    emit_partial()
                continue

            utterance_end = min(end_event.sample, audio.size)
            self.vad_end_at = time.perf_counter()
            if on_speech_end is not None:
                on_speech_end()
            if utterance_end > streamed_until:
                await self.recognizer.flush(
                    audio[streamed_until:utterance_end].copy()
                )
            else:
                await self.recognizer.flush(np.empty(0, dtype=np.float32))
            emit_partial()
            fast_text = collapse_repeated_text(self.recognizer.partial_text)
            fast_commit_ms = _elapsed_ms(self.vad_end_at)
            utterance = audio[speech_start:utterance_end].copy()
            if utterance.size == 0:
                raise RuntimeError("VAD produced an empty utterance")
            return FastPathUtterance(
                samples=utterance,
                sample_rate=TARGET_SAMPLE_RATE,
                speech_end_at=self.vad_end_at,
                fast_text=fast_text,
                fast_commit_ms=fast_commit_ms,
                funasr_processing_ms=self.recognizer.streaming_processing_ms,
            )
        raise RuntimeError(
            "Silero VAD did not find a complete speech segment in the WAV"
        )


@dataclass(slots=True)
class PlaybackProbe:
    first_audio_ready_at: float | None = None
    first_audio_submit_at: float | None = None


class ImmediateSubmitPlayer:
    """Measure software submission without claiming acoustic playback time."""

    def __init__(
        self,
        sample_rate: int,
        *,
        probe: PlaybackProbe,
        prebuffer_ms: float = 0.0,
    ) -> None:
        self.sample_rate = sample_rate
        self.prebuffer_ms = prebuffer_ms
        self.probe = probe
        self._started = False
        self._finished = False
        self._samples = 0

    @property
    def started(self) -> bool:
        return self._started

    @property
    def first_output_at(self) -> float | None:
        return self.probe.first_audio_submit_at

    @property
    def underrun_count(self) -> int:
        return 0

    @property
    def underrun_ms(self) -> float:
        return 0.0

    def write(self, samples: np.ndarray) -> int:
        audio = np.asarray(samples, dtype=np.float32).reshape(-1)
        if audio.size and self.probe.first_audio_ready_at is None:
            self.probe.first_audio_ready_at = time.perf_counter()
        self._samples += int(audio.size)
        return int(audio.size)

    def start(self) -> None:
        self._started = True
        if self._samples and self.probe.first_audio_submit_at is None:
            self.probe.first_audio_submit_at = time.perf_counter()

    def mark_source_finished(self) -> None:
        self._finished = True

    def wait_until_drained(self, timeout: float = 300.0) -> bool:
        return self._finished

    def stop(self) -> None:
        self._started = False


def summarize_voice_rows(rows: list[dict[str, Any]]) -> dict[str, Any]:
    def summarize(subset: list[dict[str, Any]]) -> dict[str, Any]:
        ok = [
            row
            for row in subset
            if row["status"] == "ok" and row["first_audio_submit_ms"] != ""
        ]
        latencies = [
            float(row["first_audio_submit_ms"]) - float(row["vad_end_ms"])
            for row in ok
        ]
        return {
            "runs": len(subset),
            "successful_latency_samples": len(ok),
            "failures": len(subset) - len(ok),
            "success_rate": len(ok) / len(subset) if subset else None,
            "vad_end_to_first_audio_submit_ms_p50": _percentile(latencies, 0.50),
            "vad_end_to_first_audio_submit_ms_p95": _percentile(latencies, 0.95),
        }

    intents = sorted({str(row["intent"]) for row in rows})
    return {
        "completed_at": _iso_now(),
        "measurement_name": "VAD end to first audio software submission",
        "overall": summarize(rows),
        "by_expected_intent": {
            intent: summarize([row for row in rows if row["intent"] == intent])
            for intent in intents
        },
        "status_counts": {
            status: sum(row["status"] == status for row in rows)
            for status in sorted({str(row["status"]) for row in rows})
        },
    }


async def run_voice_experiment(
    root: Path = DEFAULT_ROOT,
    *,
    seed: int = 20260919,
    timeout_seconds: float = 120.0,
    groq_model: str = DEFAULT_GROQ_MODEL,
    rag_index: Path | None = None,
    embedding_model: str = DEFAULT_EMBEDDING_MODEL,
    rag_device: str = "cpu",
) -> dict[str, Any]:
    if timeout_seconds <= 0:
        raise ValueError("timeout_seconds must be positive")
    _require_approved(root)
    cases = _read_jsonl(root / "voice_cases.jsonl")
    missing = [row["audio_path"] for row in cases if not Path(row["audio_path"]).is_file()]
    if missing:
        raise FormalRunBlockedError(
            "voice run requires all 12 frozen WAV files; missing: "
            + ", ".join(missing)
        )

    output_path = root / "voice_latency.csv"
    summary_path = root / "voice_summary.json"
    warmup_path = root / "voice_warmup.json"
    audio_dir = root / "voice_audio"
    state_dir = root / "voice_databases"
    for path in (output_path, summary_path, warmup_path):
        _new_output(path)
    if audio_dir.exists() or state_dir.exists():
        raise FormalRunBlockedError(
            "voice experiment output/state already exists; refusing to overwrite"
        )
    audio_dir.mkdir(parents=True)
    state_dir.mkdir(parents=True)
    _record_run_manifest(root, seed=seed)

    load_groq_env()
    groq = GroqLLMProvider(model=groq_model)
    groq.validate_configuration()
    if rag_index is None:  # licensed default (app/rag/corpus.py), never v7.1 implicitly
        from app.rag.corpus import active_index
        rag_index = active_index()[0]
    rag_store = RAGStore(rag_index)
    metadata = rag_store.metadata()
    if metadata.get("embedding_model") != embedding_model:
        raise RAGIndexError(
            f"RAG index uses {metadata.get('embedding_model')!r}, expected "
            f"{embedding_model!r}"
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
            model=MLXWhisperProvider.DEFAULT_MODEL,
            language="zh",
            initial_prompt=TRADITIONAL_CHINESE_PROMPT,
            condition_on_previous_text=False,
            hallucination_silence_threshold=1.0,
        ),
    )
    listener = PrerecordedHybridListener(
        recognizer=recognizer,
        segmenter=SpeechSegmenter(
            threshold=DEFAULT_SPEECH_THRESHOLD,
            silence_duration_ms=DEFAULT_SILENCE_DURATION_MS,
            speech_pad_ms=DEFAULT_SPEECH_PAD_MS,
        ),
    )
    tts = KokoroProvider(voice=DEFAULT_VOICE)

    rows: list[dict[str, Any]] = []
    try:
        warm_started = time.perf_counter()
        listener_timings = await listener.load()
        whisper_started = time.perf_counter()
        await recognizer.final_provider.transcribe_samples(
            np.zeros(TARGET_SAMPLE_RATE, dtype=np.float32),
            sample_rate=TARGET_SAMPLE_RATE,
        )
        whisper_warmup_ms = _elapsed_ms(whisper_started)
        tts_load_ms = await tts.preload()
        tts_warm_started = time.perf_counter()
        await tts.render_audio("你好。")
        tts_warmup_ms = _elapsed_ms(tts_warm_started)
        rag_started = time.perf_counter()
        await asyncio.to_thread(embedder.load)
        rag_load_ms = _elapsed_ms(rag_started)
        warmup = {
            "completed_at": _iso_now(),
            "excluded_from_formal_results": True,
            "total_wall_ms": _elapsed_ms(warm_started),
            **listener_timings,
            "whisper_warmup_ms": whisper_warmup_ms,
            "tts_load_ms": tts_load_ms,
            "tts_warmup_ms": tts_warmup_ms,
            "rag_embedding_load_ms": rag_load_ms,
            "funasr_device": recognizer.streaming_device,
            "whisper_device": recognizer.final_device,
            "rag_embedding_device": embedder.device,
            "tts_device": tts.device,
        }
        warmup_path.write_text(
            json.dumps(warmup, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

        runs = [
            (case, repeat)
            for case in cases
            for repeat in range(1, 6)
        ]
        random.Random(seed).shuffle(runs)
        with output_path.open("x", encoding="utf-8", newline="") as handle:
            writer = csv.DictWriter(handle, fieldnames=VOICE_COLUMNS)
            writer.writeheader()
            for index, (case, repeat) in enumerate(runs, start=1):
                started = time.perf_counter()
                timestamps: dict[str, float] = {}
                status = "ok"
                error_type = ""
                error_note = ""
                result = None
                plan: dict[str, Any] | None = None
                probe = PlaybackProbe()
                run_state = state_dir / f"run_{index:03d}_{case['case_id']}_r{repeat}"
                memory_store = MemoryStore(run_state / "memory.sqlite3")
                history = ConversationHistory(system_prompt=DEFAULT_SYSTEM_PROMPT)
                executor = build_agent_executor(
                    llm=groq,
                    memory_store=memory_store,
                    rag_retriever=retriever,
                    personalization_store=PersonalizationStore(
                        run_state / "personalization.sqlite3"
                    ),
                    reminder_store=ReminderStore(run_state / "reminders.sqlite3"),
                    conversation_history=history,
                )

                def planner(text: str) -> dict[str, Any]:
                    timestamps["router_start"] = time.perf_counter()
                    built = build_agent_plan(text)
                    timestamps["router_end"] = time.perf_counter()
                    return built

                def player_factory(sample_rate: int, *, prebuffer_ms: float = 0.0):
                    return ImmediateSubmitPlayer(
                        sample_rate,
                        probe=probe,
                        prebuffer_ms=prebuffer_ms,
                    )

                pipeline = AgentVoicePipeline(
                    listener=listener,
                    executor=executor,
                    tts=tts,
                    history=history,
                    memory=None,
                    planner=planner,
                    output_dir=(
                        audio_dir / f"run_{index:03d}_{case['case_id']}_r{repeat}"
                    ),
                    playback_cooldown_ms=0,
                    barge_in_enabled=False,
                    player_factory=player_factory,
                )
                try:
                    listener.set_audio(Path(case["audio_path"]))

                    def on_final(_text, _verification) -> None:
                        timestamps["asr_final"] = time.perf_counter()

                    def on_plan(value: dict[str, Any]) -> None:
                        nonlocal plan
                        plan = value
                        timestamps["executor_start"] = time.perf_counter()

                    def on_agent_result(_agent) -> None:
                        timestamps["executor_end"] = time.perf_counter()
                        timestamps["tts_start"] = time.perf_counter()

                    result = await asyncio.wait_for(
                        pipeline.run_turn(
                            asyncio.Event(),
                            on_final=on_final,
                            on_plan=on_plan,
                            on_agent_result=on_agent_result,
                        ),
                        timeout=timeout_seconds,
                    )
                    if result is None:
                        raise RuntimeError("Voice pipeline returned no result")
                except Exception as exc:
                    status = "timeout" if isinstance(exc, TimeoutError) else "error"
                    error_type = type(exc).__name__
                    error_note = str(exc)
                run_end = time.perf_counter()
                vad_end = listener.vad_end_at
                row = {
                    "run_id": index,
                    "case_id": case["case_id"],
                    "intent": case["intent"],
                    "length_group": case["length_group"],
                    "repeat": repeat,
                    "status": status,
                    "error_type": error_type,
                    "error_note": error_note,
                    "input_audio_s": (
                        round(listener.input_duration_s, 6)
                        if listener.input_duration_s is not None
                        else ""
                    ),
                    "speech_end_ms": (
                        round(_elapsed_ms(started, vad_end), 3)
                        if vad_end is not None
                        else ""
                    ),
                    "speech_end_source": "vad_event" if vad_end is not None else "",
                    "vad_end_ms": (
                        round(_elapsed_ms(started, vad_end), 3)
                        if vad_end is not None
                        else ""
                    ),
                    "asr_final_ms": (
                        round(_elapsed_ms(started, timestamps["asr_final"]), 3)
                        if "asr_final" in timestamps
                        else ""
                    ),
                    "router_start_ms": (
                        round(_elapsed_ms(started, timestamps["router_start"]), 3)
                        if "router_start" in timestamps
                        else ""
                    ),
                    "router_end_ms": (
                        round(_elapsed_ms(started, timestamps["router_end"]), 3)
                        if "router_end" in timestamps
                        else ""
                    ),
                    "router_stage_scope": "safety+router+decision",
                    "executor_start_ms": (
                        round(_elapsed_ms(started, timestamps["executor_start"]), 3)
                        if "executor_start" in timestamps
                        else ""
                    ),
                    "executor_end_ms": (
                        round(_elapsed_ms(started, timestamps["executor_end"]), 3)
                        if "executor_end" in timestamps
                        else ""
                    ),
                    "llm_first_token_ms": "",
                    "llm_first_token_missing_reason": (
                        "AgentExecutor uses non-streaming LLM generate(); no first-token timestamp"
                    ),
                    "tts_start_ms": (
                        round(_elapsed_ms(started, timestamps["tts_start"]), 3)
                        if "tts_start" in timestamps
                        else ""
                    ),
                    "first_audio_ready_ms": (
                        round(_elapsed_ms(started, probe.first_audio_ready_at), 3)
                        if probe.first_audio_ready_at is not None
                        else ""
                    ),
                    "first_audio_submit_ms": (
                        round(_elapsed_ms(started, probe.first_audio_submit_at), 3)
                        if probe.first_audio_submit_at is not None
                        else ""
                    ),
                    "playback_measurement": "software_submit_no_acoustic_output",
                    "run_end_ms": round(_elapsed_ms(started, run_end), 3),
                    "expected_transcript": case["expected_transcript"],
                    "funasr_text": result.fast_text if result is not None else "",
                    "final_text": result.final_text if result is not None else "",
                    "stt_source": result.stt_source if result is not None else "",
                    "predicted_route": (
                        result.agent.route
                        if result is not None and result.agent.route is not None
                        else ""
                    ),
                    "assistant_text": (
                        result.agent.text if result is not None else ""
                    ),
                    "output_audio_path": (
                        str(result.audio_path) if result is not None else ""
                    ),
                }
                writer.writerow(row)
                handle.flush()
                rows.append(row)
                print(
                    f"Voice {index:02d}/{len(runs)} {case['case_id']} "
                    f"repeat={repeat} {status}",
                    flush=True,
                )
    finally:
        await listener.close()
        await groq.close()
        tts.close()

    summary = summarize_voice_rows(rows)
    summary_path.write_text(
        json.dumps(summary, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    return summary
