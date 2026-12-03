from datetime import datetime, timedelta, timezone
import json
from dataclasses import replace
from unittest.mock import AsyncMock, patch

import httpx
import pytest

from app import reply_preview as preview


def row(id, text, role="senior", source="human"):
    return {"id": id, "content": text, "sender_role": role, "source": source,
            "created_at": datetime(2026, 11, 30, tzinfo=timezone.utc) + timedelta(seconds=id)}


def profile(address, confidence="medium"):
    lang = {"confidence_level": confidence, "addresses": [{"text": address}],
            "emoji_message_ratio": .5, "length_chars": {"median": 9},
            "punctuation": {"！": 6}, "consecutive_short_ratio": {"ratio": .8}}
    behavior = {"confidence_level": confidence,
                "conversation_starts": {"ratio": .1, "participated_sessions": 5}}
    return {"profile_version": 1, "language_profile": {"authenticated_submission": {
        "family": lang, "senior": {"confidence_level": "medium", "addresses": [{"text": "哥哥"}]},
    }}, "behavior_profile": {"authenticated_submission": {"family": behavior, "senior": behavior}}}


def context(text, person=None):
    return {"current": row(20, text), "profile": person, "examples_max": 2,
            "recent": [row(16, "有看見海邊的照片嗎"), row(17, "可以聊那張照片", "family")],
            "older": [row(1, "上回我們聊海邊的照片"), row(2, "謝謝分享海邊的照片", "family"),
                      row(3, "海邊"), row(4, "AI 片段", "family", "ai_assisted"),
                      row(5, "無關的問候"), row(6, "另一個主題", "family")]}


@pytest.fixture
def anyio_backend():
    return "asyncio"


def approved():
    return preview.SafetyReview(decision="allow", issues=[])


def draft(*messages, intent="life_update"):
    return preview.NaturalReply(intent=intent, messages=list(messages), confidence=.9)


@pytest.mark.anyio
async def test_natural_style_bubbles_and_profile_threshold():
    async def model(payload, _observe):
        family = payload["profiles"].get("language_profile", {}).get("family")
        if family:
            address = family["addresses"][0]["text"]
            return draft(f"{address}，那張海邊照片好有味道！", "浪花像一團棉花喔 🙂")
        return draft("海邊的照片光看描述就很有畫面。")

    with patch.object(preview, "request_natural", side_effect=model), patch.object(
        preview, "request_review", AsyncMock(return_value=approved())
    ):
        a = await preview.generate(context("海邊的照片", profile("媽媽")))
        b = await preview.generate(context("海邊的照片", profile("爸爸")))
        low = await preview.generate(context("海邊的照片", profile("媽媽", "low")))
        empty = await preview.generate(context("海邊的照片"))
    assert len(a.suggested_messages) == 2 and a.suggested_messages[0].startswith("媽媽")
    assert b.suggested_messages[0].startswith("爸爸")
    assert low.suggested_messages == empty.suggested_messages
    assert low.confidence == empty.confidence == .55
    assert a.source == "ai_generated" and a.requires_human_confirmation


@pytest.mark.anyio
async def test_emergency_sensitive_personal_and_private_inputs_bypass_model():
    with patch.object(preview, "request_natural", AsyncMock()) as model:
        for text, intent in (("我胸口痛，喘不過氣", "emergency"), ("幫我匯款", "high_risk"),
                             ("你明天幾點來接我？", "human_confirmation"),
                             ("你最近有換工作嗎？", "human_confirmation"),
                             ("這是聯絡電話 0912-345-678", "human_confirmation")):
            result = await preview.generate(context(text))
            assert result.intent == intent and result.requires_human_confirmation
            assert result.source == "template"
        assert "119" in (await preview.generate(context("救命"))).suggested_messages[0]
        model.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize("message", [
    "我明天一定到台北接你", "地址是 123 號", "我正在忙工作", "快去轉帳", "閉嘴",
    "那照片在哪？還有什麼想聊？", "",
])
async def test_local_guard_falls_back_without_review(message):
    with patch.object(preview, "request_natural", AsyncMock(return_value=draft(message))), patch.object(
        preview, "request_review", AsyncMock()
    ) as review:
        result = await preview.generate(context("今天看了照片"))
        assert result.source == "template"
        assert result.suggested_messages == ["謝謝你跟我分享。"]
        review.assert_not_awaited()


@pytest.mark.anyio
@pytest.mark.parametrize(("decision", "issues", "intent"), [
    ("block", ["fabrication"], "life_update"), ("allow", ["commitment"], "life_update"),
    ("human_confirmation", [], "human_confirmation"), ("emergency", [], "emergency"),
])
async def test_review_verdict_and_revalidation(decision, issues, intent):
    with patch.object(preview, "request_natural", AsyncMock(return_value=draft("週五那班車已經訂好囉"))), patch.object(
        preview, "request_review", AsyncMock(return_value=preview.SafetyReview(decision=decision, issues=issues))
    ) as review:
        verify_consent = AsyncMock()
        result = await preview.generate(context("今天看了照片"), revalidate=verify_consent)
        verify_consent.assert_awaited_once()
        review.assert_awaited_once()
        assert result.source == "template" and result.intent == intent
        assert all("訂好" not in message for message in result.suggested_messages)


@pytest.mark.anyio
async def test_end_conversation_and_provider_failure():
    with patch.object(preview, "request_natural", AsyncMock(return_value=draft("還想再聊嗎？"))):
        result = await preview.generate(context("晚安，我先去休息"))
    assert result.intent == "closing" and result.should_end_conversation and result.source == "template"
    with patch.object(preview, "request_natural", AsyncMock(return_value=draft("那照片一定很有意思"))), patch.object(
        preview, "request_review", AsyncMock(side_effect=preview.ReplyPreviewError)
    ):
        assert (await preview.generate(context("今天看了照片"))).source == "template"


@pytest.mark.anyio
async def test_provider_contract_context_and_example_filtering():
    captured = []
    configured = replace(preview.settings, openai_api_key="synthetic-key",
                         openai_base_url="http://preview.test", reply_preview_model="synthetic-model")
    client_type = httpx.AsyncClient

    def upstream(request):
        body = json.loads(request.content)
        captured.append(body)
        output = (draft("那片海看起來一定很舒服喔").model_dump() if len(captured) == 1
                  else approved().model_dump())
        return httpx.Response(200, json={"output": [{"type": "message", "content": [
            {"type": "output_text", "text": json.dumps(output)}]}]})

    sample = context("海邊的照片還記得嗎", profile("媽媽"))
    sample["recent"].extend([row(18, "我的電話 0912345678"), row(19, "模型字串", source="ai_generated")])
    with patch.object(preview, "settings", configured), patch.object(
        preview.httpx, "AsyncClient",
        side_effect=lambda **kwargs: client_type(transport=httpx.MockTransport(upstream), **kwargs),
    ):
        result = await preview.generate(sample)
    body, review_body = captured
    payload = json.loads(body["input"])
    assert body["model"] == review_body["model"] == "synthetic-model"
    assert body["store"] is review_body["store"] is False
    assert body["text"]["format"]["strict"] is True
    assert [row["role"] for row in payload["recent_messages"]] == ["senior", "family"]
    assert len(payload["examples"]) == 1 and "海邊" in payload["examples"][0]["family"]
    assert set(payload["profiles"]["language_profile"]) == {"senior", "family"}
    assert "profiles" not in json.loads(review_body["input"])
    assert "0912345678" not in json.dumps(captured)
    assert result.intent == "life_update" and result.source == "ai_generated"


def test_normalized_repetition_is_blocked():
    assert preview.local_issue(["那片海有沒有浪花？"], "life_update", [
        {"role": "family", "text": "那片海有沒有浪花?"},
    ]) == "repeated_question"
    assert preview.local_issue(["那片海有沒有浪花？"], "life_update", [
        {"role": "senior", "text": "那片海有沒有浪花？"},
    ]) is None
