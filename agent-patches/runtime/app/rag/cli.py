"""Build and query the local health-education RAG index."""

from __future__ import annotations

import argparse
import asyncio
import sys
import time
from pathlib import Path

from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
from app.llm.provider import LLMError
from app.memory.context import (
    DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
    MEMORY_USAGE_INSTRUCTIONS,
    build_memory_context,
)
from app.memory.storage import DEFAULT_MEMORY_DB, MemoryStore

from .chunker import DEFAULT_CHUNK_OVERLAP, DEFAULT_CHUNK_SIZE, chunk_documents
from .embedder import DEFAULT_EMBEDDING_MODEL, EmbeddingError, MultilingualE5Embedder
from .loader import (
    DEFAULT_DOCUMENT_DIR,
    DEFAULT_SOURCE_CATALOG,
    RAGIngestionError,
    download_documents,
    load_documents,
    load_source_catalog,
)
from .retriever import DEFAULT_MAX_CHUNKS, DEFAULT_MIN_COSINE_SIMILARITY, RAGRetriever
from .service import HealthEducationRAG
from .corpus import active_index
from .storage import RAGIndexError, RAGStore


def _embedder(args: argparse.Namespace) -> MultilingualE5Embedder:
    return MultilingualE5Embedder(args.embedding_model, device=args.device)


def _print_result_sources(results) -> None:
    seen: set[str] = set()
    for index, result in enumerate(results, start=1):
        chunk = result.chunk
        marker = f"{chunk.source_id}:{chunk.section}"
        if marker in seen:
            continue
        seen.add(marker)
        print(
            f"[{index}] {chunk.title}｜{chunk.section} "
            f"(cosine={result.cosine_similarity:.4f}, hybrid={result.hybrid_score:.4f})"
            f"\n    {chunk.source_url}"
        )


def _build(args: argparse.Namespace) -> int:
    sources = load_source_catalog(args.catalog)
    if args.offline:
        documents = load_documents(sources, args.documents_dir)
    else:
        documents = download_documents(
            sources,
            args.documents_dir,
            on_download=lambda doc: print(
                f"Downloaded [{doc.source.category}] {doc.source.title} "
                f"({len(doc.content)} chars)"
            ),
            refresh=args.refresh,
        )
    chunks = chunk_documents(
        documents,
        chunk_size=args.chunk_size,
        overlap=args.chunk_overlap,
    )
    embedder = _embedder(args)
    started = time.perf_counter()
    embeddings = embedder.encode(
        [chunk.embedding_text for chunk in chunks], kind="passage"
    )
    embedding_seconds = time.perf_counter() - started
    store = RAGStore(args.index)
    store.replace_index(
        chunks,
        embeddings,
        embedding_model=embedder.model_name,
        document_count=len(documents),
    )
    print("\nRAG index ready")
    print(f"Documents:      {len(documents)}")
    print(f"Chunks:         {len(chunks)}")
    print(f"Embedding:      {embedder.model_name}")
    print(f"Device:         {embedder.device}")
    print(f"Embedding time: {embedding_seconds:.2f} s")
    print(f"Index:          {args.index.resolve()}")
    return 0


def _search(args: argparse.Namespace) -> int:
    retriever = RAGRetriever(RAGStore(args.index), _embedder(args))
    results, elapsed = retriever.search(
        args.question,
        limit=args.top_k,
        min_cosine_similarity=args.min_score,
        categories=set(args.category) if args.category else None,
        include_expired=args.include_expired,
    )
    print(f"Question: {args.question}")
    print(f"Retrieval: {elapsed:.1f} ms")
    print("Results:")
    if results:
        _print_result_sources(results)
    else:
        print("No sufficiently relevant health-education passage found.")
    return 0


async def _ask_async(args: argparse.Namespace) -> int:
    load_groq_env()
    provider = GroqLLMProvider(model=args.model, max_tokens=args.max_tokens)
    rag = HealthEducationRAG(
        RAGRetriever(RAGStore(args.index), _embedder(args)), provider
    )
    memories: list[dict] = []
    memory_context: str | None = None
    if not args.no_memory:
        memory_store = MemoryStore(args.memory_db)
        memory_store.initialize()
        memories = memory_store.retrieve_active()
        memory_context = build_memory_context(
            memories,
            token_budget=args.memory_token_budget,
        )
    try:
        provider.validate_configuration()
        answer = await rag.answer(
            args.question,
            limit=args.top_k,
            min_score=args.min_score,
            categories=set(args.category) if args.category else None,
            include_expired=args.include_expired,
            memory_context=memory_context,
            memory_usage_instructions=(
                MEMORY_USAGE_INSTRUCTIONS if memory_context else None
            ),
        )
    finally:
        await provider.close()
    print(f"Question: {answer.question}\n")
    print(f"Answer (display):\n{answer.text}\n")
    print(f"Spoken text:\n{answer.spoken_text}\n")
    print("Sources:")
    if answer.sources:
        _print_result_sources(answer.sources)
    else:
        print("None")
    print("\nMetrics:")
    print(f"Retrieval:  {answer.retrieval_ms:.1f} ms")
    print(f"Generation: {answer.generation_ms:.1f} ms")
    print(f"Grounded:   {'yes' if answer.grounded else 'no'}")
    print(f"Memory:     {len(memories)} recalled")
    return 0


def _stats(args: argparse.Namespace) -> int:
    metadata = RAGStore(args.index).metadata()
    if not metadata:
        print("RAG index is empty.")
        return 1
    for key in ("document_count", "chunk_count", "embedding_model", "embedding_dim"):
        print(f"{key}: {metadata.get(key, 'unknown')}")
    print(f"index: {args.index.resolve()}")
    return 0


def _add_retrieval_options(parser: argparse.ArgumentParser) -> None:
    parser.add_argument("question")
    parser.add_argument("--top-k", type=int, default=DEFAULT_MAX_CHUNKS)
    parser.add_argument(
        "--min-score",
        type=float,
        default=DEFAULT_MIN_COSINE_SIMILARITY,
        help="raw cosine relevance gate (not the hybrid ranking score)",
    )
    parser.add_argument("--category", action="append", help="restrict to a category")
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--device", choices=("mps", "cpu"))
    parser.add_argument("--index", type=Path, default=active_index()[0])
    parser.add_argument(
        "--include-expired",
        action="store_true",
        help="include expired time-sensitive chunks for audit only",
    )


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    subparsers = parser.add_subparsers(dest="command", required=True)

    build = subparsers.add_parser("build", help="download documents and rebuild index")
    build.add_argument("--offline", action="store_true", help="use cached JSON documents")
    build.add_argument(
        "--refresh",
        action="store_true",
        help="redownload documents even when a cached copy exists",
    )
    build.add_argument("--catalog", type=Path, default=DEFAULT_SOURCE_CATALOG)
    build.add_argument("--documents-dir", type=Path, default=DEFAULT_DOCUMENT_DIR)
    build.add_argument("--index", type=Path, default=active_index()[0])
    build.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    build.add_argument("--device", choices=("mps", "cpu"))
    build.add_argument("--chunk-size", type=int, default=DEFAULT_CHUNK_SIZE)
    build.add_argument("--chunk-overlap", type=int, default=DEFAULT_CHUNK_OVERLAP)
    build.set_defaults(handler=_build)

    search = subparsers.add_parser("search", help="retrieve source passages only")
    _add_retrieval_options(search)
    search.set_defaults(handler=_search)

    ask = subparsers.add_parser("ask", help="retrieve and answer with Groq")
    _add_retrieval_options(ask)
    ask.add_argument("--model", default=DEFAULT_MODEL)
    ask.add_argument("--max-tokens", type=int, default=384)
    ask.add_argument("--memory-db", type=Path, default=DEFAULT_MEMORY_DB)
    ask.add_argument(
        "--memory-token-budget",
        type=int,
        default=DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
    )
    ask.add_argument(
        "--no-memory",
        action="store_true",
        help="do not add long-term memory context to the companion answer",
    )
    ask.set_defaults(handler=lambda args: asyncio.run(_ask_async(args)))

    stats = subparsers.add_parser("stats", help="show index metadata")
    stats.add_argument("--index", type=Path, default=active_index()[0])
    stats.set_defaults(handler=_stats)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return args.handler(args)
    except (RAGIngestionError, RAGIndexError, EmbeddingError, LLMError, ValueError) as exc:
        print(f"RAG error: {exc}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
