"""Past states inside stories vs current states: types, permanence, health records (3 runs each)."""
import json, os, sys, tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
sys.path.insert(0, os.getcwd())
from app.memory.extractor import extract_candidate_memories
from app.memory.service import extract_pending_memories
from app.memory.storage import MemoryStore

NOW = datetime(2026, 10, 3, 10, 0, tzinfo=timezone(timedelta(hours=8)))
PAST = [
    ("G1", "我先生過世那年，我每天晚上都睡不著，是鄰居陪著我。"),
    ("G2", "我四十幾歲失業的時候，整天心情很差，常常吃不下飯。"),
    ("G3", "我媽媽走的那陣子，我哭了好幾個月。"),
    ("G4", "年輕時在工地做工，腰常常痛到站不起來。"),
    ("G5", "我小時候身體很差，三天兩頭就發燒。"),
    ("G6", "剛退休那一兩年，我覺得很孤單，每天都不知道要做什麼。"),
]
CURRENT = [
    ("K1", "我最近晚上都睡不著。"),
    ("K2", "這幾天心情很差，吃不下飯。"),
    ("K3", "我腰最近常常痛。"),
    ("K4", "我先生過世以後，我現在晚上還是常常睡不著。"),
    ("K5", "我最近常常想起我先生，心裡很難過。"),
]
out = {}
for key, text in PAST + CURRENT:
    runs = []
    for _ in range(3):
        with tempfile.TemporaryDirectory() as tmp:
            store = MemoryStore(Path(tmp) / "m.db"); store.initialize(now=NOW)
            cap = []
            def rec(*a, **k):
                r = extract_candidate_memories(*a, **k); cap.extend(json.loads(json.dumps(r))); return r
            summary = extract_pending_memories([text], store=store, extractor=rec, now=NOW)
            rows = store.all_memories()
            runs.append({
                "health_obs": summary.health_observation_count,
                "stored": [(r["type"], r["persistence"], r["expires_at"] is None, r["sensitive"], r["content"]) for r in rows],
            })
    out[key] = {"text": text, "group": "past" if key.startswith("G") else "current", "runs": runs}
    print(key, [r["health_obs"] for r in runs], flush=True)
json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
