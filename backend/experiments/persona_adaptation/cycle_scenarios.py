"""Deterministic scenarios. Each assertion checks the complete simulated handoff."""
from datetime import timedelta
from dataclasses import replace

from experiments.persona_adaptation import chat_cycle as C
from experiments.persona_adaptation.cycle_benchmark import START, make_manager, open_session, profile_for, ready, step


def scenarios():
    result = {}
    def save(name, manager):
        result[name] = {"final_state":manager.state.value, "submissions":manager.submitted, "timeline":manager.log}

    manager = make_manager()
    step(manager,86400)
    assert manager.state == C.State.AI_IDLE
    manager.receive("old",20)
    fixed_due = manager.due_at
    for i in range(20):
        step(manager,30)
        manager.receive(f"in{i}",18)
        manager.receive(f"in{i}",18)
    assert manager.due_at == fixed_due
    manager.advance(fixed_due)
    task = ready(manager)
    assert len(task.message_ids)==21 and manager.start_reply((14,)) is None
    assert manager.submit(task,0) and not manager.submit(task,0)
    save("burst_and_duplicate_schedule",manager)

    manager = make_manager(C.Behavior(300,200,10800,14))
    open_session(manager)
    opened, deadline = manager.now, manager.deadline
    count=0
    while manager.now+timedelta(minutes=5) < deadline:
        if count:
            step(manager,180)
            manager.receive(f"near_limit_{count}",20)
            step(manager,8)
        assert manager.submit(ready(manager),0)
        count += 1
    manager.advance(deadline-timedelta(seconds=10))
    manager.receive("too_late",35)
    step(manager,8)
    assert manager.start_reply((35,)) is None
    manager.advance(deadline)
    assert manager.state==C.State.AI_COOLDOWN
    assert (manager.last_end-opened).total_seconds()==10800 and count>10
    step(manager,10)
    manager.receive("next_session",10)
    assert manager.due_at == deadline+timedelta(seconds=300)
    save("long_conversation_hard_limit_and_cooldown_anchor",manager)

    for intent in ("pause","close"):
        manager=make_manager()
        open_session(manager)
        task=ready(manager)
        manager.receive("stop",8,intent)
        assert not manager.submit(task,0)
        step(manager,7200)
        assert manager.state==C.State.AI_COOLDOWN
        if intent=="pause":
            manager.receive("ordinary",9)
            assert manager.state==C.State.AI_COOLDOWN
            manager.receive("resume",9,"continue")
            assert manager.state==C.State.AI_WAITING
        else:
            manager.receive("restart_after_close", 20)
            manager.advance(max(manager.due_at, manager.now + timedelta(seconds=manager.config.batch_quiet)))
            assert manager.submit(ready(manager), 0)
        save(f"immediate_{intent}",manager)

    manager=make_manager()
    open_session(manager)
    assert manager.submit(ready(manager),0)
    step(manager,manager.config.idle_timeout)
    assert manager.state==C.State.AI_COOLDOWN
    save("senior_stops_responding",manager)

    manager=make_manager()
    manager.receive("initial",25)
    manager.human_typing()
    step(manager,3800)
    assert manager.state==C.State.HUMAN_TYPING
    manager.human_takeover()
    manager.human_stopped_typing()
    manager.permissions(enabled=False,authorized=True)
    manager.permissions(enabled=True,authorized=True)
    manager.receive("new",25)
    assert manager.state==C.State.HUMAN_ACTIVE and not manager.pending
    manager.resume_by_human()
    assert manager.state==C.State.AI_IDLE
    save("human_intervention_in_waiting",manager)

    manager=make_manager()
    open_session(manager)
    task=manager.start_reply((30,))
    manager.human_typing()
    step(manager,30)
    assert not manager.generated(task) and not manager.submit(task,0)
    manager.human_stopped_typing()
    assert manager.state==C.State.AI_ACTIVE
    r=ready(manager)
    assert r.id != task.id and manager.submit(r,0)
    save("human_typing_during_generation",manager)

    manager=make_manager()
    open_session(manager)
    task=ready(manager)
    manager.human_sent()
    assert not manager.submit(task,0)
    save("human_message_at_submission_boundary",manager)

    manager=make_manager()
    open_session(manager)
    task=ready(manager,(25,20,10))
    assert manager.submit(task,0) and not manager.submit(task,1)
    manager.advance(manager.task_due)
    assert manager.submit(task,1)
    manager.human_typing()
    step(manager,90)
    assert not manager.submit(task,2)
    manager.human_stopped_typing()
    assert not manager.pending
    save("human_intervention_between_segments",manager)

    for intent in ("emergency","human_required"):
        for active in (False,True):
            manager=make_manager()
            if active:
                open_session(manager)
                task=ready(manager)
            else:
                manager.receive("initial",20)
                task=None
            assert manager.state in (C.State.AI_ACTIVE,C.State.AI_WAITING)
            manager.receive("urgent",16,intent)
            assert manager.state==C.State.HUMAN_REQUIRED
            assert not manager.pending and manager.task is None and (not task or not manager.submit(task,0))
            manager.receive("normal",20)
            assert manager.state==C.State.HUMAN_REQUIRED
            save(f"{intent}_{'active' if active else 'waiting'}",manager)

    for enabled,authorized,name in ((True,False,"revoked"),(False,True,"disabled")):
        manager=make_manager()
        open_session(manager)
        task=ready(manager,(30,20))
        manager.permissions(enabled=enabled,authorized=authorized)
        assert not manager.submit(task,0)
        manager.receive("new",50)
        assert manager.state==C.State.DISABLED and not manager.pending
        manager.permissions(enabled=True,authorized=True)
        assert manager.state==C.State.AI_IDLE and not manager.pending
        save(name,manager)

    manager=make_manager()
    open_session(manager)
    task=manager.start_reply((20,))
    step(manager,80)
    finished_at=manager.now
    assert manager.generated(task)
    assert manager.task_due==finished_at
    assert manager.submit(task,0)
    save("generation_latency_not_counted_twice",manager)

    manager = make_manager(config=replace(C.Settings(), quiet_hours=(22, 7)))
    manager.advance(START + timedelta(hours=12, minutes=50))  # 21:50
    manager.receive("after_quiet", 25)
    due = manager.due_at
    assert due.astimezone(C.TZ).hour == 7
    step(manager, 1200)
    manager.receive("same_window", 10)
    assert manager.due_at == due and manager.state == C.State.AI_WAITING
    manager.advance(due)
    assert manager.submit(ready(manager), 0)
    save("overnight_quiet_hours_keep_first_anchor", manager)

    manager = make_manager(C.Behavior(300, 200, 7200, 14),
                           replace(C.Settings(), quiet_hours=(22, 7)))
    manager.advance(START + timedelta(hours=12, minutes=40))  # 21:40
    open_session(manager)
    task = ready(manager, (25, 20))
    assert manager.submit(task, 0)
    manager.receive("new_pending", 18)
    boundary = manager.scheduler.next_quiet_start(manager.now)
    manager.advance(boundary)
    assert manager.state == C.State.AI_WAITING
    assert not manager.submit(task, 1) and not manager.generated(task)
    manager.advance(manager.due_at)
    replacement = ready(manager)
    assert replacement.message_ids == ("new_pending",)
    assert manager.submit(replacement, 0)
    save("quiet_boundary_cancels_segments_and_keeps_unanswered", manager)

    manager = make_manager(C.from_profile({}, session_count=1, history_seconds=90))
    open_session(manager)
    assert manager.scheduler.profile.confidence["frequency"] == "low"
    assert manager.scheduler.profile.confidence["typing"] == "low"
    assert manager.submit(ready(manager), 0)
    save("low_confidence_uses_configured_defaults", manager)

    manager = make_manager(config=replace(C.Settings(), quiet_hours=(22, 7)))
    manager.advance(START + timedelta(hours=14))  # 23:00
    manager.receive("priority", 20, "emergency")
    assert manager.state == C.State.HUMAN_REQUIRED and manager.due_at is None
    save("emergency_bypasses_quiet_hours", manager)

    for cadence in (1, 2, 4):
        manager = make_manager(profile_for(cadence, 90, 140, False, "M2"))
        assert manager.scheduler.profile.sessions_per_week >= 42
        assert manager.scheduler.band.name == "frequent"
        open_session(manager)
        assert manager.submit(ready(manager), 0)
        save(f"chat_every_{cadence}_hours", manager)

    return result
