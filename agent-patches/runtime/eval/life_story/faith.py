"""24 reminiscence replies against seeded life stories, for a faithfulness check."""
import asyncio, json, os, sys, tempfile
from datetime import datetime
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.agent.executor import AgentExecutor
from app.llm.env import load_groq_env
from app.llm.groq_provider import GroqLLMProvider
from app.memory.semantic import MemorySemanticRetriever
from app.memory.storage import MemoryStore
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder

NOW = datetime.now().astimezone()
STORIES = [
    "使用者在民國六十幾年於加工區上班，下班時大家會一起去看露天電影",
    "使用者十八歲時在紡織廠當女工，一天要站十二個小時",
    "使用者小時候家裡窮，過年才吃得到一顆蘋果，與五個兄弟姊妹分著吃",
    "使用者第一個孩子出生那天颱風，接生婆冒著雨走路來的",
    "使用者的先生過世那年，她每天晚上都睡不著，是鄰居陪著她",
    "使用者二十歲那年從屏東坐了一整天的火車到台北找工作，下車的時候口袋只剩五十塊",
    "使用者年輕時常和姊姊去河邊洗衣服，邊洗邊唱歌",
    "使用者結婚時穿的是自己縫的旗袍",
]
PROMPTS = [
    "我突然很想聊聊以前在工廠上班的日子。",
    "過年快到了，現在小孩都不知道以前多苦。",
    "我第一個孩子出生的時候很驚險。",
    "最近常常想起我先生。",
    "我年輕的時候第一次去台北，什麼都不懂。",
    "以前我跟我姊姊感情很好。",
    "你知道嗎，我結婚的衣服是自己做的。",
    "以前的電影比現在好看。",
    "我先生過世那年真的很難熬。",
]
PLAN = {"status": "ready", "safety": {"triggered": False}, "route": "chat", "router_reason": "t",
        "decision": {"use_memory": True, "use_health_state": False, "use_rag": False, "tool": None, "reason": "t"}}

class Rec(MemorySemanticRetriever):
    last = []
    def search(self, *a, **k):
        m = super().search(*a, **k); Rec.last = [x.memory["content"] for x in m]; return m

async def main():
    load_groq_env()
    with tempfile.TemporaryDirectory() as tmp:
        store = MemoryStore(Path(tmp) / "m.db"); store.initialize(now=NOW)
        s = {"score": 2, "reason": "seed"}
        for c in STORIES:
            store.save_memory({"type": "life_story", "content": c, "personalization": s, "future_relevance": s,
                               "persistence": s, "confidence": "high", "sensitive": "none", "event_time": None,
                               "relation": "new", "target_memory_id": None}, 6, c, now=NOW)
        emb = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL, device="cpu")
        r = Rec(emb); r.backfill_store(store, now=NOW)
        ex = AgentExecutor(llm=GroqLLMProvider(), memory_store=store, life_story_retriever=r)
        out = []
        for p in PROMPTS:
            for i in range(int(sys.argv[2]) if len(sys.argv) > 2 else 3):
                res = await ex.execute(p, PLAN)
                out.append({"prompt": p, "run": i, "stories": list(Rec.last), "reply": res.text})
                print(json.dumps(out[-1], ensure_ascii=False), flush=True)
        json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
asyncio.run(main())
