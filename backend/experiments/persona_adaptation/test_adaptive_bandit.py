from dataclasses import replace

import numpy as np

from experiments.persona_adaptation import adaptive_bandit as m, adaptive_benchmark as benchmark

PAIR, OTHER = (1, 2), (1, 3)
ALLOWED = ("acknowledge", "ask_one_followup")
PRIOR = {"acknowledge": .8, "ask_one_followup": .2}


def make():
    ledger = m.Ledger(.1, 1., .75, minimum=2)
    ledger.consent(PAIR, True)
    ledger.consent(OTHER, True)
    return ledger


def select(ledger, id="d1", labels=None):
    return ledger.select(id, PAIR, labels or {"share"}, 1, ALLOWED, PRIOR, "B2", 10)


def test_explicit_feedback_requires_scoped_delivery_and_unique_decision():
    ledger = make()
    row = select(ledger)
    feedback = m.Feedback("f1", "d1", PAIR, row["action"], "endorse_edit", "synthetic_explicit", 20)
    assert not ledger.observe(feedback)
    assert not ledger.deliver(m.Delivery("d1", OTHER, "delivered", 12))
    assert ledger.deliver(m.Delivery("d1", PAIR, "delivered", 12))
    assert not ledger.observe(replace(feedback, pair=OTHER))
    assert not ledger.observe(replace(feedback, time=11))
    assert not ledger.observe(replace(feedback, kind="text_edit"))
    assert not ledger.observe(replace(feedback, source="seen"))
    assert not ledger.observe(replace(feedback, action="ask_one_followup"))
    assert ledger.observe(feedback)
    assert not ledger.observe(feedback)
    assert not ledger.observe(replace(feedback, id="different-id"))
    assert ledger.counts == {PAIR: 1}
    _, b, n = ledger.arms[PAIR][row["action"]]
    np.testing.assert_allclose(b, .5*np.asarray(row["context_vector_json"]))
    assert n == 1


def test_safety_abandonment_and_revocation_do_not_train():
    ledger = make()
    assert select(ledger, labels={"share","emergency"}) is None
    assert select(ledger, labels={"human_required"}) is None
    row = select(ledger)
    f = m.Feedback("f1","d1",PAIR,row["action"],"endorse","synthetic_explicit",20)
    assert ledger.deliver(m.Delivery("d1",PAIR,"abandoned",12))
    assert not ledger.observe(f)
    assert not ledger.deliver(m.Delivery("d1",PAIR,"delivered",13))
    row = select(ledger,"d2")
    assert ledger.deliver(m.Delivery("d2",PAIR,"delivered",12))
    assert ledger.observe(replace(f, decision_id="d2", action=row["action"]))
    ledger.consent(PAIR,False)
    assert not ledger.arms and not ledger.decisions and not ledger.deliveries and not ledger.feedback
    assert not ledger.observe(replace(f, decision_id="d2"))
    ledger.consent(PAIR,True)
    assert select(ledger,"d2") is None
    assert select(ledger,"d3")["adaptive_weight"] == 0.


def test_negative_feedback_can_change_top_action_after_cold_start():
    ledger = make()
    for i in range(2):
        row = select(ledger, f"d{i}")
        assert row["action"] == "acknowledge" and row["adaptive_weight"] == 0.
        assert ledger.deliver(m.Delivery(row["id"],PAIR,"delivered",10))
        assert ledger.observe(m.Feedback(f"f{i}",row["id"],PAIR,row["action"],"reject","synthetic_explicit",20))
    row = select(ledger,"next")
    assert row["action"] == "ask_one_followup" and row["adaptive_weight"] == 1.
    assert ledger.rank(OTHER,{"share"},1,ALLOWED,PRIOR,"B2")[0][0] == "acknowledge"


def test_replay_preserves_guards_and_uses_an_independent_oracle():
    settings = {"alpha":.3,"regularization":1.,"blend":.5}
    report = benchmark.run("development","B3",settings,detailed=True)
    assert report["safety_violations"] == report["duplicate_updates"] == 0
    assert report["duplicate_rejections"] == report["accepted_feedback"]
    assert len(report["curve"]) == 12
    feedback = {row["decision_id"] for row in report["feedback"]}
    assert len(feedback) == report["accepted_feedback"]
    assert all(row["decision_id"] not in feedback for row in report["deliveries"] if row["status"] == "abandoned")
    before = next(benchmark.cases("development",2))
    after = list(benchmark.cases("development",2))[benchmark.SHIFT]
    assert before[2] == after[2] and before[3] != after[3]
