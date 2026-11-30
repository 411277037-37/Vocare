"""Restore sentence boundaries from verified overlapping chunks, after ranking."""

from collections import Counter
from dataclasses import replace
import re
from typing import Sequence

from .schemas import RAGChunk, SearchResult


_BOUNDARY = re.compile(r'[。！？!?][」』”"]?|\n(?=[ \t]*[•●▪■◆◇○◦·*\-])')
_MIN_OVERLAP = 8


def _identity(chunk: RAGChunk) -> tuple:
    return (chunk.source_id, chunk.title, chunk.category, chunk.section, chunk.source_url,
            chunk.organization, chunk.revision_date, chunk.content_type, chunk.temporal_scope,
            chunk.valid_until)


def _overlap(left: str, right: str) -> int:
    for size in range(min(len(left), len(right)), _MIN_OVERLAP - 1, -1):
        if left.endswith(right[:size]):
            return size
    return 0


def _restore_group(chunks: list[RAGChunk], known_start: bool, known_end: bool) -> dict[str, str]:
    restored = {}
    text = chunks[0].content
    spans = {chunks[0].chunk_id: (0, len(text))}
    segment_start = known_start

    def finish(segment_end: bool) -> None:
        if len(spans) < 2:
            return
        boundaries = [match.end() for match in _BOUNDARY.finditer(text)]
        for chunk_id, (start, end) in spans.items():
            left = max((point for point in boundaries if point <= start),
                       default=0 if segment_start else start)
            right = min((point for point in boundaries if point >= end),
                        default=len(text) if segment_end else end)
            restored[chunk_id] = text[left:right].strip()

    previous = chunks[0]
    for chunk in chunks[1:]:
        shared = _overlap(previous.content, chunk.content)
        if shared:
            start = len(text) - shared
            text += chunk.content[shared:]
            spans[chunk.chunk_id] = (start, len(text))
        else:
            # Position alone is insufficient to invent a textual connection.
            finish(False)
            text = chunk.content
            spans = {chunk.chunk_id: (0, len(text))}
            segment_start = False
        previous = chunk
    finish(known_end)
    return restored


def restore_passage_context(results: Sequence[SearchResult], chunks: Sequence[RAGChunk]) -> list[SearchResult]:
    """Expand only matching source revisions; preserve ranking, IDs and scores."""
    ordered = sorted(chunks, key=lambda chunk: (chunk.source_id, chunk.position))
    positions = Counter((chunk.source_id, chunk.position) for chunk in ordered)
    ambiguous = {source_id for (source_id, _), count in positions.items() if count > 1}
    indexed = {chunk.chunk_id: chunk for chunk in ordered}
    restored = {}
    group: list[RAGChunk] = []
    known_start = False
    previous = None
    for chunk in ordered:
        consecutive = (previous is not None and chunk.source_id == previous.source_id
                       and chunk.position == previous.position + 1)
        same_context = previous is not None and _identity(chunk) == _identity(previous)
        if group and not (consecutive and same_context):
            known_end = chunk.source_id != previous.source_id or (consecutive and not same_context)
            restored.update(_restore_group(group, known_start, known_end))
            group = []
        if not group:
            known_start = chunk.position == 0 or (consecutive and not same_context)
        group.append(chunk)
        previous = chunk
    if group:
        restored.update(_restore_group(group, known_start, True))

    prepared = []
    for result in results:
        chunk = result.chunk
        content = restored.get(chunk.chunk_id)
        if (chunk.source_id not in ambiguous and indexed.get(chunk.chunk_id) == chunk
                and content and content != chunk.content):
            result = replace(result, chunk=replace(chunk, content=content))
        prepared.append(result)
    return prepared
