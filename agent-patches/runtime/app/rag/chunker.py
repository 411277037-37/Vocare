"""Section-aware chunking for Traditional Chinese health documents."""

from __future__ import annotations

import re
from typing import Iterable

from .schemas import RAGChunk, RAGDocument


# 220 / 44 keeps every v2 passage (title + section + content) within 204
# reranker tokens, so query + passage fits the 256-token reranker input
# (eval/data/rag_v2_rechunk_rule.md). v1 and the 185-chunk v2 index used 700 / 100.
DEFAULT_CHUNK_SIZE = 220
DEFAULT_CHUNK_OVERLAP = 44
_HEADING = re.compile(
    r"^(?:【[^】]+】[：:]?|[一二三四五六七八九十]+、.{1,60}|●.{1,60})$"
)


def _is_heading(line: str) -> bool:
    return bool(_HEADING.fullmatch(line.strip()))


def _split_long_text(text: str, size: int, overlap: int) -> list[str]:
    pieces = []
    start = 0
    while start < len(text):
        end = min(start + size, len(text))
        if end < len(text):
            candidates = [text.rfind(mark, start + size // 2, end) for mark in "。！？；\n"]
            boundary = max(candidates)
            if boundary > start:
                end = boundary + 1
        pieces.append(text[start:end].strip())
        if end >= len(text):
            break
        start = max(end - overlap, start + 1)
    return [piece for piece in pieces if piece]


def chunk_document(
    document: RAGDocument,
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[RAGChunk]:
    if chunk_size < 100:
        raise ValueError("chunk_size must be at least 100 characters")
    if overlap < 0 or overlap >= chunk_size:
        raise ValueError("overlap must be non-negative and smaller than chunk_size")

    section = "本文"
    grouped: list[tuple[str, str]] = []
    buffer: list[str] = []

    def flush() -> None:
        if buffer:
            grouped.append((section, "\n".join(buffer).strip()))
            buffer.clear()

    for line in document.content.splitlines():
        line = line.strip()
        if not line:
            continue
        if _is_heading(line):
            flush()
            section = line
        else:
            buffer.append(line)
    flush()

    chunks: list[RAGChunk] = []
    for section_name, text in grouped:
        metadata = document.section_metadata.get(section_name)
        if document.temporal_scope == "mixed" and metadata is None:
            raise ValueError(
                f"Mixed document {document.source.source_id} has no metadata "
                f"for section {section_name!r}"
            )
        content_type = (
            metadata.content_type if metadata is not None else document.content_type
        )
        temporal_scope = (
            metadata.temporal_scope
            if metadata is not None
            else document.temporal_scope
        )
        valid_until = (
            metadata.valid_until if metadata is not None else document.valid_until
        )
        for piece in _split_long_text(text, chunk_size, overlap):
            position = len(chunks)
            chunks.append(
                RAGChunk(
                    chunk_id=f"{document.source.source_id}:{position:03d}",
                    source_id=document.source.source_id,
                    title=document.source.title,
                    category=document.source.category,
                    section=section_name,
                    content=piece,
                    source_url=document.source.url,
                    organization=document.source.organization,
                    revision_date=document.revision_date,
                    position=position,
                    content_type=content_type,
                    temporal_scope=temporal_scope,
                    valid_until=valid_until,
                )
            )
    if not chunks:
        raise ValueError(f"Document {document.source.source_id} produced no chunks")
    return chunks


def chunk_documents(
    documents: Iterable[RAGDocument],
    *,
    chunk_size: int = DEFAULT_CHUNK_SIZE,
    overlap: int = DEFAULT_CHUNK_OVERLAP,
) -> list[RAGChunk]:
    chunks: list[RAGChunk] = []
    for document in documents:
        chunks.extend(
            chunk_document(document, chunk_size=chunk_size, overlap=overlap)
        )
    return chunks
