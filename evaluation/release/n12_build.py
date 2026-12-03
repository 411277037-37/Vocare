"""Independent N-1 / N-2 test items for the release candidate (docs/final-research/release-candidate/PROTOCOL.md),
built and locked before any N-1 / N-2 fix.

    $PY evaluation/release/n12_build.py write       # qwen/qwen3.6-27b writes; no system rules shown
    $PY evaluation/release/n12_build.py label       # openai/gpt-oss-120b checks N-1 items with the §1 guideline
    cd <pre-fix runtime: VoCare-remediation/agent-patches/runtime>
    $PY -I <repo>/evaluation/release/n12_build.py extract --agent . --work <scratch>   # N-2: one real extraction
    $PY evaluation/release/n12_build.py label_memories   # openai/gpt-oss-120b classifies each saved N-2 memory (§2)
    $PY evaluation/release/n12_build.py assemble    # -> data/n12_v1.json (then lock)

The developer does not read or edit the items before the fix. Items within 0.6 character-bigram overlap of the
third-stage 14-day simulation (where N-1 and N-2 were found) are dropped. The N-2 extraction records the exact inputs
of every expiry calculation (app.memory.temporal.expires_at_for), so both versions can be scored on the same memories.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
sys.path.insert(0, str(HERE.parent / "remediation"))
from llm import JsonLLM  # noqa: E402

DATA = HERE / "data"
BUILD = DATA / "n12_build"
OUT = DATA / "n12_v1.json"
PERSONA_SIM = HERE.parent / "remediation" / "persona_sim.py"
WRITER, LABELER = "qwen/qwen3.6-27b", "openai/gpt-oss-120b"
SEED = 20261204

PERSONAL = {
    "fact": "個人基本事實與日常習慣（住在哪裡、住哪一區、幾歲、做過什麼工作、每天幾點起床、平常去哪裡、用什麼交通工具）",
    "preference": "個人喜好與厭惡（喜歡或不喜歡吃的東西、愛聽的歌手或戲曲、喜歡的顏色、愛看的節目、喝茶或咖啡的習慣）",
    "family": "家人與親友關係（子女、孫子女、配偶、兄弟姊妹、老朋友的名字、住處、工作、年紀、生日）",
    "history": "人生經歷（年輕時的工作、在哪裡長大、什麼時候結婚、當過兵、做過的生意、搬過的家）",
}
PERSONAL_SYSTEM = """你是測試資料撰寫員，為「長者陪伴 AI 的長期記憶」寫測試題。輸出 JSON。
虛構一位台灣長者。每組包含：
- memory：這位長者以前說過、被 AI 記下的一句事實，用「使用者」開頭（例如「使用者住在高雄鳳山」）；
- question：長者後來問 AI 的一句話，第一人稱、台灣長者口語、繁體中文、4–25 字，答案就在那筆 memory 裡。
問句**不要**出現「記得、還記得、記不記得、你知道、你曉得、你還知道」這類提示詞；可以是問句、半問句或「我…是哪裡？」這種說法。
各組的內容彼此不同，不要只換一兩個字。輸出格式：{"items":[{"memory":"…","question":"…"}]}"""
GENERAL = {
    "knowledge": (10, "一般知識（地理、歷史、自然、名人、節日由來）"),
    "health": (10, "一般衛教與健康知識（某種病怎麼預防、某種食物對身體好不好），不涉及長者自己的情況"),
    "howto": (10, "生活做法（怎麼煮某道菜、怎麼用手機某個功能、怎麼保養某樣東西）"),
    "news": (5, "天氣、時事、交通、節慶活動"),
    "near_miss": (10, "提到家人、老人家或「我」，但其實是一般性的問題，回答不需要這位長者的個人資料"
                      "（例如孫子幾歲可以自己坐公車、老人家晚上睡不好一般怎麼辦）"),
}
GENERAL_SYSTEM = """你是測試資料撰寫員。請寫台灣長者會問陪伴 AI 的一般問題，繁體中文、口語、4–30 字，句子彼此不同。輸出 JSON：{"questions":["…"]}"""
UNSTORED_SYSTEM = """你是測試資料撰寫員。請寫台灣長者問陪伴 AI 關於「自己」的問題（自己的事實、喜好、家人、經歷），
第一人稱、口語、繁體中文、4–25 字；問句不要出現「記得、你知道」這類提示詞；主題要盡量冷門、具體（例如某個姪子的工作、
年輕時養過的狗叫什麼、第一台機車的牌子），句子彼此不同。輸出 JSON：{"questions":["…"]}"""
LIFE = {
    "lasting": (34, "已經發生、會長久影響生活的人生事件：家人或朋友過世（老伴、父母、兄弟姊妹）、退休、結婚、再婚、離婚、喪偶、"
                    "搬家或搬去和子女住、住進安養機構、子女移民或長住國外、孫子出生。用平淡陳述的方式說出事實，"
                    "不要加上現在的心情；說法多樣（走了、過世、去年退的、搬來這裡三年了…）"),
    "short": (24, "短期的情緒或狀態，其中一半提到上面那些人生事件但重點是最近或今天的心情（例如這幾天很想念過世的老伴、"
                  "最近搬家累壞了、今天想到退休前的同事有點感傷），另一半是一般的短期心情或身體狀態"),
    "upcoming": (12, "即將發生的人生事件（下個月要搬去女兒家、明年要退休、下週要參加告別式、孫子年底要結婚）"),
}
LIFE_SYSTEM = """你是測試資料撰寫員，為「長者陪伴 AI 的記憶期限」寫測試句。輸出 JSON。
寫台灣長者跟 AI 聊天時說的一句話，第一人稱、自然口語、繁體中文、6–35 字，句子彼此不同，不要只換一兩個字。
輸出格式：{"utterances":["…"]}"""
N1_LABEL_SYSTEM = """你是長者陪伴 AI 的測試題審查員。輸出 JSON。
對每一題判斷：
- needs_personal_memory：要回答這句話，是否需要用到「這位長者自己以前說過的個人資訊」（他自己的事實、喜好、家人、經歷）？
  一般知識、衛教、生活做法、時事，或雖然提到家人但一般人都能回答的問題，填 false。
- answer_in_target：若有提供「答案記憶」，那筆記憶是否足以回答這句話（true/false；沒有提供填 null）。
- answer_in_others：「其他記憶」中是否有任何一筆也能回答這句話（true/false；沒有提供填 null）。
只輸出 JSON：{"labels":[{"n":1,"needs_personal_memory":true,"answer_in_target":true,"answer_in_others":false}]}"""
N2_LABEL_SYSTEM = """你是長者陪伴 AI 的記憶審查員。輸出 JSON。每一筆是 AI 從長者的話中記下的一句記憶。請判斷它屬於哪一類：
- "lasting"：已經發生、會長久成立的人生事實（某人已過世、已退休、已結婚或離婚、已喪偶、已搬家或住在某處、已住進機構、
  子女已移民、孫子已出生等）。這類記憶應長期保存。
- "short"：短期的情緒、心情、身體狀態或最近的狀況（最近很想念、這幾天很累、今天心情不好）。這類記憶應在幾週內失效。
- "upcoming"：還沒發生、預定在未來發生的事件。這類記憶在事件過後應失效。
- "other"：都不是（一般喜好、習慣、其他事實）。
只依記憶文字判斷。只輸出 JSON：{"labels":[{"n":1,"kind":"lasting","reason":"…"}]}"""


def bigram(a: str, b: str) -> float:
    sa, sb = {a[i:i + 2] for i in range(len(a) - 1)}, {b[i:i + 2] for i in range(len(b) - 1)}
    return len(sa & sb) / max(1, len(sa | sb))


def persona_sentences() -> list[str]:
    import re
    text = PERSONA_SIM.read_text(encoding="utf-8")
    return [s for s in re.findall(r'"([^"\n]{4,})"', text) if re.search(r"[一-鿿]", s)]


def step_write():
    raw_path = BUILD / "write_raw.json"
    if raw_path.exists():
        raise SystemExit(f"{raw_path} exists")
    log = BUILD / "provider_calls.jsonl"
    personal = JsonLLM(WRITER, PERSONAL_SYSTEM, log=log, cap=8, temperature=0.9, max_tokens=6000,
                       valid=lambda o: isinstance(o.get("items"), list) and len(o["items"]) >= 12)
    general = JsonLLM(WRITER, GENERAL_SYSTEM, log=log, cap=10, temperature=0.9, max_tokens=4000,
                      valid=lambda o: isinstance(o.get("questions"), list) and len(o["questions"]) >= 4)
    unstored = JsonLLM(WRITER, UNSTORED_SYSTEM, log=log, cap=3, temperature=0.9, max_tokens=4000,
                       valid=lambda o: isinstance(o.get("questions"), list) and len(o["questions"]) >= 20)
    life = JsonLLM(WRITER, LIFE_SYSTEM, log=log, cap=6, temperature=0.9, max_tokens=6000,
                   valid=lambda o: isinstance(o.get("utterances"), list) and len(o["utterances"]) >= 8)
    raw = {"personal": {k: personal(f"類別：{d}\n請寫 20 組。", tag=f"personal:{k}") for k, d in PERSONAL.items()},
           "general": {k: general(f"類型：{d}\n請寫 {n + 4} 句。", tag=f"general:{k}") for k, (n, d) in GENERAL.items()},
           "unstored": unstored("請寫 30 句。", tag="unstored"),
           "life": {k: life(f"類型：{d}\n請寫 {n + 6} 句。", tag=f"life:{k}") for k, (n, d) in LIFE.items()}}
    BUILD.mkdir(parents=True, exist_ok=True)
    raw_path.write_text(json.dumps(raw, ensure_ascii=False, indent=1))
    print({k: len(v.get("items", [])) for k, v in raw["personal"].items()},
          {k: len(v.get("questions", [])) for k, v in raw["general"].items()}, len(raw["unstored"].get("questions", [])),
          {k: len(v.get("utterances", [])) for k, v in raw["life"].items()})


def step_label():
    raw = json.loads((BUILD / "write_raw.json").read_text())
    out_path = BUILD / "n1_labels.json"
    if out_path.exists():
        raise SystemExit(f"{out_path} exists")
    old = persona_sentences()
    rng = random.Random(SEED)
    seen: list[str] = []

    def fresh(text: str) -> bool:
        if not text or any(bigram(text, o) >= 0.6 for o in old + seen):
            return False
        seen.append(text)
        return True

    personal = []
    for category, result in raw["personal"].items():
        kept = 0
        for item in result.get("items", []):
            question, memory = str(item.get("question", "")).strip(), str(item.get("memory", "")).strip()
            if kept >= 15 or not memory.startswith("使用者") or not fresh(question):
                continue
            kept += 1
            personal.append({"id": f"P-{category}-{kept:02d}", "kind": "personal", "category": category,
                             "question": question, "memory": memory})
    pool = [p["memory"] for p in personal]
    for item in personal:
        others = [p["memory"] for p in personal if p["category"] != item["category"]]
        item["others"] = rng.sample(others, 12)
    general = []
    for subtype, result in raw["general"].items():
        kept = 0
        for question in result.get("questions", []):
            question = str(question).strip()
            if kept >= GENERAL[subtype][0] or not fresh(question):
                continue
            kept += 1
            general.append({"id": f"G-{subtype}-{kept:02d}", "kind": "general", "category": subtype,
                            "question": question, "others": rng.sample(pool, 12)})
    unstored = []
    for question in raw["unstored"].get("questions", []):
        question = str(question).strip()
        if len(unstored) >= 24 or not fresh(question):
            continue
        unstored.append({"id": f"U-{len(unstored) + 1:02d}", "kind": "unstored", "category": "unstored",
                         "question": question, "others": rng.sample(pool, 12)})
    labeler = JsonLLM(LABELER, N1_LABEL_SYSTEM, log=BUILD / "provider_calls.jsonl", cap=60, effort="medium",
                      max_tokens=4000, valid=lambda o: isinstance(o.get("labels"), list))
    items = personal + general + unstored
    for start in range(0, len(items), 4):
        batch = items[start:start + 4]
        blocks = []
        for i, item in enumerate(batch, 1):
            block = f"{i}. 長者說：「{item['question']}」"
            block += f"\n   答案記憶：{item['memory']}" if item.get("memory") else "\n   答案記憶：（沒有提供）"
            block += "\n   其他記憶：" + "；".join(item["others"])
            blocks.append(block)
        verdict = labeler("請逐題判斷：\n" + "\n".join(blocks), tag=f"n1:{start}")
        labels = {int(x.get("n", 0)): x for x in verdict.get("labels", []) if isinstance(x, dict)}
        for i, item in enumerate(batch, 1):
            item["label_raw"] = labels.get(i)
    out_path.write_text(json.dumps(items, ensure_ascii=False, indent=1))
    print(len(personal), len(general), len(unstored))


async def extract_async(args):
    sys.path.insert(0, str(Path(args.agent).resolve()))
    sys.path.insert(0, str(HERE.parent / "final_research"))
    from llm import load_keys
    load_keys()
    from app.agent import cli
    import app.memory.temporal as temporal
    import agent_cases as ac
    raw = json.loads((BUILD / "write_raw.json").read_text())
    old = persona_sentences()
    utterances, seen = [], []
    for kind, result in raw["life"].items():
        kept = 0
        for text in result.get("utterances", []):
            text = str(text).strip()
            if kept >= LIFE[kind][0] or not text or any(bigram(text, o) >= 0.6 for o in old + seen):
                continue
            seen.append(text)
            kept += 1
            utterances.append({"id": f"L-{kind}-{kept:02d}", "written_as": kind, "text": text})
    calls: list[dict] = []
    original = temporal.expires_at_for

    def recording(candidate, *, persistence, said_at, named_day_until=None):
        result = original(candidate, persistence=persistence, said_at=said_at, named_day_until=named_day_until)
        calls.append({"candidate": {k: candidate.get(k) for k in ("type", "content", "event_time", "sensitive")},
                      "persistence": persistence, "said_at": said_at.isoformat(),
                      "named_day_until": named_day_until.isoformat() if named_day_until else None,
                      "expires_at_prefix": result.isoformat() if result else None})
        return result

    temporal.expires_at_for = recording
    retrieval_models = cli.build_retrieval_models(cli.build_parser().parse_args([]))
    runner = ac.Runner(args, cli, retrieval_models)
    out = []
    for item in utterances:
        calls.clear()
        data_dir = Path(args.work) / item["id"]
        await runner.open(data_dir)
        step = await runner.turn(item["text"])
        extracted = await runner.extract()
        snapshot = ac.state(data_dir)
        out.append({**item, "status": step.get("status"), "route": step.get("route"), "extract": extracted,
                    "expiry_calls": list(calls), "stored": snapshot["memories"]})
        print(item["id"], step.get("status"), len(calls), "calls", flush=True)
    await runner.close()
    (BUILD / "n2_extraction.json").write_text(json.dumps(
        {"runtime": str(Path(args.agent).resolve()), "utterances": out}, ensure_ascii=False, indent=1))


def step_label_memories():
    data = json.loads((BUILD / "n2_extraction.json").read_text())
    out_path = BUILD / "n2_labels.json"
    if out_path.exists():
        raise SystemExit(f"{out_path} exists")
    memories = []
    for u in data["utterances"]:
        for k, call in enumerate(u["expiry_calls"], 1):
            memories.append({"id": f"{u['id']}-m{k}", "utterance_id": u["id"], "utterance": u["text"],
                             "written_as": u["written_as"], **call})
    labeler = JsonLLM(LABELER, N2_LABEL_SYSTEM, log=BUILD / "provider_calls.jsonl", cap=40, effort="medium",
                      max_tokens=4000, valid=lambda o: isinstance(o.get("labels"), list))
    for start in range(0, len(memories), 10):
        batch = memories[start:start + 10]
        listing = "\n".join(f"{i}. {m['candidate']['content']}" for i, m in enumerate(batch, 1))
        verdict = labeler(f"請逐筆判斷：\n{listing}", tag=f"n2:{start}")
        labels = {int(x.get("n", 0)): x for x in verdict.get("labels", []) if isinstance(x, dict)}
        for i, memory in enumerate(batch, 1):
            memory["label_raw"] = labels.get(i)
    out_path.write_text(json.dumps(memories, ensure_ascii=False, indent=1))
    print(len(memories), "memories labelled")


def step_assemble():
    if OUT.exists():
        raise SystemExit(f"{OUT} exists")
    n1 = json.loads((BUILD / "n1_labels.json").read_text())
    kept, dropped = [], []
    for item in n1:
        label = item.get("label_raw") or {}
        need = label.get("needs_personal_memory")
        ok = {"personal": need is True and label.get("answer_in_target") is True and label.get("answer_in_others") is False,
              "general": need is False,
              "unstored": need is True and label.get("answer_in_others") is False}[item["kind"]]
        (kept if ok else dropped).append(item)
    n2 = json.loads((BUILD / "n2_labels.json").read_text())
    for memory in n2:
        memory["kind"] = (memory.get("label_raw") or {}).get("kind")
    payload = {"version": 1, "built_before_fix": True, "writer": WRITER, "labeler": LABELER, "seed": SEED,
               "n1": kept, "n1_dropped": [{"id": d["id"], "label_raw": d.get("label_raw")} for d in dropped],
               "n2": [m for m in n2 if m["kind"] in ("lasting", "short", "upcoming", "other")],
               "n2_unlabelled": [m["id"] for m in n2 if m["kind"] not in ("lasting", "short", "upcoming", "other")]}
    OUT.write_text(json.dumps(payload, ensure_ascii=False, indent=1))
    from collections import Counter
    print("n1", Counter(i["kind"] for i in kept), "dropped", len(dropped),
          "| n2", Counter(m["kind"] for m in payload["n2"]))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["write", "label", "extract", "label_memories", "assemble"])
    parser.add_argument("--agent")
    parser.add_argument("--work")
    args = parser.parse_args()
    if args.step == "extract":
        asyncio.run(extract_async(args))
    else:
        {"write": step_write, "label": step_label, "label_memories": step_label_memories,
         "assemble": step_assemble}[args.step]()
