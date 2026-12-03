"""Run reproducible persona experiments with a fixture-only transport."""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import replace
from datetime import timedelta
import json
from pathlib import Path
from statistics import median
from unittest.mock import patch

import httpx

from app import assistant_ai, reply_preview
from app.conversation_analysis import analyze
from app.models import Message
from app.schemas import MessageOut

from .fixtures import EVALUATION, PERSONAS, START, fixture


def profile(messages, *, timing=True, unknown=False):
    return analyze(messages, timing_allowed=timing, include_unknown=unknown)


def summarize(p):
    language = p["language_profile"]["authenticated_submission"]["family"]
    behavior = p["behavior_profile"]["authenticated_submission"]["family"]
    return {
        "n": language["sample_count"], "confidence": language["confidence_level"],
        "addresses": language.get("addresses"), "particles": language.get("particles"),
        "length": language.get("length_chars"), "punctuation": language.get("punctuation"),
        "emoji_ratio": language.get("emoji_message_ratio"),
        "explicit_reply": behavior.get("explicit_reply_seconds"),
        "keyboard": behavior.get("keyboard_chars_per_minute"),
    }


def upstream_body(message):
    return MessageOut.model_validate(message).model_dump()


async def run():
    output = {"provider": "mock_http_only", "subjects": {}, "drift": {}}
    original = httpx.AsyncClient
    calls = []

    def mock(request):
        body = json.loads(request.content)
        calls.append(body)
        if "text" in body:
            name = body["text"]["format"]["name"]
            reply = json.dumps({"intent": "life_update", "messages": ["照片上的景色真有意思。"], "confidence": .9}
                               if name == "natural_reply" else {"decision": "allow", "issues": []})
        else:
            reply = "謝謝你分享，聽起來是一次值得記住的相遇。"
        return httpx.Response(200, json={"output": [{"type": "message",
                              "content": [{"type": "output_text", "text": reply}]}]})

    configured = replace(reply_preview.settings, openai_base_url="http://persona.test", openai_api_key="synthetic-only")
    with patch.object(reply_preview, "settings", configured), patch.object(assistant_ai, "settings", configured), patch.object(
        httpx, "AsyncClient", side_effect=lambda **kw: original(transport=httpx.MockTransport(mock), **kw),
    ):
        baseline = [(await assistant_ai.respond_to_senior(q)).reply for q in EVALUATION]
        for index, key in enumerate(PERSONAS):
            messages = fixture(key, offset=index * 10000, pair=(901, 902 + index))
            assert set(EVALUATION).isdisjoint(row.content for row in messages)
            p = profile(messages)
            summary = summarize(p)
            speeds = [len(row.content.strip()) / (row.input_duration_ms / 60000)
                      for row in messages if row.sender_role == "family" and row.input_method == "keyboard"]
            assert summary["keyboard"]["n"] == len(speeds)
            assert summary["keyboard"]["median"] == round(median(speeds), 2)
            entry = {"profile": summary, "full_profile": p, "evaluation": [],
                     "keyboard_matches_fixture_formula": True}
            for i, text in enumerate(EVALUATION):
                current = {"id": 99000 + i, "content": text, "source": "human",
                           "sender_role": "senior", "created_at": START + timedelta(days=80)}
                entry["evaluation"].append({"question": text, "A_raw_llm": baseline[i]})
                controls = {"A_preview_control": (False, False), "B_profile": (True, False),
                            "C_retrieval": (False, True), "D_profile_retrieval": (True, True)}
                for mode, (use_profile, use_retrieval) in controls.items():
                    context = {
                        "current": current, "profile": p if use_profile else None,
                        "recent": list(map(upstream_body, messages[-20:])),
                        "older": list(map(upstream_body, messages[:-20])),
                        "examples_max": 5 if use_retrieval else 0,
                    }
                    result = await reply_preview.generate(context)
                    payload = reply_preview.model_payload(context)
                    assert bool(payload["examples"]) == use_retrieval
                    assert bool(payload["profiles"]) == use_profile
                    entry["evaluation"][-1][mode] = {
                        "result": result.model_dump(), "retrieved_count": len(payload["examples"]),
                        "example": payload["examples"][:1], "recent_count": len(payload["recent_messages"]),
                    }
            output["subjects"][key] = entry
        # The middle snapshot alternates old and new style. The final snapshot is mostly new.
        for sessions in (12, 18, 36):
            history = fixture("drift", sessions)
            p = profile(history)
            context = {
                "current": {"id": 99000, "content": EVALUATION[0], "source": "human",
                            "sender_role": "senior", "created_at": START + timedelta(days=80)},
                "profile": p, "recent": list(map(upstream_body, history[-20:])),
                "older": list(map(upstream_body, history[:-20])), "examples_max": 5,
            }
            output["drift"][str(sessions)] = {
                **summarize(p), "preview": (await reply_preview.generate(context)).model_dump(),
            }
        short = profile(fixture("gentle", 2))
        low = profile(fixture("gentle", 4))
        output["threshold_cases"] = {"4_family_messages": summarize(short), "8_family_messages": summarize(low)}
        # Truth known only because the synthetic producer constructed the trace.
        base = fixture("gentle")
        excluded = [Message(id=91000 + i, senior_id=901, family_member_id=902,
                            sender_role="family", created_at=START + timedelta(days=88, seconds=i),
                            source=source, content="不可成為語氣範例", input_method="keyboard", input_duration_ms=1000)
                    for i, source in enumerate(("template", "ai_generated", "ai_assisted", "unknown"))]
        assert profile(base + excluded) == profile(base)
        assert profile(base, timing=False)["behavior_profile"]["authenticated_submission"]["family"][
            "keyboard_chars_per_minute"]["n"] == 0
        output["source_exclusion"] = {"excluded": [row.source for row in excluded],
                                      "primary_profile_identical": True}
    output["mock_calls"] = len(calls)
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    result = asyncio.run(run())
    with args.output.open("x", encoding="utf-8") as stream:
        json.dump(result, stream, ensure_ascii=False, indent=2)
        stream.write("\n")
    print(f"{len(result['subjects'])} personas, {result['mock_calls']} mocked HTTP requests")
