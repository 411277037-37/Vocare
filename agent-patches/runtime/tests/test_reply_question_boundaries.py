"""Regression cases for quotation and occurrence boundaries in question edits."""

import pytest

from app.rag.grounding import memory_test_questions, soften_memory_question, tidy_chat_questions


@pytest.mark.parametrize("answer", [
    '你說「還記得哪一天嗎？」是歌詞，今天想聊什麼？',
    '你喜歡“你還記得誰嗎？”這句台詞嗎？',
    '你喜歡 "記不記得哪一天?" 這句話嗎？',
    '還記得你說「哪一種都喜歡」嗎？',
])
def test_quotes_are_never_softened_as_direct_memory_questions(answer):
    assert tidy_chat_questions(answer) == answer
    if not answer.startswith("還記得"):
        assert memory_test_questions("", answer) == []


@pytest.mark.parametrize("answer,expected", [
    ("爸爸做木工啊！他最常做什麼？他最常做什麼？", "爸爸做木工啊！他最常做什麼？"),
    ("在哪裡工作？在哪裡工作？在哪裡工作？", "在哪裡工作？"),
    ("那時做什麼？現在喜歡什麼？那時做什麼？", "那時做什麼？"),
    ("那味道還記得嗎？最喜歡哪道？最喜歡哪道？", "最喜歡哪道？"),
])
def test_one_occurrence_is_kept_even_when_question_text_repeats(answer, expected):
    assert tidy_chat_questions(answer) == expected


@pytest.mark.parametrize("question", [
    "我想問你記得那時候在哪裡工作嗎？",
    "你說你還記得她最喜歡什麼嗎？",
    "你還記得怎麼改善睡眠嗎？",
    "你記得為什麼要運動嗎？",
    "你還記得這是哪一年的事嗎？",
    "你還記得牠是什麼品種嗎？",
])
def test_ambiguous_clauses_advice_and_identification_stay_for_the_semantic_check(question):
    assert soften_memory_question(question) is None
    assert tidy_chat_questions(question) == question


def test_a_quoted_question_word_does_not_license_a_cut():
    assert soften_memory_question('還記得你說「哪一種都喜歡」嗎？') is None


def test_a_safe_memory_question_is_still_softened():
    assert tidy_chat_questions("你還記得媽媽以前最喜歡做什麼菜嗎？") == "媽媽以前最喜歡做什麼菜？"


def test_duplicate_removal_uses_direct_question_offsets_not_an_identical_quote():
    answer = '他說「什麼菜？」。\n什麼菜？\n什麼菜？'
    assert tidy_chat_questions(answer) == '他說「什麼菜？」。\n什麼菜？'
