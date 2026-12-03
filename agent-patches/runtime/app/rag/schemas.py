"""Data contracts shared by ingestion, retrieval, and answering."""

from __future__ import annotations

import math
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from typing import Any, Literal


ContentType = Literal["health_education", "weather_alert"]
DocumentTemporalScope = Literal["evergreen", "time_sensitive", "mixed"]
ChunkTemporalScope = Literal["evergreen", "time_sensitive"]
_CONTENT_TYPES = {"health_education", "weather_alert"}
_DOCUMENT_TEMPORAL_SCOPES = {"evergreen", "time_sensitive", "mixed"}
_CHUNK_TEMPORAL_SCOPES = {"evergreen", "time_sensitive"}


def _parse_aware_datetime(value: str, *, field_name: str) -> datetime:
    try:
        parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    except ValueError as exc:
        raise ValueError(f"{field_name} must be a valid ISO 8601 datetime") from exc
    if parsed.tzinfo is None or parsed.utcoffset() is None:
        raise ValueError(f"{field_name} must include a timezone")
    return parsed


@dataclass(frozen=True, slots=True)
class RAGSectionMetadata:
    content_type: ContentType = "health_education"
    temporal_scope: ChunkTemporalScope = "evergreen"
    valid_until: str | None = None

    def __post_init__(self) -> None:
        if self.content_type not in _CONTENT_TYPES:
            raise ValueError(f"Invalid content_type: {self.content_type}")
        if self.temporal_scope not in _CHUNK_TEMPORAL_SCOPES:
            raise ValueError(f"Invalid chunk temporal_scope: {self.temporal_scope}")
        if self.temporal_scope == "time_sensitive":
            if not self.valid_until:
                raise ValueError("time_sensitive metadata requires valid_until")
            _parse_aware_datetime(self.valid_until, field_name="valid_until")
        elif self.valid_until is not None:
            raise ValueError("evergreen metadata cannot have valid_until")

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RAGSectionMetadata":
        return cls(
            content_type=str(value.get("content_type", "health_education")),
            temporal_scope=str(value.get("temporal_scope", "evergreen")),
            valid_until=value.get("valid_until"),
        )


@dataclass(frozen=True, slots=True)
class RAGSource:
    source_id: str
    title: str
    category: str
    url: str
    organization: str = "臺中榮民總醫院護理衛教"

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RAGSource":
        return cls(
            source_id=str(value["source_id"]),
            title=str(value["title"]),
            category=str(value["category"]),
            url=str(value["url"]),
            organization=str(
                value.get("organization", "臺中榮民總醫院護理衛教")
            ),
        )


@dataclass(frozen=True, slots=True)
class RAGDocument:
    source: RAGSource
    content: str
    revision_date: str | None
    document_code: str | None
    retrieved_at: str
    content_sha256: str
    content_type: ContentType = "health_education"
    temporal_scope: DocumentTemporalScope = "evergreen"
    valid_until: str | None = None
    section_metadata: dict[str, RAGSectionMetadata] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if self.content_type not in _CONTENT_TYPES:
            raise ValueError(f"Invalid content_type: {self.content_type}")
        if self.temporal_scope not in _DOCUMENT_TEMPORAL_SCOPES:
            raise ValueError(f"Invalid document temporal_scope: {self.temporal_scope}")
        if self.temporal_scope == "time_sensitive":
            if not self.valid_until:
                raise ValueError("time_sensitive document requires valid_until")
            _parse_aware_datetime(self.valid_until, field_name="valid_until")
        elif self.temporal_scope == "evergreen" and self.valid_until is not None:
            raise ValueError("evergreen document cannot have valid_until")
        if self.temporal_scope == "mixed" and not self.section_metadata:
            raise ValueError("mixed document requires section_metadata")

    def to_dict(self) -> dict[str, Any]:
        value = asdict(self)
        value["source"] = asdict(self.source)
        return value

    @classmethod
    def from_dict(cls, value: dict[str, Any]) -> "RAGDocument":
        section_metadata = {
            str(section): RAGSectionMetadata.from_dict(metadata)
            for section, metadata in value.get("section_metadata", {}).items()
        }
        return cls(
            source=RAGSource.from_dict(value["source"]),
            content=str(value["content"]),
            revision_date=value.get("revision_date"),
            document_code=value.get("document_code"),
            retrieved_at=str(value["retrieved_at"]),
            content_sha256=str(value["content_sha256"]),
            content_type=str(value.get("content_type", "health_education")),
            temporal_scope=str(value.get("temporal_scope", "evergreen")),
            valid_until=value.get("valid_until"),
            section_metadata=section_metadata,
        )


@dataclass(frozen=True, slots=True)
class RAGChunk:
    chunk_id: str
    source_id: str
    title: str
    category: str
    section: str
    content: str
    source_url: str
    organization: str
    revision_date: str | None
    position: int
    content_type: ContentType = "health_education"
    temporal_scope: ChunkTemporalScope = "evergreen"
    valid_until: str | None = None

    def __post_init__(self) -> None:
        RAGSectionMetadata(
            content_type=self.content_type,
            temporal_scope=self.temporal_scope,
            valid_until=self.valid_until,
        )

    def is_expired(self, *, now: datetime | None = None) -> bool:
        if self.temporal_scope != "time_sensitive":
            return False
        resolved_now = now or datetime.now(timezone.utc)
        if resolved_now.tzinfo is None or resolved_now.utcoffset() is None:
            raise ValueError("now must be timezone-aware")
        valid_until = _parse_aware_datetime(
            self.valid_until or "", field_name="valid_until"
        )
        return valid_until <= resolved_now

    @property
    def embedding_text(self) -> str:
        return (
            f"標題：{self.title}\n分類：{self.category}\n"
            f"資料性質：{self.content_type}\n章節：{self.section}\n{self.content}"
        )


@dataclass(frozen=True, slots=True)
class SearchResult:
    """One retrieved chunk with its scores kept apart.

    - ``cosine_similarity``: raw E5 cosine; the only value the relevance gate
      may compare against a threshold.
    - ``lexical_bonus``: title/section/category/content overlap bonus; ranking
      only, 0.0 until the retriever adds it.
    - ``score``: the ranking (hybrid) score, always
      ``cosine_similarity + lexical_bonus``. It is never a gate.
    - ``reranker_score``: cross-encoder relevance (raw logit, not a
      probability), set only by the optional reranking stage. It never
      replaces any of the fields above.
    ``cosine_similarity`` may be omitted by hand-built results, in which case
    ``score`` is taken as the cosine with no bonus.
    Context preparation may restore adjacent sentence boundaries in a copy of
    ``chunk``; these scores continue to describe the original indexed anchor.
    """

    chunk: RAGChunk
    score: float
    cosine_similarity: float | None = None
    lexical_bonus: float = 0.0
    reranker_score: float | None = None

    def __post_init__(self) -> None:
        if self.reranker_score is not None and not math.isfinite(self.reranker_score):
            raise ValueError("reranker_score must be a finite number")
        if self.cosine_similarity is None:
            if self.lexical_bonus != 0.0:
                raise ValueError("lexical_bonus requires an explicit cosine_similarity")
            object.__setattr__(self, "cosine_similarity", float(self.score))
        elif abs(self.score - (self.cosine_similarity + self.lexical_bonus)) > 1e-9:
            raise ValueError(
                "score must equal cosine_similarity + lexical_bonus; "
                "cosine and hybrid scores must not be mixed"
            )

    @property
    def hybrid_score(self) -> float:
        return self.score


@dataclass(frozen=True, slots=True)
class RAGAnswer:
    question: str
    text: str
    spoken_text: str
    sources: list[SearchResult]
    model: str
    retrieval_ms: float
    generation_ms: float
    grounded: bool
