"""Topic-specific health queries must not return unrelated evidence."""

import sqlite3
from datetime import datetime
from zoneinfo import ZoneInfo

import pytest

from app.health.analyzer import HealthTrendAnalyzer
from app.health.storage import (
    HealthObservationStore,
    classify_health_category,
    classify_observation_state,
)

NOW = datetime(2026, 10, 3, 12, tzinfo=ZoneInfo("Asia/Taipei"))


def append(store, text, memory_id=1):
    return store.append_candidate({"type": "fact", "content": text, "confidence": "high",
                                   "sensitive": "health", "event_time": None}, text, memory_id, now=NOW)


@pytest.mark.parametrize("text,category", [
    ("使用者最近沒喝水", "hydration"), ("使用者這週飲水不足", "hydration"),
    ("使用者最近水分喝得少", "hydration"), ("使用者昨天頭昏", "dizziness"),
    ("使用者曾提及暈眩", "dizziness"), ("使用者這週沒睡好", "sleep"),
    ("使用者好像有一點點暈", "dizziness"),
    ("使用者漏吃了一次藥", "medication"),
    ("使用者喝水時容易嗆到", "swallowing"),
    ("使用者吞食物時覺得卡卡的", "swallowing"),
    ("使用者今天咳得很厲害", "respiratory"),
    ("使用者睡得不太好", "sleep"),
    ("使用者忘记吃药", "medication"),
    ("使用者头晕", "dizziness"),
    ("使用者喝水时呛到", "swallowing"),
])
def test_topic_synonyms_are_recognized(text, category):
    assert classify_health_category(text) == category


def test_water_query_only_counts_hydration_mentions(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    append(store, "使用者最近沒喝水")
    append(store, "使用者最近飲水不足", 2)
    append(store, "使用者昨天失眠", 3)
    report = HealthTrendAnalyzer(store).analyze("我的喝水紀錄最近怎麼樣？", now=NOW)
    assert report.requested_category == "hydration"
    assert [topic.category for topic in report.topics] == ["hydration"]
    assert report.topics[0].trend == "persistent"
    assert report.topics[0].windows[0].event_count == 2
    assert "水分攝取" in report.summary and "睡眠" not in report.summary


def test_water_query_with_only_sleep_data_returns_no_data(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    append(store, "使用者最近睡不好")
    report = HealthTrendAnalyzer(store).analyze("我這週的飲水紀錄如何？", now=NOW)
    assert report.status == "no_data" and report.topics == ()
    assert "水分攝取" in report.summary


@pytest.mark.parametrize("text,state", [
    ("食慾已改善，過去兩週每天都能吃得下飯", "resolved"),
    ("最近睡眠已明顯好轉", "resolved"),
    ("胃口已完全恢復", "resolved"),
    ("食慾未改善", "present"),
    ("食慾沒有明顯改善", "present"),
    ("食慾不算已改善", "present"),
    ("食慾尚未完全恢復", "present"),
    ("胃口不好，沒有什麼食慾", "present"),
    ("最近沒甚麼胃口", "present"),
    ("走路感覺好多了，腿不會沒力了", "resolved"),
    ("現在心情已經好多了", "resolved"),
    ("心情並沒有好多了", "present"),
    ("心情不是好多了", "present"),
    ("走路沒有好一點了", "present"),
    ("心情已经好多了", "resolved"),
    ("没有什么食欲", "present"),
    ("這幾天吃飯沒有再噎到", "resolved"),
])
def test_short_recovery_wording_and_negation(text, state):
    candidate = {"content": text, "type": "fact", "confidence": "high"}
    assert classify_observation_state(candidate, now=NOW) == state


@pytest.mark.parametrize("text,state", [
    ("我好像有點喘，不過不太確定是不是太累", "uncertain"),
    ("我好像頭暈，不是很確定原因", "uncertain"),
    ("是不是又失眠了", "uncertain"),
    ("不太確定為什麼，但我沒有頭暈", "absent"),
    ("不是很確定原因，但我沒有喘", "absent"),
])
def test_uncertainty_is_not_symptom_denial(text, state):
    assert classify_observation_state({"content": text, "confidence": "low"}, now=NOW) == state


@pytest.mark.parametrize("text,confidence,state", [
    ("使用者今天去散步時，走沒多久腿就沒力了", "high", "present"),
    ("今天走沒有多久腿就沒力了", "high", "present"),
    ("今天走没多久腿就没力了", "high", "present"),
    ("好像走沒多久腿就沒力了", "low", "uncertain"),
    ("走沒多久，但我沒有頭暈", "high", "absent"),
    ("走沒多久，但我沒有腿沒力", "high", "absent"),
    ("走沒多久腿就沒力的情況已經改善", "high", "resolved"),
])
def test_short_elapsed_time_is_not_denial_of_a_health_problem(text, confidence, state):
    assert classify_observation_state({"content": text, "confidence": confidence}, now=NOW) == state


def test_short_walk_weakness_keeps_the_mobility_trend_open(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    append(store, "使用者最近走路腿比較沒力")
    append(store, "使用者今天去散步時，走沒多久腿就沒力了", 2)
    topic = HealthTrendAnalyzer(store).analyze("我的行動紀錄如何？", now=NOW).topics[0]
    assert topic.category == "mobility"
    assert topic.latest_state == "present" and topic.trend == "persistent"
    assert topic.windows[0].event_count == 2
    assert topic.windows[0].resolved_or_absent_count == 0


@pytest.mark.parametrize("text,state", [
    ("使用者下週三要去醫院回診", "scheduled"),
    ("使用者明天去門診做檢查", "scheduled"),
    ("使用者預計去回診，尚未確定時間", "scheduled"),
    ("使用者今天去了門診檢查", "present"),
    ("使用者下週的回診取消了", "absent"),
    ("使用者下禮拜三要回診", "scheduled"),
    ("使用者下個禮拜要去醫院檢查", "scheduled"),
    ("使用者下个礼拜三要回诊", "scheduled"),
    ("使用者下禮拜的回診取消了", "absent"),
])
def test_date_only_appointment_is_a_plan_not_a_completed_visit(text, state):
    candidate = {"content": text, "type": "event", "event_time": None, "confidence": "high"}
    assert classify_observation_state(candidate, now=NOW) == state


def test_date_only_planned_visit_does_not_count_as_health_event(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    store.append_candidate(
        {"content": "使用者下週三去回診", "type": "event", "event_time": None,
         "confidence": "high", "sensitive": "health"},
        "下週三去回診", 1, now=NOW,
    )
    report = HealthTrendAnalyzer(store).analyze("回診紀錄如何？", now=NOW)
    assert report.status == "no_data" and report.topics == ()


def test_script_normalization_preserves_original_health_evidence(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    text = "使用者忘记吃药"
    append(store, text)
    observation = store.list_recent(now=NOW)[0]
    assert observation.category == "medication"
    assert observation.content == observation.source_text == text


def test_appetite_recovery_closes_trend_instead_of_counting_another_symptom(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    append(store, "使用者最近食慾不佳")
    append(store, "食慾已改善，過去兩週每天都能吃得下飯", 2)
    report = HealthTrendAnalyzer(store).analyze("我的食慾紀錄如何？", now=NOW)
    topic = report.topics[0]
    assert topic.category == "appetite" and topic.latest_state == "resolved"
    assert topic.trend == "resolved_or_denied"
    assert topic.windows[0].event_count == 1
    assert topic.windows[0].resolved_or_absent_count == 1


@pytest.mark.parametrize("text,question,category", [
    ("使用者最近沒喝水", "喝水的紀錄如何？", "hydration"),
    ("使用者昨天頭昏", "暈眩的紀錄如何？", "dizziness"),
    ("使用者最近沒睡好", "睡眠紀錄如何？", "sleep"),
])
def test_legacy_general_observations_are_read_without_rewriting_source_rows(tmp_path, text, question, category):
    store = HealthObservationStore(tmp_path / "health.db")
    row_id = append(store, text)
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("UPDATE health_observations SET category='general', state='absent' WHERE id=?", (row_id,))
        original = connection.execute("SELECT * FROM health_observations").fetchall()
    report = HealthTrendAnalyzer(store).analyze(question, now=NOW)
    assert [topic.category for topic in report.topics] == [category]
    assert report.topics[0].windows[0].event_count == 1
    with sqlite3.connect(store.db_path) as connection:
        assert connection.execute("SELECT * FROM health_observations").fetchall() == original


@pytest.mark.parametrize("text,state", [
    ("使用者下禮拜三要回診，看膝蓋", "scheduled"),
    ("使用者明天要去檢查血壓", "scheduled"),
    ("使用者今天去回診看膝蓋", "present"),
])
def test_dateless_planned_visit_is_a_plan_even_when_its_reason_names_a_symptom(text, state):
    candidate = {"content": text, "type": "event", "event_time": None, "confidence": "high"}
    assert classify_observation_state(candidate, now=NOW) == state


def test_planned_knee_visit_is_not_counted_as_a_knee_mention(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    store.append_candidate({"content": "使用者下禮拜三要回診，看膝蓋", "type": "event", "event_time": None,
                            "confidence": "high", "sensitive": "health"}, "下禮拜三要回診，看膝蓋", 1, now=NOW)
    assert HealthTrendAnalyzer(store).analyze("我的行動紀錄如何？", now=NOW).status == "no_data"


@pytest.mark.parametrize("text,category,state", [
    ("使用者昨晚睡得不錯", "sleep", "absent"),
    ("使用者昨天睡得不錯，一覺到天亮", "sleep", "absent"),
    ("使用者最近睡得很安穩", "sleep", "absent"),
    ("使用者沒有失眠，睡得很好", "sleep", "absent"),
    # Negated good sleep is a problem, never a denial of one.
    ("使用者沒有睡得很好", "sleep", "present"),
    ("使用者昨晚沒睡得很安穩", "sleep", "present"),
    ("使用者睡得不太好", "sleep", "present"),
    # Another symptom in the same sentence keeps its own category.
    ("使用者昨晚睡得不錯，但膝蓋痛", "mobility", "present"),
])
def test_good_sleep_is_a_sleep_observation_without_a_problem(text, category, state):
    candidate = {"content": text, "type": "fact", "event_time": None, "confidence": "high"}
    assert (classify_health_category(text), classify_observation_state(candidate, now=NOW)) == (category, state)


def test_good_sleep_after_poor_sleep_closes_the_trend(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    append(store, "使用者最近晚上睡不好")
    append(store, "使用者昨晚睡得不錯", 2)
    topic = HealthTrendAnalyzer(store).analyze("睡眠紀錄如何？", now=NOW).topics[0]
    assert topic.category == "sleep" and topic.trend == "resolved_or_denied"
    assert topic.windows[0].event_count == 1 and topic.windows[0].resolved_or_absent_count == 1


def test_legacy_general_good_sleep_is_not_read_as_a_sleep_problem(tmp_path):
    store = HealthObservationStore(tmp_path / "health.db")
    row_id = append(store, "使用者昨晚睡得不錯")
    with sqlite3.connect(store.db_path) as connection:
        connection.execute("UPDATE health_observations SET category='general', state='present' WHERE id=?", (row_id,))
    topic = HealthTrendAnalyzer(store).analyze("睡眠紀錄如何？", now=NOW).topics[0]
    assert topic.category == "sleep" and topic.windows[0].event_count == 0


@pytest.mark.parametrize("memory_type,text,recorded", [
    ("routine", "使用者每天早上散步十分鐘", False),
    ("habit", "使用者每天晚飯後散步半小時", False),
    ("preference", "使用者喜歡散步", False),
    # Any status word keeps it: the routine then describes a mobility state.
    ("routine", "使用者每天散步時膝蓋會痛", True),
    ("routine", "使用者散步走沒多久腿就沒力", True),
    ("fact", "使用者現在走路已經好多了", True),
    ("fact", "使用者每天早上散步十分鐘", True),
])
def test_walking_routine_alone_is_not_a_mobility_observation(tmp_path, memory_type, text, recorded):
    store = HealthObservationStore(tmp_path / "health.db")
    row_id = store.append_candidate({"content": text, "type": memory_type, "event_time": None,
                                     "confidence": "high", "sensitive": "health"}, text, 1, now=NOW)
    assert (row_id is not None) is recorded
