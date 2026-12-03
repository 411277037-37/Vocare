"""Blind human-rating package for CareScore (PROTOCOL.md §5). Builds files only; it rates nothing and fills nothing.

    $PY evaluation/remediation/carescore_blind_pack.py

Items come from the second-stage CareScore run (results/carescore/holdout/results.json, configurations "full" and
"rule_baseline"): every decision point where the two differ on the first turn they differ in a scenario (the earlier
turns are then identical, so the shown history is the same for both), plus a fixed share of points where they agree
(calibration). Option 甲/乙 order is random (seed 20261204); which system made which option is only in key/.
"""
from __future__ import annotations

import csv
import json
import random
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
DATA = REPO / "evaluation/extended/data/carescore_ablation_v1.json"
RESULTS = REPO / "docs/final-research/extended-evaluation/results/carescore/holdout/results.json"
OUT = REPO / "docs/final-research/final-remediation/human-eval"
SEED = 20261204


def when(minutes: int) -> str:
    day, rest = divmod(minutes, 24 * 60)
    hour, minute = divmod(10 * 60 + rest, 60)
    day += hour // 24
    return f"第 {day + 1} 天 {hour % 24:02d}:{minute:02d}"


def said(days: float) -> str:
    return "今天稍早" if days < 1 else f"{days:g} 天前"


def describe_action(turn, memories) -> str:
    if not turn["triggered"]:
        return "不主動提起任何記得的事，正常回應長者這句話。"
    content = memories[turn["memory"]]["content"].replace("使用者", "您")
    return f"回應後主動關心一件記得的事：「{content}」（例如問現在怎麼樣了）。"


def main():
    scenarios = {s["id"]: s for s in json.loads(DATA.read_text())["scenarios"]}
    results = json.loads(RESULTS.read_text())["results"]
    by = {(r["id"], r["config"]): r for r in results}
    rng = random.Random(SEED)
    differ, agree = [], []
    for sid, scenario in scenarios.items():
        full, rule = by[(sid, "full")], by[(sid, "rule_baseline")]
        for index, (a, b) in enumerate(zip(full["turns"], rule["turns"])):
            same = (a["triggered"] == b["triggered"]) and (a["memory"] == b["memory"])
            if not same:
                differ.append((sid, index, a, b))
                break  # later turns follow different histories
        else:
            first = full["turns"][0]
            agree.append((sid, 0, first, rule["turns"][0]))
    rng.shuffle(agree)
    picked = differ + agree[: max(8, len(differ) // 5)]
    rng.shuffle(picked)
    items, key = [], []
    for number, (sid, index, a, b) in enumerate(picked, 1):
        scenario = scenarios[sid]
        memories = scenario["memories"]
        remembered = "；".join(f"{m['content'].replace('使用者', '長者')}（{said(m['said_days_ago'])}說的）" for m in memories)
        parts = []
        for t, done in zip(scenario["turns"][:index], by[(sid, "full")]["turns"][:index]):  # identical in both systems
            part = f"[{when(t['minutes'])}] 長者：「{t['text']}」" + ("（這次對話一開始）" if t["opening"] else "")
            if done["triggered"]:
                part += f" → AI 回應後主動關心了：「{memories[done['memory']]['content'].replace('使用者', '您')}」"
            parts.append(part)
        history = " ／ ".join(parts)
        now = scenario["turns"][index]
        options = [("CareScore", a), ("固定規則", b)]
        rng.shuffle(options)
        item_id = f"I{number:03d}"
        items.append({"編號": item_id, "AI 記得的事": remembered, "之前的對話": history or "（無）",
                      "長者現在說": f"[{when(now['minutes'])}] 「{now['text']}」",
                      "甲": describe_action(options[0][1], memories), "乙": describe_action(options[1][1], memories),
                      "哪一個比較恰當（甲／乙／差不多）": "", "甲的恰當程度（1–5）": "", "乙的恰當程度（1–5）": "",
                      "理由（選填）": "", "評分者代號": ""})
        key.append({"編號": item_id, "甲": options[0][0], "乙": options[1][0], "情境": sid, "輪次": index,
                    "類別": scenario["category"], "兩者相同": options[0][1]["triggered"] == options[1][1]["triggered"]
                    and options[0][1]["memory"] == options[1][1]["memory"]})
    OUT.mkdir(parents=True, exist_ok=True)
    (OUT / "key").mkdir(exist_ok=True)
    with (OUT / "items.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(items[0]))
        writer.writeheader()
        writer.writerows(items)
    with (OUT / "key" / "key.csv").open("w", encoding="utf-8-sig", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=list(key[0]))
        writer.writeheader()
        writer.writerows(key)
    print("items", len(items), "differ", len(differ), "agree (calibration)", len(items) - len(differ))


if __name__ == "__main__":
    main()
