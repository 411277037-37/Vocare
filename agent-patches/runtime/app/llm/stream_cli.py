"""Stream an AI Companion answer from the existing Groq LLM."""

from __future__ import annotations

import argparse
import asyncio
import sys
from pathlib import Path

from app.conversation.streaming import StreamingConversation
from app.memory.context import (
    DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
    build_memory_system_prompt,
)
from app.memory.extractor import MemoryExtractionError
from app.memory.runtime import PendingConversationTurn, format_pending_conversation
from app.memory.service import extract_pending_memories
from app.memory.storage import DEFAULT_MEMORY_DB, MemoryStore

from .env import load_groq_env
from .groq_provider import (
    DEFAULT_MAX_TOKENS,
    DEFAULT_MODEL,
    DEFAULT_SYSTEM_PROMPT,
    DEFAULT_TEMPERATURE,
    GroqLLMProvider,
)
from .provider import ConversationHistory, LLMError


def _print_metrics(reply) -> None:
    print("\n\nMetrics")
    print("--------------------------")
    if reply.time_to_first_token_ms is not None:
        print(f"First visible token: {reply.time_to_first_token_ms:.1f} ms")
    print(f"Generation time:    {reply.processing_ms:.1f} ms")
    if reply.generation_tps is not None:
        print(f"Generation speed:   {reply.generation_tps:.1f} tokens/s")
    if reply.prompt_tokens is not None:
        print(f"Prompt tokens:      {reply.prompt_tokens}")
    if reply.completion_tokens is not None:
        print(f"Completion tokens:  {reply.completion_tokens}")


async def _ask(conversation: StreamingConversation, text: str):
    print("Assistant: ", end="", flush=True)
    reply = await conversation.respond(
        text,
        on_chunk=lambda chunk: print(chunk.text, end="", flush=True),
    )
    _print_metrics(reply)
    return reply


async def run(args: argparse.Namespace) -> int:
    load_groq_env()
    if args.memory_token_budget < 1:
        print("Memory error: --memory-token-budget must be at least 1", file=sys.stderr)
        return 1
    provider = GroqLLMProvider(
        model=args.model,
        temperature=args.temperature,
        max_tokens=args.max_tokens,
        require_explicit_finish_reason=True,
    )
    store = MemoryStore(args.memory_db)
    expired_at_startup = store.initialize()
    base_system_prompt = args.system_prompt
    recalled_memories = store.retrieve_active()
    history = ConversationHistory(
        system_prompt=build_memory_system_prompt(
            base_system_prompt,
            recalled_memories,
            token_budget=args.memory_token_budget,
        )
    )
    conversation = StreamingConversation(
        llm=provider,
        history=history,
    )
    pending_memory_turns: list[PendingConversationTurn] = []
    try:
        provider.validate_configuration()
        print(f"Model: {provider.model}")
        print("Runtime: Groq API (streaming)\n")
        print(
            f"Memory: {len(recalled_memories)} recalled "
            f"({store.count()} stored; financial excluded by default)"
        )
        if expired_at_startup:
            print(f"Memory expiration: {expired_at_startup} item(s) expired at startup.")

        if args.text:
            await _ask(conversation, args.text)
            return 0

        print("Ready. Enter a message; use /extract to save pending memories or /quit to stop.")
        while True:
            text = (await asyncio.to_thread(input, "\nYou: ")).strip()
            if text.lower() in {"/quit", "/exit"}:
                return 0
            if text.lower() == "/extract":
                if not pending_memory_turns:
                    print("No pending conversation to extract.")
                    continue
                snapshot = pending_memory_turns[:]
                pending_memory_turns.clear()
                try:
                    summary = await asyncio.to_thread(
                        extract_pending_memories,
                        [format_pending_conversation(snapshot)],
                        store=store,
                    )
                except MemoryExtractionError as exc:
                    pending_memory_turns[:0] = snapshot
                    print(f"Memory extraction failed: {exc}", file=sys.stderr)
                    continue
                recalled_memories = store.retrieve_active()
                history.system_prompt = build_memory_system_prompt(
                    base_system_prompt,
                    recalled_memories,
                    token_budget=args.memory_token_budget,
                )
                print(
                    "Memory extraction completed: "
                    f"{summary.candidate_count} candidate(s), "
                    f"{summary.stored_count} stored, "
                    f"{summary.rejected_count} rejected "
                    f"(new {summary.new_count}, update {summary.update_count}, "
                    f"conflict {summary.conflict_count}, "
                    f"health observations {summary.health_observation_count}, "
                    f"expired {summary.expired_count})."
                )
                continue
            if text:
                recalled_memories = await asyncio.to_thread(store.retrieve_active)
                history.system_prompt = build_memory_system_prompt(
                    base_system_prompt, recalled_memories, token_budget=args.memory_token_budget,
                )
                reply = await _ask(conversation, text)
                pending_memory_turns.append(
                    PendingConversationTurn(text, reply.text)
                )
    except (LLMError, RuntimeError, ValueError) as exc:
        print(f"\nLLM error: {exc}", file=sys.stderr)
        return 1
    finally:
        await provider.close()


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--text", help="one message; omit for an interactive session")
    parser.add_argument("--model", default=DEFAULT_MODEL)
    parser.add_argument("--max-tokens", type=int, default=DEFAULT_MAX_TOKENS)
    parser.add_argument("--temperature", type=float, default=DEFAULT_TEMPERATURE)
    parser.add_argument("--system-prompt", default=DEFAULT_SYSTEM_PROMPT)
    parser.add_argument("--memory-db", type=Path, default=DEFAULT_MEMORY_DB)
    parser.add_argument(
        "--memory-token-budget",
        type=int,
        default=DEFAULT_MEMORY_CONTEXT_TOKEN_BUDGET,
    )
    return parser


def main() -> int:
    try:
        return asyncio.run(run(build_parser().parse_args()))
    except (KeyboardInterrupt, EOFError):
        print("\nStopped.")
        return 130


if __name__ == "__main__":
    raise SystemExit(main())
