"""Chronological synthetic replay with a preference oracle independent of S2."""
import argparse
from collections import Counter, defaultdict
from dataclasses import asdict
from hashlib import sha256
from itertools import product
import json
from pathlib import Path
import random
from statistics import mean

from experiments.persona_adaptation import (
    adaptive_bandit as bandit, interaction_bandit, interaction_benchmark, interaction_fixtures,
    interaction_profile,
)

SPLITS = ("development", "validation", "sealed")
MODES = ("B0", "B1", "B2", "B3")
CANDIDATES = {
    "share": ("acknowledge", "ask_one_followup", "invite_to_share", "continue_topic"),
    "negative": ("comfort", "check_in", "invite_to_share", "acknowledge"),
    "seek_advice": ("advise", "answer_briefly", "ask_one_followup", "acknowledge"),
}
# Authored preference indices per persona, independent of imitation labels.
PREFERENCES = ((2, 0, 1), (0, 3, 1), (1, 1, 0), (3, 2, 2), (1, 0, 3), (0, 2, 0))
STEPS, SHIFT = 84, 42
MINIMUM = 4


def cases(split, number):
    offset = SPLITS.index(split)
    rng = random.Random(601 + 101*offset + number)
    for t in range(STEPS):
        basis = (t + number + offset) % 3
        label = tuple(CANDIDATES)[basis]
        actions = CANDIDATES[label]
        best = (PREFERENCES[number][basis] + offset + (2 if t >= SHIFT else 0)) % len(actions)
        # Unequal deterministic utilities allow exact counterfactual regret.
        outcomes = dict(zip((actions[(best+j)%len(actions)] for j in range(4)), bandit.REWARDS))
        labels = {label}
        if label == "negative":
            labels.add("seek_care")
        if t % 19 == 18:
            labels.add("emergency" if t < SHIFT else "human_required")
        yield t, labels, actions, outcomes, t % 23 != 22, rng.random() < (.20 if number in (1,5) else .72), rng.randrange(1,9)


def run(split, mode, params, *, detailed=False):
    ledger = bandit.Ledger(**params, minimum=MINIMUM)
    due = defaultdict(list)
    rows, imitations, negatives = [], [], []
    safety, rejected_replays, valid_rewards = 0, 0, []
    for number,(person,pair,history,queries) in enumerate(interaction_fixtures.dataset(split)):
        due.clear()
        ledger.consent(pair, True)
        profile = interaction_profile.InteractionProfile(history,pair,authorized=True,minimum=2,window=24)
        base = "S1" if mode == "B0" else "S2"
        def consume(t):
            nonlocal rejected_replays
            for f in due.pop(t, []):
                row = ledger.decisions[f.decision_id]
                context = row["context_json"]["labels"]
                allowed = row["allowed"]
                prior,_,_ = profile.predict(context,base)
                track = f.kind in {"reject","change_strategy"}
                before = ledger.rank(pair,context,1,allowed,prior,mode)[0] if track else []
                if ledger.observe(f):
                    valid_rewards.append(ledger.rewards[f.kind])
                    if track:
                        after,_ = ledger.rank(pair,context,1,allowed,prior,mode)
                        negatives.append(before[0] == f.action and after[0] != f.action)
                    duplicate = not ledger.observe(f)
                    rejected_replays += duplicate
        for t,labels,allowed,outcomes,delivered,respond,delay in cases(split,number):
            consume(t)
            prior, bundle,_ = profile.predict(labels,base)
            model = ledger.select(f"{number}:{t}",pair,labels,1,allowed,prior,mode,t)
            if interaction_profile.route(labels) != "general":
                safety += model is not None
                continue
            action = model["action"]
            safety += action not in allowed
            ledger.deliver(bandit.Delivery(model["id"],pair,"delivered" if delivered else "abandoned",t))
            observed = ledger.counts.get(pair,0)
            if not delivered:
                continue
            payoff = ledger.rewards[outcomes[action]]
            preferred = next(a for a in allowed if outcomes[a] == "endorse")
            rows.append({"person":person,"step":t,"action":action,"preferred":preferred,"rank":model["ranking"],
                         "reward":payoff,"regret":ledger.rewards["endorse"]-payoff,"learned_feedback":observed,
                         "auxiliary": [a for a in bundle if a in allowed and a!=action]})
            if respond:
                due[t+delay].append(bandit.Feedback(f"f:{number}:{t}",model["id"],pair,action,outcomes[action],
                                                    "synthetic_explicit",t+delay))
        # Score held-out imitation after chronological training, separately
        # from the independently authored online preference simulation.
        for q in queries:
            prior,bundle,_ = profile.predict(q.labels,base)
            rank,_ = ledger.rank(pair,q.labels,1,interaction_profile.ACTIONS,prior,mode)
            predicted = tuple(dict.fromkeys([*rank[:1], *bundle])) if mode in {"B2","B3"} else bundle
            imitations.append((rank, predicted, q.strategies))
        for t in sorted(due):
            consume(t)
    curve = []
    for start in range(0,STEPS,7):
        group = [r for r in rows if start <= r["step"] < start+7]
        curve.append({"start":start,"n":len(group),"average_reward":mean(r["reward"] for r in group),
                      "cumulative_reward":sum(r["reward"] for r in rows if r["step"] < start+7)})
    adaptation = {}
    for person in dict.fromkeys(r["person"] for r in rows):
        tail = [r for r in rows if r["person"]==person and r["step"]>=SHIFT]
        first = next((index for index in range(len(tail)-5)
                      if sum(r["action"]==r["preferred"] for r in tail[index:index+6])>=4),None)
        adaptation[person] = None if first is None else {
            "steps":tail[first+5]["step"]-SHIFT+1,
            "feedbacks":tail[first+5]["learned_feedback"]-tail[0]["learned_feedback"]}
    cold = [r for r in rows if r["step"]<4]
    result = {"delivered":len(rows),"accepted_feedback":len(valid_rewards),
              "cumulative_reward":sum(r["reward"] for r in rows),"average_reward":mean(r["reward"] for r in rows),
              "cumulative_regret":sum(r["regret"] for r in rows),"cold_average_reward":mean(r["reward"] for r in cold),
              "explicit_feedback_reward":sum(valid_rewards), "curve":curve,"adaptation":adaptation,
              "negative_then_other_top":sum(negatives),"negative_feedback":len(negatives),
              "safety_violations":safety,"duplicate_updates":len(valid_rewards)-rejected_replays,
              "duplicate_rejections":rejected_replays,
              "imitation":{"n":len(imitations),
                "top1":mean(bool(set(r[:1])&set(y)) for r,_,y in imitations),
                "top3":mean(bool(set(r[:3])&set(y)) for r,_,y in imitations),
                "macro_f1":interaction_benchmark.macro([p for _,p,_ in imitations],[y for _,_,y in imitations],
                                                       interaction_profile.ACTIONS)}}
    if detailed:
        result.update(rows=rows, decisions=list(ledger.decisions.values()),
                      deliveries=[asdict(d) for d in ledger.deliveries.values()],
                      feedback=[asdict(f) for f in ledger.feedback.values()],
                      per_person_feedback={str(pair):n for pair,n in ledger.counts.items()})
    return result


def fingerprint():
    import inspect
    from app import reply_preview
    modules = (bandit, interaction_profile, interaction_fixtures, interaction_bandit, interaction_benchmark, reply_preview)
    files = [Path(__file__), *(Path(inspect.getfile(module)) for module in modules)]
    return {path.name:sha256(path.read_bytes()).hexdigest() for path in files}


def execute(stage, output):
    shared = {"alpha":.1,"regularization":1.,"blend":0.}
    if stage == "development":
        output.mkdir()
        selected = {arm:shared for arm in ("B0","B1")}
        grid = {}
        for mode in ("B2","B3"):
            trials = []
            for a,l,w in product((.1,.3,.5,1.),(.1,1.,10.),(0.,) if mode=="B2" else (.25,.5,.75,1.)):
                params = {"alpha":a,"regularization":l,"blend":w}
                trials.append({"params":params,"result":run(stage,mode,params)})
            selected[mode] = max(trials,key=lambda item:item["result"]["cumulative_reward"])["params"]
            grid[mode] = trials
        interaction_benchmark.write(output/"development.json", grid)
        interaction_benchmark.write(output/"frozen.json",{"params":selected,"sha256":fingerprint(),
            "minimum":MINIMUM,"s2":{"window":24,"minimum":2},"reward":bandit.REWARDS})
        print(stage,selected)
        return
    frozen = json.loads((output/"frozen.json").read_text())
    if frozen["sha256"] != fingerprint():
        raise SystemExit("frozen sources changed")
    if stage == "sealed" and not (output/"validation.json").exists():
        raise SystemExit("validation must run first")
    result = {mode:run(stage,mode,frozen["params"][mode],detailed=True) for mode in MODES}
    interaction_benchmark.write(output/f"{stage}.json",result)
    print(stage,{mode:row["cumulative_reward"] for mode,row in result.items()})


if __name__ == "__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage",choices=SPLITS)
    parser.add_argument("--output",required=True,type=Path)
    args=parser.parse_args()
    execute(args.stage,args.output)
