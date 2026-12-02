"""Small SQLite vector store optimized for a curated local corpus."""

from __future__ import annotations

import sqlite3
from dataclasses import fields
from datetime import datetime
from pathlib import Path
from typing import Sequence

import numpy as np

from .schemas import RAGChunk, SearchResult


# Production: corpus v4 (37 documents: the 33 of v2, mohw-72895 cold weather, and 1646, 757, 3627 on
# headache/stroke warning signs and heat illness) at 220 chars / overlap 44 (322 chunks), same pipeline.
# Adopted 2026-10-23 by eval/data/rag_v4_headache_rule.md (DEV + one held-out run,
# eval/results/rag_v4_headache_choice_20261023.json).
# Since 2026-10-24 production is v4.1: the same documents and chunks, except that the discontinued
# 安心專線 number is removed from 733 (one chunk; eval/data/rag_v4_1_hotline_rule.md). Every recorded
# v4 number reproduces on it (eval/verify_production_rag.py).
# Since 2026-10-25 production is v4.2: v4.1 minus the other outdated or unsupported statements of the
# content audit (deletions only, 8 documents, 320 chunks; eval/data/rag_v4_2_corrections_rule.md). Every
# v4 number reproduces except DEV v07 and h10, which asked for deleted content and now get no evidence.
# Since 2026-10-25 (later) production is v4.3: v4.2 plus 1687 (stroke treatment window), 1648 (cold weather and
# stroke) and mohw-19209 (安心專線 1925), and 702's outdated targets/salt/BMI deleted (40 documents, 335 chunks;
# eval/data/rag_v4_3_fix_rule.md, DEV + one held-out run, eval/results/rag_v4_3_fix_choice_20261025.json).
# Since 2026-10-25 (later) production is v6.1: v4.3 plus 14 pages for the elder-question gaps (54 documents,
# 462 chunks; eval/data/rag_v6_rule.md) with the reranker threshold re-selected to -2.6 (app/rag/retriever.py,
# eval/data/rag_v6_1_rule.md, DEV + one held-out run).
# Since 2026-11-11 production is v7.1: v6.1 plus eight pages on caregiving and common conditions (62 documents,
# 541 chunks; eval/data/rag_v7_1_rule.md, DEV + one held-out run). The threshold stays -2.6.
DEFAULT_RAG_INDEX = Path("data/rag/index/health_education_v7_1_c220.sqlite3")
RAG_INDEX_V6 = Path("data/rag/index/health_education_v6_c220.sqlite3")
RAG_INDEX_V4_3 = Path("data/rag/index/health_education_v4_3_c220.sqlite3")
RAG_INDEX_V4_2 = Path("data/rag/index/health_education_v4_2_c220.sqlite3")
RAG_INDEX_V4_1 = Path("data/rag/index/health_education_v4_1_c220.sqlite3")
RAG_INDEX_V4 = Path("data/rag/index/health_education_v4_c220.sqlite3")
# Corpus v2 at 220 chars (33 documents, 287 chunks): production from 2026-09-30 to 2026-10-23
# (eval/data/rag_v2_rechunk_rule.md); the comparison index R of the v3 and v4 rounds.
RAG_INDEX_V2_C220 = Path("data/rag/index/health_education_v2_c220.sqlite3")
# Corpus v2 at 700 chars (185 chunks): production C' before the re-chunk; the
# index of every v2 experiment up to round 4.
RAG_INDEX_V2_C700 = Path("data/rag/index/health_education_v2.sqlite3")
# Corpus v1 (20 / 110): the corpus of every experiment recorded before the switch.
RAG_INDEX_V1 = Path("data/rag/index/health_education.sqlite3")


class RAGIndexError(RuntimeError):
    pass


class RAGStore:
    def __init__(self, path: Path | str = DEFAULT_RAG_INDEX) -> None:
        self.path = Path(path)

    def _connect(self) -> sqlite3.Connection:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        connection = sqlite3.connect(self.path)
        connection.row_factory = sqlite3.Row
        return connection

    def initialize(self) -> None:
        with self._connect() as connection:
            connection.executescript(
                """
                CREATE TABLE IF NOT EXISTS rag_meta (
                    key TEXT PRIMARY KEY,
                    value TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS rag_chunks (
                    chunk_id TEXT PRIMARY KEY,
                    source_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    category TEXT NOT NULL,
                    section TEXT NOT NULL,
                    content TEXT NOT NULL,
                    source_url TEXT NOT NULL,
                    organization TEXT NOT NULL,
                    revision_date TEXT,
                    content_type TEXT NOT NULL DEFAULT 'health_education',
                    temporal_scope TEXT NOT NULL DEFAULT 'evergreen',
                    valid_until TEXT,
                    position INTEGER NOT NULL,
                    embedding BLOB NOT NULL,
                    embedding_dim INTEGER NOT NULL
                );
                CREATE INDEX IF NOT EXISTS idx_rag_chunks_category
                ON rag_chunks(category);
                """
            )
            columns = {
                row["name"]
                for row in connection.execute("PRAGMA table_info(rag_chunks)")
            }
            migrations = {
                "content_type": (
                    "ALTER TABLE rag_chunks ADD COLUMN content_type "
                    "TEXT NOT NULL DEFAULT 'health_education'"
                ),
                "temporal_scope": (
                    "ALTER TABLE rag_chunks ADD COLUMN temporal_scope "
                    "TEXT NOT NULL DEFAULT 'evergreen'"
                ),
                "valid_until": "ALTER TABLE rag_chunks ADD COLUMN valid_until TEXT",
            }
            for column, statement in migrations.items():
                if column not in columns:
                    connection.execute(statement)

    def replace_index(
        self,
        chunks: Sequence[RAGChunk],
        embeddings: np.ndarray,
        *,
        embedding_model: str,
        document_count: int,
    ) -> None:
        if not chunks:
            raise RAGIndexError("Cannot build an index without chunks")
        vectors = np.asarray(embeddings, dtype=np.float32)
        if vectors.ndim != 2 or vectors.shape[0] != len(chunks):
            raise RAGIndexError("Embedding matrix does not match chunks")
        if vectors.shape[1] < 1:
            raise RAGIndexError("Embedding vectors are empty")
        self.initialize()
        rows = []
        for chunk, vector in zip(chunks, vectors, strict=True):
            rows.append(
                (
                    chunk.chunk_id,
                    chunk.source_id,
                    chunk.title,
                    chunk.category,
                    chunk.section,
                    chunk.content,
                    chunk.source_url,
                    chunk.organization,
                    chunk.revision_date,
                    chunk.content_type,
                    chunk.temporal_scope,
                    chunk.valid_until,
                    chunk.position,
                    sqlite3.Binary(np.ascontiguousarray(vector, dtype="<f4").tobytes()),
                    int(vector.shape[0]),
                )
            )
        with self._connect() as connection:
            connection.execute("DELETE FROM rag_chunks")
            connection.executemany(
                """
                INSERT INTO rag_chunks (
                    chunk_id, source_id, title, category, section, content,
                    source_url, organization, revision_date, content_type,
                    temporal_scope, valid_until, position,
                    embedding, embedding_dim
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                rows,
            )
            metadata = {
                "embedding_model": embedding_model,
                "embedding_dim": str(vectors.shape[1]),
                "document_count": str(document_count),
                "chunk_count": str(len(chunks)),
            }
            connection.executemany(
                "INSERT OR REPLACE INTO rag_meta (key, value) VALUES (?, ?)",
                metadata.items(),
            )

    def metadata(self) -> dict[str, str]:
        """The index's recorded metadata, with document_count and chunk_count counted from its chunks.

        2026-12-03 (final research D-8): v8-limited was made by deleting chunks from a copy of the v8 index, so its
        rag_meta still says 43 documents and 362 chunks while it holds 42 and 284 (`/health` already counted rows).
        The index file is left as it is; a recorded value that differs is kept as recorded_document_count /
        recorded_chunk_count.
        """
        self.initialize()
        with self._connect() as connection:
            meta = {
                str(row["key"]): str(row["value"])
                for row in connection.execute("SELECT key, value FROM rag_meta")
            }
            chunks, documents = connection.execute(
                "SELECT COUNT(*), COUNT(DISTINCT source_id) FROM rag_chunks"
            ).fetchone()
        if meta:  # an empty index stays empty
            for key, actual in (("document_count", documents), ("chunk_count", chunks)):
                recorded = meta.get(key)
                if recorded is not None and recorded != str(actual):
                    meta[f"recorded_{key}"] = recorded
                meta[key] = str(actual)
        return meta

    def contextualize(self, results: Sequence[SearchResult]) -> list[SearchResult]:
        """Read matching source chunks without changing the index or retrieval scores."""
        if not results:
            return []
        from .passage_context import restore_passage_context

        source_ids = sorted({result.chunk.source_id for result in results})
        columns = [field.name for field in fields(RAGChunk)]
        placeholders = ",".join("?" for _ in source_ids)
        with self._connect() as connection:
            rows = connection.execute(
                f"SELECT {', '.join(columns)} FROM rag_chunks WHERE source_id IN ({placeholders}) "
                "ORDER BY source_id, position", source_ids,
            ).fetchall()
        chunks = [RAGChunk(**{column: row[column] for column in columns}) for row in rows]
        return restore_passage_context(results, chunks)

    def search(
        self,
        query_embedding: np.ndarray,
        *,
        limit: int = 5,
        categories: set[str] | None = None,
        include_expired: bool = False,
        now: datetime | None = None,
    ) -> list[SearchResult]:
        if limit < 1:
            raise ValueError("limit must be at least 1")
        query = np.asarray(query_embedding, dtype=np.float32).reshape(-1)
        if query.size == 0:
            raise ValueError("query_embedding is empty")
        self.initialize()
        sql = "SELECT * FROM rag_chunks"
        values: list[str] = []
        if categories:
            placeholders = ",".join("?" for _ in categories)
            sql += f" WHERE category IN ({placeholders})"
            values.extend(sorted(categories))
        with self._connect() as connection:
            rows = connection.execute(sql, values).fetchall()
        if not include_expired:
            rows = [
                row
                for row in rows
                if not RAGChunk(
                    chunk_id=row["chunk_id"],
                    source_id=row["source_id"],
                    title=row["title"],
                    category=row["category"],
                    section=row["section"],
                    content=row["content"],
                    source_url=row["source_url"],
                    organization=row["organization"],
                    revision_date=row["revision_date"],
                    position=int(row["position"]),
                    content_type=row["content_type"],
                    temporal_scope=row["temporal_scope"],
                    valid_until=row["valid_until"],
                ).is_expired(now=now)
            ]
        if not rows:
            return []

        scored: list[SearchResult] = []
        for row in rows:
            dimension = int(row["embedding_dim"])
            vector = np.frombuffer(row["embedding"], dtype="<f4", count=dimension)
            if vector.size != query.size:
                raise RAGIndexError(
                    f"Query dimension {query.size} does not match index dimension {vector.size}"
                )
            score = float(np.dot(query, vector))
            chunk = RAGChunk(
                chunk_id=row["chunk_id"],
                source_id=row["source_id"],
                title=row["title"],
                category=row["category"],
                section=row["section"],
                content=row["content"],
                source_url=row["source_url"],
                organization=row["organization"],
                revision_date=row["revision_date"],
                position=int(row["position"]),
                content_type=row["content_type"],
                temporal_scope=row["temporal_scope"],
                valid_until=row["valid_until"],
            )
            scored.append(
                SearchResult(chunk=chunk, score=score, cosine_similarity=score)
            )
        scored.sort(key=lambda item: item.score, reverse=True)
        return scored[:limit]
