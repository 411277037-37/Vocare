"""Health RAG v8.2 (app/rag/evidence.py): deterministic checks, the evidence gate, answer verification, and how the
executor uses them. No model or network is used; model calls are fakes returning fixed JSON."""
import asyncio
import json
from types import SimpleNamespace

import pytest

from app.agent.executor import AgentExecutor
from app.agent.safety import EMERGENCY_MESSAGE
from app.llm.provider import LLMReply
from app.rag.evidence import (
    PERSONAL_MEDICAL_REPLY, RAG_SYSTEM_PROMPT_V82, VERIFIED_EMPTY_REPLY, AnswerVerifier,
    EvidenceGate, GateDecision, advice_problems, join_claims, number_problems, phone_problems, split_claims, url_problems,
)
from app.rag.schemas import RAGChunk, SearchResult


class FakeJSONClient:
    """client.chat.completions.create returning queued JSON objects."""

    def __init__(self, *outputs):
        self.outputs = list(outputs)
        self.calls = []
        self.chat = SimpleNamespace(completions=SimpleNamespace(create=self.create))

    def create(self, **kwargs):
        self.calls.append(kwargs)
        if not self.outputs:
            raise AssertionError("unexpected model call")
        data = self.outputs.pop(0)
        return SimpleNamespace(choices=[SimpleNamespace(finish_reason="stop", message=SimpleNamespace(content=json.dumps(data, ensure_ascii=False)))],
                               usage=SimpleNamespace(prompt_tokens=100, completion_tokens=20))


class QueueLLM:
    def __init__(self, *texts):
        self.texts, self.calls = list(texts), []

    async def generate(self, messages):
        self.calls.append(messages)
        return LLMReply(text=self.texts.pop(0), model="fake-llm", processing_ms=10.0, prompt_tokens=50, completion_tokens=30)


class Retriever:
    def __init__(self, results):
        self.results = results

    def search(self, question, **kwargs):
        return self.results, 5.0


def passage(n, content, title="衛教", section="本文"):
    return SearchResult(chunk=RAGChunk(chunk_id=f"d{n}:000", source_id=f"d{n}", title=f"{title}{n}", category="測試", section=section,
                                       content=content, source_url=f"https://example.test/{n}", organization="測試機關",
                                       revision_date="2026-01-01", position=0), score=0.9)


PLAN = {"status": "ready", "safety": {"triggered": False}, "route": "health_education", "router_reason": "測試",
        "decision": {"use_memory": False, "use_health_state": False, "use_rag": True, "tool": None, "reason": "測試"}}


# --- deterministic checks -------------------------------------------------------------------------------------------
@pytest.mark.parametrize("claim,evidence,question", [
    ("午睡最好不要超過 30 分鐘。", "避免午睡、或午睡不超過半小時。", ""),           # 半小時 = 30 分鐘
    ("每週至少 150 分鐘的中度身體活動。", "每週從事中度的身體活動至少150分。", ""),  # 分 = 分鐘
    ("長照2.0提供居家服務。", "提供居家服務、日間照顧。", "長照2.0有哪些服務？"),     # the user's own words
    ("GDS-15 量表 7 分以下表示心理健康良好。", "7分以下→保持良好心理健康", ""),     # 15 is part of a name
    ("男性不宜超過兩杯。", "男性不宜超過2杯/日", ""),                                 # Chinese numerals
    ("1. 保持光線明亮。2. 收好電線。", "保持光線明亮、收好電線雜物。", ""),         # list markers
    ("還能一次攝取多種蛋白質。", "包成小捲，攝取多種蛋白質。", ""),                   # 一次 as wording
    ("每日不超過 4,000 毫克。", "每日超過4,000毫克可能傷肝", ""),
    ("通常 1‑3 天內會緩解。", "通常在1-3天內會自行緩解。", ""),
])
def test_numbers_that_the_passages_hold_pass(claim, evidence, question):
    assert number_problems(claim, evidence, question) == []


@pytest.mark.parametrize("claim,evidence", [
    ("通常 1-3 天內會緩解。", "通常1-2天內會自然恢復；3天後回診。"),   # each end appears, the range does not
    ("每天鈉攝取不超過 2400 毫克。", "每天鈉攝取不超過2400公克。"),      # right number, wrong unit
    ("每天要喝 2000 毫升的水。", "每天要多喝水。"),
])
def test_wrong_numbers_ranges_and_units_are_caught(claim, evidence):
    assert number_problems(claim, evidence)


def test_phone_numbers_and_urls():
    evidence = "可善用失智症關懷專線0800-474-580洽詢。"
    assert phone_problems("專線是 0800‑474‑580。", evidence) == []
    assert phone_problems("緊急時請撥 119，也可以打 1925。", evidence) == []   # safety lines
    assert phone_problems("可以打 0800-111-222 問問看。", evidence)
    assert url_problems("詳見 https://example.test/x") and not url_problems("詳見國健署網站")


@pytest.mark.parametrize("claim,flagged", [
    ("晚上可以一次吃兩顆。", True),
    ("血壓穩定就可以自行停藥。", True),
    ("不要自行一次吃兩顆，先問醫師。", False),                           # a warning
    ("衛教資料沒有提到「忘藥後一次吃兩顆」的安全性。", False),           # the user's words, quoted
    ("請不要自行停藥或減量。", False),
    ("您可能是得了憂鬱症。", True),
])
def test_personal_medical_advice_is_told_from_warnings_and_quotes(claim, flagged):
    assert bool(advice_problems(claim, "一般用藥注意事項。")) is flagged


# --- claims ---------------------------------------------------------------------------------------------------------
def test_citations_after_the_full_stop_belong_to_the_sentence_before():
    claims, reference = split_claims("保持光線明亮。 [1][2]多做運動提升肌力。[3]你最近有運動嗎？")
    assert [c.text for c in claims] == ["保持光線明亮。", "多做運動提升肌力。", "你最近有運動嗎？"]
    assert [c.cited for c in claims] == [(1, 2), (3,), ()] and reference == ()
    claims, reference = split_claims("血糖最好保持在 70-99 mg/dL。\n\n參考來源：[1][2][3][4]")
    assert reference == (1, 2, 3, 4) and claims[0].text == "血糖最好保持在 70-99 mg/dL。"


def test_kept_sentences_carry_only_their_supporting_passages():
    claims, _ = split_claims("空腹血糖控制在 70-99 mg/dL。你最近有量血糖嗎？")
    claims[0].label, claims[0].passages = "supported", (2,)
    claims[1].label = "no_claim"
    assert join_claims(claims) == "空腹血糖控制在 70-99 mg/dL[2]。你最近有量血糖嗎？"


# --- gate and verifier ----------------------------------------------------------------------------------------------
def test_a_personal_medication_decision_is_not_sent_to_the_model():
    client = FakeJSONClient()
    decision = EvidenceGate(client)("我血壓藥今天忘了吃，晚上可以一次吃兩顆嗎？", [passage(1, "按時服藥。")])
    assert decision.verdict == "not_for_general_education" and decision.source == "rule" and not client.calls


def test_the_gate_keeps_only_the_passages_that_answer():
    client = FakeJSONClient({"verdict": "partial", "usable_passages": [2, 9], "supported_points": ["避免睡前喝咖啡"],
                             "missing": "夜尿的原因"})
    decision = EvidenceGate(client)("晚上常起來尿尿睡不好怎麼辦？", [passage(1, "a"), passage(2, "b")])
    assert decision.usable == (2,) and decision.missing == "夜尿的原因" and decision.tokens["prompt"] == 100


def test_a_failed_gate_lets_the_answer_go_on_to_verification():
    class Broken(FakeJSONClient):
        def create(self, **kwargs):
            raise TimeoutError
    decision = EvidenceGate(Broken())("吃止痛藥要注意什麼？", [passage(1, "a"), passage(2, "b")])
    assert decision.failed and decision.verdict == "complete" and decision.usable == (1, 2)


def test_verification_removes_what_is_unsupported_and_a_wrong_number_overrides_the_model():
    client = FakeJSONClient({"claims": [
        {"n": 1, "label": "supported", "passages": [1], "reason": ""},
        {"n": 2, "label": "supported", "passages": [1], "reason": ""},      # the model missed the number
        {"n": 3, "label": "unsupported", "passages": [], "reason": "資料沒提到散熱"},
        {"n": 4, "label": "safety_guidance", "passages": [], "reason": "轉介"}]})
    results = [passage(1, "天熱時不可補充含咖啡因的飲料，因為咖啡因有利尿作用。")]
    verified = AnswerVerifier(client)("長輩可以喝咖啡嗎？", results,
                                      "天熱時不要喝含咖啡因的飲料[1]。每天最多 2 杯[1]。這會影響散熱[1]。有疑問請問醫師。")
    assert [c.label for c in verified.claims] == ["supported", "contradicted", "unsupported", "safety_guidance"]
    assert verified.text == "天熱時不要喝含咖啡因的飲料[1]。有疑問請問醫師。" and verified.supported == 1
    assert {r["label"] for r in verified.removed} == {"contradicted", "unsupported"}


# --- executor -------------------------------------------------------------------------------------------------------
def executor(llm, results, *, gate=None, verifier=None, prompt=None):
    return AgentExecutor(llm=llm, rag_retriever=Retriever(results), rag_evidence_gate=gate, rag_answer_verifier=verifier,
                         rag_system_prompt=prompt)


class FixedGate:
    def __init__(self, decision):
        self.decision, self.calls = decision, []

    def __call__(self, question, results):
        self.calls.append((question, list(results)))
        return self.decision


@pytest.mark.parametrize("verdict,status,reply", [
    ("not_for_general_education", "no_evidence", PERSONAL_MEDICAL_REPLY),
    ("safety", "blocked_by_safety", EMERGENCY_MESSAGE),
])
def test_the_gate_answers_without_the_model_when_the_evidence_must_not_be_used(verdict, status, reply):
    llm = QueueLLM()
    result = asyncio.run(executor(llm, [passage(1, "a")], gate=FixedGate(GateDecision(verdict))).execute("問題", PLAN))
    assert result.status == status and result.text == reply and not result.sources and llm.calls == []
    assert result.evidence_gate["verdict"] == verdict


@pytest.mark.parametrize("verdict", ["insufficient", "not_in_knowledge_base"])
def test_insufficient_or_unrelated_evidence_gets_the_no_evidence_reply(verdict):
    # Development round 2 answered insufficient evidence with a limit sentence: more unsupported content, not less.
    llm = QueueLLM()
    result = asyncio.run(executor(llm, [passage(1, "a")], gate=FixedGate(GateDecision(verdict))).execute("問題", PLAN))
    assert result.status == "no_evidence" and result.text.startswith("目前的衛教資料沒有這個問題的資訊") and llm.calls == []


def test_partial_evidence_answers_from_the_usable_passages_with_prompt_v2_and_no_note():
    llm = QueueLLM("保持光線明亮[1]。其他部分目前的衛教資料沒有寫到，建議問醫師或藥師。")
    gate = FixedGate(GateDecision("partial", usable=(2,), supported_points=("保持光線明亮",), missing="跌倒後的恐懼"))
    result = asyncio.run(executor(llm, [passage(1, "甲乙丙不相關段落"), passage(2, "保持光線明亮。")], gate=gate,
                                  prompt=RAG_SYSTEM_PROMPT_V82).execute("跌倒後很怕走路怎麼辦？", PLAN))
    system = "\n".join(m["content"] for m in llm.calls[0] if m["role"] == "system")
    assert RAG_SYSTEM_PROMPT_V82 in system and "跌倒後的恐懼" not in system and "甲乙丙不相關段落" not in system
    assert [s.chunk.source_id for s in result.sources] == ["d2"] and result.status == "completed"


def test_nothing_supported_is_written_once_more_then_kept_when_it_passes():
    client = FakeJSONClient({"claims": [{"n": 1, "label": "unsupported", "passages": [], "reason": "資料沒寫"}]},
                            {"claims": [{"n": 1, "label": "supported", "passages": [1], "reason": ""}]})
    llm = QueueLLM("多吃保健食品就好[1]。", "保持光線明亮[1]。")
    result = asyncio.run(executor(llm, [passage(1, "保持光線明亮。")], verifier=AnswerVerifier(client)).execute("怎麼防跌？", PLAN))
    assert len(llm.calls) == 2 and "多吃保健食品就好" in llm.calls[1][-2]["content"]
    assert result.text.startswith("保持光線明亮[1]。") and result.answer_verification["regenerated"] is True
    assert result.status == "completed"


def test_it_is_written_again_only_once_then_refused_safely():
    unsupported = {"claims": [{"n": 1, "label": "unsupported", "passages": [], "reason": "資料沒寫"}]}
    llm = QueueLLM("多吃保健食品就好[1]。", "多喝雞湯就好[1]。")
    result = asyncio.run(executor(llm, [passage(1, "保持光線明亮。")], verifier=AnswerVerifier(FakeJSONClient(unsupported, unsupported)))
                         .execute("怎麼防跌？", PLAN))
    assert len(llm.calls) == 2 and result.text == VERIFIED_EMPTY_REPLY and result.status == "no_evidence"
    assert not result.sources and result.answer_verification["refused"] is True


def test_without_v82_parts_the_health_path_is_unchanged():
    llm = QueueLLM("保持光線明亮[1]。")
    result = asyncio.run(executor(llm, [passage(1, "保持光線明亮。")]).execute("怎麼防跌？", PLAN))
    system = "\n".join(m["content"] for m in llm.calls[0] if m["role"] == "system")
    assert RAG_SYSTEM_PROMPT_V82 not in system
    assert result.evidence_gate is None and result.answer_verification is None


def test_the_section_heading_counts_as_evidence():
    # hpa-19042 holds 70-99 mg/dL in its section heading, not in its content (2026-12-02 smoke test).
    result = passage(1, "逆轉代謝症候群……", section="●定期監測：確保空腹血糖在正常控制範圍內(70-99mg/dL)")
    client = FakeJSONClient({"claims": [{"n": 1, "label": "supported", "passages": [1], "reason": ""}]})
    verified = AnswerVerifier(client)("血糖要控制在多少？", [result], "空腹血糖正常範圍是 70-99 mg/dL[1]。")
    assert verified.claims[0].label == "supported" and "70-99mg/dL" in client.calls[0]["messages"][1]["content"]


def test_the_production_switch_is_off_unless_a_passing_configuration_is_named(monkeypatch):
    from app.rag import corpus, evidence
    monkeypatch.setattr(corpus, "_setting", lambda name: "")
    assert evidence.generation_setting() == "" and evidence.production_parts(object(), "") == {}
    monkeypatch.setattr(corpus, "_setting", lambda name: "v8.2-X")
    assert evidence.generation_setting() == ""                      # an unknown name keeps production
    monkeypatch.setattr(corpus, "_setting", lambda name: "v8.2-F")
    parts = evidence.production_parts(object(), evidence.generation_setting())
    assert parts["rag_answer_check"] is None and parts["rag_system_prompt"] is None
    assert isinstance(parts["rag_evidence_gate"], EvidenceGate) and isinstance(parts["rag_answer_verifier"], AnswerVerifier)
    assert evidence.production_parts(object(), "v8.2-E")["rag_system_prompt"] == RAG_SYSTEM_PROMPT_V82
