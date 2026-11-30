"""An incomplete memory response must not acknowledge pending conversation evidence."""

import asyncio
from datetime import datetime, timedelta, timezone
from functools import partial
import json
from types import SimpleNamespace

import pytest

from app.llm.provider import ConversationHistory
from app.memory.extractor import MemoryExtractionError, extract_candidate_memories
from app.memory.runtime import ConversationMemoryRuntime
from app.memory.storage import MemoryStore
from tests.test_memory import _candidate


TEXT = "我每天早上會在公園散步。"
CONTENT = "使用者每天早上會在公園散步"
NOW = datetime(2026, 11, 8, 10, tzinfo=timezone(timedelta(hours=8)))


def candidate():
    return _candidate(content=CONTENT, personalization=2, future_relevance=2, persistence=2)


def response(memories, finish="stop", **message_fields):
    choice = SimpleNamespace(message=SimpleNamespace(
        content=json.dumps({"candidate_memories": memories}, ensure_ascii=False), **message_fields))
    if finish != "missing":
        choice.finish_reason = finish
    return SimpleNamespace(choices=[choice])


class Client:
    def __init__(self, *responses):
        self.responses = iter(responses)
        self.calls = []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **options):
        self.calls.append(options)
        return next(self.responses)


@pytest.mark.parametrize("has_candidate", [False, True])
@pytest.mark.parametrize("finish", ["length", "content_filter", "tool_calls", None, "missing"])
def test_even_valid_memory_json_is_rejected_if_the_response_did_not_complete(has_candidate, finish):
    client = Client(response([candidate()] if has_candidate else [], finish))
    with pytest.raises(MemoryExtractionError):
        extract_candidate_memories(TEXT, client=client, now=NOW)
    assert len(client.calls) == 1


@pytest.mark.parametrize("fields", [{"tool_calls": [{"id": "unexpected-tool"}]}, {"refusal": "synthetic refusal"}])
def test_memory_json_with_a_refusal_or_tool_call_is_not_accepted(fields):
    with pytest.raises(MemoryExtractionError):
        extract_candidate_memories(TEXT, client=Client(response([], **fields)), now=NOW)


def test_multiple_memory_choices_are_not_silently_reduced_to_the_first():
    multiple = response([])
    multiple.choices.append(response([candidate()]).choices[0])
    with pytest.raises(MemoryExtractionError):
        extract_candidate_memories(TEXT, client=Client(multiple), now=NOW)


@pytest.mark.parametrize("has_candidate", [False, True])
def test_a_normal_memory_response_still_accepts_empty_or_populated_results(has_candidate):
    memories = [candidate()] if has_candidate else []
    assert extract_candidate_memories(TEXT, client=Client(response(memories)), now=NOW) == memories


@pytest.mark.parametrize("has_partial_candidate", [False, True])
def test_incomplete_extraction_preserves_the_pending_turn_until_a_completed_retry(tmp_path, has_partial_candidate):
    client = Client(response([candidate()] if has_partial_candidate else [], "length"), response([candidate()]))
    store = MemoryStore(tmp_path / "memory.db")
    history = ConversationHistory(system_prompt="base")
    runtime = ConversationMemoryRuntime(
        store=store, history=history, base_system_prompt="base", idle_seconds=600,
        extractor=partial(extract_candidate_memories, client=client),
    )
    runtime.initialize()

    async def scenario():
        try:
            await runtime.add_turn(TEXT, "想多說說散步的經過嗎？", turn_id="incomplete-memory-turn")
            with pytest.raises(MemoryExtractionError):
                await runtime.extract_now()
            assert runtime.pending_count == 1 and not store.all_memories()
            [pending] = store.pending_turns()
            assert pending["turn_id"] == "incomplete-memory-turn" and pending["user_text"] == TEXT
            summary = await runtime.extract_now()
            assert summary.stored_count == 1
            assert runtime.pending_count == 0 and not store.pending_turns()
            assert [row["content"] for row in store.all_memories()] == [CONTENT]
            assert CONTENT in history.system_prompt and len(client.calls) == 2
        finally:
            await runtime.shutdown()

    asyncio.run(scenario())
