import numpy as np
import pytest

from experiments.persona_adaptation import nonstationary_bandit as m, nonstationary_benchmark as bench
from experiments.persona_adaptation.adaptive_bandit import Delivery, Feedback

PAIR = (11,22)


def admit(ledger, id, delivered, arrive):
    row = ledger.select(str(id),PAIR,{"share"},1,("acknowledge",),{"acknowledge":1.},"B2",delivered)
    assert ledger.deliver(Delivery(row["id"],PAIR,"delivered",delivered))
    f = Feedback(f"f{id}",row["id"],PAIR,row["action"],"endorse","synthetic_explicit",arrive)
    assert ledger.observe(f)
    assert not ledger.observe(f)
    return np.asarray(row["context_vector_json"])


def test_elapsed_discount_uses_delivery_age_but_leaves_ridge_unchanged():
    learner = m.NonstationaryLedger("C2",alpha=.1,regularization=.1,minimum=4,gamma=.9,clock="time",time_unit=24)
    learner.consent(PAIR,True)
    vector = admit(learner,1,0,48)
    learner._tick(PAIR,72)
    a,b,_ = learner._arm(PAIR,"acknowledge")
    np.testing.assert_allclose(a,.1*np.eye(len(vector))+.9**3*np.outer(vector,vector))
    np.testing.assert_allclose(b,.9**3*vector)
    assert np.linalg.eigvalsh(a).min() == pytest.approx(.1)


def test_event_decay_ignores_wall_time_and_counts_only_valid_arrivals():
    learner = m.NonstationaryLedger("C2",alpha=.1,regularization=1.,minimum=4,gamma=.9,clock="events")
    learner.consent(PAIR,True)
    x=admit(learner,1,0,48)
    admit(learner,2,49,51)
    learner._tick(PAIR,1000)
    a,b,_=learner._arm(PAIR,"acknowledge")
    np.testing.assert_allclose(a,np.eye(len(x))+1.9*np.outer(x,x))
    np.testing.assert_allclose(b,1.9*x)


def test_window_counts_valid_arrivals_and_revocation_clears_state():
    learner = m.NonstationaryLedger("C3",alpha=.1,regularization=1.,minimum=4,window=8)
    learner.consent(PAIR,True)
    for i in range(10):
        admit(learner,i,2*i,2*i+1)
    assert learner.window_span(PAIR)=={"count":8,"arrival_hours":[5,19],"delivery_hours":[4,18]}
    _,b,n=learner._arm(PAIR,"acknowledge")
    assert n==8 and b[0]==8
    learner.consent(PAIR,False)
    assert learner.window_span(PAIR) is None and PAIR not in learner.times
    assert learner.select("new",PAIR,{"share"},1,("acknowledge",),{},"B2",22) is None


def test_replay_and_unchanged_counterfactual():
    result=bench.run("development","C3",dict(alpha=.1,regularization=1.,minimum=4,window=8),True)
    assert result["metrics"]["traces"]==16
    assert result["metrics"]["safety"]["mean"]==result["metrics"]["duplicate_updates"]["mean"]==0
    assert set(result["curves"])==set(bench.SCENARIOS)
    assert all(t["window"]["count"]<=8 for t in result["traces"])
