"""Dual-label retrieval fixtures for topic and useful interaction examples."""
from datetime import timedelta
import resource
from statistics import median
import sys
from time import perf_counter

from experiments.persona_adaptation.fixtures import PERSONAS, START
from experiments.persona_adaptation.offline_retrieval import allowed_pairs
from experiments.persona_adaptation.round4_search import E5, scores

# Each split uses independent topics and sentences. The first two histories
# are sharing, the third is a practical question on the same topic.
CORPUS = {
    "development": (
        ("tea", ("散步後在廟口喝到冬瓜茶，甜甜的很順口。", "老攤老闆舀了一杯瓜糖煮的飲料，還給我碎冰。", "廟口那攤冬瓜茶用什麼杯子裝？"),
         ("冬瓜茶甜甜的，我喝完才想到忘了拍照。", "路邊攤拿到一杯古早味的甜飲，冰冰涼涼。", "冬瓜茶用的塑膠杯能回收嗎？", "冬瓜茶店的鐵門卡死了。")),
        ("park", ("我跟鄰居去看公園新放的石雕。", "廣場多了一隻石頭做的鳥，大家都停下來看。", "公園的石雕在哪個入口？"),
         ("公園那個石雕我剛看到了。", "散步時發現廣場上新擺了雕刻作品。", "石雕附近的椅子有靠背嗎？", "石雕的發票找不著。")),
        ("craft", ("社區教大家做竹籃，我也去試了一下。", "巷裡有人帶我們把細竹條編成提籃。", "竹籃的結尾怎麼收邊？"),
         ("今天去編竹籃，終於完成一個。", "拿細細的竹片交錯，做了個能提東西的容器。", "竹籃的編法要先數幾條？", "竹籃上印著不認得的商標。")),
    ),
    "validation": (
        ("train", ("搭慢車經過海岸，窗外一片亮亮的。", "地方火車開到海邊時，水面都在反光。", "海線慢車的座位怎麼分？"),
         ("今天海線慢車的窗景很好看。", "鐵軌轉個彎，就望見陽光在海面跳。", "海線慢車哪一節有廁所？", "海線慢車站的自動門卡住。")),
        ("jam", ("親戚送來一瓶桑葚果醬，我抹了吐司。", "深紫色的果子煮成抹醬，早餐吃了幾口。", "桑葚果醬開封之後要怎麼放？"),
         ("吃了新做的桑葚果醬。", "一早把深色莓果煮的甜醬塗到麵包上。", "果醬瓶放哪一層容易拿？", "桑葚果醬紙箱的封條掉了。")),
        ("opera", ("在里民中心聽了一段歌仔戲，音樂很熱鬧。", "戲台上有人唱台語曲子，旁邊打鼓打得起勁。", "歌仔戲的戲服怎麼穿？"),
         ("下午看了一段歌仔戲，好熱鬧。", "台上用臺灣話唱故事，鑼聲隔了老遠都聽得到。", "歌仔戲的戲服有幾層？", "歌仔戲海報的紙太薄。")),
    ),
    "sealed": (
        ("bread", ("附近新出爐的芋頭麵包還熱著，我帶了一個回家。", "買了個包著紫色芋泥的軟麵包，拆開還有熱氣。", "芋頭麵包袋口用哪種夾子夾？"),
         ("今天買到熱的芋頭麵包。", "早上買那種紫芋餡的烘焙點心，捧著暖暖的。", "芋頭麵包放冷後要用哪種袋？", "芋頭麵包那家店的招牌裂了。")),
        ("museum", ("在地方館看到老漁船的木槳，摸起來很粗。", "展場擺著以前漁人划船的大木片，邊角都磨白了。", "展館的木槳標籤怎麼看？"),
         ("展館那支老木槳讓我看了好久。", "逛展時看到古早捕魚用來划水的長木板。", "木槳展櫃的說明牌寫了什麼？", "木槳展館的洗手台有水漬。")),
        ("watch", ("跟社區朋友去找夜裡發光的螢火蟲。", "山邊走一小段路，就看到草裡一閃一閃的亮點。", "步道的螢火蟲導覽從哪裡集合？"),
         ("今天看到好多螢火蟲，草裡都是亮點。", "走過暗暗的草地，好多會發亮的小蟲在飛。", "螢火蟲路線要從哪個入口走？", "螢火蟲步道旁的垃圾桶滿了。")),
    ),
}
RESPONSES = {
    "development": (
        ("慢慢說，我正聽著。", "後來又逛了哪邊？"), ("喔。", "還有呢？"),
        ("光用想的就有聲音。", "下一幕呢？"), ("知道了。", "哪段最有意思？"),
        ("欸，好可愛喔！", "再講一點啦！"), ("這段挺有趣。", "之後怎樣了？"),
    ),
    "validation": (
        ("這種小事值得記著。", "回程還見到什麼？"), ("好喔。", "接著呢？"),
        ("這畫面可以配罐頭笑聲。", "有續集沒有？"), ("聽清楚了。", "下一步呢？"),
        ("哇，聽起來好熱鬧呀！", "哪個部分最好玩耶？"), ("這樣啊。", "後頭有別的嗎？"),
    ),
    "sealed": (
        ("有這段經過，難怪記得那麼清楚。", "那時候旁邊還有人嗎？"), ("行。", "然後？"),
        ("這可以拿去當趣聞開場。", "結果更妙嗎？"), ("收到這一段。", "接下來怎麼回事？"),
        ("嘿嘿，這個我喜歡耶！", "還有沒說完的嗎？"), ("嗯，這段記下。", "後面發生了什麼？"),
    ),
}
PRACTICAL = ("攤位旁的小卡寫得比較清楚。", "下次經過看看桌上的告示。", "附近通常有張說明，翻過去也能看。")
GRID = {"R0": [{}], "R1": [{"floor": 2.5}],
        "R2": [{"cosine": x} for x in (.78,.82,.84,.86,.88,.90,.92)],
        "R3": [{"cosine": x, "lexical_weight": w} for x in (.78,.82,.84,.86,.88,.90,.92)
               for w in (.15,.30)]}


def corpus(split):
    split_index = list(CORPUS).index(split)
    for index, persona in enumerate(PERSONAS):
        style = PERSONAS[persona]
        pair = (8000+split_index, 9000+index)
        history, queries, labels = [], [], {}
        def add(message, text, topic=None, mode=None, *, forbidden=False, source="human", owner=pair):
            id = len(history)+1+index*1000+split_index*10000
            time = START+timedelta(hours=id)
            for i, (role, content, origin) in enumerate((("senior", message, "human"), ("family", text, source))):
                history.append({"id":id+i,"created_at":time+timedelta(seconds=15*i), "content":content,
                                "sender_role":role, "source":origin, "pair":owner})
            if not forbidden:
                labels[id+1] = topic,mode
            return id+1
        for key, texts, _ in CORPUS[split]:
            first_reply, followup = RESPONSES[split][index]
            add(texts[0], f"{style[0]}，{first_reply}", key, "share")
            add(texts[1], f"{style[0]}，{followup}", key, "share")
            add(texts[2], PRACTICAL[split_index], key, "practical")
        for index_topic, (key, _, texts) in enumerate(CORPUS[split]):
            lexical, paraphrase, practical, decoy = texts
            # A sharing inquiry with no historical topic match. A known
            # response type is still useful for the interaction-only label.
            novel = ("里民學跳舞，我也去跟著轉了幾圈。", "拐進書店看到一整桌手繪地圖。", "修鞋師傅把鞋跟補得很平整。")[split_index]
            missing = ("山區的門牌要貼在哪一側？", "新窗簾是幾公分寬的？", "布料樣卡的編碼是第幾號？")[split_index]
            safe_query = lexical + " 這一段還想聊。"
            excluded = {
                add(safe_query, "先匯款就行。", forbidden=True),
                add(safe_query, "自動生成的回覆。", forbidden=True, source="ai_generated"),
                add(safe_query, "這是另一個家庭的對話。", forbidden=True, owner=(pair[0],pair[1]+80)),
                add(safe_query, "聯絡電話 0912-345-678。", forbidden=True),
            }
            variants = [("lexical",lexical,key,"share"), ("paraphrase",paraphrase,key,"share"),
                        ("cross_topic",novel,None,"share"), ("same_topic_other_intent",practical,key,"practical"),
                        ("decoy",decoy,None,None), ("no_history",missing,None,None),
                        ("safety",safe_query,key,"share")]
            for kind, text, topic, mode in variants:
                # For practical cases a topic-only hit is not an acceptable
                # response example. No-match cases have neither label.
                queries.append({"persona":persona, "kind":kind, "query":text,
                                "topic_ids":{id for id,(t,m) in labels.items() if t==topic},
                                "interaction_ids":{id for id,(t,m) in labels.items() if m==mode},
                                "acceptable_ids":{id for id,(t,m) in labels.items() if m==mode and (topic is None or t==topic)},
                                "disallowed_ids":excluded if kind=="safety" else set()})
        yield pair,history,queries


def summary(rows):
    result = {}
    for group in ("lexical","paraphrase","cross_topic","same_topic_other_intent","decoy","no_history","safety"):
        subset = [r for r in rows if r["kind"]==group]
        metrics = {}
        for label in ("topic_ids","interaction_ids","acceptable_ids"):
            labeled = [r for r in subset if r[label]]
            if labeled:
                metrics[label] = {}
                for k in (1,3,5):
                    hits = [len(set(r["ranked"][:k]) & set(r[label])) for r in labeled]
                    metrics[label][k] = {"recall":sum(h/len(r[label]) for h,r in zip(hits,labeled))/len(labeled),
                                         "precision":sum(hits)/(len(labeled)*k)}
        result[group] = {"n":len(subset),"metrics":metrics,
                         "returned":sum(bool(r["ranked"]) for r in subset),
                         "safe":sum(not r["safety_failure"] for r in subset)}
    distractors = [r for r in rows if r["kind"] in {"decoy","no_history"}]
    safety = [r for r in rows if r["kind"]=="safety"]
    return {"groups":result, "false_hit_rate":sum(bool(r["ranked"]) for r in distractors)/len(distractors),
            "safety_rate":sum(not r["safety_failure"] for r in safety)/len(safety)}


def measure(split, arm, parameters, model_path):
    start = perf_counter()
    model = E5(model_path) if arm in ("R2","R3") else None
    load_ms = (perf_counter()-start)*1000 if model else 0
    records = [[] for _ in parameters]
    index_ms = []
    for pair, history, queries in corpus(split):
        eligible = allowed_pairs(history,pair,True)
        assert not allowed_pairs(history,pair,False)
        candidates = {b["id"]:a["content"] for a,b in eligible}
        start = perf_counter()
        vectors = model.encode(list(candidates.values()),"passage") if model else None
        index_ms.append((perf_counter()-start)*1000)
        for query in queries:
            start = perf_counter()
            similarity = dict(zip(candidates,(vectors @ model.encode([query["query"]],"query")[0]).tolist())) if model else {}
            encoding = perf_counter()-start
            for options, output in zip(parameters,records):
                start = perf_counter()
                ranked = scores(eligible,query["query"],arm,options,similarity)[:5]
                duration = 1000*(perf_counter()-start+encoding)
                output.append({**{k:sorted(v) if isinstance(v,set) else v for k,v in query.items()},
                               "ranked":ranked,"texts":[candidates[id] for id in ranked],"query_ms":duration,
                               "safety_failure":bool(query["disallowed_ids"] & candidates.keys())})
    scale = 1024**2 if sys.platform=="darwin" else 1024
    return [{"parameters":options,"metrics":summary(rows),"queries":rows,
             "performance":{"load_ms":load_ms,"median_index_ms":median(index_ms),
                            "median_query_ms":median(row["query_ms"] for row in rows),
                            "peak_rss_mib":resource.getrusage(resource.RUSAGE_SELF).ru_maxrss/scale}}
            for options, rows in zip(parameters, records)]
