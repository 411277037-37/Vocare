"""Historical Profile comparison and fictional scheduler timelines."""
import argparse
from datetime import datetime, timedelta, timezone
import json
from math import ceil
from pathlib import Path
from statistics import median

from app import conversation_analysis as production
from app.models import Message
from experiments.persona_adaptation import chat_cycle as C, dynamic_profile as dynamic
from experiments.persona_adaptation import offline_adaptation as base

START = datetime(2026, 11, 1, 1, tzinfo=timezone.utc)
EXAMPLES = (
    ("frequent", 6, 1200, 240), ("one_hour", 24, 3600, 140),
    ("two_hours", 72, 7200, 105), ("four_hours", 120, 14400, 80),
    ("daily_late", 24, 86400, 60), ("weekly_late", 168, 604800, 40),
    ("unreliable_device", 24, 3600, 700),
)


def make_manager(profile=None, config=C.Settings()):
    return C.SessionManager(START, C.SessionScheduler(profile or C.Behavior(), config))


def step(manager, seconds):
    manager.advance(manager.now + timedelta(seconds=seconds))


def open_session(manager):
    manager.receive("m1", 35)
    manager.advance(manager.due_at)


def ready(manager, lengths=(36,), generation_seconds=4):
    task = manager.start_reply(lengths)
    assert task is not None
    step(manager, generation_seconds)
    assert manager.generated(task)
    manager.advance(manager.task_due)
    return task


def history(spacing_hours, delay, speed):
    pair = (500, 600)
    rows = []
    for n in range(max(12, ceil(168 / spacing_hours) + 1)):
        # Long replies may coincide with the next inbound, so the fixture
        # is sorted before it reaches the production statistics.
        started = START + timedelta(hours=n * spacing_hours)
        for j, (role, content, ts, method) in enumerate((
            ("senior", "今天在窗邊看到小花開了。", started, "unknown"),
            ("family", "這朵小花看起來真好，後來又看到什麼呢？",
             started + timedelta(seconds=delay), "keyboard"),
            ("senior", "花離窗台很近。", started + timedelta(seconds=delay + 40), "unknown"),
        )):
            rows.append(Message(id=3*n+j+1, senior_id=pair[0], family_member_id=pair[1],
                                sender_role=role, source="human", content=content, created_at=ts,
                                input_method=method, reply_to_message_id=3*n+1 if j == 1 else None,
                                input_duration_ms=max(1000, round(len(content)*60000 / speed)) if j == 1 else None))
    return sorted(rows,key=lambda row:(row.created_at,row.id)),pair


def compare_reply_models():
    # Compare both estimators on the same previously authored fictional
    # routine traces. Preserve their documented parameters and target.
    result = {}
    data = [row for row in dynamic.workloads("sealed") if row[1] == "routine"]
    for method in ("M2","M3"):
        scored = dynamic.run_cases(data, method, dynamic.BASELINES[method])
        reached = [row["behavior_latency"]["reply"] for row in scored if row["behavior_latency"].get("reply")]
        errors = [row["behavior_error"]["reply"] for row in scored]
        result[method] = {"median_error_seconds":median(errors), "reached":len(reached), "count":len(scored),
                          "median_sessions":median(x["sessions"] for x in reached) if reached else None}
    return result


def profile_for(spacing, delay, speed, device, reply_method):
    rows,pair = history(spacing,delay,speed)
    profile = production.analyze(rows,timing_allowed=True,include_unknown=False)
    observations = base.observations(rows,pair,authorized=True,timing_allowed=True)
    explicit = base.profile(observations,reply_method,dynamic.BASELINES[reply_method]).get("reply", {})
    stamps = [stamp for stamp,_ in observations]
    sessions = 1 + sum((later-earlier).total_seconds() > production.SESSION_GAP for earlier,later in zip(stamps,stamps[1:]))
    return C.from_profile(profile, session_count=sessions, history_seconds=(stamps[-1]-stamps[0]).total_seconds(),
                          explicit_reply=explicit, typing_values=C.keyboard_samples(rows,pair,timing_allowed=True),
                          device_change_suspected=device)


def distribution(delays):
    ordered = sorted(delays)
    return {"n":len(delays),"min":ordered[0],"median":median(ordered),
            "p90":ordered[(9*len(ordered)-1)//10],"max":ordered[-1]}


def persona_trials(reply_method):
    output = {}
    for name, spacing, incoming_delay, speed in EXAMPLES:
        profile = profile_for(spacing,incoming_delay,speed,name=="unreliable_device",reply_method)
        manager = make_manager(profile)
        open_session(manager)
        first_time = manager.now
        waits, arrival_waits = [], []
        for turn in range(10):
            if turn:
                step(manager,35)
                manager.receive(f"turn{turn}",20+turn*9)
                step(manager,manager.config.batch_quiet)
            arrived = next(iter(manager.pending.values()))[0]
            task = ready(manager,(18+turn*9,),generation_seconds=5 if turn%3 else 24)
            assert manager.submit(task,0)
            waits.append((manager.now-task.started_at).total_seconds())
            arrival_waits.append((manager.now-arrived).total_seconds())
        output[name] = {"history_reply_seconds":incoming_delay,"spacing_hours":spacing,
                        "band":manager.scheduler.band.name,
                        "wait_seconds":(first_time-START).total_seconds(),
                        "session_limit_seconds":manager.scheduler.duration,
                        "speed_cpm":profile.typing_cpm or manager.config.default_typing_cpm,
                        "confidence":profile.confidence,"typing_distribution":profile.typing_distribution,
                        "explicit_reply_distribution":profile.reply_distribution,
                        "independent_sessions":profile.independent_sessions,
                        "sessions_per_week":profile.sessions_per_week,
                        "latency_seconds":distribution(waits),
                        "arrival_to_first_bubble_seconds":distribution(arrival_waits),"timeline":manager.log}
    return output


if __name__ == "__main__":
    from experiments.persona_adaptation.cycle_scenarios import scenarios
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    comparison=compare_reply_models()
    chosen=min(comparison,key=lambda name:(-comparison[name]["reached"],comparison[name]["median_error_seconds"]))
    result={"selection":comparison,"selected_reply_model":chosen,"language_candidate":"M4",
            "personas":persona_trials(chosen),"scenarios":scenarios()}
    with args.output.open("x",encoding="utf8") as f:
        json.dump(result,f,ensure_ascii=False,indent=2,allow_nan=False)
        f.write("\n")
    print(f"{len(result['personas'])} behavior profiles; {len(result['scenarios'])} scenario timelines")
