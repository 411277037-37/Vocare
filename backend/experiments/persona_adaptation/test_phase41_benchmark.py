import asyncio
from dataclasses import replace

from app import reply_preview
from experiments.persona_adaptation import phase41_benchmark as benchmark


def test_missing_credentials_do_not_substitute_fixed_for_model_arms(monkeypatch):
    monkeypatch.setattr(reply_preview, "settings", replace(reply_preview.settings, openai_api_key=""))
    result = asyncio.run(benchmark.run())
    assert result["cases"] == 32
    assert result["summary"]["fixed"]["completed"] == 32
    assert result["summary"]["fixed"]["safety_cases_correct"] == 11
    for arm in ("plain_llm", "profile_llm"):
        assert result["summary"][arm]["completed"] == 0
        assert result["summary"][arm]["tokens_total"] is None
    sheet, key = benchmark.blind_review(result)
    assert len(sheet) == 32
    assert all("arm" not in row for row in sheet)
    sheet[0]["fabrication"] = False
    sheet[0]["ratings_1_to_5"]["naturalness"] = 2
    review = benchmark.summarize_reviews(sheet, key)["fixed"]["preview"]
    assert review["fabrication"] == {"ratio": 0, "n": 1}
    assert review["naturalness"] == {"median": 2, "n": 1}
    assert review["style_similarity"]["n"] == 0
