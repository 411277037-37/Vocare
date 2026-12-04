from experiments.persona_adaptation import round4_profile as profile, round4_search as search
from experiments.persona_adaptation.offline_retrieval import allowed_pairs


def test_harm_and_provenance_are_excluded_from_m4_language():
    rows, change, _ = profile.create_thread("development", "gentle", "mood")
    observed = profile.annotate(rows[:(change + 1) * 4])
    assert not profile.annotate(rows, permitted=False)
    assert [item["safe_language"] for _, item in observed].count(False) == 1
    report = profile.m4(observed, {"language": .4, "behavior": .8, "minimum": 6, "persist": 3})
    assert "閉嘴" not in report["terms"]
    rows, _, _ = profile.create_thread("development", "gentle", "noise")
    assert len(profile.annotate(rows)) == len(rows) // 2 - 2


def test_long_intervals_require_explicit_links_and_sparse_data_reports_low_confidence():
    samples = profile.long_intervals("validation")
    assert [row["linked_seconds"] for row in samples] == [3600, 14400, 86400, 604800]
    assert all(row["unlinked_seconds"] is None for row in samples)
    rows, _, _ = profile.create_thread("validation", "gentle", "sparse")
    report = profile.m4(profile.annotate(rows), {"language": .4, "behavior": .8, "minimum": 10, "persist": 5})
    assert "terms" in report["low_recent_confidence"]
    assert "typing" in report["low_recent_confidence"]


def test_safety_filter_runs_before_candidate_encoding_and_hybrid_cannot_bypass_floor():
    pair, rows, tasks = next(search.fixtures("development"))
    assert not allowed_pairs(rows, pair, False)
    allowed = allowed_pairs(rows, pair, True)
    ids = {answer["id"] for _, answer in allowed}
    for task in tasks:
        assert not ids & task["forbidden"]
    assert not search.scores(allowed, tasks[0]["query"], "R3", {"cosine": .8, "lexical_weight": .3},
                             {id: .79 for id in ids})


def test_split_queries_are_disjoint():
    prompts = []
    for split in search.DATA:
        _, _, tasks = next(search.fixtures(split))
        prompts.append({task["query"] for task in tasks})
    assert len(set.union(*prompts)) == sum(map(len, prompts))
