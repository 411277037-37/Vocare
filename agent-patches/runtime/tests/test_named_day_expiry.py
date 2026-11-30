"""An event that names a day but no hour is kept a week after that day (2026-11-30; before, the day after).

"下週三要回診" has no event_time, so it used to never expire (persistence 2)
or linger 45 days (persistence 1) and be told as an upcoming visit weeks later.
"""

from datetime import date, datetime, timedelta, timezone

from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.reminders.parser import latest_named_day
from tests.test_life_story import NOW, _candidate
from tests.test_memory_edge_regressions import _model_extractor, _store

# NOW is Saturday 2026-10-03 10:00 in Taipei; 下週三 is 2026-10-07, as reminders read it.


def _event(content="使用者下週三要回診", **extra):
    return _candidate(memory_type="event", content=content, source_turn_index=1, **extra)


def _save(tmp_path, said, candidate, *, said_at=NOW, extracted_at=NOW):
    store = _store(tmp_path)
    extract_pending_memories(
        ["[第1輪]"], store=store, now=extracted_at,
        source_turns=(MemorySourceTurn(said, said_at),),
        extractor=_model_extractor([candidate]),
    )
    return store, store.all_memories()[-1]


def test_latest_named_day_reads_the_forms_reminders_read():
    assert latest_named_day("下週三要回診", NOW) == date(2026, 10, 7)
    assert latest_named_day("明天要去領藥", NOW) == date(2026, 10, 4)
    assert latest_named_day("10月20日要回診", NOW) == date(2026, 10, 20)
    # Two days named: the appointment is the later one, not 今天.
    assert latest_named_day("今天跟醫生約好下禮拜三回診", NOW) == date(2026, 10, 7)
    assert latest_named_day("下週三要回診，今天先去拿藥", NOW) == date(2026, 10, 7)


def test_latest_named_day_skips_past_repeating_and_impossible_days():
    for text in ("上週三去看過了", "上個禮拜三去看過了", "我每週三去游泳", "每個禮拜三去游泳",
                 "2月30日", "下個月左右可能會去看醫生", "有空的時候再去"):
        assert latest_named_day(text, NOW) is None, text


def test_a_dated_event_without_an_hour_is_kept_a_week_after_that_day(tmp_path):
    store, row = _save(tmp_path, "下週三要回診", _event())
    # Kept through Wednesday 10-14 (local), a week after the visit, so how it went can still be asked.
    assert row["expires_at"] == "2026-10-14T16:00:00+00:00"
    assert store.expire_active(now=datetime(2026, 10, 14, 23, 0, tzinfo=NOW.tzinfo)) == 0
    assert store.expire_active(now=datetime(2026, 10, 15, 0, 1, tzinfo=NOW.tzinfo)) == 1
    assert store.retrieve_active(now=NOW + timedelta(days=24)) == []


def test_the_day_is_read_from_when_it_was_said_not_when_extracted(tmp_path):
    late_night = datetime(2026, 10, 3, 23, 50, tzinfo=NOW.tzinfo)
    _, row = _save(tmp_path, "明天要回診", _event("使用者明天要回診", persistence=1),
                   said_at=late_night, extracted_at=late_night + timedelta(minutes=40))
    # 明天 is Sunday 10-04, so it is kept through Sunday 10-11, not a day later.
    assert row["expires_at"] == "2026-10-11T16:00:00+00:00"


def test_an_event_with_an_hour_keeps_its_event_time_rule(tmp_path):
    _, row = _save(tmp_path, "下週三下午兩點回診", _event(event_time="2026-10-07T14:00:00+08:00"))
    assert row["expires_at"] == "2026-10-14T06:00:00+00:00"   # a week after its time


def test_undated_past_and_non_event_memories_are_unchanged(tmp_path):
    _, fuzzy = _save(tmp_path / "fuzzy", "下個月左右可能會去看醫生", _event("使用者下個月可能看醫生", persistence=1))
    assert fuzzy["expires_at"] == "2026-11-17T02:00:00+00:00"   # the 45-day fuzzy rule
    _, past = _save(tmp_path / "past", "上週三已經去過了", _event("使用者上週三去過醫院", persistence=0))
    assert past["expires_at"] == "2026-10-03T16:00:00+00:00"    # persistence 0: over; kept to the end of that day
    _, kept = _save(tmp_path / "kept", "上週三去看過了", _event("使用者上週三看過醫生"))
    assert kept["expires_at"] is None                           # no upcoming day named
    _, routine = _save(tmp_path / "routine", "我每天早上七點散步，明天也會去",
                       _candidate(memory_type="routine", content="使用者每天早上散步", source_turn_index=1))
    assert routine["expires_at"] is None


def test_the_model_resolves_relative_days_from_when_the_turn_was_said(tmp_path):
    seen = []

    def extractor(text, *, now, **kwargs):
        seen.append(now)
        return []

    # Said at 23:50 Taipei (kept in the outbox as UTC), extracted after a restart the next morning.
    said = datetime(2026, 10, 3, 23, 50, tzinfo=NOW.tzinfo).astimezone(timezone.utc)
    extract_pending_memories(["[第1輪]"], store=_store(tmp_path), now=datetime(2026, 10, 4, 9, 0, tzinfo=NOW.tzinfo),
                             source_turns=(MemorySourceTurn("明天要回診", said),), extractor=extractor)
    assert [value.astimezone(NOW.tzinfo).date() for value in seen] == [date(2026, 10, 3)]
