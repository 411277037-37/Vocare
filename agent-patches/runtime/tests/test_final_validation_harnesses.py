"""Unit tests for the Final Research Validation Round harnesses (eval/).

Only pure logic is tested here: metrics, schedules, validators and decision
rules. Nothing touches a model, the network, the microphone or production data.
"""

from __future__ import annotations

import json
from datetime import datetime

import pytest

from eval import barge_in_sensitivity as bis
from eval import health_trend_e2e as hte
from eval import linucb_alpha_sensitivity as las
from eval import rag_final_holdout as rfh
from eval import stt_accuracy as sta
from eval.final_validation_common import app_digest, tree_digest


# ---------------------------------------------------------------- common
def test_app_digest_ignores_non_production_files():
    base = {"app/a.py": "1", "eval/x.py": "2"}
    changed_eval = {"app/a.py": "1", "eval/x.py": "3"}
    assert app_digest(base) == app_digest(changed_eval)
    assert tree_digest(base) != tree_digest(changed_eval)


# ---------------------------------------------------------------- D: STT
@pytest.mark.parametrize(
    ("run", "digits"),
    [("一百三十八", "138"), ("一百零五", "105"), ("兩千", "2000"), ("七十六", "76"),
     ("十五", "15"), ("零九一二三四五六七八", "0912345678"), ("八", "8")],
)
def test_chinese_numerals_become_digits(run, digits):
    assert sta.chinese_number(run) == digits


def test_cer_ignores_punctuation_and_numeral_style():
    scored = sta.score_text("明天早上八點提醒我吃藥。", "明天早上8點，提醒我吃藥", group="reminder_time")
    assert scored["cer"] == 0.0 and scored["exact"] and scored["number_error"] is False


def test_number_error_detects_wrong_time():
    scored = sta.score_text("明天早上八點提醒我吃藥。", "明天早上九點提醒我吃藥。", group="reminder_time")
    assert scored["number_error"] is True
    assert scored["char_edits"] == 1


def test_number_error_only_for_number_groups():
    assert sta.score_text("我們一起去", "我們一起去", group="chat")["number_error"] is None


def test_edit_distance():
    assert sta.edit_distance("abc", "abc") == 0
    assert sta.edit_distance("abc", "abd") == 1
    assert sta.edit_distance("", "ab") == 2


def test_stt_manifest_has_enough_planned_items_and_policy():
    data = sta.load_manifest()
    planned = [i for i in data["items"] if i["id"].startswith("S")]
    assert len(planned) >= sta.FORMAL_MIN_ITEMS
    groups = {i["group"] for i in planned}
    assert {"chat", "health", "reminder_time", "number"} <= groups
    assert {i["rate"] for i in planned} >= {"normal", "fast", "slow"}
    assert not any(i["reference_status"] == "human_confirmed" for i in data["items"] if "confirmed_by" not in i)


# ---------------------------------------------------------------- E: health trend
def test_health_trend_gold_matches_the_documented_definition():
    data = hte.load_cases()
    assert hte.validate_cases(data) == []
    assert len(data["cases"]) >= 30


def test_spec_expected_labels():
    now = datetime.fromisoformat("2026-09-21T20:00:00+08:00")

    def s(days, state):
        return {"days_ago": days, "gold": {"category": "sleep", "state": state}}

    assert hte.spec_expected([s(5, "present"), s(1, "present")], now, 10, "sleep")["trend"] == "persistent"
    assert hte.spec_expected([s(10, "present"), s(3, "present")], now, 10, "sleep")["trend"] == "recurring"
    assert hte.spec_expected([s(3, "uncertain")], now, 10, "sleep")["trend"] == "recent"
    assert hte.spec_expected([s(20, "present")], now, 10, "sleep")["trend"] == "historical"
    assert hte.spec_expected([s(9, "present"), s(2, "resolved")], now, 10, "sleep")["trend"] == "resolved_or_denied"
    assert hte.spec_expected([s(1, "scheduled")], now, 10, "sleep")["status"] == "no_data"


def test_compare_exact():
    a = {"status": "ok", "trend": "recent", "counts": {"7": 1}, "uncertain": {"7": 0}}
    assert hte.compare(a, dict(a))["exact"]
    assert not hte.compare(a, {**a, "trend": "historical"})["trend"]


# ---------------------------------------------------------------- F: LinUCB alpha
def test_convergence_round():
    assert las.convergence_round(["a", "b", "b", "b"], "b") == 2
    assert las.convergence_round(["b", "b"], "b") == 1
    assert las.convergence_round(["b", "a"], "b") is None


def test_entropy_bits():
    assert las.entropy_bits({"a": 10, "b": 0}) == 0.0
    assert las.entropy_bits({"a": 5, "b": 5}) == pytest.approx(1.0)


def test_one_run_uses_production_simulation_and_is_deterministic():
    first = las.one_run(0.7, las.seeds()[0], 50)
    second = las.one_run(0.7, las.seeds()[0], 50)
    assert first == second
    # The published single-seed run (outputs/personalization/linucb_evaluation_50_rounds.json).
    assert first["cumulative_reward"] == 37


# ---------------------------------------------------------------- G: RAG final holdout
def _item(i, **extra):
    return {"id": f"a{i}", "question": f"新問題第{i}題怎麼辦？", "topic": "t", "expected_answerability": "answerable",
            "accepted_source_ids": ["src"], **extra}


def _ood(i):
    return {"id": f"o{i}", "question": f"範圍外問題{i}", "topic": "t", "expected_answerability": "out_of_corpus",
            "corpus_checked": True}


def _holdout(**overrides):
    base = {"version": 1, "status": "ready",
            "author": {"name_or_role": "independent", "participated_in_rag_tuning": False, "saw_development_sets": False},
            "answerable": [_item(i) for i in range(30)], "out_of_corpus": [_ood(i) for i in range(20)]}
    base.update(overrides)
    return base


def test_placeholder_holdout_is_not_available():
    assert not rfh.is_available(rfh.load_holdout())


def test_valid_holdout_passes():
    errors, warnings = rfh.validate(_holdout(), corpus_source_ids={"src"}, earlier={})
    assert errors == [] and warnings == []


def test_holdout_rejects_tuning_author_unknown_source_and_dev_overlap():
    bad_author = _holdout(author={"name_or_role": "me", "participated_in_rag_tuning": True, "saw_development_sets": True})
    assert any("participated" in e for e in rfh.validate(bad_author, corpus_source_ids={"src"}, earlier={})[0])
    assert any("not in production corpus" in e for e in rfh.validate(_holdout(), corpus_source_ids=set(), earlier={})[0])
    overlap = {rfh.normalize("新問題第0題怎麼辦？"): "eval/data/x.json"}
    assert any("development question" in e for e in rfh.validate(_holdout(), corpus_source_ids={"src"}, earlier=overlap)[0])


def test_holdout_legacy_keys_are_aliases(tmp_path):
    path = tmp_path / "h.json"
    path.write_text(json.dumps({"status": "ready", "answerable": [{"case_id": "x", "question": "q", "gold_source_ids": ["s"]}],
                                "unanswerable": [{"case_id": "y", "question": "r"}]}), encoding="utf-8")
    data = rfh.load_holdout(path)
    assert data["answerable"][0]["id"] == "x" and data["answerable"][0]["accepted_source_ids"] == ["s"]
    assert data["out_of_corpus"][0]["id"] == "y"


def test_cited_sources_maps_markers_to_passed_sources():
    assert rfh.cited_sources("答案[1]，另見[3][9]", ["a", "b", "c"]) == ["a", "c"]


def test_earlier_questions_cover_existing_sets():
    assert len(rfh.earlier_questions()) > 100


# ---------------------------------------------------------------- A: barge-in sensitivity
def test_schedule_is_abba_and_balanced():
    plan = bis.schedule([100.0, 180.0], 2)
    blocks = []
    for trial in plan:
        key = (trial["pass"], trial["confirm_ms"])
        if not blocks or blocks[-1] != key:
            blocks.append(key)
    assert blocks == [(1, 100.0), (1, 180.0), (2, 180.0), (2, 100.0)]
    assert sum(t["polarity"] == "positive" for t in plan) == sum(t["polarity"] == "negative" for t in plan)
    assert [t["trial_id"] for t in plan] == list(range(1, len(plan) + 1))


def test_derive_scores_mechanism_and_false_interruption():
    hit = {"timestamps": {"1.barge_in_confirmed": 1.0, "1.playback_stopped": 1.2}, "cancel_reasons": ["barge_in"],
           "latencies_ms": {"user_speech_start_to_playback_stopped_ms": 190.0}, "success": False}
    assert bis.derive(hit, "positive")["mechanism_success"] is True
    assert bis.derive(hit, "negative")["false_interruption"] is True
    quiet = {"timestamps": {}, "cancel_reasons": [], "latencies_ms": {}, "false_barge_in": False, "barge_in_count": 0}
    assert bis.derive(quiet, "negative")["false_interruption"] is False
    assert bis.derive(quiet, "positive")["mechanism_success"] is False


def _rows(ms, successes, positives, false_hits, negatives, latency):
    rows = []
    for i in range(positives):
        rows.append({"confirm_ms": ms, "polarity": "positive", "stimulus": "s", "mechanism_success": i < successes,
                     "harness_success": i < successes, "speech_start_to_confirmed_ms": latency - 5,
                     "confirmed_to_playback_stop_ms": 2.0, "speech_start_to_playback_stop_ms": latency})
    for i in range(negatives):
        rows.append({"confirm_ms": ms, "polarity": "negative", "stimulus": "n", "false_interruption": i < false_hits})
    return rows


def test_decision_rule_prefers_fast_admissible_and_reports_comparable_range():
    rows = (_rows(100.0, 14, 14, 3, 14, 110) + _rows(150.0, 14, 14, 1, 14, 160)
            + _rows(180.0, 14, 14, 1, 14, 188) + _rows(300.0, 12, 14, 0, 14, 305))
    decision = bis.summarize(rows)["decision"]
    assert "100.0" not in decision["admissible"]          # more false interruptions than 180
    assert "300.0" not in decision["admissible"]          # success 12/14 < 0.90
    assert decision["fastest_admissible"] == "150.0"
    assert "150.0" in decision["comparable_to_180"]       # < 30 ms apart, same counts
    assert decision["production_180_admissible"] and decision["production_changed"] is False
