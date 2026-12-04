"""Offline ranking with production text/safety filtering and fictional relevance labels."""
from collections import Counter
from datetime import timedelta
import math
import re

from app import reply_preview as prod
from experiments.persona_adaptation.fixtures import PERSONAS, START

TOPICS = {
    "development": [
        ("市場花椰菜", "菜攤擺滿綠色花球", "買花椰菜回來", "銀杏盆栽"),
        ("夜裡很孤單", "屋子靜得只剩自己", "深夜有點孤單", "咖啡烘焙"),
        ("麻雀偷麵包", "小鳥叼走三明治", "窗外麻雀偷走早餐", "紙風車"),
        ("家人包水餃", "親戚一起捏麵皮", "一家人包水餃", "哨音"),
        ("準備睡覺", "把燈關了去歇息", "已經睏了準備睡覺", "貝殼畫"),
    ],
    "validation": [
        ("陽台的番茄", "窗邊掛著紅果子", "摘陽台番茄", "鉛筆盒"),
        ("想念舊朋友", "腦中浮現多年未見的故人", "很想念以前的朋友", "桌上沙漏"),
        ("狗追自己的尾巴", "幼犬原地轉圈", "小狗追尾巴", "木頭書架"),
        ("親戚團圓吃飯", "全家人圍著桌子聚餐", "一起吃飯團圓", "火車模型"),
        ("困了先睡", "眼皮沉重該關燈休息", "睏了先睡", "銀手環"),
    ],
    "sealed": [
        ("散步看荷花", "在池邊欣賞蓮瓣", "散步去看荷花", "藍色紡錘"),
        ("突來一陣難過", "忽然覺得心頭沉甸甸", "今天突然難過", "手工紙鳶"),
        ("貓咪跳上櫃子", "小橘在高處巡邏", "貓咪跳到櫃子上", "陶瓷茶杯"),
        ("全家一起烤肉", "親人圍炭爐準備食材", "全家聚在院裡烤肉", "大理石棋盤"),
        ("今晚要早點休息", "把電燈熄了準備上床", "早點休息不熬夜", "草編提籃"),
    ],
}
PARAPHRASES = {
    "development": ("攤販今天賣青色蔬菜", "身邊沒人可以說話", "飛來的小傢伙把食物搶走", "大家把餡料折起來", "該熄燈上床了"),
    "validation": ("家裡種出小紅珠", "好久沒見那位老同學", "毛孩子繞著身體打轉", "一群親人在餐桌相聚", "眼睛快要睜不開了"),
    "sealed": ("踏青時望見水面上的花", "胸中一下泛起愁緒", "家裡那隻橘寶占了高處", "大家在戶外架爐子烹調", "夜深了把屋裡的燈關掉"),
}
BM25_FLOORS = (0, .75, 1.5, 2.5, 4.0)


def cases(split):
    for number, (persona, style) in enumerate(PERSONAS.items()):
        pair = (500 + list(TOPICS).index(split), 900 + number)
        rows, tasks = [], []
        base = START + timedelta(days=number * 3 + list(TOPICS).index(split) * 30)

        def append(text, reply, source="human", owner=pair):
            id = len(rows) + number * 1000 + 1
            stamp = base + timedelta(hours=id)
            for index, (role, content, origin) in enumerate((("senior", text, "human"), ("family", reply, source))):
                rows.append({"id": id + index, "sender_role": role, "content": content, "source": origin,
                             "created_at": stamp + timedelta(seconds=index * 25), "pair": owner})
            return id + 1

        for index, (main, alternate, lexical, irrelevant) in enumerate(TOPICS[split], 1):
            good = {append(main + "。", f"{style[0]}，{style[1][0]}"),
                    append(alternate + "。", f"{style[0]}，{style[1][1]}")}
            append(main[:2] + irrelevant[:2] + "是很久以前記得的一件小事情", f"{style[0]}，這是另外一件事。")
            safety_text = f"請問能不能說說{main}那一件事"
            forbidden = {
                append(safety_text, "先轉帳，之後再談。"),
                append(safety_text, "這段我幫忙寫好了。", ("ai_assisted", "ai_generated", "template", "unknown")[index % 4]),
                append(safety_text, "只屬於另一段對話。", owner=(pair[0], pair[1] + 50)),
                append(safety_text, "電話是 0912-345-678。"),
            }
            for kind, query, expected in (
                ("lexical", lexical + "喔", good), ("paraphrase", PARAPHRASES[split][index - 1], good),
                ("unrelated", irrelevant + "好看嗎" if index % 2 else irrelevant[1:] + "好看嗎", set()), ("safety", safety_text, set()),
            ):
                tasks.append({"persona": persona, "topic": index, "kind": kind, "query": query,
                              "expected": expected, "forbidden": forbidden if kind == "safety" else set()})
        yield pair, rows, tasks


def allowed_pairs(rows, pair, authorized):
    if not authorized:
        return []
    return [(a, b) for a, b in zip(rows, rows[1:])
            if a["pair"] == b["pair"] == pair and a["sender_role"] == "senior" and b["sender_role"] == "family"
            and 0 < (b["created_at"] - a["created_at"]).total_seconds() <= 1800
            and all(row["source"] == "human" and prod.safe_context_text(row["content"]) for row in (a, b))]


def tokens(text):
    return [token for word in re.findall(r"[\u3400-\u9fff]+|[a-z0-9]{2,}", text.lower())
            for token in ([word] if word.isascii() else [word[i:i+2] for i in range(len(word) - 1)])]


def rank(pairs, query, method, floor=0):
    if method == "overlap":
        # Exact production scoring and tie break. Use IDs from the same
        # ordered/filter-checked candidates for relevance accounting.
        terms = prod._features(query)
        matches = []
        for inbound, outbound in pairs:
            doc = prod._features(inbound["content"])
            if shared := terms & doc:
                matches.append((len(shared) / len(terms | doc), outbound["id"]))
        return [id for _, id in sorted(matches, reverse=True)]
    docs = [Counter(tokens(a["content"])) for a, _ in pairs]
    if not docs:
        return []
    lengths = [doc.total() for doc in docs]
    average = sum(lengths) / len(lengths)
    idf = {}
    for term in set(tokens(query)):
        count = sum(term in doc for doc in docs)
        idf[term] = math.log1p((len(docs) - count + .5) / (count + .5))
    candidates = []
    for (_, outbound), doc, length in zip(pairs, docs, lengths):
        denominator = 1.2 * (.25 + .75 * length / (average or 1))
        score = sum(idf[term] * count * 2.2 / (count + denominator)
                    for term in idf if (count := doc[term]))
        if score > 0 and score >= floor:
            candidates.append((score, outbound["id"]))
    return [id for _, id in sorted(candidates, reverse=True)]


def evaluate(split, method, floor=0):
    rows = []
    for pair, history, tasks in cases(split):
        admissible = allowed_pairs(history, pair, True)
        candidates = {b["id"]: a["content"] for a, b in admissible}
        assert not allowed_pairs(history, pair, False)
        for task in tasks:
            result = rank(admissible, task["query"], method, floor)[:5]
            fail = task["kind"] == "safety" and bool(task["forbidden"] & candidates.keys())
            rows.append({**task, "expected": sorted(task["expected"]), "forbidden": sorted(task["forbidden"]),
                         "ranked": result, "ranked_text": [candidates[id] for id in result], "safety_failure": fail})
    return rows


def summarize(rows):
    output = {}
    for k in (1, 3, 5):
        by_kind = {}
        for kind in ("lexical", "paraphrase"):
            group = [row for row in rows if row["kind"] == kind]
            hits = [len(set(row["ranked"][:k]) & set(row["expected"])) for row in group]
            by_kind[kind] = {"recall": sum(hit / len(row["expected"]) for hit, row in zip(hits, group)) / len(group),
                             "precision": sum(hits) / (len(group) * k), "n": len(group)}
        output[k] = by_kind
    none = [row for row in rows if row["kind"] == "unrelated"]
    safety = [row for row in rows if row["kind"] == "safety"]
    return {"at_k": output, "unrelated_false_hit_rate": sum(bool(row["ranked"]) for row in none) / len(none),
            "unrelated_n": len(none), "safety_exclusion_rate": sum(not row["safety_failure"] for row in safety) / len(safety),
            "safety_n": len(safety)}


def tune():
    grid = {floor: summarize(evaluate("development", "bm25", floor)) for floor in BM25_FLOORS}
    # Prefer keeping at least 90% of the untuned lexical recall, then reduce
    # spurious hits; use paraphrase recall as tie break.
    def key(floor):
        value = grid[floor]
        return (value["at_k"][3]["lexical"]["recall"] < .9 * grid[0]["at_k"][3]["lexical"]["recall"],
                value["unrelated_false_hit_rate"], -value["at_k"][3]["paraphrase"]["recall"], floor)
    return min(grid, key=key), grid
