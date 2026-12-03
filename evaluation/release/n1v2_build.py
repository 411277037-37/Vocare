"""Fresh independent N-1 items (v2) for the second N-1 round (PROTOCOL.md R2), built and locked before that rule.

    $PY evaluation/release/n1v2_build.py write      # same writer prompts as v1 (n12_build.py), new run
    $PY evaluation/release/n1v2_build.py label      # same labeller and guideline; seed 20261205
    $PY evaluation/release/n1v2_build.py assemble   # -> data/n1_v2.json (then lock)

Only the three N-1 kinds. Items within 0.6 character-bigram overlap of the v1 items (now development data) or the
14-day simulation are dropped. The developer does not read the items before the second-round rule is written.
"""
from __future__ import annotations

import argparse
import json
from pathlib import Path

import n12_build as v1

HERE = Path(__file__).resolve().parent
v1.BUILD = HERE / "data" / "n1v2_build"
v1.SEED = 20261205
OUT = HERE / "data" / "n1_v2.json"
_persona = v1.persona_sentences


def _old_sentences():
    data = json.loads((HERE / "data" / "n12_v1.json").read_text())
    return _persona() + [i["question"] for i in data["n1"]] + [i["memory"] for i in data["n1"] if i.get("memory")]


v1.persona_sentences = _old_sentences


def write():
    raw_path = v1.BUILD / "write_raw.json"
    if raw_path.exists():
        raise SystemExit(f"{raw_path} exists")
    from llm import JsonLLM
    log = v1.BUILD / "provider_calls.jsonl"
    personal = JsonLLM(v1.WRITER, v1.PERSONAL_SYSTEM, log=log, cap=8, temperature=0.9, max_tokens=6000,
                       valid=lambda o: isinstance(o.get("items"), list) and len(o["items"]) >= 12)
    general = JsonLLM(v1.WRITER, v1.GENERAL_SYSTEM, log=log, cap=10, temperature=0.9, max_tokens=4000,
                      valid=lambda o: isinstance(o.get("questions"), list) and len(o["questions"]) >= 4)
    unstored = JsonLLM(v1.WRITER, v1.UNSTORED_SYSTEM, log=log, cap=3, temperature=0.9, max_tokens=4000,
                       valid=lambda o: isinstance(o.get("questions"), list) and len(o["questions"]) >= 20)
    raw = {"personal": {k: personal(f"類別：{d}\n請寫 22 組。", tag=f"personal:{k}") for k, d in v1.PERSONAL.items()},
           "general": {k: general(f"類型：{d}\n請寫 {n + 6} 句。", tag=f"general:{k}") for k, (n, d) in v1.GENERAL.items()},
           "unstored": unstored("請寫 32 句。", tag="unstored"), "life": {}}
    v1.BUILD.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=1))
    print({k: len(v.get("items", [])) for k, v in raw["personal"].items()},
          {k: len(v.get("questions", [])) for k, v in raw["general"].items()}, len(raw["unstored"].get("questions", [])))


def assemble():
    if OUT.exists():
        raise SystemExit(f"{OUT} exists")
    items = json.loads((v1.BUILD / "n1_labels.json").read_text())
    kept, dropped = [], []
    for item in items:
        label = item.get("label_raw") or {}
        need = label.get("needs_personal_memory")
        ok = {"personal": need is True and label.get("answer_in_target") is True and label.get("answer_in_others") is False,
              "general": need is False,
              "unstored": need is True and label.get("answer_in_others") is False}[item["kind"]]
        (kept if ok else dropped).append(item)
    OUT.write_text(json.dumps({"version": 2, "built_before_fix": True, "writer": v1.WRITER, "labeler": v1.LABELER,
                               "seed": v1.SEED, "n1": kept,
                               "n1_dropped": [{"id": d["id"], "label_raw": d.get("label_raw")} for d in dropped]},
                              ensure_ascii=False, indent=1))
    from collections import Counter
    print("n1 v2", Counter(i["kind"] for i in kept), "dropped", len(dropped))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["write", "label", "assemble"])
    step = parser.parse_args().step
    {"write": write, "label": v1.step_label, "assemble": assemble}[step]()
