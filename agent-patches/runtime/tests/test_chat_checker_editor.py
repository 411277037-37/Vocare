"""The optional checker-model editor reuses the client and remains bounded, validated and traceable."""

import asyncio

import pytest

from app.agent.executor import AgentExecutor
from app.agent.test_executor import _plan
from app.rag.grounding import ChatAdviceCheck, ReplyCheckError
from tests.test_chat_advice_check import SequenceLLM
from tests.test_reply_check_contracts import Client, sdk_response


@pytest.fixture(autouse=True)
def _repair_flow_kept_off_by_default(monkeypatch):
    """These tests cover the second repair order, which production keeps off (USE_CHAT_REPAIR_V2, 2026-11-16)."""
    monkeypatch.setattr("app.agent.executor.USE_CHAT_REPAIR_V2", True)


def test_checker_editor_uses_one_request_and_preserves_the_final_validation_and_model():
    safe = "以前姐姐常煮湯給你喝。想說說那段日子嗎？"
    edit = '{"body": "以前姐姐常煮湯給你喝", "question": "想說說那段日子嗎"}'  # punctuation is completed by the program
    client = Client(sdk_response('{"remove": ["有營養"]}'), sdk_response(edit), sdk_response('{"remove": []}'))
    check = ChatAdviceCheck(client)
    check.rewrite_enabled = True
    llm = SequenceLLM("以前姐姐常煮湯，那鍋湯很有營養。想說說嗎？")
    result = asyncio.run(AgentExecutor(llm=llm, chat_advice_check=check).execute("以前姐姐常煮湯給我喝。", _plan("chat")))
    assert result.text == result.spoken_text == safe and result.chat_check_rewritten
    assert result.model == result.chat_check_rewrite_model == check.model
    assert len(llm.calls) == 1


@pytest.mark.parametrize("content,finish", [
    (None, "stop"), ("", "stop"), ('{"body": "未完成', "length"), ('{"reply":"不應直接送出"}', "stop"),
    ("直接寫的回覆，沒有欄位。", "stop"), ('{"body": "", "question": ""}', "stop"),
    ('{"body": 3, "question": "好嗎？"}', "stop"), ('{"body": "<think>內部</think>正文在這裡", "question": ""}', "stop"),
])
def test_editor_rejects_incomplete_empty_unstructured_or_thinking_output(content, finish):
    check = ChatAdviceCheck(Client(sdk_response(content, finish)))
    with pytest.raises(ReplyCheckError):
        check.rewrite("原話", "", "原稿", ["原稿"])


def test_editor_is_opt_in_for_library_callers_and_skips_photo_context():
    check = ChatAdviceCheck(Client())
    assert not check.can_rewrite("")
    check.rewrite_enabled = True
    assert check.can_rewrite("")
    assert not check.can_rewrite('{"context_type":"photo_chat","photo":{}}')


def test_the_two_fields_are_joined_and_an_empty_question_is_allowed():
    from app.rag.grounding import compose_chat_edit

    assert compose_chat_edit('{"body": "好，那你先好好休息。", "question": ""}') == "好，那你先好好休息。"
    assert compose_chat_edit('{"body": "", "question": "最近睡得好嗎？"}') == "最近睡得好嗎？"
    assert compose_chat_edit('{"body": "牛肉麵聽起來很香啊！", "question": "今天這碗吃起來怎麼樣"}') == (
        "牛肉麵聽起來很香啊！今天這碗吃起來怎麼樣？")
