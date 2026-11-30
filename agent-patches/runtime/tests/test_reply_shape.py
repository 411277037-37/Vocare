"""Reply shape (2026-11-13): one spoken paragraph, follow-ups without a topic asked again in full, chat style rules."""

import asyncio

import pytest

from app.agent.decision import names_health_topic
from app.agent.executor import RAG_NO_EVIDENCE_REPLY, AgentExecutor, followup_clarification
from app.agent.prompts import CHAT_STYLE_INSTRUCTION
from app.agent.test_executor import FakeLLM, FakeMemoryStore, _plan, _result
from app.llm.provider import ConversationHistory
from app.rag.context import as_one_paragraph, build_spoken_text


class Retriever:
    def __init__(self, results=()):
        self.results = list(results)
        self.calls = []

    def search(self, question, **kwargs):
        self.calls.append(question)
        return list(self.results), 20.0


def history(*user_turns):
    turns = []
    for text in user_turns:
        turns += [{"role": "user", "content": text}, {"role": "assistant", "content": "好的。"}]
    return ConversationHistory(system_prompt="t", turns=turns)


def run(executor, text, plan):
    return asyncio.run(executor.execute(text, plan))


def test_a_numbered_list_becomes_ordered_sentences_and_a_citation_line_stays_the_source_line():
    text = "預防跌倒有兩個重點：  \n1. 充足營養與規律運動[1]。  \n2. 定期追蹤血壓[2]\n\n[1] [2]"
    assert as_one_paragraph(text) == (
        "預防跌倒有兩個重點：第一，充足營養與規律運動[1]。第二，定期追蹤血壓[2]\n\n參考來源：[1][2]")


def test_lines_without_numbers_are_joined_and_bold_marks_dropped():
    text = "睡前可以聽音樂[1]。\n- **不要喝太多水**\n- 佈置安靜的睡眠環境[2]。\n\n參考來源：[1][2]"
    assert as_one_paragraph(text) == "睡前可以聽音樂[1]。不要喝太多水。佈置安靜的睡眠環境[2]。\n\n參考來源：[1][2]"


@pytest.mark.parametrize("text", [
    "每天 1.5 杯乳品[1]。", "好的，已經幫你設定。", "睡前不要喝太多水[1]。\n\n參考來源：[1][2]", "",
])
def test_a_reply_already_in_one_paragraph_is_unchanged(text):
    assert as_one_paragraph(text) == text


def test_a_short_first_line_is_a_heading_but_short_list_items_are_sentences():
    assert as_one_paragraph("骨質疏鬆\n預防最重要的是補充鈣質[1]。") == "骨質疏鬆：預防最重要的是補充鈣質[1]。"
    assert as_one_paragraph("要注意兩件事：\n- 多喝水\n- 多走動") == "要注意兩件事：多喝水。多走動"


def test_a_single_numbered_line_keeps_no_ordinal_and_a_decimal_is_not_a_marker():
    assert as_one_paragraph("1. 多喝水。") == "多喝水。"
    assert as_one_paragraph("1.5 杯牛奶。\n2.5 碗飯。") == "1.5 杯牛奶。2.5 碗飯。"


def test_keycap_numbers_inside_a_sentence_are_read_as_ordinals_and_emoji_are_not_spoken():
    text = "預防跌倒有三個步驟：1️⃣ 充足營養[1]。2️⃣ 慢性病管理[1]。3️⃣ 居家環境[2]。"
    assert as_one_paragraph(text) == "預防跌倒有三個步驟：第一，充足營養[1]。第二，慢性病管理[1]。第三，居家環境[2]。"
    assert as_one_paragraph("只有一點：1️⃣ 多喝水。") == "只有一點：多喝水。"
    assert build_spoken_text("生日快樂！🎉 今天有什麼計畫？😊") == "生日快樂！ 今天有什麼計畫？"


def test_the_spoken_text_has_no_list_numbers():
    spoken = build_spoken_text(as_one_paragraph("1. 多喝水[1]。\n2. 多走動[1]。\n\n[1]"))
    assert spoken == "第一，多喝水。第二，多走動。"


def test_health_answers_reach_the_person_as_one_paragraph():
    llm = FakeLLM("1. 走道保持暢通[1]。\n2. 浴室設置扶手[1]。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=Retriever([_result()]))
    result = run(executor, "長輩要怎麼預防跌倒？", _plan("health_education", rag=True))
    assert result.status == "completed" and result.text == "第一，走道保持暢通[1]。第二，浴室設置扶手[1]。"


def test_a_citation_line_written_by_the_model_still_counts_for_the_no_information_test():
    # Joined only after that test: 「…建議立即就醫治療。\n[1]」 stays an answer, as before 2026-11-13.
    llm = FakeLLM("若同時伴隨單側無力，建議立即就醫治療。\n[1]")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=Retriever([_result()]))
    result = run(executor, "頭痛欲裂會不會是中風的前兆？", _plan("health_education", rag=True))
    assert result.status == "completed" and result.text == "若同時伴隨單側無力，建議立即就醫治療。\n\n參考來源：[1]"


@pytest.mark.parametrize("text,named", [
    ("那血糖太低呢？", True), ("那高血壓的人可以喝咖啡嗎？", True), ("那失智的人呢？", True),
    ("那可以喝咖啡嗎？", False), ("那浴室呢？", False), ("那多久要回診？", False), ("那要吃什麼比較好？", False),
])
def test_named_health_topics(text, named):
    assert names_health_topic(text) is named


def test_a_follow_up_without_a_topic_is_asked_again_in_full_quoting_the_earlier_question():
    llm = FakeLLM()
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=Retriever([_result()]),
                             conversation_history=history("長輩便秘怎麼辦？", "那要吃什麼比較好？"))
    result = run(executor, "那浴室呢？", _plan("health_education", rag=True))
    assert result.status == "no_evidence" and llm.calls == [] and result.sources == ()
    assert result.text == result.spoken_text == followup_clarification("長輩便秘怎麼辦？")
    assert "「長輩便秘怎麼辦？」" in result.text


def test_an_earlier_statement_is_not_quoted():
    executor = AgentExecutor(llm=FakeLLM(), memory_store=FakeMemoryStore([]), rag_retriever=Retriever(),
                             conversation_history=history("我今天去公園散步"))
    result = run(executor, "那可以喝咖啡嗎？", _plan("health_education", rag=True))
    assert result.status == "no_evidence" and result.text == followup_clarification(None)


def test_a_long_earlier_question_is_clipped():
    assert len(followup_clarification("長" * 50)) < len(followup_clarification("長" * 29)) + 5


@pytest.mark.parametrize("text,turns", [
    ("那血糖太低呢？", ("糖尿病要注意什麼？",)),  # names its own topic
    ("那浴室呢？", ()),                            # nothing earlier to lean on
])
def test_follow_ups_that_can_stand_alone_are_searched_as_before(text, turns):
    llm = FakeLLM("要注意低血糖[1]。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=Retriever([_result()]),
                             conversation_history=history(*turns))
    result = run(executor, text, _plan("health_education", rag=True))
    assert result.status == "completed" and llm.calls


def test_with_the_rewrite_on_the_follow_up_still_goes_to_the_rewrite():
    retriever = Retriever()
    executor = AgentExecutor(llm=FakeLLM(), memory_store=FakeMemoryStore([]), rag_retriever=retriever,
                             conversation_history=history("長輩要怎麼預防跌倒？"),
                             rag_query_rewriter=lambda question, turns: None)
    result = run(executor, "那浴室呢？", _plan("health_education", rag=True))
    assert result.text == RAG_NO_EVIDENCE_REPLY


def test_an_everyday_follow_up_without_evidence_is_still_answered_as_chat():
    llm = FakeLLM("市場的菜很新鮮呢。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=Retriever(),
                             conversation_history=history("明天要去市場"),
                             health_question_judge=lambda question, turns: False)
    result = run(executor, "那要買什麼菜？", _plan("health_education", rag=True))
    assert result.route == "chat" and result.status == "completed"


def test_chat_style_rules_go_to_plain_chat_only():
    llm = FakeLLM()
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=Retriever([_result()]))
    run(executor, "今天覺得有點寂寞。", _plan("chat"))
    run(executor, "長輩要怎麼預防跌倒？", _plan("health_education", rag=True))
    assert CHAT_STYLE_INSTRUCTION in llm.calls[0][0]["content"]
    assert CHAT_STYLE_INSTRUCTION not in llm.calls[1][0]["content"]
