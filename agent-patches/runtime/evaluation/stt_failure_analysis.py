"""Analyze STT timing outliers and annotated decoder-output failures."""

from __future__ import annotations

import argparse
import json
import math
import re
import time
import wave
from collections import Counter
from pathlib import Path
from typing import Any

import numpy as np

from .common import (
    append_jsonl,
    create_run_dir,
    iso_now,
    latency_statistics,
    write_json,
    write_run_metadata,
)


DEFAULT_RAW = Path(
    "evaluation/results/stt_20260922_115607_170647/raw.jsonl"
)
DEFAULT_ANNOTATIONS = Path("evaluation/data/stt_failure_annotations.json")
QUIET_THRESHOLD_DBFS = -40.0
FRAME_MS = 20.0


def _read_jsonl(path: Path) -> list[dict[str, Any]]:
    return [
        json.loads(line)
        for line in path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]


def _load_annotations(path: Path) -> dict[str, dict[str, str]]:
    payload = json.loads(path.read_text(encoding="utf-8"))
    files = payload.get("files") if isinstance(payload, dict) else None
    if not isinstance(files, dict) or not files:
        raise ValueError("STT failure annotations must contain a non-empty files map")
    return files


def _compact_text(text: str) -> str:
    return re.sub(r"[\s，,。.!！?？、；;：:]", "", text)


def max_consecutive_repeat(text: str, *, max_unit_chars: int = 12) -> dict[str, Any]:
    """Return the strongest consecutive repeated substring in decoded text."""
    compact = _compact_text(text)
    best_unit = ""
    best_count = 1 if compact else 0
    for unit_size in range(1, min(max_unit_chars, len(compact) // 2) + 1):
        for start in range(0, len(compact) - unit_size * 2 + 1):
            unit = compact[start : start + unit_size]
            count = 1
            cursor = start + unit_size
            while compact[cursor : cursor + unit_size] == unit:
                count += 1
                cursor += unit_size
            repeated_chars = unit_size * count
            best_chars = len(best_unit) * best_count
            if count > 1 and (repeated_chars, count) > (best_chars, best_count):
                best_unit = unit
                best_count = count
    return {
        "unit": best_unit or None,
        "count": best_count,
        "repeated_characters": len(best_unit) * best_count,
    }


def _audio_features(path: Path) -> dict[str, float]:
    with wave.open(str(path), "rb") as handle:
        if handle.getnchannels() != 1 or handle.getsampwidth() != 2:
            raise ValueError(f"{path} must be mono PCM16 WAV")
        sample_rate = handle.getframerate()
        samples = np.frombuffer(handle.readframes(handle.getnframes()), dtype="<i2")
    if samples.size == 0:
        raise ValueError(f"{path} contains no audio")
    audio = samples.astype(np.float32) / 32768.0
    rms = float(np.sqrt(np.mean(np.square(audio, dtype=np.float64))))
    rms_dbfs = 20.0 * math.log10(max(rms, 1e-12))
    frame_samples = max(1, round(sample_rate * FRAME_MS / 1000.0))
    frame_count = audio.size // frame_samples
    framed = audio[: frame_count * frame_samples].reshape(frame_count, frame_samples)
    frame_rms = np.sqrt(np.mean(np.square(framed, dtype=np.float64), axis=1))
    frame_dbfs = 20.0 * np.log10(np.maximum(frame_rms, 1e-12))
    quiet = frame_dbfs < QUIET_THRESHOLD_DBFS
    longest_quiet = current = 0
    for is_quiet in quiet:
        current = current + 1 if is_quiet else 0
        longest_quiet = max(longest_quiet, current)
    return {
        "file_duration_ms": audio.size / sample_rate * 1000.0,
        "rms_dbfs": rms_dbfs,
        "quiet_frame_ratio": float(np.mean(quiet)) if quiet.size else 0.0,
        "longest_quiet_ms": longest_quiet * FRAME_MS,
    }


def _numeric_group_summary(rows: list[dict[str, Any]]) -> dict[str, Any]:
    runs = [run for row in rows for run in row["runs"]]
    return {
        "file_count": len(rows),
        "run_count": len(runs),
        "rtf": latency_statistics([float(run["rtf"]) for run in runs]),
        "final_stt_latency_ms": latency_statistics(
            [float(run["final_stt_latency_ms"]) for run in runs]
        ),
        "file_duration_ms": latency_statistics(
            [float(row["audio_features"]["file_duration_ms"]) for row in rows]
        ),
        "vad_utterance_duration_ms": latency_statistics(
            [float(row["vad_utterance_duration_ms"]) for row in rows]
        ),
        "rms_dbfs": latency_statistics(
            [float(row["audio_features"]["rms_dbfs"]) for row in rows]
        ),
        "quiet_frame_ratio": latency_statistics(
            [float(row["audio_features"]["quiet_frame_ratio"]) for row in rows]
        ),
        "longest_quiet_ms": latency_statistics(
            [float(row["audio_features"]["longest_quiet_ms"]) for row in rows]
        ),
    }


def analyze_stt_failures(
    *,
    raw_path: Path = DEFAULT_RAW,
    annotations_path: Path = DEFAULT_ANNOTATIONS,
    output_root: Path = Path("evaluation/results"),
) -> tuple[Path, dict[str, Any]]:
    started = time.perf_counter()
    source_rows = _read_jsonl(raw_path)
    annotations = _load_annotations(annotations_path)
    run_dir = create_run_dir("stt_failure", output_root)
    raw_output = run_dir / "raw.jsonl"
    write_run_metadata(
        run_dir,
        metric="stt_failure_analysis",
        configuration={
            "source_raw": str(raw_path.resolve()),
            "annotations": str(annotations_path.resolve()),
            "quiet_threshold_dbfs": QUIET_THRESHOLD_DBFS,
            "frame_ms": FRAME_MS,
            "claim_scope": (
                "Annotated output behavior and acoustic association only; "
                "no causal or transcript-accuracy claim"
            ),
        },
    )

    grouped: dict[str, list[dict[str, Any]]] = {}
    for source_row in source_rows:
        if source_row.get("status") != "ok":
            continue
        name = Path(source_row["audio_path"]).name
        grouped.setdefault(name, []).append(source_row)
    missing = sorted(set(annotations) - set(grouped))
    if missing:
        raise ValueError(f"Annotated files absent from STT raw results: {missing}")

    records: list[dict[str, Any]] = []
    for name, runs in sorted(grouped.items()):
        annotation = annotations.get(
            name,
            {"output_class": "unreviewed", "note": "No manual annotation"},
        )
        audio_path = Path(runs[0]["audio_path"])
        transcript_counts = Counter(str(run.get("text", "")) for run in runs)
        representative_text = transcript_counts.most_common(1)[0][0]
        record = {
            "audio_file": name,
            "audio_path": str(audio_path.resolve()),
            "output_class": annotation["output_class"],
            "annotation_note": annotation["note"],
            "repeat_pattern": max_consecutive_repeat(representative_text),
            "representative_text": representative_text,
            "distinct_transcript_count": len(transcript_counts),
            "vad_utterance_duration_ms": float(runs[0]["audio_duration_ms"]),
            "audio_features": _audio_features(audio_path),
            "runs": [
                {
                    "attempt": run["attempt"],
                    "rtf": run["rtf"],
                    "inference_ms": run["inference_ms"],
                    "final_stt_latency_ms": run["final_stt_latency_ms"],
                    "text": run["text"],
                }
                for run in runs
            ],
        }
        records.append(record)
        append_jsonl(raw_output, record)

    classes = sorted({record["output_class"] for record in records})
    summary = {
        "metric": "stt_failure_analysis",
        "completed_at": iso_now(),
        "source_file_count": len(records),
        "source_run_count": sum(len(record["runs"]) for record in records),
        "groups": {
            class_name: _numeric_group_summary(
                [record for record in records if record["output_class"] == class_name]
            )
            for class_name in classes
        },
        "anomalous_files": [
            {
                "audio_file": record["audio_file"],
                "output_class": record["output_class"],
                "repeat_pattern": record["repeat_pattern"],
                "annotation_note": record["annotation_note"],
            }
            for record in records
            if record["output_class"] not in {"typical", "unreviewed"}
        ],
        "interpretation": (
            "Differences are descriptive associations. One annotated anomaly "
            "cannot establish whether duration, silence, level, or content caused it."
        ),
        "analysis_wall_ms": (time.perf_counter() - started) * 1000.0,
        "raw_results": str(raw_output.resolve()),
    }
    write_json(run_dir / "summary.json", summary)
    return run_dir, summary


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--raw", type=Path, default=DEFAULT_RAW)
    parser.add_argument("--annotations", type=Path, default=DEFAULT_ANNOTATIONS)
    parser.add_argument("--output-root", type=Path, default=Path("evaluation/results"))
    args = parser.parse_args()
    run_dir, summary = analyze_stt_failures(
        raw_path=args.raw,
        annotations_path=args.annotations,
        output_root=args.output_root,
    )
    print(f"Results: {run_dir.resolve()}")
    print(json.dumps(summary["groups"], ensure_ascii=False, indent=2))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
