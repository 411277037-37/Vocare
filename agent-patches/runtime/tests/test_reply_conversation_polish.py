"""Replay observed conversational defects through checking and final delivery text."""

import asyncio
from dataclasses import replace

import pytest

from app.agent.executor import AgentExecutor
from app.agent.test_executor import FakeMemoryStore, FakeRetriever, _plan, _result
from app.reminiscence.context import PhotoContext
from app.rag.grounding import (
    ChatAdviceCheck, ReplyCheckError, excess_chat_questions, leading_chat_choices,
    photo_memory_questions,
)
from tests.test_chat_advice_check import SequenceLLM
from tests.test_reply_check_contracts import Client, sdk_response


@pytest.mark.parametrize("answer,expected", [
    ("麵是什麼口味？你用了什麼食材？", ["你用了什麼食材？"]),
    ("牠是什麼樣子呢？？牠停在哪裡？", ["牠停在哪裡？"]),
    ("你想聊卡片的圖案，還是收到時的經過？", []),
    ("孫子寫了「今天好嗎？生日開心嗎？」。想說說這張卡片嗎？", []),
    ('他問了“今天好嗎？”和"要吃什麼？"。你想聊什麼？還有別的事嗎？', ["還有別的事嗎？"]),
    ("喜歡這張卡片。", []),
])
def test_question_budget_distinguishes_direct_questions_from_quotes_and_options(answer, expected):
    assert excess_chat_questions(answer) == expected


def test_question_budget_keeps_the_remaining_question_when_the_checker_flags_the_first():
    first, second = "收到卡片讓你開心嗎？", "卡片是什麼樣子？"
    client = Client(sdk_response('{"remove": ["' + first + '"]}'))
    check = ChatAdviceCheck(client)
    assert check("收到卡片很開心。", "", first + second) == [first]


def test_direct_question_budget_still_applies_if_the_model_misses_multiple_questions():
    check = ChatAdviceCheck(Client(sdk_response('{"remove": []}')))
    assert check("我剛煮好一碗麵。", "", "麵是什麼口味？你用了什麼食材？") == ["你用了什麼食材？"]


def test_question_budget_never_turns_an_unavailable_content_check_into_a_pass():
    check = ChatAdviceCheck(Client(sdk_response('{"remove": []}', "length")))
    with pytest.raises(ReplyCheckError):
        check("我剛煮好一碗麵。", "", "麵是什麼口味？你用了什麼食材？")


@pytest.mark.parametrize("answer,flagged", [
    ("牠的羽毛看起來光滑，還是靜靜地觀察周圍？", True),
    ("那隻鳥是灰色，還是白色？", True),
    ("你想先聊小鳥的外觀，還是牠停留的經過？", False),
    ("你比較喜歡紅色還是藍色？", False),
    ("想先聊圖案，還是收到卡片的經過？", False),
    ("孫子問了「紅色還是藍色？」。你想聊什麼？", False),
])
def test_factual_choices_are_opened_up_without_removing_personal_choices(answer, flagged):
    assert bool(leading_chat_choices(answer)) is flagged
    check = ChatAdviceCheck(Client(sdk_response('{"remove": []}')))
    assert bool(check("想跟你分享。", "", answer)) is flagged


def test_partial_choice_deletion_cannot_turn_an_unconfirmed_detail_into_a_statement():
    question = "牠的羽毛看起來光滑，還是靜靜地觀察周圍？"
    draft = "灰色的小鳥停在欄杆上。" + question
    partial = '{"remove": ["，還是靜靜地觀察周圍？"]}'
    # The rewrite repeats the question; the whole question is then deleted, never cut down to 「牠的羽毛看起來光滑」.
    check = ChatAdviceCheck(Client(sdk_response(partial), sdk_response(partial), sdk_response('{"remove": []}')))
    executor = AgentExecutor(llm=SequenceLLM(draft, draft), chat_advice_check=check)
    result = asyncio.run(executor.execute("牠是灰色的小鳥，停在欄杆上。", _plan("chat")))
    assert result.status == "completed" and result.chat_check_rewritten
    assert result.text == "灰色的小鳥停在欄杆上。"
    assert "光滑" not in result.spoken_text


@pytest.mark.parametrize("photo,question,draft,fragment,corrected", [
    # One question each: since 2026-11-14 a second question is dropped by the program before the check.
    (False, "我今天在陽台看到一隻小鳥，覺得很開心，想跟你分享。",
     "聽起來真是個可愛的小驚喜！看到牠讓你有什麼樣的感覺？",
     "看到牠讓你有什麼樣的感覺？", "看到小鳥讓你很開心。牠是什麼樣子？"),
    (True, "這是孫子做給我的卡片，我很喜歡。",
     "你說這張卡片很喜歡，想聊聊背後的故事嗎？",
     "你說這張卡片很喜歡", "你很喜歡孫子做的卡片。想說說這張卡片的故事嗎？"),
    (False, "牠是灰色的小鳥，停在欄杆上。",
     "灰色的小鳥停在欄杆上。牠的羽毛看起來光滑，還是靜靜地觀察周圍？",
     "牠的羽毛看起來光滑，還是靜靜地觀察周圍？", "灰色的小鳥停在欄杆上。你還注意到什麼？"),
])
@pytest.mark.parametrize("rewrite_still_bad", [False, True])
def test_flagged_conversation_defects_are_rewritten_or_removed(photo, question, draft, fragment, corrected,
                                                               rewrite_still_bad):
    llm = SequenceLLM(draft, draft if rewrite_still_bad else corrected)
    seen = []

    def check(text, background, answer):
        seen.append((text, background, answer))
        return [fragment] if fragment in answer else []

    executor = AgentExecutor(llm=llm, chat_advice_check=check)
    context = PhotoContext(photo_id="synthetic-card", title="孫子做的卡片") if photo else None
    result = asyncio.run(executor.execute(question, _plan("chat"), photo_context=context))
    assert result.status == "completed" and result.chat_check_rewritten
    assert fragment not in result.text and fragment not in result.spoken_text
    assert result.user_text == question and len(llm.calls) == 2
    assert len(seen) == (3 if rewrite_still_bad else 2)
    assert all(text == question for text, _, _ in seen)
    assert question in llm.calls[1][-1]["content"]
    if not rewrite_still_bad:
        assert result.text == corrected
    if photo:
        assert all('"context_type": "photo_chat"' in background for _, background, _ in seen)


@pytest.mark.parametrize("rewrite", [False, True])
def test_uncited_answer_can_identify_the_third_source_after_grounding_and_rewrite(rewrite):
    facts = ["走道要淨空。", "照明要充足。", "浴室放防滑墊。"]
    template = _result()
    sources = [replace(template, chunk=replace(template.chunk, source_id=f"s{i}", chunk_id=f"s{i}:0", content=fact))
               for i, fact in enumerate(facts, 1)]
    unsupported = "保證不會跌倒。"
    llm = SequenceLLM(facts[2] + (unsupported if rewrite else ""), facts[2])
    checked = []

    def check(question, passages, answer):
        checked.append((passages, answer))
        return [unsupported] if unsupported in answer else []

    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever(sources),
                             rag_answer_check=check, rag_answer_rewrite=rewrite)
    result = asyncio.run(executor.execute("浴室要怎麼預防跌倒？", _plan("health_education", rag=True)))
    assert result.status == "completed" and result.text.startswith(facts[2])
    assert "參考來源：[1][2][3]" in result.text and "[" not in result.spoken_text
    assert result.sources == tuple(sources) and unsupported not in result.text
    assert all("[資料 3]" in passages and facts[2] in passages for passages, _ in checked)
    assert len(checked) == (2 if rewrite else 1)


def test_explicit_third_source_citation_is_preserved_without_adding_other_sources():
    from app.rag.context import ensure_visual_citations

    answer = "這段敘述有明確引用[3]。"
    assert ensure_visual_citations(answer, source_count=3) == answer


BIRD_PHOTO = PhotoContext(photo_id="p1", title="陽台的小鳥", place="家裡陽台",
                          visual_description="陽台欄杆上停著一隻小鳥，旁邊有幾盆植物。")


@pytest.mark.parametrize("answer,flagged", [
    ("牠停了好一陣子才飛走。你還記得那時候天氣怎麼樣嗎？", ["你還記得那時候天氣怎麼樣嗎？"]),
    ("你記得那天是誰拍的嗎？", ["你記得那天是誰拍的嗎？"]),
    ("記不記得那是哪一年？", ["記不記得那是哪一年？"]),
    ("想聊聊那天的事嗎？", []),
    ("你說你還記得那天的陽光。想多說一點嗎？", []),
])
def test_photo_chat_invites_a_story_instead_of_testing_recall(answer, flagged):
    background = BIRD_PHOTO.check_context("牠停了好一陣子才飛走。")
    assert photo_memory_questions(background, answer) == flagged
    assert photo_memory_questions("", answer) == []  # ordinary chat is not a photo turn
    check = ChatAdviceCheck(Client(sdk_response('{"remove": []}')))
    assert check("牠停了好一陣子才飛走。", background, answer) == flagged


def test_a_recall_question_that_survives_the_rewrite_is_deleted_before_delivery():
    # Live on 2026-11-10 a photo reply ending "你還記得那時候天氣怎麼樣嗎？" was delivered after its rewrite. That one is
    # now reworded by the program (next test); one without a question word still goes through the rewrite.
    draft = "聽起來牠停留了好一陣子。你還記得那時候的天氣嗎？"
    rewritten = "牠停了好一陣子才飛走。你還記得那時候的天氣嗎？"
    check = ChatAdviceCheck(Client(*(sdk_response('{"remove": []}') for _ in range(3))))
    executor = AgentExecutor(llm=SequenceLLM(draft, rewritten), chat_advice_check=check)
    result = asyncio.run(executor.execute("牠停了好一陣子才飛走。", _plan("chat"), photo_context=BIRD_PHOTO))
    assert result.status == "completed" and result.chat_check_rewritten
    assert result.text == "牠停了好一陣子才飛走。" and "還記得" not in result.spoken_text


def test_a_recall_question_with_a_question_word_is_reworded_without_a_rewrite():
    draft = "聽起來牠停留了好一陣子。你還記得那時候天氣怎麼樣嗎？"
    check = ChatAdviceCheck(Client(sdk_response('{"remove": []}')))
    llm = SequenceLLM(draft)
    executor = AgentExecutor(llm=llm, chat_advice_check=check)
    result = asyncio.run(executor.execute("牠停了好一陣子才飛走。", _plan("chat"), photo_context=BIRD_PHOTO))
    assert result.status == "completed" and not result.chat_check_rewritten and len(llm.calls) == 1
    assert result.text == "聽起來牠停留了好一陣子。那時候天氣怎麼樣？"


def test_a_second_question_is_dropped_without_a_rewrite():
    draft = "包水餃的時光一定很溫馨吧。你們通常都用什麼餡料？有沒有什麼特別的包法或小祕訣？"
    llm = SequenceLLM(draft)
    executor = AgentExecutor(llm=llm, chat_advice_check=lambda question, passages, answer: [])
    result = asyncio.run(executor.execute("以前過年全家都會一起包水餃。", _plan("chat")))
    assert result.text == "包水餃的時光一定很溫馨吧。你們通常都用什麼餡料？" and len(llm.calls) == 1
