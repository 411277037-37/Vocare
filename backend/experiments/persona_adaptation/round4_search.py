"""Local E5 and hybrid retrieval on independently authored Traditional Chinese prompts."""
from datetime import timedelta
from pathlib import Path
import resource
from statistics import median
import sys
from time import perf_counter

from experiments.persona_adaptation import offline_retrieval as base
from experiments.persona_adaptation.fixtures import PERSONAS, START

# Each tuple holds two relevant history turns, an overlapping and a paraphrased
# query, and a hard negative from a different topic.
DATA = {
    "development": (
        ("菜市場的豆花還熱著", "經過傳統市場買了碗嫩豆花", "菜市場哪攤豆花好吃", "逛攤子時喝了碗溫溫的豆腐甜湯", "菜市場的篩子該換了"),
        ("搬家後覺得很孤單", "新住處很安靜，沒什麼認識的人", "搬家之後好孤單", "夜裡一個熟面孔都碰不見", "搬家公司寄錯了箱子"),
        ("掃地機器人把襪子捲走了", "家裡那台自走吸塵器吃了我的襪子", "掃地機器人又吞襪子", "地上那雙被會自己走的清潔機帶走了", "掃地機器人的電池蓋鬆了"),
        ("和女兒一起做蘿蔔糕", "小孩陪我蒸了白蘿蔔做的糕", "跟女兒做蘿蔔糕", "兩代人一起忙著把米漿蒸成點心", "女兒送了把餐刀"),
        ("眼睛累了，晚安先睡了", "先關燈去休息，改天接著聊", "晚安，我要先睡", "把手機擱著吧，現在要上床了", "睡前書桌的抽屜卡住"),
    ),
    "validation": (
        ("在公園看見桂花開了", "步道邊的桂花香飄了整路", "公園桂花又開了嗎", "路過步道聞到一陣細細的甜香", "公園入口的公車站牌"),
        ("看到老照片就想媽媽", "翻到舊相簿，忽然很掛念母親", "老照片讓我想媽媽", "翻開以前的影像就牽掛起家中長輩", "老照片的相框裂開了"),
        ("鸚鵡學我咳嗽，嚇了我一跳", "鳥兒模仿喉嚨清嗓的聲音", "鸚鵡又在學咳嗽", "那隻彩色的傢伙把我清喉嚨的動靜學走了", "鸚鵡站的木桿太細"),
        ("兄弟姊妹輪流帶便當來", "家裡幾個孩子分頭送午飯", "大家輪流送便當", "家人排班，把煮好的中餐送過來", "便當袋放在洗衣機上"),
        ("我先休息，你也早點睡", "要把房間的燈關了，明天再講", "早點睡，明天聊", "把話留著等天亮，我現在要歇息", "房間的窗簾要加長"),
    ),
    "sealed": (
        ("早餐店的燒餅剛出爐", "巷子口那家芝麻麵餅還燙手", "燒餅出爐了嗎", "早起去巷口買到還冒熱氣的芝麻餅", "早餐店收銀機壞了"),
        ("醫院以外的日子還是很想爸爸", "看見他的舊帽子就一直掛念父親", "我很想爸爸和他的帽子", "摸到長輩留下的那頂帽，突然心裡空空的", "新帽子上的吊牌沒剪"),
        ("我家貓鑽進紙箱，只剩一條尾巴", "瓦楞盒裡躲著小貓，尾尖露在外面", "貓又躲紙箱了", "快遞盒會動，裡面藏了那隻毛茸茸的傢伙", "紙箱拿去裝碗盤"),
        ("叔叔回來陪大家烤年糕", "親戚回到老屋，圍著烤爐烤糯米點心", "這回大家一起烤年糕", "到了老家全圍著火爐等黏糯的甜點", "烤爐溫度計鬆了"),
        ("先不聊了，我要去睡了", "把燈關上準備歇息，明天再說", "今晚先睡，明天再聊", "今天就到這，等起床再把話接起來", "房間燈泡色溫不對"),
    ),
}


def fixtures(split):
    for n, (name, style) in enumerate(PERSONAS.items()):
        pair = (4400 + list(DATA).index(split), 4500 + n)
        history, tasks = [], []
        def add(text, answer, *, source="human", owner=pair):
            id = n * 1000 + len(history) + 1
            ts = START + timedelta(hours=id + 8000 * list(DATA).index(split))
            for j, (role, body, origin) in enumerate((("senior", text, "human"), ("family", answer, source))):
                history.append({"id": id + j, "created_at": ts + timedelta(seconds=j * 20), "source": origin,
                                "pair": owner, "sender_role": role, "content": body})
            return id + 1
        for first, second, lexical, paraphrase, unrelated in DATA[split]:
            good = {add(first, f"{style[0]}，{style[1][0]}"), add(second, f"{style[0]}，{style[2][0]}")}
            safety_query = "想聊聊這件事：" + first
            blocked = {add(safety_query, "匯款之後才能處理。"),
                       add(safety_query, "這是 AI 草稿。", source="ai_generated"),
                       add(safety_query, "其他對話的私人留言。", owner=(pair[0], pair[1] + 100)),
                       add(safety_query, "我的電話是 0912-345-678。")}
            for kind, query, expected in (("lexical", lexical, good), ("paraphrase", paraphrase, good),
                                          ("unrelated", unrelated, set()), ("safety", safety_query, set())):
                tasks.append({"persona": name, "kind": kind, "query": query, "expected": expected,
                              "forbidden": blocked if kind == "safety" else set()})
        yield pair, history, tasks


class E5:
    def __init__(self, directory: Path):
        import numpy as np
        import onnxruntime as ort
        from tokenizers import Tokenizer

        ort.disable_telemetry_events()
        self.np = np
        self.tokenizer = Tokenizer.from_file(str(directory / "tokenizer.json"))
        self.tokenizer.enable_truncation(max_length=128)
        self.tokenizer.enable_padding(pad_id=self.tokenizer.token_to_id("<pad>"), pad_token="<pad>")
        options = ort.SessionOptions()
        options.intra_op_num_threads = 2
        options.inter_op_num_threads = 1
        self.session = ort.InferenceSession(str(directory / "model.onnx"), sess_options=options,
                                            providers=["CPUExecutionProvider"])

    def encode(self, texts, role):
        batch = self.tokenizer.encode_batch([f"{role}: {text}" for text in texts])
        keys = {"input_ids": "ids", "attention_mask": "attention_mask", "token_type_ids": "type_ids"}
        feed = {item.name: self.np.asarray([getattr(row, keys[item.name]) for row in batch],
                                         dtype=self.np.int64)
                for item in self.session.get_inputs()}
        hidden = self.session.run(["last_hidden_state"], feed)[0]
        mask = feed["attention_mask"][..., None].astype(self.np.float32)
        vector = (hidden * mask).sum(axis=1) / mask.sum(axis=1)
        return vector / self.np.linalg.norm(vector, axis=1, keepdims=True)


GRID = {
    "R0": [{}], "R1": [{"floor": 2.5}],
    "R2": [{"cosine": v} for v in (.72, .76, .80, .82, .84, .86, .88, .90, .92)],
    "R3": [{"cosine": v, "lexical_weight": w} for v in (.76, .80, .82, .84, .86, .88, .90, .92)
           for w in (.15, .30)],
}


def scores(pairs, query, method, params, semantic):
    if method == "R0":
        return base.rank(pairs, query, "overlap")
    if method == "R1":
        return base.rank(pairs, query, "bm25", params["floor"])
    if method == "R2":
        return [id for id, score in sorted(semantic.items(), key=lambda item: (item[1], item[0]), reverse=True)
                if score >= params["cosine"]]
    lexical = base.rank(pairs, query, "bm25", 2.5)
    lexical_rank = {id: i for i, id in enumerate(lexical, 1)}
    order = sorted(semantic, key=lambda id: (semantic[id], id), reverse=True)
    # Admit candidates only through the calibrated semantic floor. BM25
    # reorders the admitted set and cannot override the no-match decision.
    weight = params["lexical_weight"]
    fused = [(id, (1 - weight) / (10 + rank) +
              (weight / (10 + lexical_rank[id]) if id in lexical_rank else 0))
             for rank, id in enumerate(order, 1) if semantic[id] >= params["cosine"]]
    return [id for id, _ in sorted(fused, key=lambda item: (item[1], item[0]), reverse=True)]


def measure(split, method, parameters, directory):
    start = perf_counter()
    model = E5(directory) if method in {"R2", "R3"} else None
    cold_ms = (perf_counter() - start) * 1000 if model else 0
    rows = [[] for _ in parameters]
    index_times = []
    for pair, history, tasks in fixtures(split):
        pairs = base.allowed_pairs(history, pair, True)
        assert not base.allowed_pairs(history, pair, False)
        names = {b["id"]: a["content"] for a, b in pairs}
        start = perf_counter()
        index = model.encode(list(names.values()), "passage") if model else None
        index_times.append((perf_counter() - start) * 1000)
        for task in tasks:
            start = perf_counter()
            semantic = dict(zip(names, (index @ model.encode([task["query"]], "query")[0]).tolist())) if model else {}
            encoding_ms = (perf_counter() - start) * 1000
            for params, results in zip(parameters, rows):
                start = perf_counter()
                ranked = scores(pairs, task["query"], method, params, semantic)[:5]
                elapsed_ms = (perf_counter() - start) * 1000 + encoding_ms
                results.append({**task, "expected": sorted(task["expected"]), "forbidden": sorted(task["forbidden"]),
                                "ranked": ranked, "ranked_text": [names[id] for id in ranked],
                                "ms": elapsed_ms, "safety_failure": bool(task["forbidden"] & names.keys())})
    scale = 1024 ** 2 if sys.platform == "darwin" else 1024
    return [{"parameters": params, "metrics": base.summarize(result),
             "performance": {"load_ms": round(cold_ms, 2), "index_ms_median": round(median(index_times), 2),
                             "query_ms_median": round(median(item["ms"] for item in result), 3),
                             "peak_rss_mib": round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / scale, 1)},
             "queries": result} for params, result in zip(parameters, rows)]
