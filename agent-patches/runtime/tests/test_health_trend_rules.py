"""C2: every Health State trend rule and its window boundaries, on a fixed clock.

Observations are written through the real `HealthObservationStore` (state is
derived by production `classify_observation_state` from content/confidence) and
read back by the real `HealthTrendAnalyzer`. Rules under test are
`app/health/analyzer.py` `_classify_trend` and `_window_stats`.
"""

from __future__ import annotations

from datetime import datetime, timedelta
from zoneinfo import ZoneInfo

import pytest

from app.health.analyzer import HealthTrendAnalyzer
from app.health.storage import HealthObservationStore


TAIPEI = ZoneInfo("Asia/Taipei")
NOW = datetime(2026, 9, 28, 12, 0, tzinfo=TAIPEI)
QUESTION = "我最近頭暈的狀況怎麼樣？"

# Content -> state via production rules (confidence low -> uncertain).
PRESENT = ("我今天有點頭暈", "high")
UNCERTAIN = ("我好像有點頭暈", "low")
RESOLVED = ("頭暈已經好了", "high")
ABSENT = ("我沒有頭暈", "high")


def _store(tmp_path, observations) -> HealthObservationStore:
    """observations: iterable of (timedelta before NOW, (content, confidence))."""
    store = HealthObservationStore(tmp_path / "health.db")
    for memory_id, (ago, (content, confidence)) in enumerate(observations, start=1):
        store.append_candidate(
            {
                "type": "fact",
                "content": content,
                "confidence": confidence,
                "sensitive": "health",
                "event_time": None,
            },
            content,
            memory_id,
            now=NOW - ago,
        )
    return store


def _topic(tmp_path, observations):
    report = HealthTrendAnalyzer(_store(tmp_path, observations)).analyze(QUESTION, now=NOW)
    assert report.status == "ok"
    assert [t.category for t in report.topics] == ["dizziness"]
    topic = report.topics[0]
    counts = {w.days: w.event_count for w in topic.windows}
    return topic, (counts[7], counts[14], counts[30])


def d(days: float, seconds: float = 0) -> timedelta:
    return timedelta(days=days, seconds=seconds)


# --------------------------------------------------------------------------
# The paper's Fig. 4 example
# --------------------------------------------------------------------------


def test_fig4_example_counts_2_3_4_and_is_persistent(tmp_path) -> None:
    topic, counts = _topic(
        tmp_path,
        [(d(20), PRESENT), (d(10), PRESENT), (d(1), PRESENT), (d(4), UNCERTAIN)],
    )

    assert counts == (2, 3, 4)
    assert topic.trend == "persistent"
    uncertain_7 = next(w.uncertain_count for w in topic.windows if w.days == 7)
    assert uncertain_7 == 1


# --------------------------------------------------------------------------
# One case per rule
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("observations", "expected_counts", "expected_trend"),
    [
        # persistent: 7-day >= 2
        ([(d(1), PRESENT), (d(3), PRESENT)], (2, 2, 2), "persistent"),
        # recurring: 7-day == 1 and 14-day >= 2
        ([(d(2), PRESENT), (d(10), PRESENT)], (1, 2, 2), "recurring"),
        # recent: 7-day == 1 and 14-day < 2
        ([(d(2), PRESENT)], (1, 1, 1), "recent"),
        ([(d(2), PRESENT), (d(20), PRESENT)], (1, 1, 2), "recent"),
        # historical: 7-day == 0 and 30-day > 0 (even with 14-day >= 2)
        ([(d(20), PRESENT)], (0, 0, 1), "historical"),
        ([(d(9), PRESENT), (d(12), PRESENT)], (0, 2, 2), "historical"),
        # resolved_or_denied: newest observation is resolved/absent
        ([(d(5), PRESENT), (d(1), RESOLVED)], (1, 1, 1), "resolved_or_denied"),
        ([(d(5), PRESENT), (d(1), ABSENT)], (1, 1, 1), "resolved_or_denied"),
        ([(d(1), ABSENT)], (0, 0, 0), "resolved_or_denied"),
    ],
)
def test_each_trend_rule(tmp_path, observations, expected_counts, expected_trend) -> None:
    topic, counts = _topic(tmp_path, observations)

    assert counts == expected_counts
    assert topic.trend == expected_trend


def test_closed_state_only_wins_when_it_is_the_newest(tmp_path) -> None:
    topic, counts = _topic(tmp_path, [(d(3), RESOLVED), (d(1), PRESENT), (d(2), PRESENT)])

    assert counts == (2, 2, 2)
    assert topic.trend == "persistent"


# --------------------------------------------------------------------------
# Window boundaries
# --------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("ago", "expected_counts"),
    [
        (d(7), (1, 1, 1)),  # exactly 7 days: inside the 7-day window
        (d(7, 1), (0, 1, 1)),  # one second later: outside it
        (d(14), (0, 1, 1)),  # exactly 14 days: inside the 14-day window
        (d(14, 1), (0, 0, 1)),
        (d(30), (0, 0, 1)),  # exactly 30 days: inside the 30-day window
    ],
)
def test_window_edges_are_inclusive(tmp_path, ago, expected_counts) -> None:
    _topic_, counts = _topic(tmp_path, [(ago, PRESENT)])

    assert counts == expected_counts


def test_observation_just_past_30_days_is_no_data(tmp_path) -> None:
    report = HealthTrendAnalyzer(_store(tmp_path, [(d(30, 1), PRESENT)])).analyze(
        QUESTION, now=NOW
    )

    assert report.status == "no_data"
    assert report.topics == ()


def test_exactly_7_days_makes_recurring_not_historical(tmp_path) -> None:
    topic, counts = _topic(tmp_path, [(d(7), PRESENT), (d(13), PRESENT)])

    assert counts == (1, 2, 2)
    assert topic.trend == "recurring"


# --------------------------------------------------------------------------
# uncertain and same-day repeats
# --------------------------------------------------------------------------


def test_uncertain_counts_as_a_mention(tmp_path) -> None:
    topic, counts = _topic(tmp_path, [(d(1), UNCERTAIN), (d(2), UNCERTAIN)])

    assert counts == (2, 2, 2)
    assert topic.trend == "persistent"
    assert {w.days: w.uncertain_count for w in topic.windows} == {7: 2, 14: 2, 30: 2}


def test_closed_states_do_not_count_as_mentions(tmp_path) -> None:
    topic, counts = _topic(
        tmp_path, [(d(1), RESOLVED), (d(2), ABSENT), (d(3), PRESENT)]
    )

    assert counts == (1, 1, 1)
    assert {w.days: w.resolved_or_absent_count for w in topic.windows}[7] == 2
    assert topic.trend == "resolved_or_denied"


def test_several_mentions_on_the_same_day_each_count(tmp_path) -> None:
    topic, counts = _topic(
        tmp_path,
        [(d(2, 0), PRESENT), (d(2, 60), PRESENT), (d(2, 120), PRESENT)],
    )

    assert counts == (3, 3, 3)
    assert topic.trend == "persistent"


def test_same_timestamp_newest_row_decides_resolution(tmp_path) -> None:
    # Identical observed_at: the later-inserted row is treated as newest.
    topic, _counts = _topic(tmp_path, [(d(1), PRESENT), (d(1), RESOLVED)])
    assert topic.trend == "resolved_or_denied"


def test_same_timestamp_positive_inserted_last_is_not_resolved(tmp_path) -> None:
    topic, _counts = _topic(tmp_path, [(d(1), RESOLVED), (d(1), PRESENT)])
    assert topic.trend == "recent"
