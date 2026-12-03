"""Full Safety/Router/Memory/RAG/Reminder Agent in a text-only terminal.

Development databases are separate from the voice runtime by default. This
entrypoint never imports audio, STT, VAD or TTS, or sends OS notifications.
"""

from __future__ import annotations

import argparse
import asyncio
import contextlib
import math
import os
import stat
import sys
from dataclasses import dataclass
from functools import partial
from pathlib import Path

from app.decision_trace import DecisionTraceRecorder, DecisionTraceStore
from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_MODEL, GroqLLMProvider
from app.llm.provider import ConversationHistory
from app.memory.context import DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET
from app.memory.extractor import extract_candidate_memories
from app.memory.runtime import DEFAULT_MEMORY_IDLE_SECONDS, ConversationMemoryRuntime
from app.memory.semantic import MemorySemanticRetriever
from app.memory.storage import MemoryStore
from app.personalization.storage import PersonalizationStore
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder
from app.rag.grounding import (
    USE_CHAT_ADVICE_CHECK,
    USE_CHAT_HEALTH_TIPS,
    USE_RAG_ANSWER_CHECK,
    USE_RAG_ANSWER_REWRITE,
    ChatAdviceCheck,
    GroundingCheck,
)
from app.agent.loneliness import USE_LONELINESS_JUDGE, LonelinessJudge
from app.rag.rewrite import (
    USE_EVERYDAY_QUESTION_FALLBACK, USE_FOLLOWUP_PROPOSAL, USE_HEALTH_RAG_REWRITE, HealthQueryRewriter,
    HealthQuestionJudge,
)
from app.rag.retriever import (
    PRODUCTION_RERANKER_DTYPE, PRODUCTION_RERANKER_MAX_LENGTH,
    USE_HEALTH_RAG_RERANKER, build_health_rag_retriever,
)
from app.rag.corpus import active_index
from app.rag.storage import RAGIndexError, RAGStore
from app.reminders.storage import ReminderStore
from app.reminders.tools import ReminderTools

from .executor import AgentExecutionResult
from .service import build_agent_executor, memory_care_enabled
from .text_session import AgentTextSession, CompleteTextReplyProvider
from .unified_planner import make_unified_agent_planner


DEFAULT_TEXT_DATA_DIR = Path("data/text_agent")
DEFAULT_TEXT_MAX_TOKENS = 384


@dataclass
class TextStack:
    session: AgentTextSession
    groq: GroqLLMProvider
    reminder_db: Path


def default_rag_device() -> str:
    """Resolve RAG device from VOCARE_RAG_DEVICE, else mps when available, else cpu."""
    configured = os.environ.get("VOCARE_RAG_DEVICE", "").strip().lower()
    if configured:
        if configured not in {"mps", "cpu"}:
            raise ValueError("VOCARE_RAG_DEVICE must be 'mps' or 'cpu'")
        return configured
    try:
        import torch

        return "mps" if torch.backends.mps.is_available() else "cpu"
    except ImportError:
        return "cpu"


def build_retrieval_models(args: argparse.Namespace):
    """The embedder and, when enabled, the reranker of one text stack; neither is loaded yet."""
    embedder = MultilingualE5Embedder(args.embedding_model, device=args.rag_device)
    reranker = None
    if args.rag_reranker:
        from app.rag.reranker import CrossEncoderReranker

        reranker_dtype = "float32" if args.rag_device == "cpu" else PRODUCTION_RERANKER_DTYPE
        reranker = CrossEncoderReranker(
            device=args.rag_device, dtype=reranker_dtype,
            max_length=PRODUCTION_RERANKER_MAX_LENGTH,
        )
    return embedder, reranker


async def build_text_stack(args: argparse.Namespace, *, memory_store=None, reminder_store=None,
                           personalization_store=None, health_store=None, trace_store=None,
                           retrieval_models=None, device_health=None, context_signals=None) -> TextStack:
    """Wire the same production planner/capabilities, with no audio side effects.

    ``retrieval_models`` is a pair from build_retrieval_models that several stacks may share.
    """
    _validate_args(args)
    load_groq_env()
    groq = GroqLLMProvider(model=args.model, max_tokens=args.max_tokens, require_explicit_finish_reason=True)
    try:
        groq.validate_configuration()
        if not args.rag_index.is_file():
            raise RAGIndexError("RAG index is missing; build it with python -m app.rag.cli build --offline")
        rag_store = RAGStore(args.rag_index)
        metadata = rag_store.metadata()
        if metadata.get("embedding_model") != args.embedding_model:
            raise RAGIndexError("RAG index embedding model does not match --embedding-model")
        embedder, reranker = retrieval_models if retrieval_models is not None else build_retrieval_models(args)
        rag = build_health_rag_retriever(rag_store, embedder, use_reranker=args.rag_reranker, reranker=reranker)
        client = groq.sync_client()
        store = memory_store if memory_store is not None else MemoryStore(args.memory_db or args.data_dir / "memory.db")
        history = ConversationHistory(system_prompt="AI Companion text session")
        memory = ConversationMemoryRuntime(
            store=store, history=history, base_system_prompt=history.system_prompt,
            token_budget=args.memory_token_budget, idle_seconds=args.memory_idle_seconds,
            retriever=MemorySemanticRetriever(embedder),
            extractor=partial(extract_candidate_memories, client=client),
            on_status=lambda message: print(f"[Memory] {message}", file=sys.stderr, flush=True),
        )
        await asyncio.to_thread(memory.initialize)
        reminder_db = args.reminder_db or args.data_dir / "reminders.db"
        reminder_store = reminder_store if reminder_store is not None else ReminderStore(reminder_db)
        reminder_tools = ReminderTools(reminder_store)
        chat_check = ChatAdviceCheck(client) if args.chat_advice_check else None
        if callable(getattr(chat_check, "rewrite", None)):
            chat_check.rewrite_enabled = True
        # Device health (Apple 健康) joins the conversational health state only when a provider is given (VoCare).
        health_state = None
        if device_health is not None:
            from app.health.device import CompositeHealthStateProvider
            from app.health.provider import HealthTrendProvider
            from app.health.storage import HealthObservationStore
            health_state = CompositeHealthStateProvider(
                HealthTrendProvider(health_store if health_store is not None else HealthObservationStore(store.db_path)),
                device_health,
            )
        executor = build_agent_executor(
            llm=CompleteTextReplyProvider(groq), memory_store=store, rag_retriever=rag,
            health_state_provider=health_state,
            personalization_store=(personalization_store if personalization_store is not None else
                                   PersonalizationStore(args.personalization_db or args.data_dir / "personalization.db")),
            health_store=health_store,
            reminder_tools=reminder_tools, conversation_history=history,
            life_story_retriever=MemorySemanticRetriever(embedder),
            memory_token_budget=args.memory_token_budget,
            rag_query_rewriter=HealthQueryRewriter(client, model=args.model) if args.rag_rewrite else None,
            rag_answer_check=GroundingCheck(client) if args.rag_answer_check else None,
            rag_answer_rewrite=args.rag_answer_rewrite,
            chat_health_tips=args.chat_health_tips,
            chat_advice_check=chat_check,
            health_question_judge=HealthQuestionJudge(client) if args.everyday_fallback else None,
            health_question_proposer=(
                HealthQueryRewriter(client, model=args.model)
                if args.followup_proposal and not args.rag_rewrite else None
            ),
            loneliness_judge=LonelinessJudge(client) if args.loneliness_judge else None,
            context_signals=context_signals,
            memory_care=memory_care_enabled(),
        )
        recorder = DecisionTraceRecorder(trace_store if trace_store is not None else DecisionTraceStore(args.decision_trace_db or args.data_dir / "decision_traces.db"))
        session = AgentTextSession(
            executor=executor, history=history, memory=memory, trace_recorder=recorder,
            planner=make_unified_agent_planner(
                client=client, model=args.model,
                reminder_update_route_guard=reminder_tools.should_guard_update_route,
                reminder_confirmation_route_guard=reminder_tools.should_guard_cancel_answer,
                reminder_completion_guard=reminder_tools.can_complete_incomplete_request,
                conversation_history=history,
            ),
        )
        memory.resume_pending()
        return TextStack(session, groq, reminder_db)
    except BaseException:
        with contextlib.suppress(Exception):
            await groq.close()
        raise


def print_result(result: AgentExecutionResult) -> None:
    print(f"\nAssistant: {result.text}", flush=True)
    print(f"[{result.status} | route={result.route or 'safety'}]", flush=True)
    seen = set()
    for source in result.sources:
        chunk = source.chunk
        if chunk.source_id not in seen:
            seen.add(chunk.source_id)
            print(f"Source: {chunk.title} — {chunk.source_url}", flush=True)


async def read_line() -> str:
    """Wait for terminal input without a blocking executor thread on shutdown."""
    loop = asyncio.get_running_loop()
    future = loop.create_future()
    fd = sys.stdin.fileno()
    # Regular files are always readable but kqueue/epoll cannot register them.
    if stat.S_ISREG(os.fstat(fd).st_mode):
        line = sys.stdin.readline()
        if not line:
            raise EOFError
        return line.strip()
    pending = bytearray()

    def ready() -> None:
        if future.done():
            return
        try:
            # TextIOWrapper.readline() can both block on a partial pipe line
            # and prefetch later lines, hiding them from the next fd readiness
            # event. Read one byte per event so neither can happen. Decode only
            # after a full line, including UTF-8 characters split across writes.
            chunk = os.read(fd, 1)
            if chunk and chunk != b"\n":
                pending.extend(chunk)
                return
            if not chunk and not pending:
                raise EOFError
            future.set_result(pending.decode(sys.stdin.encoding or "utf-8", errors=sys.stdin.errors or "strict").strip())
        except Exception as exc:
            future.set_exception(exc)

    print("\nYou: ", end="", flush=True)
    try:
        loop.add_reader(fd, ready)
        return await future
    finally:
        loop.remove_reader(fd)


async def run(args: argparse.Namespace) -> int:
    stack = None
    exit_code = 0
    try:
        stack = await build_text_stack(args)
        session = stack.session
        print("Text Agent ready; no microphone, audio playback or OS notifications.", flush=True)
        print(f"Memory DB: {session.memory.store.db_path}\nReminder DB: {stack.reminder_db}", flush=True)
        print("Commands: /extract, /quit. Reminders are stored; scheduler is not started.", flush=True)
        if args.text is not None:
            await session.respond(args.text, deliver=print_result)
        else:
            while True:
                try:
                    text = await read_line()
                except EOFError:
                    break
                if text.lower() in {"/quit", "/exit"}:
                    break
                if text.lower() == "/extract":
                    try:
                        summary = await session.memory.extract_now()
                        print("No pending memories." if summary is None else f"Stored {summary.stored_count} memories.", flush=True)
                    except Exception as exc:
                        print(f"Extraction failed; pending turns retained: {exc}", file=sys.stderr)
                    continue
                if not text:
                    continue
                if text.startswith("/"):
                    print("Unknown command; use /extract or /quit.", flush=True)
                    continue
                try:
                    await session.respond(text, deliver=print_result)
                except Exception as exc:
                    print(f"Agent turn failed (no fallback to plain LLM): {exc}", file=sys.stderr)
                    exit_code = 1
    except Exception as exc:
        print(f"Text Agent failed: {exc}", file=sys.stderr)
        exit_code = 1
    finally:
        if stack is not None:
            try:
                await stack.session.memory.shutdown()
                if stack.session.memory.pending_count:
                    print(f"WARNING: {stack.session.memory.pending_count} turn(s) not saved; extraction failed.", file=sys.stderr)
                    exit_code = 1
            except Exception as exc:
                print(f"Memory shutdown failed: {exc}", file=sys.stderr)
                exit_code = 1
            finally:
                try:
                    await stack.groq.close()
                except Exception as exc:
                    print(f"LLM cleanup failed: {exc}", file=sys.stderr)
                    exit_code = 1
    return exit_code


def _validate_args(args: argparse.Namespace) -> None:
    if args.memory_token_budget < 1:
        raise ValueError("--memory-token-budget must be at least 1")
    if not math.isfinite(args.memory_idle_seconds) or args.memory_idle_seconds <= 0:
        raise ValueError("--memory-idle-seconds must be finite and positive")
    if args.max_tokens < 1:
        raise ValueError("--max-tokens must be at least 1")
    if args.text is not None and not args.text.strip():
        raise ValueError("--text cannot be blank")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text", help="one message; omit for interactive mode")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_TEXT_MAX_TOKENS)
    parser.add_argument("--data-dir", type=Path, default=DEFAULT_TEXT_DATA_DIR, help="isolated text-development databases")
    for name in ("memory", "reminder", "personalization", "decision-trace"):
        parser.add_argument(f"--{name}-db", type=Path, help="explicit override; may share existing data only if you choose")
    parser.add_argument("--memory-token-budget", type=int, default=DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET)
    parser.add_argument("--memory-idle-seconds", type=float, default=DEFAULT_MEMORY_IDLE_SECONDS)
    parser.add_argument("--rag-index", type=Path, default=active_index()[0])  # licensed default (app/rag/corpus.py)
    parser.add_argument("--embedding-model", default=DEFAULT_EMBEDDING_MODEL)
    parser.add_argument("--rag-device", choices=("mps", "cpu"), default=default_rag_device())
    parser.add_argument("--rag-reranker", action=argparse.BooleanOptionalAction, default=USE_HEALTH_RAG_RERANKER)
    parser.add_argument("--rag-rewrite", action=argparse.BooleanOptionalAction, default=USE_HEALTH_RAG_REWRITE)
    parser.add_argument("--rag-answer-check", action=argparse.BooleanOptionalAction, default=USE_RAG_ANSWER_CHECK)
    parser.add_argument("--rag-answer-rewrite", action=argparse.BooleanOptionalAction, default=USE_RAG_ANSWER_REWRITE)
    parser.add_argument("--chat-health-tips", action=argparse.BooleanOptionalAction, default=USE_CHAT_HEALTH_TIPS)
    parser.add_argument("--chat-advice-check", action=argparse.BooleanOptionalAction, default=USE_CHAT_ADVICE_CHECK)
    parser.add_argument("--everyday-fallback", action=argparse.BooleanOptionalAction, default=USE_EVERYDAY_QUESTION_FALLBACK)
    parser.add_argument("--followup-proposal", action=argparse.BooleanOptionalAction, default=USE_FOLLOWUP_PROPOSAL)
    parser.add_argument("--loneliness-judge", action=argparse.BooleanOptionalAction, default=USE_LONELINESS_JUDGE)
    return parser


def main() -> int:
    args = build_parser().parse_args()
    try:
        return asyncio.run(run(args))
    except KeyboardInterrupt:
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
