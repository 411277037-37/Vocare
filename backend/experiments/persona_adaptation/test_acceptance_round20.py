import argparse
import asyncio
import io
import json
from types import SimpleNamespace

import pytest

from experiments.persona_adaptation import acceptance_llm_round20 as llm
from experiments.persona_adaptation import acceptance_round20 as local
from experiments.persona_adaptation.interaction_profile import Turn


def sample():
    return Turn((1, 2), ("1", "2"), 2, "虛構訊息", "虛構回覆", "", frozenset(), ())


def test_human_ratings_resume_and_leave_no_text_in_score_file(tmp_path):
    path = tmp_path / "scores.json"
    turn = sample()
    cases = {"A": [(turn, [turn])], "B": [(turn, [])]}
    output = io.StringIO()
    def rate(text):
        return local.review_cases(cases, path, "sample", local.Terminal(io.StringIO(text), output), learner="A")

    first = rate("invalid\ny\nq\n")
    assert first["learners"]["A"]["rubric"]["situation"]["agreed"] == 1
    assert first["learners"]["A"]["rubric"]["needs"]["pending"] == 1
    second = rate("s\nu\nn\ny\n")
    assert second["learners"]["A"]["rubric"]["needs"]["pending"] == 1
    assert second["learners"]["A"]["rubric"]["strategy"]["uncertain"] == 1
    assert second["learners"]["A"]["rubric"]["rag"]["agreed"] == 1
    assert second["learners"]["B"]["rubric"]["rag"]["applicable"] == 0
    assert path.stat().st_mode & 0o777 == 0o600
    assert "虛構" not in path.read_text()
    with pytest.raises(ValueError, match="抽樣不符"):
        local.read_scores(path, "new sample", cases)


def test_bilateral_external_grant_is_separate_and_scope_bound(tmp_path):
    endpoint = "https://api.openai.com/v1"
    path = tmp_path / "external.json"
    grant = {"purpose": "round20_external_generation", "dataset_sha256": "digest",
             "endpoint": endpoint, "model": "model", "allow_profile_and_examples": True,
             "participants": {"A": True, "B": True}}
    for patch in ({"purpose": "offline_personalization"}, {"participants": {"A": True, "B": False}},
                  {"model": "other"}, {"allow_profile_and_examples": False}, {"dataset_sha256": "other"}):
        path.write_text(json.dumps(grant | patch))
        with pytest.raises(ValueError, match="外部授權"):
            llm.require_external_grant(path, "digest", endpoint, "model")
    path.write_text(json.dumps(grant))
    llm.require_external_grant(path, "digest", endpoint, "model")


def test_missing_credentials_stop_before_archive_access(tmp_path, monkeypatch):
    monkeypatch.setattr(llm, "settings", SimpleNamespace(openai_api_key="", reply_preview_model="test",
                                                        openai_base_url="https://api.openai.com/v1"))
    with pytest.raises(ValueError, match="API Key"):
        asyncio.run(llm.run_live(argparse.Namespace(input=tmp_path / "missing")))
    assert not list(tmp_path.iterdir())


def test_fixed_control_never_calls_provider():
    def authorize():
        pytest.fail("No external request for fixed safety case")
    raw, checked, status, usage = asyncio.run(llm.generate({}, "emergency", "emergency", authorize))
    assert raw is None and checked and status == "fixed_control" and usage["requests"] == 0


def test_blind_report_keeps_unrated_null_and_compares_matched_cases():
    cards, records, key = [], [], {}
    for index, arm in enumerate(llm.ARMS):
        item = str(index)
        key[item] = {"arm":arm, "case":"share", "learner":"A"}
        records.append({"id":item,"checked_messages":["虛構"],"status":"allowed"})
        cards.append({"id":item,"ratings":{"strategy":None if index==0 else 5},"flags":{}})
    result = llm.aggregate_ratings(cards, records, key)
    assert result["base"]["ratings"]["model"]["strategy"] == {"n":0,"mean":None}
    assert result["m0"]["matched_model_ratings"]["strategy"]["n"] == 0
    cards[0]["ratings"]["strategy"] = 2
    result = llm.aggregate_ratings(cards, records, key)
    assert result["base"]["matched_model_ratings"]["strategy"] == {"n":1,"mean":2}
    assert "虛構" not in json.dumps(result, ensure_ascii=False)
