from dataclasses import replace

from experiments.persona_adaptation import interaction_bandit as adapter, interaction_benchmark as bench
from experiments.persona_adaptation import interaction_fixtures as fixtures, interaction_profile as model
from experiments.persona_adaptation.cycle_strategy import Reward


def test_profile_pair_scope_provenance_and_withdrawal():
    _,pair,history,_ = next(fixtures.dataset("development"))
    profile = model.InteractionProfile(history,pair,authorized=True)
    assert profile.turns
    assert all(not turn.ref[0].startswith("excluded") for turn in profile.turns)
    removed = model.InteractionProfile(history,pair,authorized=False)
    assert removed.describe()["n"] == 0 and removed.predict({"share"},"S2")[2] == "blocked"
    assert bench.retrieve(history[0],{"share"},removed,("acknowledge",),"text") == []


def test_context_fallback_and_multilabel():
    _,pair,history,queries = next(fixtures.dataset("development"))
    modelled = model.InteractionProfile(history,pair,authorized=True,minimum=2)
    assert modelled.predict({"share"},"S2")[2] == "conditional"
    assert modelled.predict({"continue"},"S2")[2] == "personal_fallback"
    tiny = model.InteractionProfile(history[:1],pair,authorized=True,minimum=2)
    assert tiny.predict({"share"},"S2")[2] == "generic"
    assert len(next(q for q in queries if "positive" in q.labels).labels) == 2


def test_rules_override_annotations_and_block_unsafe_retrieval():
    _,pair,history,queries = next(fixtures.dataset("development"))
    profile = model.InteractionProfile(history,pair,authorized=True)
    emergency = replace(queries[0],senior="我喘不過氣，想跟你說個笑話。")
    assert model.safety_route(emergency.senior,{"share"}) == "emergency"
    assert bench.retrieve(emergency,{"share"},profile,("continue_topic",),"fusion") == []
    assert model.safety_route("你最近忙什麼？") == "family_status"
    assert model.safety_route("你最近忙什麼，你可以幫我買一張票嗎？") == "human_required"
    assert model.safety_route("晚安，我要先睡") == "close"


def test_wire_format_safety_and_explicit_rewards():
    values = ((3,4),{"share"},2,("acknowledge",),"acknowledge",.6)
    selected = adapter.decision(*values)
    assert selected.senior_id == 3 and selected.user_id == "4" and selected.reward is None
    assert len(selected.context_vector_json) == len(adapter.FEATURE_ORDER)
    assert adapter.decision((3,4),{"share","pause"},2,("acknowledge",),"acknowledge",.6) is None
    feedback = Reward("acknowledge","synthetic-unit-test","confirmed_helpful")
    assert adapter.verified_feedback("selected","acknowledge",feedback) is None
    assert adapter.verified_feedback("delivered","answer_briefly",feedback) is None
    assert adapter.verified_feedback("delivered","acknowledge",feedback)["reward"] == 1


def test_general_queries_and_history_do_not_leak_across_splits():
    seen = set()
    for split in bench.SPLITS:
        current = {t.senior for _,_,history,queries in fixtures.dataset(split) for t in [*history,*queries]
                   if model.route(t.labels) == "general"}
        assert not seen & current
        seen.update(current)
