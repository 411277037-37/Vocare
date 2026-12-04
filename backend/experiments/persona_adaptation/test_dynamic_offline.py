from datetime import timedelta

from experiments.persona_adaptation import dynamic_offline as run, dynamic_profile as p, dynamic_search as r
from experiments.persona_adaptation.offline_retrieval import allowed_pairs

PARAMS = {"language_max": .78, "behavior_max": .90, "min_messages": 6, "min_sessions": 4, "persist": 3}


def observations(scenario):
    rows, meta, offsets, pair, change, old, new, alt, _ = p.make_trace("development","gentle",scenario)
    return p.extract(rows,meta,pair), change, old, new, alt


def test_stale_and_single_resumed_session_preserve_existing_style():
    data, change, _, _, _ = observations("gap")
    sessions = p.groups(data)
    initial = [item for session in sessions[:change] for item in session]
    before = p.dynamic(initial,PARAMS)
    stale = p.dynamic(initial,PARAMS,as_of=initial[-1][0]+timedelta(days=40))
    resumed = p.dynamic(initial+sessions[change],PARAMS)
    assert before["phrases"] == stale["phrases"] == resumed["phrases"]
    assert {row["confidence"] for row in resumed["diagnostics"].values()} == {"low"}
    assert before["generation_preferences"]["phrases"] == {"importance":"high","required_each_reply":False}


def test_burst_and_hostile_text_are_not_generation_targets():
    data, change, _, new, _ = observations("burst")
    sessions = p.groups(data)
    assert len(sessions[change]) == 23
    after = p.dynamic([item for session in sessions[:change+1] for item in session],PARAMS)
    assert after["phrases"].get(new,0) < .025
    data, change, *_ = observations("mood")
    unsafe = [row for _,row in data if not row["safe"]]
    assert len(unsafe) == 1
    after = p.dynamic([item for session in p.groups(data)[:change+3] for item in session],PARAMS)
    assert "閉嘴" not in after["terms"]


def test_topic_applicability_and_device_are_separate():
    data, _, _, _, alt = observations("topic")
    fit = p.dynamic(data,PARAMS)
    assert fit["phrase_applicability"][alt] == ["emotional"]
    assert fit["context_language"]["emotional"]["phrases"][alt] > 0
    assert alt not in fit["context_language"]["casual"]["phrases"]
    data, change, *_ = observations("device")
    assert any(row["typing"] is not None and not row["trusted_typing"] for _,row in data)
    after = p.dynamic([item for session in p.groups(data)[:change+5] for item in session],PARAMS)
    assert after["typing"]["median"] < 110


def test_dual_labels_and_sources():
    pair, history, queries = next(r.corpus("validation"))
    assert not allowed_pairs(history,pair,False)
    allowed = {b["id"] for _,b in allowed_pairs(history,pair,True)}
    assert all(not allowed & q["disallowed_ids"] for q in queries)
    cross = next(q for q in queries if q["kind"]=="cross_topic")
    contrast = next(q for q in queries if q["kind"]=="same_topic_other_intent")
    assert not cross["topic_ids"] and cross["interaction_ids"]
    assert contrast["topic_ids"] - contrast["interaction_ids"]
    assert contrast["acceptable_ids"] == contrast["topic_ids"] & contrast["interaction_ids"]


def test_long_delays():
    rows=run.long_intervals()
    assert [row["linked_seconds"] for row in rows]==[3600,7200,14400,86400,604800]
    assert all(row["unlinked_seconds"] is None for row in rows)


def test_admitted_retrieval_text_and_queries_do_not_cross_splits():
    seen = set()
    for split in r.CORPUS:
        current = set()
        for pair, history, queries in r.corpus(split):
            for inbound, outbound in allowed_pairs(history, pair, True):
                current.update((inbound["content"], outbound["content"]))
            current.update(query["query"] for query in queries)
        assert not seen & current
        seen.update(current)
