from __future__ import annotations

import csv
import json
import time
import wave
from pathlib import Path
from types import SimpleNamespace

import numpy as np
import pytest

from app.rag.schemas import RAGChunk, SearchResult
from app.stt.schemas import STTResult
from app.stt.vad import SpeechEvent
from evaluation.common import (
    bootstrap_median_interval,
    cluster_bootstrap_median_interval,
    latency_statistics,
    wilson_interval,
)
from evaluation.barge_in_combine import combine_barge_in_runs
from evaluation.memory import evaluate_memory_cases
from evaluation.voice_cancellation import evaluate_voice_cancellation
from evaluation.memory_retrieval import evaluate_memory_retrieval
from evaluation.memory_expiration import evaluate_memory_expiration
from evaluation.formal_uncertainty import analyze_formal_uncertainty
from evaluation.playback import MeasuredAudioStreamPlayer
from evaluation.rag import evaluate_rag
from evaluation.router import evaluate_router
from evaluation.stt import evaluate_stt
from evaluation.stt_failure_analysis import (
    analyze_stt_failures,
    max_consecutive_repeat,
)
from evaluation.statistical_validation import validate_repeated_measure_uncertainty
from evaluation.voice_compare import compare_voice_runs
from evaluation.voice import paired_voice_differences, summarize_voice_rows


def test_barge_in_combine_preserves_provenance_and_summarizes_successes(tmp_path):
    source_a = tmp_path / "run_a"
    source_b = tmp_path / "run_b"
    source_a.mkdir()
    source_b.mkdir()
    (source_a / "raw.jsonl").write_text(
        json.dumps(
            {
                "trial": 1,
                "status": "ok",
                "barge_in_latency_ms": 500.0,
                "stop_teardown_ms": 1.0,
            }
        )
        + "\n",
        encoding="utf-8",
    )
    (source_b / "raw.jsonl").write_text(
        "\n".join(
            [
                json.dumps(
                    {
                        "trial": 1,
                        "status": "ok",
                        "barge_in_latency_ms": 700.0,
                        "stop_teardown_ms": 3.0,
                    }
                ),
                json.dumps({"trial": 2, "status": "error", "error": "test"}),
            ]
        )
        + "\n",
        encoding="utf-8",
    )

    run_dir, summary = combine_barge_in_runs(
        [source_a, source_b], output_root=tmp_path / "results"
    )

    assert summary["raw_rows"] == 3
    assert summary["successful_trials"] == 2
    assert summary["failed_trials"] == 1
    assert summary["barge_in_latency_ms"]["median"] == 600.0
    rows = [
        json.loads(line)
        for line in (run_dir / "raw.jsonl").read_text(encoding="utf-8").splitlines()
    ]
    assert rows[0]["source_run"] == str(source_a)
    assert rows[1]["source_trial"] == 1
    assert rows[2]["combined_trial"] == 3


def test_latency_statistics_reports_required_fields_and_interpolated_p95():
    result = latency_statistics([1, 2, 3, 4])
    assert result == {
        "n": 4,
        "mean": 2.5,
        "median": 2.5,
        "min": 1.0,
        "max": 4.0,
        "p95": pytest.approx(3.85),
    }
    assert latency_statistics([])["n"] == 0


def test_wilson_interval_and_bootstrap_median_are_bounded_and_reproducible():
    interval = wilson_interval(93, 96)
    assert interval["lower"] < 93 / 96 < interval["upper"]
    assert interval["n"] == 96

    first = bootstrap_median_interval([1, 2, 3, 4], resamples=500, seed=7)
    second = bootstrap_median_interval([1, 2, 3, 4], resamples=500, seed=7)
    assert first == second
    assert first["estimate"] == 2.5
    assert first["lower"] <= first["estimate"] <= first["upper"]


def test_cluster_bootstrap_resamples_complete_clusters_reproducibly():
    clusters = {"a": [1, 2, 3], "b": [10, 11, 12]}
    first = cluster_bootstrap_median_interval(clusters, resamples=500, seed=7)
    second = cluster_bootstrap_median_interval(clusters, resamples=500, seed=7)

    assert first == second
    assert first["cluster_n"] == 2
    assert first["observation_n"] == 6
    assert first["estimate"] == 6.5
    assert first["resampling_unit"] == "unique audio clip"


def test_statistical_validation_preserves_three_runs_per_clip(tmp_path):
    stt_run = tmp_path / "stt"
    voice_run = tmp_path / "voice"
    stt_run.mkdir()
    voice_run.mkdir()
    stt_rows = []
    voice_rows = []
    for clip_index in range(14):
        for repeat in range(3):
            stt_rows.append(
                {
                    "status": "ok",
                    "audio_path": f"/private/source/test{clip_index:02d}.wav",
                    "repeat": repeat + 1,
                    "rtf": 0.1 + clip_index / 100,
                    "final_stt_latency_ms": 300 + clip_index,
                }
            )
            voice_rows.append(
                {
                    "status": "ok",
                    "input_audio": f"/private/source/test{clip_index:02d}.wav",
                    "repeat": repeat + 1,
                    "speech_end_to_first_audio_ms": 4000 + clip_index,
                    "final_stt_latency_ms": 1000 + clip_index,
                }
            )
    for run_dir, rows in ((stt_run, stt_rows), (voice_run, voice_rows)):
        (run_dir / "raw.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8"
        )

    _, summary = validate_repeated_measure_uncertainty(
        stt_run=stt_run,
        voice_run=voice_run,
        output_root=tmp_path / "results",
    )

    interval = summary["stt"]["rtf"]["clip_cluster_median_ci95"]
    assert interval["cluster_n"] == 14
    assert interval["observation_n"] == 42
    assert set(summary["voice"]["speech_end_to_first_audio_ms"]["cluster_sizes"].values()) == {3}


def test_voice_pairing_uses_within_pair_streaming_minus_sequential():
    rows = [
        {
            "pair_index": 1,
            "mode": "sequential",
            "speech_end_to_first_audio_ms": 5000.0,
            "final_stt_latency_ms": 1000.0,
        },
        {
            "pair_index": 1,
            "mode": "streaming",
            "speech_end_to_first_audio_ms": 4200.0,
            "final_stt_latency_ms": 1100.0,
        },
        {
            "pair_index": 2,
            "mode": "sequential",
            "speech_end_to_first_audio_ms": 4500.0,
            "final_stt_latency_ms": 900.0,
        },
        {
            "pair_index": 2,
            "mode": "streaming",
            "speech_end_to_first_audio_ms": 4700.0,
            "final_stt_latency_ms": 950.0,
        },
    ]

    assert paired_voice_differences(rows) == [-800.0, 200.0]
    summary = summarize_voice_rows(rows)
    assert summary["speech_end_to_first_audio_ms"]["median"] == 4600.0
    assert summary["final_stt_latency_ms"]["n"] == 4


def test_measured_player_records_stop_only_after_abort_and_close():
    events = []

    class Stream:
        def start(self):
            events.append("start")

        def abort(self):
            events.append("abort")

        def close(self):
            time.sleep(0.001)
            events.append("close")

    player = MeasuredAudioStreamPlayer(
        24_000,
        stream_factory=lambda **_kwargs: Stream(),
    )
    player.start()
    player.stop()

    assert events == ["start", "abort", "close"]
    assert player.playback_stop_requested_at is not None
    assert player.playback_stopped_at is not None
    assert player.playback_stopped_at >= player.playback_stop_requested_at


def test_router_evaluation_writes_raw_rows_and_confusion_matrix(tmp_path):
    cases = tmp_path / "router.csv"
    with cases.open("w", encoding="utf-8", newline="") as handle:
        writer = csv.DictWriter(
            handle, fieldnames=("case_id", "text", "expected_route")
        )
        writer.writeheader()
        writer.writerow({"case_id": "a", "text": "聊天", "expected_route": "chat"})
        writer.writerow(
            {"case_id": "b", "text": "提醒我", "expected_route": "action"}
        )

    run_dir, summary = evaluate_router(
        cases_path=cases,
        output_root=tmp_path / "results",
        router=lambda text: {
            "route": "action" if "提醒" in text else "chat",
            "reason": "fake",
        },
    )

    assert summary["accuracy"] == 1
    assert summary["latency_ms"]["n"] == 2
    assert len((run_dir / "raw.jsonl").read_text(encoding="utf-8").splitlines()) == 2


def _chunk(source_id: str) -> RAGChunk:
    return RAGChunk(
        chunk_id=f"{source_id}-0",
        source_id=source_id,
        title="title",
        category="test",
        section="section",
        content="content",
        source_url="https://example.com",
        organization="test",
        revision_date=None,
        position=0,
    )


def test_rag_evaluation_uses_top_three_source_hit(tmp_path):
    cases = tmp_path / "rag.json"
    cases.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "case_id": "r1",
                        "question": "q",
                        "gold_source_ids": ["gold"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    class Retriever:
        def search(self, question, *, limit, min_score):
            assert limit == 3
            return [SearchResult(_chunk("gold"), 0.9)], 1.0

    _, summary = evaluate_rag(
        cases_path=cases,
        output_root=tmp_path / "results",
        retriever=Retriever(),
    )

    assert summary["hits"] == 1
    assert summary["top1_hits"] == 1
    assert summary["top1_hit_rate"] == 1
    assert summary["top3_hit_rate"] == 1
    assert summary["mean_reciprocal_rank"] == 1
    assert summary["hit_rank_counts"] == {"1": 1, "2": 0, "3": 0, "miss": 0}


def test_rag_evaluation_records_first_gold_rank_and_mrr(tmp_path):
    cases = tmp_path / "rag.json"
    cases.write_text(
        json.dumps(
            {
                "cases": [
                    {
                        "case_id": "r1",
                        "question": "q",
                        "gold_source_ids": ["gold"],
                    }
                ]
            }
        ),
        encoding="utf-8",
    )

    class Retriever:
        def search(self, question, *, limit, min_score):
            return [
                SearchResult(_chunk("other"), 0.95),
                SearchResult(_chunk("gold"), 0.90),
            ], 1.0

    run_dir, summary = evaluate_rag(
        cases_path=cases,
        output_root=tmp_path / "results",
        retriever=Retriever(),
    )

    row = json.loads((run_dir / "raw.jsonl").read_text(encoding="utf-8"))
    assert row["hit_rank"] == 2
    assert row["top1_hit"] is False
    assert row["top3_hit"] is True
    assert row["reciprocal_rank"] == 0.5
    assert summary["top1_hit_rate"] == 0
    assert summary["top3_hit_rate"] == 1
    assert summary["mean_reciprocal_rank"] == 0.5
    assert summary["hit_rank_counts"]["2"] == 1


def _candidate(
    *,
    content: str,
    confidence: str = "high",
    persistence: int = 2,
    relation: str = "new",
    target_memory_id: int | None = None,
):
    return {
        "type": "routine",
        "content": content,
        "personalization": {"score": 2, "reason": "test"},
        "future_relevance": {"score": 2, "reason": "test"},
        "persistence": {"score": persistence, "reason": "test"},
        "confidence": confidence,
        "sensitive": "health" if "膝蓋" in content or "吃藥" in content else "none",
        "event_time": None,
        "relation": relation,
        "target_memory_id": target_memory_id,
    }


def test_memory_evaluation_is_case_validation_without_accuracy(tmp_path):
    cases = tmp_path / "memory.json"
    cases.write_text(
        json.dumps(
            {
                "base_now": "2026-09-21T10:00:00+08:00",
                "cases": [
                    {
                        "case_id": "insert",
                        "kind": "insert",
                        "steps": [
                            {
                                "action": "extract",
                                "text": "每天散步",
                                "expected": {
                                    "new_count": 1,
                                    "status_counts": {"active": 1},
                                },
                            }
                        ],
                    },
                    {
                        "case_id": "expire",
                        "kind": "expire",
                        "steps": [
                            {
                                "action": "extract",
                                "text": "膝蓋不適",
                                "expected": {"new_count": 1},
                            },
                            {
                                "action": "expire",
                                "advance_days": 31,
                                "expected": {
                                    "expired_count": 1,
                                    "status_counts_at_least": {"expired": 1},
                                },
                            },
                        ],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    def extractor(text, *, existing_memories, now):
        return [
            _candidate(
                content=text,
                persistence=1 if "膝蓋" in text else 2,
            )
        ]

    _, summary = evaluate_memory_cases(
        cases_path=cases,
        output_root=tmp_path / "results",
        extractor=extractor,
    )

    assert summary["passed_case_count"] == 2
    assert summary["by_kind"]["insert"] == {
        "case_count": 1,
        "passed": 1,
        "failed": 0,
        "errors": 0,
    }
    assert summary["by_kind"]["expire"]["passed"] == 1
    assert "accuracy" not in summary
    assert "not a Memory accuracy" in summary["interpretation"]


def test_memory_expiration_evaluator_bypasses_extraction_and_should_store(tmp_path):
    run_dir, summary = evaluate_memory_expiration(output_root=tmp_path / "results")

    assert summary["case_count"] == 7
    assert summary["passed_case_count"] == 7
    assert summary["failed_case_count"] == 0
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    assert config["configuration"]["should_store_excluded"] is True
    assert config["configuration"]["llm_extraction_excluded"] is True


def test_formal_uncertainty_reads_persisted_raw_rows(tmp_path):
    fields = {
        "router": [
            {"status": "ok", "correct": True},
            {"status": "ok", "correct": False},
        ],
        "rag": [
            {"status": "ok", "top1_hit": True},
            {"status": "ok", "top1_hit": True},
        ],
        "stt": [
            {"status": "ok", "rtf": 0.1},
            {"status": "ok", "rtf": 0.2},
        ],
        "voice": [
            {"status": "ok", "speech_end_to_first_audio_ms": 4000},
            {"status": "ok", "speech_end_to_first_audio_ms": 5000},
        ],
        "barge_in": [
            {"status": "ok", "barge_in_latency_ms": 500},
            {"status": "ok", "barge_in_latency_ms": 600},
        ],
    }
    runs = {}
    for name, rows in fields.items():
        run = tmp_path / name
        run.mkdir()
        (run / "raw.jsonl").write_text(
            "".join(json.dumps(row) + "\n" for row in rows),
            encoding="utf-8",
        )
        runs[name] = run

    _, summary = analyze_formal_uncertainty(
        router_run=runs["router"],
        rag_run=runs["rag"],
        stt_run=runs["stt"],
        voice_run=runs["voice"],
        barge_in_run=runs["barge_in"],
        output_root=tmp_path / "results",
    )

    assert summary["router_accuracy"]["successes"] == 1
    assert summary["rag_top1_hit_rate"]["successes"] == 2
    assert summary["voice_median_speech_end_to_first_audio_ms"]["estimate"] == 4500


def _write_wav(path: Path) -> None:
    with wave.open(str(path), "wb") as handle:
        handle.setnchannels(1)
        handle.setsampwidth(2)
        handle.setframerate(16_000)
        handle.writeframes(np.zeros(1024, dtype="<i2").tobytes())


def test_stt_failure_analysis_keeps_annotations_separate_from_raw_results(tmp_path):
    audio = tmp_path / "repeat.wav"
    _write_wav(audio)
    raw = tmp_path / "raw.jsonl"
    rows = [
        {
            "attempt": attempt,
            "audio_path": str(audio),
            "status": "ok",
            "audio_duration_ms": 64.0,
            "inference_ms": 80.0,
            "final_stt_latency_ms": 81.0,
            "rtf": 1.25,
            "text": "用紙" * 8,
        }
        for attempt in (1, 2, 3)
    ]
    raw.write_text(
        "".join(json.dumps(row, ensure_ascii=False) + "\n" for row in rows),
        encoding="utf-8",
    )
    annotations = tmp_path / "annotations.json"
    annotations.write_text(
        json.dumps(
            {
                "files": {
                    "repeat.wav": {
                        "output_class": "repetition_hallucination",
                        "note": "manual review",
                    }
                }
            }
        ),
        encoding="utf-8",
    )

    run_dir, summary = analyze_stt_failures(
        raw_path=raw,
        annotations_path=annotations,
        output_root=tmp_path / "results",
    )

    row = json.loads((run_dir / "raw.jsonl").read_text(encoding="utf-8"))
    assert row["output_class"] == "repetition_hallucination"
    assert row["repeat_pattern"]["count"] == 8
    assert summary["source_file_count"] == 1
    assert summary["groups"]["repetition_hallucination"]["run_count"] == 3
    assert "accuracy" not in summary


def test_repeat_pattern_does_not_flag_nonconsecutive_text():
    assert max_consecutive_repeat("今天出去散步") == {
        "unit": None,
        "count": 1,
        "repeated_characters": 0,
    }


def test_voice_comparison_reports_signed_delta_without_claiming_improvement(tmp_path):
    sequential = tmp_path / "sequential"
    streaming = tmp_path / "streaming"
    for path, enabled, value in (
        (sequential, False, 4000.0),
        (streaming, True, 4500.0),
    ):
        path.mkdir()
        (path / "config.json").write_text(
            json.dumps({"configuration": {"input_audio": ["same.wav"]}}),
            encoding="utf-8",
        )
        (path / "summary.json").write_text(
            json.dumps(
                {
                    "stream_agent_response": enabled,
                    "streaming_applied_count": 1 if enabled else 0,
                    "successes": 1,
                    "speech_end_to_first_audio_ms": {
                        "n": 1,
                        "mean": value,
                        "median": value,
                        "min": value,
                        "max": value,
                        "p95": value,
                    },
                    "final_stt_latency_ms": {"n": 1, "median": 1000.0},
                }
            ),
            encoding="utf-8",
        )
        (path / "raw.jsonl").write_text(
            json.dumps({"status": "ok", "speech_end_to_first_audio_ms": value})
            + "\n",
            encoding="utf-8",
        )

    run_dir, summary = compare_voice_runs(
        sequential,
        streaming,
        output_root=tmp_path / "results",
    )

    assert summary["median_improved"] is False
    assert summary["change_streaming_minus_sequential"]["median"]["delta_ms"] == 500
    assert len((run_dir / "raw.jsonl").read_text().splitlines()) == 2


def test_stt_evaluation_uses_provider_inference_for_rtf_and_event_latency(tmp_path):
    audio = tmp_path / "input.wav"
    _write_wav(audio)

    class Provider:
        actual_device = "fake-gpu"

        async def load(self):
            return None

        async def transcribe_samples(self, samples, *, sample_rate):
            return STTResult(
                text="你好",
                language="zh",
                model="fake",
                duration_ms=len(samples) / sample_rate * 1000,
                processing_ms=10,
            )

    class Segmenter:
        silence_duration_ms = 1
        speech_pad_ms = 0

        def load(self):
            return 0

        def reset(self):
            self.calls = 0

        def feed(self, _samples):
            self.calls += 1
            if self.calls == 1:
                return [SpeechEvent("start", 0)]
            if self.calls == 2:
                return [SpeechEvent("end", 1024)]
            return []

    _, summary = __import__("asyncio").run(
        evaluate_stt(
            [audio],
            output_root=tmp_path / "results",
            provider=Provider(),
            segmenter=Segmenter(),
        )
    )

    assert summary["rtf"]["n"] == 1
    assert summary["rtf"]["mean"] == pytest.approx(10 / 64)
    assert summary["final_stt_latency_ms"]["n"] == 1


def test_memory_retrieval_evaluation_reports_hits_without_claiming_accuracy(tmp_path):
    from tests.test_memory_semantic import FakeEmbedder

    cases = tmp_path / "memory.json"
    cases.write_text(
        json.dumps(
            {
                "base_now": "2026-09-21T10:00:00+08:00",
                "cases": [
                    {
                        "case_id": "walk",
                        "kind": "conflict",
                        "steps": [
                            {"action": "extract", "text": "我每天晚上都會散步"},
                            {"action": "extract", "text": "我最近很少散步了"},
                        ],
                    },
                    {
                        "case_id": "coffee",
                        "kind": "duplicate",
                        "steps": [
                            {"action": "extract", "text": "我每天早上喝咖啡"},
                            {"action": "extract", "text": "早上我都會喝咖啡"},
                        ],
                    },
                    {
                        "case_id": "music",
                        "kind": "insert",
                        "steps": [{"action": "extract", "text": "我喜歡聽音樂"}],
                    },
                ],
            }
        ),
        encoding="utf-8",
    )

    _, summary = evaluate_memory_retrieval(
        cases_path=cases,
        output_root=tmp_path / "results",
        top_k=2,
        embedder=FakeEmbedder(),
        case_topics={"walk": "walk", "coffee": "coffee", "music": "music"},
        probes=("我女兒住在高雄", "幫我把這段程式碼的變數改成駝峰命名。"),
    )

    assert summary["seeded_memory_count"] == 3
    assert summary["query_count"] == 2
    assert summary["retrieval_hit_rate"] == 1.0
    assert summary["candidate_count_within_top_k"] is True
    assert summary["candidate_count"]["max"] <= 2
    assert summary["failure_cases"]["missed_expected_memory"] == []
    assert summary["failure_cases"]["cross_topic_retrieval"] == []
    assert summary["out_of_domain_probe"]["all_correctly_empty"] is True
    probe_rows = summary["out_of_domain_probe"]["probes"]
    assert [row["intent_filtered"] for row in probe_rows] == [False, True]
    assert probe_rows[1]["best_score"] is None
    assert "accuracy" not in summary
    assert "not a Memory accuracy estimate" in summary["interpretation"]


def test_voice_cancellation_evaluation_is_architecture_not_latency(tmp_path):
    _, summary = evaluate_voice_cancellation(
        output_root=tmp_path / "results",
        barge_in_trials=3,
    )

    # Streaming can begin speaking before the whole reply exists.
    sequential = summary["modes"]["sequential"]["speech_end_to_first_audio_ms"]
    streaming = summary["modes"]["streaming"]["speech_end_to_first_audio_ms"]
    assert streaming < sequential
    # Arming barge-in must not disable streaming.
    assert summary["modes"]["streaming_barge_in"]["completed"] is True
    assert summary["modes"]["streaming_barge_in"]["clauses_spoken"] == 3

    barge_in = summary["barge_in"]
    assert barge_in["trials"] == 3
    assert barge_in["interruption_became_next_turn"] == 3
    assert barge_in["trials_with_clauses_played_after_cancellation"] == 0
    assert barge_in["trials_with_pending_tasks"] == 0
    assert barge_in["history_rows_per_trial"] == [2]

    # The summary must not present itself as real-model or human latency.
    assert "not a latency benchmark" in summary["metric"] or "not" in summary[
        "interpretation"
    ]
    assert "human-perceived latency" in summary["interpretation"]


def test_memory_evaluation_keeps_the_scores_of_a_rejected_candidate(tmp_path):
    """Regression: `expire_02_cold` failed with only `rejected_count=1` on record.

    A rejected candidate never reaches the database, so the evaluation must keep
    its scores itself or the failure cannot be explained afterwards.
    """
    cases = tmp_path / "memory.json"
    cases.write_text(
        json.dumps(
            {
                "base_now": "2026-09-21T10:00:00+08:00",
                "cases": [
                    {
                        "case_id": "rejected",
                        "kind": "expire",
                        "steps": [
                            {
                                "action": "extract",
                                "text": "我這幾天有點感冒。",
                                "expected": {"new_count_at_least": 1},
                            }
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )

    def extractor(text, *, existing_memories, now):
        candidate = _candidate(content="使用者這幾天有點感冒", persistence=0)
        candidate["future_relevance"] = {"score": 1, "reason": "短暫狀態"}
        return [candidate]

    run_dir, summary = evaluate_memory_cases(
        cases_path=cases,
        output_root=tmp_path / "results",
        extractor=extractor,
    )

    assert summary["failed_case_count"] == 1
    record = json.loads((run_dir / "raw.jsonl").read_text(encoding="utf-8").splitlines()[0])
    [evidence] = record["candidates"]
    assert evidence["content"] == "使用者這幾天有點感冒"
    assert (evidence["personalization"], evidence["future_relevance"], evidence["persistence"]) == (2, 1, 0)
    assert evidence["total_score"] == 3
    assert evidence["threshold"] == 4
    assert evidence["should_store"] is False
    assert evidence["future_relevance_reason"] == "短暫狀態"


def test_distractors_enlarge_the_store_without_touching_the_cases(tmp_path):
    from evaluation.memory_retrieval import load_distractors
    from tests.test_memory_semantic import FakeEmbedder

    cases = tmp_path / "memory.json"
    cases.write_text(
        json.dumps(
            {
                "base_now": "2026-09-21T10:00:00+08:00",
                "cases": [
                    {
                        "case_id": "walk",
                        "kind": "conflict",
                        "steps": [
                            {"action": "extract", "text": "我每天晚上都會散步"},
                            {"action": "extract", "text": "我最近很少散步了"},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    distractors = tmp_path / "distractors.json"
    distractors.write_text(
        json.dumps({"memories": ["我喜歡喝咖啡", "我女兒住高雄", "我喜歡聽音樂"]}),
        encoding="utf-8",
    )

    _, summary = evaluate_memory_retrieval(
        cases_path=cases,
        output_root=tmp_path / "results",
        top_k=4,
        embedder=FakeEmbedder(),
        case_topics={"walk": "walk"},
        probes=(),
        distractors_path=distractors,
        distractor_count=2,
    )

    assert summary["query_count"] == 1
    assert summary["distractor_count"] == 2
    assert summary["seeded_memory_count"] == 3
    assert summary["retrieval_hit_rate"] == 1.0
    # A larger store is always a superset of a smaller one.
    assert load_distractors(distractors, 2) == load_distractors(distractors, 3)[:2]
    with pytest.raises(ValueError):
        load_distractors(distractors, 4)


def test_memory_evaluation_can_run_the_semantic_top_k_path(tmp_path):
    from app.memory.semantic import MemorySemanticRetriever
    from tests.test_memory_semantic import FakeEmbedder

    cases = tmp_path / "memory.json"
    cases.write_text(
        json.dumps(
            {
                "base_now": "2026-09-21T10:00:00+08:00",
                "cases": [
                    {
                        "case_id": "duplicate",
                        "kind": "duplicate",
                        "steps": [
                            {"action": "extract", "text": "喜歡喝咖啡"},
                            {"action": "extract", "text": "每天散步"},
                            {"action": "extract", "text": "每天早上散步"},
                        ],
                    }
                ],
            }
        ),
        encoding="utf-8",
    )
    seen: list[list[str]] = []

    def extractor(text, *, existing_memories, now):
        seen.append([memory["content"] for memory in existing_memories])
        return [_candidate(content=text)]

    run_dir, summary = evaluate_memory_cases(
        cases_path=cases,
        output_root=tmp_path / "results",
        extractor=extractor,
        retriever=MemorySemanticRetriever(FakeEmbedder(), top_k=16, min_score=0.5),
    )

    # Only the same-topic memory reaches the relation judge, not the coffee one.
    assert seen[-1] == ["每天散步"]
    assert summary["relation_retrieval"]["mode"] == "semantic"
    assert summary["relation_retrieval"]["top_k"] == 16
    assert summary["relation_retrieval"]["fallbacks"] == 0
    config = json.loads((run_dir / "config.json").read_text(encoding="utf-8"))
    assert config["configuration"]["relation_retrieval"]["top_k"] == 16


def test_the_clock_shift_runner_moves_now_and_nothing_else():
    import subprocess
    import sys

    code = ("import datetime as d; n = d.datetime.now(d.timezone.utc); "
            "print((n - d.datetime(2000, 1, 1, tzinfo=d.timezone.utc)).days, isinstance(n, d.datetime), d.date.today().year)")
    script = Path(__file__).resolve().parents[1] / "eval" / "clock_shift.py"
    plain = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, check=True).stdout.split()
    import os
    shifted = subprocess.run([sys.executable, str(script), "-m", "this_module_does_not_exist"],
                             capture_output=True, text=True, env={**os.environ, "CLOCK_SHIFT_DAYS": "400"})
    assert "this_module_does_not_exist" in shifted.stderr  # runs the requested module
    probe = Path(__file__).resolve().parent / "_clock_probe_tmp.py"
    probe.write_text(code, encoding="utf-8")
    try:
        moved = subprocess.run([sys.executable, str(script), str(probe)], capture_output=True, text=True, check=True,
                               env={**os.environ, "CLOCK_SHIFT_DAYS": "400"}).stdout.split()
    finally:
        probe.unlink()
    assert 399 <= int(moved[0]) - int(plain[0]) <= 401 and moved[1] == "True"
