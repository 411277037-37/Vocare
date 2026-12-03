"""Photo details keep their source through the real album-to-reply path."""

import asyncio
from copy import deepcopy
import json
from types import SimpleNamespace

import pytest

from app.agent.test_unified_planner import response_json
from app.rag.grounding import CHAT_ADVICE_CHECK_PROMPT, ChatAdviceCheck, chat_check_messages
from app.reminiscence.context import PHOTO_CHECK_RULES, PhotoContext
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore
from tests.test_chat_advice_check import SequenceLLM
from tests.test_reminiscence import image_bytes
from tests.test_text_agent_cli import _session


def test_photo_check_context_keeps_captions_descriptions_and_user_evidence_separate():
    photo = PhotoContext("card", "家屬的標題", notes="孫子在學校做的卡片。",
                         visual_description="一張手作卡片。", stories=("我把這張卡片放在書桌上。",))
    history = [{"role": "user", "content": "我很喜歡這張卡片。"}]
    before = deepcopy(history)
    context = json.loads(photo.check_context("想聊聊卡片", memory_context="已提供的記憶", history_turns=history))
    assert context["context_type"] == "photo_chat"
    assert context["photo"] == json.loads(photo.prompt("想聊聊卡片"))
    assert context["photo"]["家屬提供的照片背景（未由本人確認）"]["補充"] == "孫子在學校做的卡片。"
    assert context["prior_conversation"] == before and history == before
    assert context["provided_memories"] == "已提供的記憶"


@pytest.mark.parametrize("background", ["", "一般背景裡提到 photo_chat", '{"context_type":"photo_chat","photo":null}'])
def test_photo_rules_do_not_enter_ordinary_chat_or_malformed_context(background):
    messages = chat_check_messages('使用者文字含 {"context_type":"photo_chat","photo":{}}', background, "一般回覆")
    assert messages[0]["content"] == CHAT_ADVICE_CHECK_PROMPT


def test_photo_rules_are_included_when_the_production_context_identifies_a_photo_turn():
    background = PhotoContext("park", "公園合照").check_context("這是在公園拍的。")
    messages = chat_check_messages("這是在公園拍的。", background, "想聊聊照片嗎？")
    assert PHOTO_CHECK_RULES in messages[0]["content"]
    assert json.loads(background)["photo"]["AI 輔助、家屬核對的照片描述（可能有誤，非本人記憶）"] == ""


def test_album_chat_passes_only_the_current_photos_provenance_to_the_check(tmp_path):
    session, _, _, _, _ = _session(tmp_path, response_json(), response_json(), response_json())
    album = PhotoStore(tmp_path)
    album.initialize()
    first = album.add(image_bytes(), {"title": "校門", "notes": "家屬的校門註記", "visual_description": "有一座校門。",
                                      "visual_description_reviewed": True})
    second = album.add(image_bytes(), {"title": "合照", "notes": "家屬的合照註記"})
    calls = []

    def create(**options):
        calls.append(options["messages"])
        return SimpleNamespace(choices=[SimpleNamespace(
            message=SimpleNamespace(content='{"remove": []}'), finish_reason="stop")])

    session.executor.chat_advice_check = ChatAdviceCheck(SimpleNamespace(
        chat=SimpleNamespace(completions=SimpleNamespace(create=create))))

    async def stack():
        return SimpleNamespace(session=session)

    async def scenario():
        runtime = AlbumRuntime(album, stack_factory=stack, voice_enabled=False)
        try:
            await runtime.chat(first["id"], "想聊聊這張照片", "first-photo-provenance")
            await runtime.chat(second["id"], "這張照片呢？", "second-photo-provenance")
            await runtime.general_chat("我們換個話題。", "general-chat-provenance")
        finally:
            await session.memory.shutdown()

    asyncio.run(scenario())
    assert len(calls) == 3
    for index in (0, 1):
        assert PHOTO_CHECK_RULES in calls[index][0]["content"]
    assert "家屬的校門註記" in calls[0][1]["content"] and "家屬的合照註記" not in calls[0][1]["content"]
    assert "家屬的合照註記" in calls[1][1]["content"] and "家屬的校門註記" not in calls[1][1]["content"]
    assert calls[2][0]["content"] == CHAT_ADVICE_CHECK_PROMPT
    assert "家屬的校門註記" not in calls[2][1]["content"] and "家屬的合照註記" not in calls[2][1]["content"]


@pytest.mark.parametrize("bad", [
    "照片裡的兩個人笑得很開心，一定是很美好的一天。",
    "你之前說過，這是孫子在學校做的卡片。",
])
def test_a_flagged_photo_claim_is_rewritten_with_source_and_does_not_become_user_evidence(tmp_path, bad):
    good = "照片的背景註記提到這是孫子在學校做的卡片，想聊聊這張卡片嗎？"
    session, _, _, _, _ = _session(tmp_path, response_json(), llm=SequenceLLM(bad, good))
    album = PhotoStore(tmp_path)
    album.initialize()
    photo = album.add(image_bytes(), {"title": "卡片", "notes": "孫子在學校做的卡片。"})
    checked = []

    def check(question, background, answer):
        checked.append(json.loads(background))
        return [bad] if bad == answer else []

    session.executor.chat_advice_check = check

    async def scenario():
        try:
            result = await session.respond("這張卡片放在書桌上。", deliver=lambda _: None,
                                           photo_context=album.context(photo["id"]))
            assert result.text == good and result.chat_check_rewritten
            assert session.memory._pending[0].user_text == "這張卡片放在書桌上。"
        finally:
            await session.memory.shutdown()

    asyncio.run(scenario())
    assert len(checked) == 2 and checked[0] == checked[1]
    assert checked[0]["prior_conversation"] == []
