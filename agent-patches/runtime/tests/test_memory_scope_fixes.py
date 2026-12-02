"""Regression boundaries for hypothetical evidence and unrelated retrieval tasks."""
import pytest

from app.memory.scorer import calculate_memory_score
from app.memory.semantic import relation_query_texts
from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.memory.transcript import format_conversation
from tests.test_memory_semantic import NOW, _candidate, _retriever, _search, _store


@pytest.mark.parametrize("source", [
    "如果以後退休，我也許會學鋼琴，不過現在只是隨口假設。",
    "假如我中了樂透，我可能會環遊世界。",
    "這只是舉例，不是真的計畫：我以後要搬去海邊。",
    "請記住這個例子：我想當畫家，但這只是打個比方。",
])
def test_pure_hypothesis_does_not_become_a_goal_even_with_high_scores(source):
    value = _candidate("使用者想學鋼琴", memory_type="goal")
    decision = calculate_memory_score(value, source_text=source)
    assert not decision.should_store
    assert decision.reason == "hypothetical_only"


@pytest.mark.parametrize("source", [
    "我希望明年能學會拍照，這是我的目標。",
    "如果我睡不著，我通常會聽老歌。",
    "我打算退休後去學畫畫。",
    "如果明天不下雨，我已經約好要去看老朋友。",
    "我擔心自己可能有失智症，但醫師還沒有確診。",
    "我不只是隨口假設，我已經決定退休後去學畫畫。",
    "我不是沒有這個打算，我想明年開始學游泳。",
])
def test_real_goals_conditional_habits_and_uncertain_health_are_preserved(source):
    value = _candidate("使用者提過的個人資訊", memory_type="goal")
    assert calculate_memory_score(value, source_text=source).should_store


def test_mixed_real_information_and_hypothesis_are_scored_per_evidence(tmp_path):
    store = _store(tmp_path)
    source = "我每天早上散步。假如中樂透，我可能會搬去國外，這只是隨口假設。"
    real = _candidate("使用者每天早上散步", memory_type="routine")
    real["evidence_quote"] = "我每天早上散步"
    imagined = _candidate("使用者可能會搬去國外", memory_type="goal")
    imagined["evidence_quote"] = "我可能會搬去國外"
    summary = extract_pending_memories([source], store=store, now=NOW,
        extractor=lambda *args, **kwargs: [real, imagined])
    assert summary.stored_count == 1 and summary.rejected_count == 1
    assert [row["content"] for row in store.all_memories()] == [real["content"]]


@pytest.mark.parametrize("source", [
    "我每天早上散步，假如我中樂透，我可能搬去國外，這只是隨口假設。",
    "假如我中樂透，我可能搬去國外，這只是隨口假設，但我每天早上散步。",
])
def test_real_clause_in_the_same_sentence_survives_a_hypothetical(source):
    value = _candidate("使用者每天早上散步", memory_type="routine")
    value["evidence_quote"] = "我每天早上散步"
    assert calculate_memory_score(value, source_text=source).should_store


@pytest.mark.parametrize("source", [
    "請說明什麼是板塊運動。", "幫我把這句法文翻成中文。",
    "請計算三十六除以四。", "這段 TypeScript 為什麼會報錯？",
    "幫我寫一個二分搜尋演算法。", "請把 CSS 字型改成紅色。",
    "請問加拿大的首都是哪裡？", "明天台中的天氣會下雨嗎？",
])
def test_unrelated_tasks_skip_spuriously_matching_vectors(tmp_path, source):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者會編織毛衣"), 6, "毛衣", now=NOW)
    retriever = _retriever()
    assert _search(store, retriever, [source]) == []
    assert relation_query_texts(source) == []


@pytest.mark.parametrize("source", [
    "請解釋我之前說過的工作。", "幫我翻譯，我女兒雅婷住加拿大。",
    "你記得我以前當過什麼老師嗎？", "我每天早上都會寫 TypeScript。",
    "我的頭暈可能是什麼原因？", "媽媽最近身體有點不舒服。",
    "睡不著的時候我會放音樂。", "以前當過老師，現在退休了。",
    "請幫我計算 BMI。", "請說明用藥時間。",
    "請說明什麼是流感，最近下樓梯膝蓋會痛。",
    "請解釋天氣預報。晚上散步時膝蓋不舒服。",
])
def test_personal_recollection_and_mixed_tasks_keep_retrieval(source):
    assert relation_query_texts(source) == [source]


def test_structured_task_is_not_restored_by_recency_fallback(tmp_path):
    store = _store(tmp_path)
    store.save_memory(_candidate("使用者每天晚上散步"), 6, "散步", now=NOW)
    text = "請計算三十六除以四。"
    seen = []
    def extractor(source, *, existing_memories, **kwargs):
        seen.append(existing_memories)
        return []
    turn = MemorySourceTurn(text, NOW)
    extract_pending_memories([format_conversation([(text, "")])], store=store, now=NOW,
        source_turns=(turn,), extractor=extractor)
    assert seen == [[]]


@pytest.mark.parametrize("text", [
    "幫我把這段程式碼的變數改成駝峰命名。",
    "我不記得這張照片是在什麼地方拍的。",
])
def test_one_off_task_or_unknown_photo_detail_cannot_be_saved_as_fact(tmp_path, text):
    store = _store(tmp_path)
    turn = MemorySourceTurn(text, NOW)
    candidate = _candidate("使用者提過一件事", memory_type="fact")
    summary = extract_pending_memories([format_conversation([(text, "")])], store=store, now=NOW,
        source_turns=(turn,), extractor=lambda *args, **kwargs: [candidate])
    assert summary.rejected_count == 1 and summary.stored_count == 0
    assert store.all_memories() == []


def test_preference_reversal_searches_previous_polarity_without_changing_evidence(tmp_path):
    import numpy as np
    from app.memory.semantic import MemorySemanticRetriever
    class PolarityEmbedder:
        model_name, device = "polarity-test", "cpu"
        def __init__(self): self.queries = []
        def encode(self, texts, *, kind):
            self.queries.extend(texts)
            return np.asarray([[1., 0.] if "不喜歡" in text else [0., 1.] for text in texts], dtype=np.float32)
    store = _store(tmp_path)
    target = store.save_memory(_candidate("使用者不喜歡吃苦瓜", memory_type="preference"), 6, "苦瓜", now=NOW)
    retriever = MemorySemanticRetriever(PolarityEmbedder())
    original = "我現在喜歡吃苦瓜了，口味改變了。"
    assert [m.memory["id"] for m in _search(store, retriever, [original])] == [target]
    assert "我現在不喜歡吃苦瓜了，口味改變了。" in retriever.embedder.queries
    assert store.all_memories()[0]["content"] == "使用者不喜歡吃苦瓜"
