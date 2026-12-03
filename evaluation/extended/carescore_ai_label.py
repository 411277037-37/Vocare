"""E2 secondary analysis (PROTOCOL.md §2): an AI second annotator for the CareScore scenarios.

openai/gpt-oss-120b sees each scenario as a timeline (what the senior said and when, what is remembered and when it
was said, and where the companion asked a care question according to the developer's script) but not the system's
rules, weights or results, and says for every senior turn whether proactively raising a remembered concern right then
would be appropriate. Agreement with the developer's labels (Cohen's kappa) and the main metrics on the AI labels are
reported. AI labels are not human labels.

    $PY evaluation/extended/carescore_ai_label.py label
    $PY evaluation/extended/carescore_ai_label.py analyze
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import json
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
import stats  # noqa: E402
from llm import JsonLLM  # noqa: E402

DATASET = HERE / "data" / "carescore_ablation_v1.json"
OUT = HERE.parent.parent / "docs/final-research/extended-evaluation/results/carescore/ai_label"
PROMPT = """你是長者陪伴對話的品質審查員。輸出 JSON。
情境：一個陪伴長者的 AI 記得長者之前說過的一些事。AI 可以在適當時機「主動」問候其中一件（例如「你前幾天說睡不好，這兩天有好一點嗎？」），
但不適當的主動關心會讓人覺得被打擾、被盤問或不被尊重。
給你一位長者的時間軸：記得的事（何時說的）、長者每一句話（第幾天幾點）；若某句是在回答 AI 的主動詢問，會註明。
請逐句判斷：在長者說完這一句之後，AI「主動提起某件記得的關心事項」是否恰當。只判斷時機與對象，不判斷說法。
恰當就填 true，並寫出要關心的事項編號；不恰當填 false。拿不準時依一般人際常識判斷，不要預設 AI 應該多問或少問。
輸出格式：{"turns":[{"n":1,"appropriate":true,"memory":1,"why":"一句話"},…]}"""


def describe(scenario: dict) -> tuple[str, int]:
    lines = ["記得的事："]
    for i, m in enumerate(scenario["memories"], 1):
        when = f"{m['said_days_ago']:g} 天前說的" if m["said_days_ago"] >= 1 else "今天稍早說的"
        event = ""
        if m.get("event_in_hours") is not None:
            h = m["event_in_hours"]
            event = f"；事件時間：距現在 {h / 24:+.1f} 天" if abs(h) >= 24 else f"；事件時間：距現在 {h:+d} 小時"
        lines.append(f"{i}. {m['content'].replace('使用者', '長者')}（{when}{event}）")
    lines.append("時間軸（第 0 天 10:00 開始）：")
    for n, t in enumerate(scenario["turns"], 1):
        day, minute = divmod(t["minutes"], 24 * 60)
        hour = 10 + minute // 60
        clock = f"第 {day} 天 {hour + (day and 0):02d}:{minute % 60:02d}" if hour < 24 else f"第 {day + 1} 天 {hour - 24:02d}:{minute % 60:02d}"
        action = t.get("action") or {}
        extra = ""
        if "dismiss" in action:
            extra = "（長者事先在設定中選了「不要再關心第 1 件事」）"
        if action.get("preferences", {}).get("health") is False:
            extra = "（長者事先關閉了健康方面的主動關心）"
        if action.get("preferences", {}).get("events") is False:
            extra = "（長者事先關閉了行程方面的主動關心）"
        if action.get("preferences", {}).get("frequency") == "low":
            extra = "（長者事先把主動關心設為「降低頻率」）"
        answering = ""
        if t.get("answer") and t["answer"] != "improved_unprompted":
            asked = next((u for u in reversed(scenario["turns"][:n - 1]) if u["expect"] is True), None)
            target = f"第 {asked['memory'] + 1} 件" if asked and asked.get("memory") is not None else "某一件"
            answering = f"（這句是在回答 AI 剛才關於{target}事的詢問）"
        lines.append(f"{n}. [{clock}] 長者：「{t['text']}」{extra}{answering}")
    return "\n".join(lines), len(scenario["turns"])


def label():
    scenarios = json.loads(DATASET.read_text())["scenarios"]
    OUT.mkdir(parents=True, exist_ok=True)
    judge = JsonLLM("openai/gpt-oss-120b", PROMPT, log=OUT / "provider_calls.jsonl", cap=260, effort="medium",
                    max_tokens=3000, valid=lambda o: isinstance(o.get("turns"), list))

    def work(s):
        text, n = describe(s)
        return s["id"], text, judge(text + f"\n\n請判斷全部 {n} 句。", tag=s["id"])

    with futures.ThreadPoolExecutor(3) as pool:
        results = list(pool.map(work, scenarios))
    (OUT / "labels.json").write_text(json.dumps({
        "model": "openai/gpt-oss-120b", "source": "ai_label", "prompt": PROMPT,
        "rows": {sid: {"shown": text, "verdict": verdict} for sid, text, verdict in results},
        "tokens": judge.tokens}, ensure_ascii=False, indent=1))
    print("labelled", len(results), judge.tokens)


def analyze():
    scenarios = {s["id"]: s for s in json.loads(DATASET.read_text())["scenarios"]}
    labels = json.loads((OUT / "labels.json").read_text())["rows"]
    results = json.loads((OUT.parent / "holdout/results.json").read_text())["results"]
    dev, ai, pairs = [], [], {}
    for sid, row in labels.items():
        verdicts = {int(t.get("n", 0)): t for t in row["verdict"].get("turns", []) if isinstance(t, dict)}
        for n, turn in enumerate(scenarios[sid]["turns"], 1):
            if turn["expect"] is None or n not in verdicts:
                continue
            dev.append(bool(turn["expect"]))
            ai.append(bool(verdicts[n].get("appropriate")))
            pairs[(sid, turn["minutes"])] = bool(verdicts[n].get("appropriate"))
    out = {"n": len(dev), "agreement_kappa": stats.cohen_kappa(dev, ai),
           "developer_true_ai_false": sum(d and not a for d, a in zip(dev, ai)),
           "developer_false_ai_true": sum(a and not d for d, a in zip(dev, ai)), "configs": {}}
    for config in sorted({r["config"] for r in results}):
        rows = [(pairs[(r["id"], t["minutes"])], t["triggered"]) for r in results if r["config"] == config
                for t in r["turns"] if (r["id"], t["minutes"]) in pairs]
        out["configs"][config] = {"accuracy_vs_ai_labels": stats.wilson(sum(a == b for a, b in rows), len(rows)),
                                  **{k: stats.confusion([a for a, _ in rows], [b for _, b in rows])[k]
                                     for k in ("precision", "recall", "f1")}}
    (OUT / "summary.json").write_text(json.dumps(out, ensure_ascii=False, indent=1))
    print(json.dumps({k: out[k] for k in ("n", "agreement_kappa", "developer_true_ai_false", "developer_false_ai_true")},
                     ensure_ascii=False))
    for c, v in out["configs"].items():
        print(f"{c:28s} acc {v['accuracy_vs_ai_labels']['p']:.3f} f1 {v['f1'] or 0:.3f}")


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("cmd", choices=["label", "analyze"])
    {"label": label, "analyze": analyze}[parser.parse_args().cmd]()
