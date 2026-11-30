"""Added latency of life story recall inside AgentExecutor._load_memory (mps)."""
import asyncio, os, statistics, sys, tempfile, time
from datetime import datetime
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.agent.executor import AgentExecutor
from app.memory.semantic import MemorySemanticRetriever
from app.memory.storage import MemoryStore
from app.rag.embedder import DEFAULT_EMBEDDING_MODEL, MultilingualE5Embedder

NOW = datetime.now().astimezone()
def cand(t, c):
    s = {"score": 2, "reason": "seed"}
    return {"type": t, "content": c, "personalization": s, "future_relevance": s, "persistence": s,
            "confidence": "high", "sensitive": "none", "event_time": None, "relation": "new", "target_memory_id": None}

embedder = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL, device="mps")
t0 = time.perf_counter(); embedder.load(); print(f"load {1000*(time.perf_counter()-t0):.0f} ms")
for n in (50, 200, 500):
    with tempfile.TemporaryDirectory() as tmp:
        store = MemoryStore(Path(tmp) / "m.db"); store.initialize(now=NOW)
        for i in range(n):
            t = "life_story" if i % 3 == 0 else "fact"
            store.save_memory(cand(t, f"使用者第{i}件事：民國{50+i%40}年在第{i}個地方工作，遇到很多人"), 6, "x", now=NOW)
        retriever = MemorySemanticRetriever(embedder); retriever.backfill_store(store, now=NOW)
        plain = AgentExecutor(llm=None, memory_store=store)
        story = AgentExecutor(llm=None, memory_store=store, life_story_retriever=retriever)
        text = "我想聊聊以前在工廠上班的日子"
        def timed(ex, k=30):
            out = []
            for _ in range(k):
                t = time.perf_counter(); asyncio.run(ex._load_memory(text)); out.append(1000*(time.perf_counter()-t))
            return out
        if n == 50:
            fresh = MultilingualE5Embedder(DEFAULT_EMBEDDING_MODEL, device="mps"); fresh.load()
            cold = AgentExecutor(llm=None, memory_store=store, life_story_retriever=MemorySemanticRetriever(fresh))
            t = time.perf_counter(); asyncio.run(cold._load_memory(text)); print(f"first encode after load (no warm-up): {1000*(time.perf_counter()-t):.0f} ms")
        a, b = timed(plain), timed(story)
        print(f"N={n:3d}  without stories median {statistics.median(a):6.1f} ms | with stories median {statistics.median(b):6.1f} ms  (+{statistics.median(b)-statistics.median(a):.1f} ms, p95 {sorted(b)[int(0.95*len(b))-1]:.1f})")
