import os, sys
sys.path.insert(0, os.getcwd())
from datetime import datetime, timedelta, timezone
from app.memory.extractor import extract_candidate_memories
now = datetime(2026, 9, 21, 10, 0, tzinfo=timezone(timedelta(hours=8)))
existing = [{"id": 1, "type": "routine", "content": "使用者平常晚上十點就睡", "confidence": "high"}]
for i in range(5):
    out = extract_candidate_memories("我最近失眠，常常到凌晨一點才睡。", existing_memories=existing, now=now)
    print(i, [(c["type"], c["relation"]) for c in out], flush=True)
