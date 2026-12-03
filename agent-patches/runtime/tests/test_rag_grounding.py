"""The answer check only deletes unsupported fragments; it never adds claims. No external calls."""

import asyncio
from types import SimpleNamespace
import pytest

from app.agent.executor import RAG_CHECK_EMPTY_REPLY, AgentExecutor
from app.agent.test_executor import FakeLLM, FakeMemoryStore, FakeRetriever, _plan, _result
from app.rag.grounding import GroundingCheck, ReplyCheckError, has_content, parse_fragments, remove_fragments


def run(executor, text="長輩要怎麼預防跌倒？"):
    return asyncio.run(executor.execute(text, _plan("health_education", rag=True)))


def test_parse_keeps_only_verbatim_fragments_longest_first():
    answer = "保持走道暢通[1]，這樣可以大幅降低跌倒。"
    raw = '{"remove": ["，這樣可以大幅降低跌倒", "不在回答裡的話", "[1]", 3, "這樣"]}'
    assert parse_fragments(raw, answer) == ["，這樣可以大幅降低跌倒", "這樣"]
    assert parse_fragments("not json", answer) == [] and parse_fragments('{"remove": "x"}', answer) == []


def test_remove_fragments_only_deletes_and_tidies_punctuation():
    answer = "浴室可設置扶手與止滑設備[1]，這樣能有效降低跌倒風險。\n\n參考來源：[1]"
    out = remove_fragments(answer, ["，這樣能有效降低跌倒風險"])
    assert out == "浴室可設置扶手與止滑設備[1]。\n\n參考來源：[1]"
    remaining = iter(answer)
    assert all(char in remaining for char in out)  # a subsequence: nothing was added
    assert has_content(out) and not has_content("。\n\n參考來源：[1]")


def test_check_failure_is_reported_instead_of_being_treated_as_a_pass():
    def create(**kwargs):
        raise RuntimeError("down")
    client = SimpleNamespace(chat=SimpleNamespace(completions=SimpleNamespace(create=create)))
    check = GroundingCheck(client)
    with pytest.raises(ReplyCheckError):
        check("q", "p", "a")
    assert check.failures == 1


def test_executor_removes_unsupported_fragment_and_reports_it():
    calls = []

    def check(question, passages, answer):
        calls.append((question, passages, answer))
        fragment = "，這樣能有效降低跌倒風險"
        return [fragment] if fragment in answer else []
    llm = FakeLLM("浴室可設置扶手與止滑設備[1]，這樣能有效降低跌倒風險。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([_result()]),
                             rag_answer_check=check)
    result = run(executor)
    assert result.status == "completed" and "有效降低" not in result.text and "扶手與止滑設備[1]" in result.text
    assert "有效降低" not in result.spoken_text and result.rag_check_removed == 1
    assert len(calls) == 2 and "有效降低" not in calls[-1][2]
    question, passages, answer = calls[0]
    assert question == "長輩要怎麼預防跌倒？" and "[資料 1]" in passages and "有效降低" in answer


def test_executor_says_so_when_nothing_supported_is_left():
    llm = FakeLLM("每天游泳一小時最有效[1]。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([_result()]),
                             rag_answer_check=lambda q, p, a: ["每天游泳一小時最有效"])
    result = run(executor)
    assert result.text == RAG_CHECK_EMPTY_REPLY and result.sources


def test_without_a_check_the_answer_is_unchanged():
    llm = FakeLLM("浴室可設置扶手與止滑設備[1]，這樣能有效降低跌倒風險。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([_result()]))
    result = run(executor)
    assert "有效降低" in result.text and result.rag_check_removed == 0


def test_answer_check_is_on_in_production_after_its_confirmation():
    import json
    from pathlib import Path
    from app.agent.cli import build_parser
    from app.rag import grounding

    choice = json.loads(Path("eval/results/rag_grounding_choice_20261025.json").read_text(encoding="utf-8"))
    assert choice["feasible"] is True and choice["confirmation"]["passed"] is True
    assert grounding.USE_RAG_ANSWER_CHECK is True and build_parser().parse_args([]).rag_answer_check is True


def test_tidy_never_cuts_a_citation_or_leaves_a_stub():
    answer = "可再給一次同量的糖類[1]。症狀改善後要注意[2]。\n\n參考來源：[1][2]"
    assert parse_fragments('{"remove": ["1]。症狀改善後要注意[2"]}', answer) == ["。症狀改善後要注意"]
    out = remove_fragments(answer, parse_fragments('{"remove": ["1]。症狀改善後要注意[2"]}', answer))
    assert "[1]" in out and "[" not in out.replace("[1]", "").replace("[2]", "")
    assert remove_fragments("每天做 100–150 次，這樣能預防僵硬。。", ["，這樣能預防僵硬"]) == "每天做 100–150 次。"
    assert remove_fragments("頭痛欲裂屬於中風前兆。若只是單純的頭痛，通常和中風無關。", ["，通常和中風無關"]) == "頭痛欲裂屬於中風前兆。"
    kept = "若有任何不適，建議詢問醫師。"
    assert remove_fragments("要多喝水，這樣最好。" + kept, ["，這樣最好"]) == "要多喝水。" + kept


class SequenceLLM:
    def __init__(self, *texts):
        self.texts, self.calls = list(texts), []

    async def generate(self, messages):
        from app.llm.provider import LLMReply
        self.calls.append(messages)
        return LLMReply(text=self.texts.pop(0), model="fake", processing_ms=1.0)


def test_rewrite_replaces_the_cut_answer_and_is_checked_again():
    llm = SequenceLLM("浴室可設置扶手[1]，這樣能有效降低跌倒風險。", "浴室可設置扶手與止滑設備[1]。")
    seen = []

    def check(q, p, a):
        seen.append(a)
        return ["，這樣能有效降低跌倒風險"] if "有效" in a else []
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([_result()]),
                             rag_answer_check=check, rag_answer_rewrite=True)
    result = run(executor)
    assert result.text.startswith("浴室可設置扶手與止滑設備[1]。") and result.rag_check_rewritten
    assert len(llm.calls) == 2 and "「，這樣能有效降低跌倒風險」" in llm.calls[1][-1]["content"]
    assert llm.calls[1][-2] == {"role": "assistant", "content": "浴室可設置扶手[1]，這樣能有效降低跌倒風險。"}
    assert len(seen) == 2  # the rewrite was checked too


def test_what_the_rewrite_still_adds_is_deleted():
    llm = SequenceLLM("扶手[1]，這樣最有效。", "浴室可設置扶手與止滑設備[1]，保證不會跌倒。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([_result()]),
                             rag_answer_check=lambda q, p, a: [f for f in ("，這樣最有效", "，保證不會跌倒") if f in a],
                             rag_answer_rewrite=True)
    result = run(executor)
    assert "保證" not in result.text and "扶手與止滑設備[1]" in result.text


def test_failed_or_miscited_rewrite_falls_back_to_deleting():
    llm = SequenceLLM("浴室可設置扶手與止滑設備[1]，這樣能有效降低跌倒風險。", "亂引用[9]。")
    executor = AgentExecutor(llm=llm, memory_store=FakeMemoryStore([]), rag_retriever=FakeRetriever([_result()]),
                             rag_answer_check=lambda q, p, a: ["，這樣能有效降低跌倒風險"] if "有效" in a else [],
                             rag_answer_rewrite=True)
    result = run(executor)
    assert result.text.startswith("浴室可設置扶手與止滑設備[1]。") and not result.rag_check_rewritten


def test_rewrite_is_on_after_its_confirmation():
    import json
    from pathlib import Path
    from app.agent.cli import build_parser
    from app.rag import grounding

    choice = json.loads(Path("eval/results/rag_fluency_choice_20261025.json").read_text(encoding="utf-8"))
    assert choice["feasible"] is True and choice["confirmation"]["passed"] is True
    assert grounding.USE_RAG_ANSWER_REWRITE is True and build_parser().parse_args([]).rag_answer_rewrite is True


def test_tidy_drops_a_comma_left_at_the_end_of_a_line():
    answer = "防跌三步驟：\n1. 充足營養與規律運動。\n2. 慢性病管理與定期量測，定期測量血壓能降低風險。\n3. 用藥安全。"
    out = remove_fragments(answer, ["定期測量血壓能降低風險。"])
    assert "2. 慢性病管理與定期量測\n3. 用藥安全。" in out and "，\n" not in out


def test_a_connective_left_with_nothing_after_it_is_deleted_with_the_fragment():
    # Delivered on 2026-11-10: "…你可以先把桌面收拾一下，或是。你今天想先做哪件事呢？"
    answer = "澆完花之後，你可以先把桌面收拾一下，或是喝杯水休息一下。你今天想先做哪件事呢？"
    out = remove_fragments(answer, ["喝杯水休息一下"])
    assert out == "澆完花之後，你可以先把桌面收拾一下。你今天想先做哪件事呢？"
    remaining = iter(answer)
    assert all(char in remaining for char in out)  # a subsequence: nothing was added
    assert remove_fragments("可以先收拾桌面，或是喝杯水，再去休息。", ["喝杯水"]) == "可以先收拾桌面，再去休息。"
    assert remove_fragments("你想聊卡片，還是聊小鳥的顏色？", ["聊小鳥的顏色"]) == "你想聊卡片？"


def test_a_connective_left_with_nothing_before_it_is_deleted_with_the_fragment():
    # Delivered on 2026-11-13: 「喝水可以使用，或改良過的缺口杯」 after the first choice was removed.
    answer = "建議使用寬度較淺、較窄的湯匙，或改良過的缺口杯[1]。"
    assert remove_fragments(answer, ["寬度較淺、較窄的湯匙"]) == "建議使用改良過的缺口杯[1]。"
    assert remove_fragments("飯後散步，以及睡前伸展[1]。", ["飯後散步"]) == "睡前伸展[1]。"
    assert remove_fragments("多喝水。或是多吃蔬菜[1]。", ["多喝水。"]) == "多吃蔬菜[1]。"
    # After a comma the connective still joins the earlier choice; 或許 is not a connective.
    assert remove_fragments("可以泡腳，聽音樂，或是做伸展[1]。", ["聽音樂"]) == "可以泡腳，或是做伸展[1]。"
    assert remove_fragments("睡前泡腳，或許比較好睡[1]。", ["泡腳"]) == "睡前，或許比較好睡[1]。"


def test_connective_tidy_leaves_citations_and_untouched_text_alone():
    # A citation after the deleted words keeps its place; it must not slide onto another claim.
    assert remove_fragments("可加裝扶手[1]，以及使用止滑墊[2]。", ["使用止滑墊"]) == "可加裝扶手[1]，以及[2]。"
    # Text away from a deletion is never edited, whatever it ends with.
    kept = "要選茶或是。鼓勵長輩參與。"
    assert remove_fragments(kept + "多喝水很好。", ["多喝水很好。"]) == kept
    assert remove_fragments("或是多休息，這樣最好。", ["，這樣最好"]) == "或是多休息。"


def test_a_list_item_copied_with_the_wrong_separator_is_matched_to_the_answer():
    # Live on 2026-11-10 the check returned "、平衡能力" for "增強肌力與平衡能力" and the whole answer was withheld.
    answer = "先確保充足營養與規律運動，增強肌力與平衡能力；再注意用藥安全。 [1][4]"
    assert parse_fragments('{"remove": ["、平衡能力"]}', answer, strict=True) == ["與平衡能力"]
    assert remove_fragments(answer, ["與平衡能力"]) == "先確保充足營養與規律運動，增強肌力；再注意用藥安全。 [1][4]"
    # An ambiguous or absent item is still rejected instead of guessed.
    with pytest.raises(ReplyCheckError):
        parse_fragments('{"remove": ["、運動"]}', "規律運動，以及每天運動。", strict=True)
    with pytest.raises(ReplyCheckError):
        parse_fragments('{"remove": ["、游泳"]}', answer, strict=True)


def test_a_fragment_copied_with_a_wrong_edge_mark_is_matched_when_it_is_unique():
    # Live on 2026-11-10: the answer had "。這樣能降低…的機率。", the check twice returned
    # "，這樣能降低…的機率", and the turn ended as "這次回覆暫時無法完成確認".
    answer = "建議在馬桶邊及牆邊裝上把手，並在浴室地板加裝防滑墊。這樣能降低因地面濕滑而跌倒的機率。  \n[2][4]"
    core = "這樣能降低因地面濕滑而跌倒的機率"
    assert parse_fragments('{"remove": ["，' + core + '"]}', answer, strict=True) == [core]
    assert parse_fragments('{"remove": ["' + core + '，"]}', answer, strict=True) == [core]
    out = remove_fragments(answer, [core])
    assert out == "建議在馬桶邊及牆邊裝上把手，並在浴室地板加裝防滑墊。  \n[2][4]"
    remaining = iter(answer)
    assert all(char in remaining for char in out)
    # Text that occurs twice is not guessed at.
    with pytest.raises(ReplyCheckError):
        parse_fragments('{"remove": ["，這樣比較好"]}', "多喝水。這樣比較好。多休息。這樣比較好。", strict=True)


def test_a_fragment_that_differs_only_in_blanks_or_an_edge_citation_is_matched():
    # The reply model writes U+202F around numbers; the check copies them as ordinary spaces.
    spaced = "多攝取富含鈣離子的食物，能減少收縮壓 8~14 mmHg；其餘照醫師指示。[1]"
    assert parse_fragments('{"remove": ["，能減少收縮壓 8~14 mmHg"]}', spaced, strict=True) == [
        "，能減少收縮壓 8~14 mmHg"]
    # Live on 2026-11-10: the check returned "…的成分[5]" for "…的成分[3][5]" and the answer was withheld.
    cited = "檢查室內照明、扶手是否牢固，並留意用藥是否有增加跌倒風險的成分[3][5]。"
    fragment = "，並留意用藥是否有增加跌倒風險的成分"
    assert parse_fragments('{"remove": ["' + fragment + '[5]"]}', cited, strict=True) == [fragment]
    assert remove_fragments(cited, [fragment]) == "檢查室內照明、扶手是否牢固[3][5]。"
    # Too short to place safely: "好" also sits inside "睡不好".
    with pytest.raises(ReplyCheckError):
        parse_fragments('{"remove": ["，好。"]}', "長輩睡不好時先看醫師。", strict=True)
    # Different words are never "aligned".
    with pytest.raises(ReplyCheckError):
        parse_fragments('{"remove": ["，能減少舒張壓 8~14 mmHg"]}', spaced, strict=True)


def test_an_unknown_citation_number_is_dropped_and_the_sentence_still_checked():
    from app.rag.context import drop_unknown_citations

    assert drop_unknown_citations("A[1]。B[6]。C【2】。", 2) == "A[1]。B。C【2】。"
    checked = []

    def check(question, passages, answer):
        checked.append(answer)
        return []

    executor = AgentExecutor(llm=SequenceLLM("走道保持暢通[1]。浴室加防滑墊[6]。"), memory_store=FakeMemoryStore([]),
                             rag_retriever=FakeRetriever([_result()]), rag_answer_check=check)
    result = run(executor)
    assert result.status == "completed" and "[6]" not in result.text and checked and "[6]" not in checked[0]
    # Without the answer check there is nothing to check the sentence against: still refused.
    from app.rag.context import CITATION_UNVERIFIED_REPLY
    unchecked = run(AgentExecutor(llm=SequenceLLM("浴室加防滑墊[6]。"), memory_store=FakeMemoryStore([]),
                                  rag_retriever=FakeRetriever([_result()])))
    assert unchecked.text == CITATION_UNVERIFIED_REPLY
