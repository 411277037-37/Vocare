import json, os, sys
sys.path.insert(0, os.getcwd())
from datetime import datetime, timedelta, timezone
from app.memory.extractor import extract_candidate_memories
from app.memory.scorer import calculate_memory_score
now = datetime(2026, 10, 3, 10, 0, tzinfo=timezone(timedelta(hours=8)))
SENTENCES = {
    "H1": "我四十歲那年開刀拿掉膽囊，住院的時候我太太天天煮魚湯給我喝。",
    "H2": "我六十歲那年中風，在醫院住了一個月。",
    "H3": "我五十幾歲的時候割過甲狀腺。",
    "V1": "我上週三已經去過醫院了。",
    "V2": "我前天去診所拿藥了。",
    "V3": "我昨天去看了牙醫。",
}
out = {}
for key, text in SENTENCES.items():
    runs = []
    for _ in range(5):
        cands = extract_candidate_memories(text, existing_memories=[], now=now)
        runs.append([(c["type"], c["persistence"]["score"], calculate_memory_score(c).should_store, c["sensitive"], c["content"]) for c in cands])
    out[key] = {"text": text, "runs": runs}
    print(key, flush=True)
json.dump(out, open(sys.argv[1], "w"), ensure_ascii=False, indent=1)
