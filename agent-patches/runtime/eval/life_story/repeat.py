import os, sys
sys.path.insert(0, os.getcwd())
from datetime import datetime, timedelta, timezone
from app.memory.extractor import extract_candidate_memories
now = datetime(2026, 9, 21, 10, 0, tzinfo=timezone(timedelta(hours=8)))
existing = [{"id": 1, "type": "relationship", "content": "使用者的女兒叫美玲", "confidence": "high"}]
for i in range(5):
    out = extract_candidate_memories("我女兒美玲住在高雄。", existing_memories=existing, now=now)
    print(i, [(c["type"], c["persistence"]["score"], c["relation"]) for c in out], flush=True)
