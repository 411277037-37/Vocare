"""Shared provenance for the Final Research Validation Round (2026-09-30).

Every experiment in this round embeds the same two records in its output:

* ``source_tree_sha256`` -- same file set and formula as ``eval/snapshot.py``
  (the project is not a git repository), and
* ``production_config()`` -- the values read from the production modules at
  run time, not copied from documentation.

Nothing here changes production state.

Write the round baseline from the project root:
    .venv-companion/bin/python -m eval.final_validation_common
"""

from __future__ import annotations

import hashlib
import json
import platform
import subprocess
from datetime import datetime
from pathlib import Path
from typing import Any

SNAPSHOT_ROOTS = ("app", "evaluation", "eval", "tests", "native/macos_aec")
SNAPSHOT_SUFFIXES = {".py", ".swift", ".json", ".csv"}
RESULTS_DIR = Path("eval/results")


def sha256_file(path: str | Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()


def source_tree_hashes(root: Path = Path(".")) -> dict[str, str]:
    files = sorted(
        p.relative_to(root)
        for base in SNAPSHOT_ROOTS
        for p in (root / base).rglob("*")
        if p.is_file()
        and p.suffix in SNAPSHOT_SUFFIXES
        and "__pycache__" not in p.parts
        and "results" not in p.parts
    )
    return {str(p): sha256_file(root / p) for p in files}


def tree_digest(hashes: dict[str, str]) -> str:
    return hashlib.sha256("".join(f"{k}:{v}\n" for k, v in hashes.items()).encode()).hexdigest()


def app_digest(hashes: dict[str, str]) -> str:
    """Production code only: evaluation files added in this round do not move it."""
    return tree_digest({k: v for k, v in hashes.items() if k.startswith("app/")})


def production_config() -> dict[str, Any]:
    """Read the effective production values from the modules themselves."""
    import app.rag.retriever as retriever
    from app.agent.safety import SAFETY_RULES
    from app.conversation import agent_voice_pipeline as pipeline
    from app.conversation.echo_gate import DEFAULT_ECHO_GATE_MARGIN_DB
    from app.health.analyzer import DEFAULT_TREND_DAYS, TREND_WINDOWS
    from app.llm.groq_provider import DEFAULT_MAX_TOKENS, DEFAULT_MODEL, DEFAULT_TEMPERATURE
    from app.memory.extractor import DEFAULT_MEMORY_MODEL
    from app.memory.runtime import DEFAULT_MEMORY_IDLE_SECONDS
    from app.memory.scorer import MEMORY_THRESHOLD
    from app.memory.semantic import DEFAULT_MEMORY_RELATION_MIN_SCORE, DEFAULT_MEMORY_RELATION_TOP_K
    from app.personalization.linucb import DEFAULT_ALPHA
    from app.rag.chunker import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE
    from app.rag.embedder import DEFAULT_EMBEDDING_MODEL
    from app.rag.reranker import DEFAULT_RERANKER_MODEL, DEFAULT_RERANKER_REVISION
    from app.rag.storage import DEFAULT_RAG_INDEX
    from app.stt.funasr_streaming_provider import DEFAULT_FUNASR_MODEL, DEFAULT_FUNASR_CPU_THREADS
    from app.stt.mlx_whisper_provider import MLXWhisperProvider
    from app.stt.vad import (
        DEFAULT_SILENCE_DURATION_MS,
        DEFAULT_SPEECH_PAD_MS,
        DEFAULT_SPEECH_THRESHOLD,
    )
    from app.tts.kokoro_provider import DEFAULT_MODEL as KOKORO_MODEL, DEFAULT_VOICE

    severities = [rule.severity for rule in SAFETY_RULES]
    return {
        "safety": {
            "rule_count": len(SAFETY_RULES),
            "emergency": severities.count("emergency"),
            "urgent": severities.count("urgent"),
        },
        "llm": {
            "planner_and_final_model": DEFAULT_MODEL,
            "final_temperature": DEFAULT_TEMPERATURE,
            "final_max_tokens": DEFAULT_MAX_TOKENS,
            "memory_extraction_model": DEFAULT_MEMORY_MODEL,
        },
        "stt": {
            "funasr_cpu_threads": DEFAULT_FUNASR_CPU_THREADS,
            "whisper_temperature": MLXWhisperProvider.DEFAULT_TEMPERATURE,
            "vad": "silero-vad",
            "vad_threshold": DEFAULT_SPEECH_THRESHOLD,
            "vad_silence_ms": DEFAULT_SILENCE_DURATION_MS,
            "vad_pad_ms": DEFAULT_SPEECH_PAD_MS,
            "streaming_model": DEFAULT_FUNASR_MODEL,
            "final_model": MLXWhisperProvider.DEFAULT_MODEL,
        },
        "tts": {"model": KOKORO_MODEL, "voice": DEFAULT_VOICE},
        "rag": {
            "index": str(DEFAULT_RAG_INDEX),
            "index_sha256": sha256_file(DEFAULT_RAG_INDEX) if Path(DEFAULT_RAG_INDEX).exists() else None,
            "embedding_model": DEFAULT_EMBEDDING_MODEL,
            "cosine_threshold": retriever.DEFAULT_MIN_COSINE_SIMILARITY,
            "hybrid_margin_cosine_only_path": retriever.DEFAULT_HYBRID_SCORE_MARGIN,
            "reranker_enabled": retriever.USE_HEALTH_RAG_RERANKER,
            "reranker_model": DEFAULT_RERANKER_MODEL,
            "reranker_revision": DEFAULT_RERANKER_REVISION,
            "reranker_dtype": retriever.PRODUCTION_RERANKER_DTYPE,
            "reranker_max_length": retriever.PRODUCTION_RERANKER_MAX_LENGTH,
            "candidate_pool": retriever.DEFAULT_RERANKER_CANDIDATE_POOL,
            "reranker_threshold": retriever.DEFAULT_MIN_RERANKER_SCORE,
            "final_top_k": retriever.DEFAULT_MAX_CHUNKS,
            "window_fallback": retriever.USE_HEALTH_RAG_WINDOW_FALLBACK,
            "chunk_size": DEFAULT_CHUNK_SIZE,
            "chunk_overlap": DEFAULT_CHUNK_OVERLAP,
        },
        "memory": {
            "should_store_threshold": MEMORY_THRESHOLD,
            "relation_top_k": DEFAULT_MEMORY_RELATION_TOP_K,
            "relation_min_cosine": DEFAULT_MEMORY_RELATION_MIN_SCORE,
            "cli_idle_seconds": DEFAULT_MEMORY_IDLE_SECONDS,
        },
        "health_trend": {"windows_days": list(TREND_WINDOWS), "period_days": DEFAULT_TREND_DAYS},
        "voice": {
            "barge_in_confirm_ms": pipeline.DEFAULT_BARGE_IN_CONFIRM_MS,
            "echo_gate_margin_db": DEFAULT_ECHO_GATE_MARGIN_DB,
            "playback_cooldown_ms": pipeline.DEFAULT_PLAYBACK_COOLDOWN_MS,
        },
        "personalization": {"linucb_alpha": DEFAULT_ALPHA},
    }


def rag_corpus_snapshot(index: str | Path | None = None) -> dict[str, Any]:
    """Document/chunk counts and a content hash of the production RAG index."""
    import sqlite3

    from app.rag.storage import DEFAULT_RAG_INDEX

    path = Path(index or DEFAULT_RAG_INDEX)
    connection = sqlite3.connect(f"file:{path}?mode=ro", uri=True)
    try:
        meta = dict(connection.execute("SELECT key, value FROM rag_meta").fetchall())
        rows = connection.execute(
            "SELECT chunk_id, source_id, title, section, content FROM rag_chunks ORDER BY chunk_id"
        ).fetchall()
    finally:
        connection.close()
    content = hashlib.sha256()
    for row in rows:
        content.update("\x1f".join(str(value) for value in row).encode())
        content.update(b"\x1e")
    return {
        "index": str(path),
        "index_file_sha256": sha256_file(path),
        "chunk_text_sha256": content.hexdigest(),
        "document_count": len({row[1] for row in rows}),
        "chunk_count": len(rows),
        "metadata": meta,
    }


def provenance() -> dict[str, Any]:
    hashes = source_tree_hashes()
    return {
        "recorded_at": datetime.now().astimezone().isoformat(),
        "source_tree_sha256": tree_digest(hashes),
        "app_tree_sha256": app_digest(hashes),
        "file_count": len(hashes),
        "machine": {
            "hw_model": _sysctl("hw.model"),
            "chip": _sysctl("machdep.cpu.brand_string"),
            "macos": platform.mac_ver()[0],
            "python": platform.python_version(),
        },
    }


def _sysctl(name: str) -> str:
    try:
        return subprocess.run(["sysctl", "-n", name], capture_output=True, text=True).stdout.strip()
    except OSError:
        return ""


def write_json(path: Path, value: Any) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2), encoding="utf-8")
    return path


def main() -> int:
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    hashes = source_tree_hashes()
    record = {
        **provenance(),
        "production_config": production_config(),
        "rag_corpus": rag_corpus_snapshot(),
        "app_files": {k: v for k, v in hashes.items() if k.startswith("app/")},
    }
    path = write_json(RESULTS_DIR / f"final_validation_baseline_{stamp}.json", record)
    print(json.dumps({k: record[k] for k in ("source_tree_sha256", "app_tree_sha256", "file_count")}, indent=1))
    print(f"Baseline: {path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
