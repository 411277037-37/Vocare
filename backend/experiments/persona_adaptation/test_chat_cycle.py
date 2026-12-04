from dataclasses import replace
from datetime import timedelta

import pytest

from experiments.persona_adaptation import chat_cycle as c
from experiments.persona_adaptation.cycle_benchmark import (
    START, compare_reply_models, make_manager, open_session, persona_trials, ready, step,
)
from experiments.persona_adaptation.cycle_scenarios import scenarios


def test_virtual_end_to_end_scenarios():
    result = scenarios()
    assert len(result) == 23
    assert len(result["human_intervention_between_segments"]["submissions"]) == 2
    assert result["human_message_at_submission_boundary"]["submissions"] == []
    for name in ("human_required_waiting", "human_required_active", "emergency_waiting", "emergency_active"):
        assert not result[name]["submissions"]
        assert result[name]["final_state"] == "HUMAN_REQUIRED"


@pytest.mark.parametrize("name,band", [("frequent","frequent"), ("one_hour","regular"),
    ("two_hours","occasional"), ("four_hours","rare"), ("daily_late","regular"), ("weekly_late","very_rare")])
def test_scheduler_limits_clamp_dates_even_weekly_reply(name,band):
    profiles=persona_trials("M2")
    item=profiles[name]
    limits=next(b for b in c.Settings().bands if b.name==band)
    assert item["band"]==band
    assert limits.wait[0] <= item["wait_seconds"] <= limits.wait[1]
    assert limits.duration[0] <= item["session_limit_seconds"] <= limits.duration[1]
    assert item["latency_seconds"]["min"] >= 30


def test_timezone_preference_respects_latest_and_first_anchor():
    manager=make_manager(c.Behavior(300,120,7200,14,(10,)))
    anchor=START+timedelta(minutes=50)  # 09:50 Asia/Taipei
    manager.advance(anchor)
    manager.receive("first",20)
    due=anchor+timedelta(minutes=10)
    assert manager.due_at==due
    step(manager,120)
    manager.receive("second",10)
    assert manager.due_at==due
    unavailable=make_manager(c.Behavior(300,120,7200,14,(22,)))
    unavailable.receive("first",20)
    assert unavailable.due_at==START+timedelta(minutes=5)


def test_timing_trust_uses_only_consent_and_sane_keyboard():
    manager=make_manager()
    rows=[]
    from types import SimpleNamespace
    for method,source,duration,owner in [
        ("keyboard","human",6000,1),("paste","human",2000,1),("voice","human",2000,1),
        ("mixed","human",2000,1),("unknown","human",2000,1),("keyboard","ai_generated",2000,1),
        ("keyboard","human",2000,9),("keyboard","human",900,1),
    ]:
        rows.append(SimpleNamespace(senior_id=1,family_member_id=owner,sender_role="family",content="您好，今天好些嗎",
                                    source=source,input_method=method,input_duration_ms=duration))
    values=c.keyboard_samples(rows,(1,1),timing_allowed=True)
    assert len(values)==1 and not c.keyboard_samples(rows,(1,1),timing_allowed=False)
    for values,consent,device in [(values,True,False),([80]*7,False,False),
                                  ([80]*7,True,True),([80]*6+[720]*4,True,False)]:
        profile=c.from_profile({},session_count=0,history_seconds=0,typing_values=values,
                               timing_allowed=consent,device_change_suspected=device)
        assert profile.typing_cpm is None and profile.confidence["typing"]=="low"
    assert c.from_profile({},session_count=0,history_seconds=0,typing_values=[80]*6+[700]).typing_cpm==80
    assert manager.config.default_typing_cpm==120


def test_minimum_delay_model_elapsed_and_segment_order():
    config=replace(c.Settings(), min_reply_gap=41, segment_gap=19)
    manager=make_manager(c.Behavior(1200,240,7200,14),config)
    open_session(manager)
    task=manager.start_reply((10,15))
    assert (task.theoretical_at-task.started_at).total_seconds()==41
    assert not manager.submit(task,0)
    step(manager,10)
    assert manager.generated(task)
    assert manager.task_due==task.started_at+timedelta(seconds=41)
    manager.advance(manager.task_due)
    assert not manager.submit(task,1)
    assert manager.submit(task,0) and not manager.submit(task,0)
    assert manager.task_due==manager.now+timedelta(seconds=19)
    assert not manager.submit(task,1)
    step(manager,19)
    assert manager.submit(task,1)


def test_batched_new_message_is_not_consumed_by_old_generation():
    manager=make_manager()
    open_session(manager)
    task=manager.start_reply((25,))
    manager.receive("second",14)
    manager.receive("third",18)
    step(manager,4)
    assert manager.generated(task)
    manager.advance(manager.task_due)
    assert manager.submit(task,0)
    follow=manager.start_reply((25,))
    assert follow.message_ids==("second","third")
    assert follow.theoretical_at>=manager.last_send+timedelta(seconds=30)


def test_generation_cannot_finish_after_session_limit():
    manager=make_manager(c.Behavior(300,200,7200,14))
    open_session(manager)
    deadline=manager.deadline
    manager.advance(deadline-timedelta(seconds=50))
    task=manager.start_reply((15,10))
    assert task is not None
    manager.advance(deadline-timedelta(seconds=6))
    assert not manager.generated(task)  # second bubble could not fit
    manager.advance(deadline)
    assert manager.state==c.State.AI_COOLDOWN and not manager.submit(task,0)


def test_compare_existing_reply_models():
    report=compare_reply_models()
    assert set(report)=={"M2","M3"}
    assert all(result["count"]==6 for result in report.values())


def test_quartiles_and_configurable_defaults():
    config = replace(c.Settings(), fallback_band="occasional", default_typing_cpm=100)
    uncertain = c.from_profile({}, session_count=2, history_seconds=604800, config=config)
    manager = make_manager(uncertain, config)
    open_session(manager)
    assert manager.scheduler.band.name == "occasional"
    assert manager.start_reply((100,)).theoretical_at > manager.now + timedelta(seconds=60)
    assert uncertain.typing_distribution == {}
    fitted = c.from_profile({}, session_count=5, history_seconds=604800,
                            typing_values=[60, 80, 100, 120, 140, 800])
    assert fitted.typing_distribution == {"n": 5, "p25": 80, "median": 100, "p75": 120}


def test_strategy_cannot_grant_action_and_silence_is_not_reward():
    from experiments.persona_adaptation.cycle_strategy import Context, Reward, select_allowed_action

    class Policy:
        def choose(self, context, allowed_actions):
            return "ask_one_followup"

    context = Context("life_update", 2)
    assert select_allowed_action(Policy(), context, ("acknowledge",)) is None
    assert select_allowed_action(Policy(), context, ()) is None
    assert select_allowed_action(Policy(), context, ("ask_one_followup",)) == "ask_one_followup"
    with pytest.raises(ValueError, match="explicit feedback"):
        Reward("acknowledge", "silence", "no_reply")
