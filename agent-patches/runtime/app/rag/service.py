"""Grounded health-education answer orchestration."""

from __future__ import annotations

from app.llm.provider import LLMProvider

from .context import (
    CITATION_UNVERIFIED_REPLY, NO_EVIDENCE_REPLY, NO_EVIDENCE_SPOKEN, InvalidCitationError,
    build_rag_messages, build_spoken_text, ensure_visual_citations, prepare_rag_context,
)
from .retriever import DEFAULT_MAX_CHUNKS, DEFAULT_MIN_COSINE_SIMILARITY, RAGRetriever
from .schemas import RAGAnswer


class HealthEducationRAG:
    def __init__(self, retriever: RAGRetriever, llm: LLMProvider) -> None:
        self.retriever = retriever
        self.llm = llm

    async def answer(
        self,
        question: str,
        *,
        limit: int = DEFAULT_MAX_CHUNKS,
        min_score: float | None = DEFAULT_MIN_COSINE_SIMILARITY,
        categories: set[str] | None = None,
        include_expired: bool = False,
        memory_context: str | None = None,
        memory_usage_instructions: str | None = None,
    ) -> RAGAnswer:
        results, retrieval_ms = self.retriever.search(
            question,
            limit=limit,
            # min_score is the raw-cosine relevance gate.
            min_cosine_similarity=min_score,
            categories=categories,
            include_expired=include_expired,
        )
        contextualize = getattr(self.retriever, "contextualize", None)
        if results and callable(contextualize):
            results = contextualize(results)
        results = list(prepare_rag_context(results).sources)
        if not results:
            return RAGAnswer(
                question=question.strip(),
                text=NO_EVIDENCE_REPLY,
                spoken_text=NO_EVIDENCE_SPOKEN,
                sources=[],
                model="none",
                retrieval_ms=retrieval_ms,
                generation_ms=0.0,
                grounded=False,
            )
        reply = await self.llm.generate(
            build_rag_messages(
                question,
                results,
                memory_context=memory_context,
                memory_usage_instructions=memory_usage_instructions,
            )
        )
        try:
            display_text = ensure_visual_citations(reply.text, source_count=len(results))
            grounded = True
        except InvalidCitationError:
            display_text = CITATION_UNVERIFIED_REPLY
            grounded = False
        return RAGAnswer(
            question=question.strip(),
            text=display_text,
            spoken_text=build_spoken_text(display_text),
            sources=results,
            model=reply.model,
            retrieval_ms=retrieval_ms,
            generation_ms=reply.processing_ms,
            grounded=grounded,
        )
