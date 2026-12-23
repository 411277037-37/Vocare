"""N-4 (2026-12-23): a health cause that only the system's question named is not saved as the person's words."""
from __future__ import annotations

import json
from types import SimpleNamespace

import pytest

from app.memory.extractor import extract_candidate_memories, without_borrowed_medicine
from app.memory.transcript import format_conversation
from tests.test_memory_semantic import _candidate


class _Client:
    def __init__(self, memories):
        reply = SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(
            content=json.dumps({"candidate_memories": memories}, ensure_ascii=False), tool_calls=None, refusal=None))])
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=lambda **_: reply))


def _extract(said: str, asked: str, content: str) -> str:
    candidate = {**_candidate(content), "evidence_quote": said, "source_turn_index": 1, "event_time": None}
    candidate.update(relation="new", target_memory_id=None)
    [memory] = extract_candidate_memories(format_conversation([(said, asked)]), client=_Client([candidate]), source_turn_count=1)
    return memory["content"]


def test_a_cause_named_only_by_the_question_is_removed():
    assert _extract("好多了", "你吃了降血壓藥以後有沒有好一點？", "使用者感覺服用降血壓藥後好多了") == "使用者感覺好多了"


@pytest.mark.parametrize("said", ["吃了藥有好多了", "對，好多了", "有，比較好", "是啊，舒服多了"])
def test_the_persons_own_words_or_confirmation_keep_it(said):
    content = "使用者服用降血壓藥後好多了"
    assert _extract(said, "你吃了降血壓藥以後有沒有好一點？", content) == content


@pytest.mark.parametrize("content", ["使用者每天早餐後散步", "使用者早上吃降血壓藥", "使用者週日要帶孫子去公園"])
def test_other_memories_are_left_alone(content):
    assert without_borrowed_medicine(content, "好啊") == content


def test_a_memory_that_would_be_empty_is_left_as_it_was():
    assert without_borrowed_medicine("使用者服用降血壓藥後", "好多了") == "使用者服用降血壓藥後"
