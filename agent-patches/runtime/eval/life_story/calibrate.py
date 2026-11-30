import os, sys
sys.path.insert(0, os.getcwd())
import numpy as np
from app.rag.embedder import MultilingualE5Embedder, DEFAULT_EMBEDDING_MODEL
STORIES = [
 "使用者二十歲那年從屏東坐了一整天的火車到台北找工作，下車的時候口袋只剩五十塊",
 "使用者小時候家裡窮，過年才吃得到一顆蘋果，與五個兄弟姊妹分著吃",
 "使用者在民國六十幾年於加工區上班，下班時大家會一起去看露天電影",
 "使用者第一個孩子出生那天颱風，接生婆冒著雨走路來的",
 "使用者年輕時在金門當兵，晚上站哨時可以聽到對岸的廣播",
 "使用者1975年在基隆結婚，那天下大雨，客人都淋得濕答答的",
 "使用者年輕時跑船，第一次在日本橫濱看到下雪，高興得不得了",
 "使用者十八歲時在紡織廠當女工，一天要站十二個小時",
]
RELATED = [
 ("我剛剛看電視在演火車，想到我以前北上打拚的日子", 0),
 ("過年快到了，現在小孩都不知道以前多苦", 1),
 ("以前看露天電影好熱鬧喔", 2),
 ("今天颱風好大，讓我想起以前的事", 3),
 ("我孫子要去當兵了", 4),
 ("我跟我太太結婚快五十年了", 5),
 ("你知道日本會下雪嗎", 6),
 ("我以前在工廠做工很辛苦", 7),
]
GENERIC = ["我想聊聊我年輕的時候"]
UNRELATED = ["今天天氣不錯", "我等一下要吃午餐", "我最近膝蓋有點痛", "幫我設定明天早上八點的提醒",
             "高血壓要注意什麼", "你覺得我要不要去散步", "我女兒下週要回來看我", "晚上睡不太好"]
emb = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL, device="cpu")
sv = emb.encode(STORIES, kind="query")
def scores(q): return (sv @ emb.encode([q], kind="query")[0])
print("RELATED: target score / best other story / target rank")
tgt = []
for q, t in RELATED:
    s = scores(q); other = max(np.delete(s, t)); rank = int((s > s[t]).sum()) + 1
    tgt.append(s[t]); print(f"  {s[t]:.3f}  other={other:.3f}  rank={rank}  {q}")
for q in GENERIC:
    s = scores(q); print(f"GENERIC top3 {sorted(s)[-3:]}  {q}")
print("UNRELATED: best story score")
unr = []
for q in UNRELATED:
    s = scores(q); unr.append(s.max()); print(f"  {s.max():.3f}  {STORIES[int(s.argmax())][:14]}  {q}")
print(f"\nmin related target = {min(tgt):.3f}   max unrelated = {max(unr):.3f}")
