"""Run each probe sentence through the full Memory pipeline of the copy in cwd."""

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta, timezone
from pathlib import Path

sys.path.insert(0, os.getcwd())

from app.memory.context import build_memory_context  # noqa: E402
from app.memory.extractor import extract_candidate_memories  # noqa: E402
from app.memory.service import extract_pending_memories  # noqa: E402
from app.memory.storage import MemoryStore  # noqa: E402

NOW = datetime(2026, 10, 3, 10, 0, tzinfo=timezone(timedelta(hours=8)))

PROBES = [
    # (id, group, text)
    ("A01", "keep", "我退休前是國小老師。"),
    ("A02", "keep", "我年輕的時候住在台南。"),
    ("A03", "keep", "我以前在郵局上班了三十年。"),
    ("A04", "keep", "我小時候住在眷村。"),
    ("A05", "keep", "我以前很喜歡去爬山。"),
    ("A06", "keep", "我以前每天都會騎腳踏車上班。"),
    ("A07", "keep", "我有白內障，去年開過刀。"),
    ("A08", "keep", "我上週三已經去過醫院了。"),
    ("A09", "keep", "我昨天去看了牙醫，醫生說下個月要再回診。"),
    ("A10", "keep", "上個月我去女兒家住了一個禮拜。"),
    ("A11", "keep", "我下週三下午兩點要去看醫生。"),
    ("A12", "keep", "我女兒叫美玲。"),
    ("A13", "keep", "我最近膝蓋不好。"),
    ("B01", "story", "1975年我在基隆結婚，那天下大雨，客人都淋得濕答答的。"),
    ("B02", "story", "小時候住眷村，常跟隔壁的小孩去偷摘芒果，被老伯追著跑。"),
    ("B03", "story", "我年輕的時候跑船，第一次在日本橫濱看到下雪，高興得不得了。"),
    ("B04", "story", "我六十歲那年中風，在醫院住了一個月，那時候很怕再也走不了路。"),
    ("B05", "story", "我先生過世那年，我每天晚上都睡不著，是鄰居陪著我。"),
    ("B06", "story", "我十八歲的時候在紡織廠當女工，一天要站十二個小時。"),
]


def run_one(text: str) -> dict:
    with tempfile.TemporaryDirectory() as tmp:
        store = MemoryStore(Path(tmp) / "memory.db")
        store.initialize(now=NOW)
        captured: list[dict] = []

        def recording(*args, **kwargs):
            result = extract_candidate_memories(*args, **kwargs)
            captured.extend(json.loads(json.dumps(result)))
            return result

        summary = extract_pending_memories(
            [text], store=store, extractor=recording, now=NOW
        )
        rows = store.all_memories()
        expired_in_10y = store.expire_active(now=NOW + timedelta(days=3650))
        context = build_memory_context([dict(row) for row in rows])
        return {
            "candidates": [
                {
                    "type": c["type"],
                    "content": c["content"],
                    "scores": [
                        c["personalization"]["score"],
                        c["future_relevance"]["score"],
                        c["persistence"]["score"],
                    ],
                    "sensitive": c["sensitive"],
                }
                for c in captured
            ],
            "stored": [
                {
                    "type": row["type"],
                    "status": row["status"],
                    "expires_at": row["expires_at"],
                    "in_turn_context": row["content"] in context,
                }
                for row in rows
            ],
            "health_observations": summary.health_observation_count,
            "expired_after_10y": expired_in_10y,
        }


def main() -> None:
    out = {}
    for probe_id, group, text in PROBES:
        try:
            out[probe_id] = {"group": group, "text": text, **run_one(text)}
        except Exception as exc:  # keep going; record the failure
            out[probe_id] = {"group": group, "text": text, "error": repr(exc)}
        print(probe_id, json.dumps(out[probe_id], ensure_ascii=False), flush=True)
    Path(sys.argv[1]).write_text(json.dumps(out, ensure_ascii=False, indent=1))


if __name__ == "__main__":
    main()
