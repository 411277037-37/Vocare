"""Current mood that mentions family vs family-only facts (3 runs each)."""
import json, os, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.memory.extractor import extract_candidate_memories
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore
NOW = datetime(2026, 10, 4, 10, 0, tzinfo=timezone(timedelta(hours=8)))
MOOD = [("M1", "我最近常常想起我先生，心裡很難過。"), ("M2", "兒子很久沒回來，我這陣子很孤單。"),
        ("M3", "跟媳婦吵架以後，我這幾天都睡不好。"), ("M4", "女兒搬去國外，我最近心情一直很低落。"),
        ("M5", "想到過世的媽媽，我最近常常哭。")]
FAMILY = [("F1", "我女兒下個月要結婚。"), ("F2", "我兒子在台中當工程師。"), ("F3", "我跟兒子最近意見不合。"),
          ("F4", "我孫子考上大學了。"), ("F5", "我先生以前很會煮飯。")]
out = {}
for key, text in MOOD + FAMILY:
    runs = []
    for _ in range(3):
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "m.db"); store.initialize(now=NOW)
            summary = extract_pending_memories([text], store=store, now=NOW)
            runs.append({"health_obs": summary.health_observation_count,
                         "stored": [(r["type"], r["sensitive"], r["content"]) for r in store.all_memories()]})
    out[key] = {"text": text, "runs": runs}
    print(key, [r["health_obs"] for r in runs], flush=True)
json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
