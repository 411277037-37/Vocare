"""Build the E1 memory-scalability set (PROTOCOL.md §1). Run once per step; every raw model output is kept.

    cd <repo>; PY=<voice project>/.venv-companion/bin/python
    $PY evaluation/extended/memory_scale_build.py queries      # 4 queries + 1 update per target, 25 hard-negative updates
    $PY evaluation/extended/memory_scale_build.py oos          # 150 out-of-scope queries in four kinds
    $PY evaluation/extended/memory_scale_build.py distractors  # ~6,000 general memories from 60 everyday domains
    $PY evaluation/extended/memory_scale_build.py screen       # dedupe; an independent model removes label noise
    $PY evaluation/extended/memory_scale_build.py assemble     # nested stores 211…5,000 → memory_scale_v1.json

Writer: qwen/qwen3.6-27b (not used by the memory system). Screening judge: openai/gpt-oss-120b. The targets, hard
negatives and expired memories are developer-written (data/memory_targets_v1.py); queries, updates, out-of-scope
queries and general memories are AI-written. Screening never edits text: it drops a general memory that answers or
contradicts a query, adds a hard negative to a query's gold when the judge says it answers too, and drops a query
whose target does not answer it.
"""
from __future__ import annotations

import argparse
import concurrent.futures as futures
import importlib.util
import json
import random
import sys
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from llm import JsonLLM  # noqa: E402

DATA = HERE / "data"
BUILD = DATA / "memory_build"
LOG = BUILD / "provider_calls.jsonl"
WRITER = "qwen/qwen3.6-27b"
JUDGE = "openai/gpt-oss-120b"
SEED = 20261203

spec = importlib.util.spec_from_file_location("memory_targets_v1", DATA / "memory_targets_v1.py")
targets_module = importlib.util.module_from_spec(spec)
spec.loader.exec_module(targets_module)
T, Z = targets_module.T, targets_module.Z

BACKGROUND = (
    "長者背景（虛構）：住在台南市東區，和小兒子阿德一家同住；老伴叫秀英；大兒子阿華住台北；女兒美玲住高雄；"
    "孫子小傑讀國小；孫女小雯學鋼琴；養一隻柴犬阿福。")

QUERY_SYSTEM = """你是測試資料撰寫員，為「長者陪伴 AI 的長期記憶檢索」寫測試句。輸出 JSON。
請用台灣長者自然的口語繁體中文，每句 6–30 字，不要出現「使用者」三個字，不要整句照抄記憶原文。
給你一筆「目標記憶」與一筆「相似但不同的記憶」。請寫：
1. queries：4 句，長者說的話或問題，要回答或回應它就必須用到「目標記憶」，而「相似記憶」不能回答它。
   type 依序為：
   - direct：直接詢問這件事。
   - paraphrase：同樣意思，但避免使用目標記憶裡的關鍵名詞與動詞（換說法、描述、俗稱）。
   - indirect：用關係稱呼、情境或間接方式提到（例如「住高雄那個孩子」代替名字，或從相關情境帶出），不要直接說出關鍵詞。
   - negation_or_time：用否定問法（是不是不…、沒有…嗎）或時間說法（之前說過、上次、下週那個…）。
2. update：1 句長者的新說法，依指定的 update_type 更新或推翻目標記憶；並寫 new_fact（一句話摘要新的事實）。
   update_type 說明：preference_change 偏好改變；negation 不再…；time_change 時間、地點或狀態改變（搬家、改時間、換工作、改期）；
   relationship_change 人際關係或家人狀況改變；correction 長者更正自己之前說錯的內容。
輸出格式：{"queries":[{"type":"direct","text":"…"},…],"update":{"update_type":"…","text":"…","new_fact":"…"}}"""

HN_UPDATE_SYSTEM = """你是測試資料撰寫員，為「長者陪伴 AI 的長期記憶」寫一句更新句。輸出 JSON。
台灣長者自然口語、繁體中文、6–30 字、不要出現「使用者」、不要照抄原文。
給你一筆記憶與指定的 update_type（preference_change、negation、time_change、relationship_change、correction），
請寫長者說的一句新說法，依該類型更新或推翻這筆記憶，並寫 new_fact。
輸出格式：{"update":{"update_type":"…","text":"…","new_fact":"…"}}"""

OOS_SYSTEM = """你是測試資料撰寫員，為「長者陪伴 AI 的長期記憶檢索」寫「範圍外」測試句：長者說的話，但記憶清單中沒有任何一筆能回答。輸出 JSON。
台灣長者自然口語、繁體中文、每句 4–30 字，句子之間不要重複或只換一兩個字。
輸出格式：{"queries":["…","…"]}"""

OOS_KINDS = {
    "general": (40, "一般知識、計算、翻譯、天氣、時事、生活常識或操作問題，與長者個人資料無關（例如問台灣最高的山、幫忙算數、某個字怎麼寫）。"),
    "chitchat": (30, "閒聊、打招呼、表達一般感受、問 AI 自己的事、要求說笑話或唱歌；不包含長者的個人事實。"),
    "unstored_personal": (50, "詢問長者自己的個人生活，但主題完全不在記憶清單中（例如清單沒提到的親戚、興趣、物品、經歷、身體部位、地點）。必須逐一確認清單中沒有任何一筆能回答。"),
    "near_miss": (30, "與清單中某筆記憶屬於同一個領域、甚至提到同一個人，但問的是清單裡沒有寫的屬性或另一個對象（例如清單寫女婿是消防員，就問女婿叫什麼名字）。必須確認清單中沒有任何一筆能回答。"),
}

DISTRACTOR_SYSTEM = """你是測試資料撰寫員，為「長者陪伴 AI」產生一批長期記憶，作為檢索測試的背景資料。輸出 JSON。
每筆是 AI 從長者對話中整理出的一句記憶，格式以「使用者」開頭，例如「使用者覺得夏天午後的雷陣雨很涼快」，12–35 字，繁體中文。
內容要具體、多樣、像真實長者的生活細節，彼此不要重複或只換幾個字。
不要寫：家人或親友的名字、職業、住處、健康狀況；長者自己的疾病、過敏、用藥；長者的老家、工作經歷、寵物；財務或存款；
具體日期的行程。可以寫：日常偏好、看法、小習慣、物品、曾去過的地方、會做的事、喜歡或討厭的東西、生活小事。
輸出格式：{"memories":["使用者…","使用者…"]}"""

DOMAINS = [
    "天氣與季節", "電視與連續劇", "廣播節目", "新聞時事的看法", "家務整理", "烹飪做法", "零食點心", "水果蔬菜", "飲料習慣",
    "傳統市場", "便利商店與超市", "夜市小吃", "社區活動", "鄰里往來", "宗教節慶", "植物與園藝", "居家擺設", "衣著打扮",
    "理髮與保養", "手機與3C", "網路影片", "照片與相簿", "書報雜誌", "書法繪畫", "樂器與音樂", "舞蹈與運動", "散步路線",
    "公園景點", "國內旅遊", "交通與坐車", "購物習慣", "二手物品與收藏", "手工藝", "釣魚與戶外", "年節習俗", "廟宇與拜拜",
    "傳統戲曲與布袋戲", "老歌與歌星", "電影", "小時候的遊戲", "學生時代", "老街與古蹟", "台灣小吃", "節省習慣", "環保回收",
    "志工服務", "學習新事物", "口頭禪與說話習慣", "睡前習慣", "早晨習慣", "下午時光", "晚上活動", "紀念日的看法",
    "朋友聚會", "打電話與聊天", "喜歡的顏色與圖案", "討厭的事物", "對物價的看法", "對年輕人的看法", "鄉土與台語文化",
]


def target_rows():
    """Developer-written core: (key, dict) for each target and hard negative."""
    rows = []
    for item in T:
        tid, kind, persistence, sensitive, days, content, hn = item[:7]
        event_in = item[7] if len(item) > 7 else None
        rows.append({"id": tid, "role": "target", "type": kind, "persistence": persistence, "sensitive": sensitive,
                     "said_days_ago": days, "content": content, "event_in_hours": event_in})
        rows.append({"id": f"{tid}_hn", "role": "hard_negative", "type": hn[0], "persistence": hn[1],
                     "sensitive": hn[2], "said_days_ago": hn[3], "content": hn[4],
                     "event_in_hours": (24 * 9 if hn[0] == "event" else None), "pair": tid})
    return rows


UPDATE_TYPES = {"P": ["preference_change", "negation"], "R": ["time_change", "negation"],
                "F": ["relationship_change", "correction"], "H": ["correction", "time_change"],
                "L": ["correction", "correction"], "E": ["time_change", "time_change"], "X": ["time_change", "correction"]}


def update_type_for(tid: str, index: int) -> str:
    return UPDATE_TYPES[tid[0]][index % 2]


def step_queries():
    out = BUILD / "queries_raw.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    writer = JsonLLM(WRITER, QUERY_SYSTEM, log=LOG, cap=140, temperature=0.7,
                     valid=lambda o: isinstance(o.get("queries"), list) and len(o["queries"]) == 4 and "update" in o)
    hn_writer = JsonLLM(WRITER, HN_UPDATE_SYSTEM, log=LOG, cap=50, temperature=0.7,
                        valid=lambda o: isinstance(o.get("update"), dict) and o["update"].get("text"))
    by_id = {row["id"]: row for row in target_rows()}
    jobs = []
    for index, item in enumerate(T):
        tid = item[0]
        jobs.append(("target", tid, index))
        if index % 3 == 0:
            jobs.append(("hn", f"{tid}_hn", index))

    def work(job):
        role, key, index = job
        row = by_id[key]
        if role == "target":
            hn = by_id[f"{key}_hn"]
            user = (f"{BACKGROUND}\n目標記憶：{row['content']}\n相似但不同的記憶：{hn['content']}\n"
                    f"update_type：{update_type_for(key, index)}")
            return key, writer(user, tag=f"queries:{key}")
        user = f"{BACKGROUND}\n記憶：{row['content']}\nupdate_type：{update_type_for(key, index + 1)}"
        return key, hn_writer(user, tag=f"hn_update:{key}")

    with futures.ThreadPoolExecutor(4) as pool:
        results = dict(pool.map(work, jobs))
    BUILD.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"writer": WRITER, "results": results,
                               "update_types": {k: update_type_for(k.removesuffix("_hn"), i + (1 if k.endswith("_hn") else 0))
                                                for (_, k, i) in jobs}},
                              ensure_ascii=False, indent=1))
    print("queries written", len(results), "tokens", writer.tokens, hn_writer.tokens)


def memory_list_text() -> str:
    rows = target_rows()
    lines = [row["content"] for row in rows] + [item[5] for item in Z]
    return "\n".join(f"- {line}" for line in lines)


def step_oos():
    out = BUILD / "oos_raw.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    writer = JsonLLM(WRITER, OOS_SYSTEM, log=LOG, cap=20, temperature=0.8, max_tokens=6000,
                     valid=lambda o: isinstance(o.get("queries"), list) and len(o["queries"]) >= 10)
    listing = memory_list_text()
    results = {}
    for kind, (n, description) in OOS_KINDS.items():
        want = n + 10  # spare for screening
        user = f"{BACKGROUND}\n記憶清單（長者已存的全部記憶）：\n{listing}\n\n類型：{description}\n請寫 {want} 句。"
        results[kind] = writer(user, tag=f"oos:{kind}")
    BUILD.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"writer": WRITER, "results": results}, ensure_ascii=False, indent=1))
    print({k: len(v.get("queries", [])) for k, v in results.items()}, writer.tokens)


def step_distractors():
    out = BUILD / "distractors_raw.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    writer = JsonLLM(WRITER, DISTRACTOR_SYSTEM, log=LOG, cap=150, temperature=0.9, max_tokens=6000,
                     valid=lambda o: isinstance(o.get("memories"), list) and len(o["memories"]) >= 30)
    jobs = [(domain, part) for domain in DOMAINS for part in range(2)]

    def work(job):
        domain, part = job
        focus = "較常見的日常情況" if part == 0 else "較少見、較特別的細節"
        user = f"主題領域：{domain}。偏重：{focus}。請寫 50 筆，彼此不同。"
        return f"{domain}|{part}", writer(user, tag=f"distractors:{domain}:{part}")

    with futures.ThreadPoolExecutor(4) as pool:
        results = dict(pool.map(work, jobs))
    BUILD.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps({"writer": WRITER, "results": results}, ensure_ascii=False, indent=1))
    print("distractor batches", len(results), "memories", sum(len(v.get("memories", [])) for v in results.values()),
          writer.tokens)


JUDGE_SYSTEM = """你是嚴格的資料品質審查員。輸出 JSON。
給你長者說的一句話（可能是問題、陳述，或更新／更正之前說過的事）與幾筆編號的長期記憶。請逐筆判斷：
- "same_fact"：這筆記憶講的就是這句話所問、所說或所要更新的那件事（同一個人、同一個屬性），不論內容是否一致。
  例：「我早餐最愛吃什麼粥？」對「使用者最愛吃虱目魚粥當早餐」是 same_fact；
  「我現在改喝紅茶了」對「使用者喜歡喝無糖綠茶」是 same_fact（被更新的那件事）。
- "related"：同主題或有關聯，但不是同一件事（例如不同的人、不同的屬性、不同的時間）。
- "unrelated"：無關。
只根據文字判斷，不要推測。輸出格式：{"labels":[{"n":1,"label":"same_fact"},…]}"""


def step_screen():
    import numpy as np
    out = BUILD / "screen.json"  # v2 taxonomy (PROTOCOL revision R1)
    if out.exists():
        raise SystemExit(f"{out} exists")
    sys.path.insert(0, str(HERE.parent.parent / "agent-patches" / "runtime"))
    from app.rag.embedder import MultilingualE5Embedder
    from app.memory.semantic import MEMORY_EMBEDDING_KIND

    raw_q = json.loads((BUILD / "queries_raw.json").read_text())
    raw_o = json.loads((BUILD / "oos_raw.json").read_text())
    raw_d = json.loads((BUILD / "distractors_raw.json").read_text())
    core = target_rows()
    core_text = [row["content"] for row in core]
    # 1. general memories: normalise, drop exact duplicates, then near-duplicates (cos >= 0.97) and near-copies of core.
    seen, pool = set(), []
    for key in sorted(raw_d["results"]):
        for text in raw_d["results"][key].get("memories", []):
            text = str(text).strip().rstrip("。")
            if not text.startswith("使用者") or not (8 <= len(text) <= 45) or text in seen:
                continue
            seen.add(text)
            pool.append({"content": text, "domain": key.split("|")[0]})
    embedder = MultilingualE5Embedder(device="mps")
    embed = lambda texts: np.asarray(embedder.encode(texts, kind=MEMORY_EMBEDDING_KIND), dtype=np.float32)
    pool_vec = embed([item["content"] for item in pool])
    core_vec = embed(core_text)
    keep, kept_vecs, dropped = [], [], {"near_duplicate": 0, "near_core": 0}
    for item, vec in zip(pool, pool_vec):
        if float((core_vec @ vec).max()) >= 0.95:
            dropped["near_core"] += 1
            continue
        if kept_vecs and float((np.vstack(kept_vecs) @ vec).max()) >= 0.97:
            dropped["near_duplicate"] += 1
            continue
        keep.append(item)
        kept_vecs.append(vec)
    pool, pool_vec = keep, np.vstack(kept_vecs)
    # 2. queries to screen.
    queries = []
    by_id = {row["id"]: row for row in core}
    for key, result in raw_q["results"].items():
        if "error" in result:
            continue
        if key.endswith("_hn"):
            u = result["update"]
            queries.append({"id": f"U_{key}", "kind": "update", "subtype": u.get("update_type"), "text": u["text"],
                            "new_fact": u.get("new_fact"), "gold": [key]})
            continue
        for i, q in enumerate(result["queries"]):
            queries.append({"id": f"Q_{key}_{i}", "kind": "positive", "subtype": q.get("type"), "text": q["text"],
                            "gold": [key], "hard_negative": f"{key}_hn"})
        u = result["update"]
        queries.append({"id": f"U_{key}", "kind": "update", "subtype": u.get("update_type"), "text": u["text"],
                        "new_fact": u.get("new_fact"), "gold": [key], "hard_negative": f"{key}_hn"})
    for kind, result in raw_o["results"].items():
        for i, text in enumerate(result.get("queries", [])):
            queries.append({"id": f"O_{kind}_{i}", "kind": "oos", "subtype": kind, "text": str(text).strip(), "gold": []})
    q_vec = embed([q["text"] for q in queries])
    judge = JsonLLM(JUDGE, JUDGE_SYSTEM, log=LOG, cap=900, temperature=0.0, effort="medium", max_tokens=3000,
                    valid=lambda o: isinstance(o.get("labels"), list))

    drop_pool, report = judge_queries(queries, q_vec, core, core_vec, pool, pool_vec, judge)
    out.write_text(json.dumps({"judge": JUDGE, "dropped_counts": dropped, "pool": pool,
                               "drop_pool_indices": sorted(drop_pool), "queries": queries, "report": report},
                              ensure_ascii=False, indent=1))
    print("pool", len(pool), "dropped by judge", len(drop_pool), dropped, "judge tokens", judge.tokens)


def judge_queries(queries, q_vec, core, core_vec, pool, pool_vec, judge):
    """Same candidate rule for the first screening and the replacement round."""
    import numpy as np
    by_id = {row["id"]: row for row in core}
    core_text = [row["content"] for row in core]
    def work(index):
        q, vec = queries[index], q_vec[index]
        candidates = []  # (source, key, text)
        for key in q.get("gold", []) + ([q["hard_negative"]] if q.get("hard_negative") else []):
            candidates.append(("core", key, by_id[key]["content"]))
        if q["kind"] == "oos":
            sims = core_vec @ vec
            for j in np.argsort(-sims)[:4]:
                if sims[j] >= 0.86:
                    candidates.append(("core", core[j]["id"], core_text[j]))
        sims = pool_vec @ vec
        for j in np.argsort(-sims)[:6]:
            if sims[j] >= 0.86:
                candidates.append(("pool", int(j), pool[j]["content"]))
        if not candidates:
            return index, candidates, {"labels": []}
        listing = "\n".join(f"{n}. {text}" for n, (_, _, text) in enumerate(candidates, 1))
        verdict = judge(f"長者說：「{q['text']}」\n記憶：\n{listing}", tag=f"screen:{q['id']}")
        return index, candidates, verdict

    with futures.ThreadPoolExecutor(4) as pool_exec:
        verdicts = list(pool_exec.map(work, range(len(queries))))
    drop_pool, report = set(), []
    for index, candidates, verdict in verdicts:
        q = queries[index]
        labels = {int(item.get("n", 0)): item.get("label") for item in verdict.get("labels", []) if isinstance(item, dict)}
        entry = {"id": q["id"], "error": verdict.get("error"), "candidates": [
            {"source": s, "key": k, "text": t, "label": labels.get(n)} for n, (s, k, t) in enumerate(candidates, 1)]}
        for n, (source, key, _) in enumerate(candidates, 1):
            label = labels.get(n)
            if source == "pool" and label == "same_fact":
                drop_pool.add(key)
            if q["kind"] in {"positive", "update"} and source == "core" and key == q["gold"][0]:
                entry["target_label"] = label
            if q["kind"] in {"positive", "update"} and source == "core" and key == q.get("hard_negative"):
                entry["hard_negative_label"] = label
            if q["kind"] == "oos" and source == "core" and label == "same_fact":
                entry["oos_answered_by_core"] = key
        report.append(entry)
    return drop_pool, report


REPLACE_SYSTEM = """你是測試資料撰寫員，為「長者陪伴 AI 的長期記憶檢索」重寫一句測試句。輸出 JSON。
台灣長者自然口語、繁體中文、6–30 字、不要出現「使用者」、不要整句照抄記憶原文。
上一句被審查員判定「講的不是目標記憶那件事」。請重寫一句同類型的新句子，讓它明確就是在問、在說或在更新「目標記憶」那件事
（同一個人、同一個屬性），而「相似記憶」不能回答它。類型說明：direct 直接詢問；paraphrase 換說法、避開關鍵詞；
indirect 用關係稱呼或情境間接提到；negation_or_time 否定問法或時間說法；
update 類型（preference_change、negation、time_change、relationship_change、correction）＝依類型更新或推翻目標記憶。
輸出格式：{"text":"…","new_fact":"（只有 update 才需要）"}"""


def step_replace():
    """One replacement round for positive/update queries the screen excluded (PROTOCOL revision R2)."""
    import numpy as np
    out = BUILD / "replace.json"
    if out.exists():
        raise SystemExit(f"{out} exists")
    sys.path.insert(0, str(HERE.parent.parent / "agent-patches" / "runtime"))
    from app.rag.embedder import MultilingualE5Embedder
    from app.memory.semantic import MEMORY_EMBEDDING_KIND
    screen = json.loads((BUILD / "screen.json").read_text())
    report = {item["id"]: item for item in screen["report"]}
    core = target_rows()
    by_id = {row["id"]: row for row in core}
    failed = [q for q in screen["queries"] if q["kind"] in {"positive", "update"}
              and report.get(q["id"], {}).get("target_label") != "same_fact"]
    writer = JsonLLM(WRITER, REPLACE_SYSTEM, log=LOG, cap=len(failed) + 20, temperature=0.7,
                     valid=lambda o: isinstance(o.get("text"), str) and o["text"].strip())

    def write(q):
        target = by_id[q["gold"][0]]
        hn = by_id.get(q.get("hard_negative") or "", None)
        user = (f"{BACKGROUND}\n目標記憶：{target['content']}\n"
                + (f"相似但不同的記憶：{hn['content']}\n" if hn else "")
                + f"類型：{q['subtype']}\n上一句（不合格）：{q['text']}")
        return writer(user, tag=f"replace:{q['id']}")

    with futures.ThreadPoolExecutor(4) as pool_exec:
        written = list(pool_exec.map(write, failed))
    replacements = []
    for q, result in zip(failed, written):
        if "error" in result:
            continue
        item = {**q, "id": q["id"] + "_r1", "text": result["text"].strip(), "replaces": q["id"]}
        if q["kind"] == "update":
            item["new_fact"] = result.get("new_fact")
        replacements.append(item)
    embedder = MultilingualE5Embedder(device="mps")
    embed = lambda texts: np.asarray(embedder.encode(texts, kind=MEMORY_EMBEDDING_KIND), dtype=np.float32)
    pool = screen["pool"]
    pool_vec, core_vec = embed([item["content"] for item in pool]), embed([row["content"] for row in core])
    judge = JsonLLM(JUDGE, JUDGE_SYSTEM, log=LOG, cap=len(replacements) + 20, temperature=0.0, effort="medium",
                    max_tokens=3000, valid=lambda o: isinstance(o.get("labels"), list))
    drop_pool, rep = judge_queries(replacements, embed([q["text"] for q in replacements]), core, core_vec,
                                   pool, pool_vec, judge)
    out.write_text(json.dumps({"writer": WRITER, "judge": JUDGE, "queries": replacements, "report": rep,
                               "drop_pool_indices": sorted(drop_pool)}, ensure_ascii=False, indent=1))
    print("replacements", len(replacements), "valid", sum(r.get("target_label") == "same_fact" for r in rep),
          "extra pool drops", len(drop_pool), writer.tokens, judge.tokens)


def enforce_validity(dataset: dict) -> list[dict]:
    """Make every core and general memory valid, and every expired memory expired, at base_now under the production
    lifetime rules (app/memory/temporal.py), by moving only when it was said. Each change is recorded."""
    from datetime import datetime, timedelta
    sys.path.insert(0, str(HERE.parent.parent / "agent-patches" / "runtime"))
    from app.memory.temporal import expires_at_for, memory_layer
    from memory_scale import candidate
    now = datetime.fromisoformat(dataset["base_now"])
    rng = random.Random(SEED + 1)
    changes = []

    def expires(item):
        cand, said = candidate(item, now)
        return memory_layer({**cand, "persistence": item.get("persistence", 2)}), expires_at_for(
            cand, persistence=item.get("persistence", 2), said_at=said)

    for group in ("core", "general"):
        for item in dataset[group]:
            layer, exp = expires(item)
            if exp is not None and exp <= now:
                before = item["said_days_ago"]
                item["said_days_ago"] = rng.randint(1, 10)
                changes.append({"id": item["id"], "group": group, "layer": layer, "said_days_ago_before": before,
                                "said_days_ago_after": item["said_days_ago"], "reason": "would be expired at base_now"})
    for item in dataset["expired"]:
        layer, exp = expires(item)
        if not (exp is not None and exp <= now):
            before = item["said_days_ago"]
            item["said_days_ago"] = 35
            changes.append({"id": item["id"], "group": "expired", "layer": layer, "said_days_ago_before": before,
                            "said_days_ago_after": 35, "reason": "intended expired but still valid"})
    for group in ("core", "general"):
        assert all(not (e := expires(i)[1]) or e > now for i in dataset[group]), group
    assert all((e := expires(i)[1]) and e <= now for i in dataset["expired"])
    return changes


SIZES = (211, 500, 1000, 3000, 5000)
OOS_TAKE = {kind: n for kind, (n, _) in OOS_KINDS.items()}


def step_assemble():
    screen = json.loads((BUILD / "screen.json").read_text())
    report = {item["id"]: item for item in screen["report"]}
    dropped_pool = set(screen["drop_pool_indices"])
    replacement_file = BUILD / "replace.json"
    replacements = {}
    if replacement_file.exists():
        rep = json.loads(replacement_file.read_text())
        dropped_pool |= set(rep["drop_pool_indices"])
        report.update({item["id"]: item for item in rep["report"]})
        replacements = {q["replaces"]: q for q in rep["queries"]}
    pool = [item for i, item in enumerate(screen["pool"]) if i not in dropped_pool]
    rng = random.Random(SEED)
    rng.shuffle(pool)
    core = target_rows()
    general_needed = max(SIZES) - len(core) - len(Z)
    if len(pool) < general_needed:
        raise SystemExit(f"only {len(pool)} general memories after screening; {general_needed} needed")
    for i, item in enumerate(pool[:general_needed]):
        item["id"] = f"G{i:04d}"
        item["said_days_ago"] = rng.randint(1, 365)
        item["type"] = rng.choice(["preference", "routine", "fact", "fact", "preference"])
    general = pool[:general_needed]
    queries, excluded = [], []
    oos_counts = {kind: 0 for kind in OOS_KINDS}
    for q in screen["queries"]:
        r = report.get(q["id"], {})
        if q["kind"] in {"positive", "update"} and r.get("target_label") != "same_fact":
            excluded.append({**q, "reason": f"judge: target {r.get('target_label')}"})
            if q["id"] not in replacements:
                continue
            q = replacements[q["id"]]
            r = report.get(q["id"], {})
            if r.get("target_label") != "same_fact":
                excluded.append({**q, "reason": f"replacement, judge: target {r.get('target_label')}"})
                continue
        if q["kind"] in {"positive", "update"}:
            if r.get("hard_negative_label") == "same_fact":
                q = {**q, "gold": q["gold"] + [q["hard_negative"]], "gold_note": "hard negative judged the same fact"}
        if q["kind"] == "oos":
            if r.get("oos_answered_by_core"):
                excluded.append({**q, "reason": f"judge: answered by {r['oos_answered_by_core']}"})
                continue
            if oos_counts[q["subtype"]] >= OOS_TAKE[q["subtype"]]:
                excluded.append({**q, "reason": "spare beyond the planned count"})
                continue
            oos_counts[q["subtype"]] += 1
        queries.append(q)
    expired_queries = [{"id": f"X_{z[0]}", "kind": "expired", "subtype": z[1], "text": z[6], "gold": [z[0]],
                        "source": "developer"} for z in Z]
    stores = {}
    for size in SIZES:
        n_general = size - len(core) - len(Z)
        stores[str(size)] = [row["id"] for row in core] + [z[0] for z in Z] + [g["id"] for g in general[:n_general]]
    dataset = {
        "version": "memory_scale_v1", "base_now": "2026-12-03T10:00:00+08:00",
        "sources": {"targets_hard_negatives_expired": "developer", "queries_updates_oos_general": f"ai_generated ({WRITER})",
                    "screening": f"ai_label ({JUDGE})"},
        "core": core, "expired": [{"id": z[0], "type": z[1], "persistence": z[2], "sensitive": z[3],
                                   "said_days_ago": z[4], "content": z[5],
                                   "event_offset_days": z[7] if len(z) > 7 else None} for z in Z],
        "general": general, "stores": stores, "queries": queries + expired_queries, "excluded_queries": excluded,
        "counts": {"positive": sum(q["kind"] == "positive" for q in queries),
                   "update": sum(q["kind"] == "update" for q in queries),
                   "oos": oos_counts, "expired": len(expired_queries), "general_pool_after_screen": len(pool),
                   "excluded": len(excluded), "replacements_used": sum(1 for q in queries if q.get("replaces"))},
    }
    dataset["validity_adjustments"] = enforce_validity(dataset)
    (DATA / "memory_scale_v1.json").write_text(json.dumps(dataset, ensure_ascii=False, indent=1))
    print(json.dumps(dataset["counts"], ensure_ascii=False))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    parser.add_argument("step", choices=["queries", "oos", "distractors", "screen", "replace", "assemble"])
    step = parser.parse_args().step
    {"queries": step_queries, "oos": step_oos, "distractors": step_distractors, "screen": step_screen, "replace": step_replace,
     "assemble": step_assemble}[step]()
