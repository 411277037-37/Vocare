"""Opt-in Groq + local E5 memory smoke with synthetic, isolated evidence only.

Run: python -m eval.memory_policy_live --run-groq
This is a bounded developer smoke, not human acceptance or a statistical study.
"""
from __future__ import annotations

import argparse
import asyncio
from dataclasses import asdict
from datetime import datetime, timedelta
from functools import partial
import json
import os
from pathlib import Path
import re
from types import SimpleNamespace
from zoneinfo import ZoneInfo

from app.agent.executor import AgentExecutor
from app.health.storage import HealthObservationStore
from app.llm.env import load_groq_env
from app.llm.groq_provider import GroqLLMProvider
from app.memory.extractor import DEFAULT_MEMORY_MODEL, extract_candidate_memories
from app.memory.semantic import MemorySemanticRetriever
from app.memory.service import MemorySourceTurn, extract_pending_memories
from app.memory.storage import MemoryStore
from app.memory.transcript import format_conversation
from app.rag.embedder import MultilingualE5Embedder


NOW = datetime(2026, 11, 17, 10, tzinfo=ZoneInfo("Asia/Taipei"))
MAX_API_CALLS = 20
CASE_IDS = (
    "explicit_preference", "stable_routine", "unimportant_chat", "dated_event", "duplicate",
    "preference_correction", "temporary_activity_pause", "health_chronology", "undiagnosed_health_concern",
    "ai_description_not_evidence", "confirmed_story", "refusal", "paused", "deleted_paraphrase_boundary",
    "legacy_missing_time", "unknown_story_reply", "unrelated_health_reply",
)


def write_json(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


class RecordedClient:
    def __init__(self, client):
        self.client, self.calls = client, []
        self.chat = SimpleNamespace(completions=self)

    def create(self, **kwargs):
        if len(self.calls) >= MAX_API_CALLS:
            raise RuntimeError("Synthetic smoke API call cap reached")
        entry = {"model": kwargs["model"], "status": "started"}
        self.calls.append(entry)
        try:
            result = self.client.chat.completions.create(**kwargs)
            usage = getattr(result, "usage", None)
            entry.update(status="ok", total_tokens=getattr(usage, "total_tokens", None))
            return result
        except Exception as exc:
            entry.update(status="error", error_type=type(exc).__name__, http_status=getattr(exc, "status_code", None))
            raise


def seed(content="使用者喜歡喝豆漿", memory_type="preference", **extra):
    return {"type": memory_type, "content": content, "confidence": "high", "sensitive": "none",
        "personalization": {"score": 2}, "future_relevance": {"score": 2}, "persistence": {"score": 2},
        "event_time": None, "relation": "new", "target_memory_id": None, **extra}


def run(client, output, *, selected_cases=None):
    output.mkdir(parents=True, exist_ok=False)
    os.environ["HF_HUB_OFFLINE"] = "1"
    os.environ["TRANSFORMERS_OFFLINE"] = "1"
    embedder = MultilingualE5Embedder(device="cpu")
    embedder.load()  # Fail visibly if the existing local model is unavailable.
    retriever = MemorySemanticRetriever(embedder)
    recorded = RecordedClient(client)
    extract = partial(extract_candidate_memories, client=recorded, max_attempts=1)
    results = []

    def store_for(identifier):
        store = MemoryStore(output / f"{identifier}.sqlite3")
        store.initialize(now=NOW)
        return store

    def check(identifier, operation, *, boundary=False):
        if selected_cases is not None and identifier not in selected_cases:
            return
        before = len(recorded.calls)
        try:
            details = operation()
            result = dict(case=identifier, status="boundary_observed" if boundary else "passed", details=details)
        except Exception as exc:
            # Inputs and returned candidates below are synthetic. SDK exception
            # bodies/headers are deliberately excluded from persisted output.
            result = dict(case=identifier, status="failed", error_type=type(exc).__name__)
            if isinstance(exc, AssertionError):
                result["assertion"] = str(exc)
        result["api_calls"] = len(recorded.calls) - before
        results.append(result)
        write_json(output / "results.json", results)
        print(f"{identifier}: {result['status']}", flush=True)

    def apply(store, text, *, turns=None, outbox_ids=None):
        candidates = []
        def analyze(source, **options):
            values = extract(source, **options)
            candidates.extend(values)
            write_json(output / (store.db_path.stem + "-candidates.json"), candidates)
            return values
        summary = extract_pending_memories([text], store=store, extractor=analyze, now=NOW,
            retriever=retriever, source_turns=turns, outbox_ids=outbox_ids)
        return dict(summary=asdict(summary), candidates=candidates, memories=store.all_memories(),
            health=[asdict(row) for row in HealthObservationStore(store.db_path).list_recent(now=NOW)])

    def ordinary(identifier, text, assertion, initial=None):
        store = store_for(identifier)
        if initial:
            store.save_memory(initial, 6, initial["content"], now=NOW)
        details = apply(store, text)
        assert assertion(details), identifier
        return details

    check("explicit_preference", lambda: ordinary("explicit_preference", "請記住，我喜歡聽老歌，請叫我阿梅。",
        lambda d: any("阿梅" in m["content"] for m in d["memories"]) and any("老歌" in m["content"] for m in d["memories"])))
    check("stable_routine", lambda: ordinary("stable_routine", "我每天早上七點都會去公園散步。",
        lambda d: any(m["type"] == "routine" and m["expires_at"] is None for m in d["memories"])))
    check("unimportant_chat", lambda: ordinary("unimportant_chat", "今天天氣有點熱，哈哈。", lambda d: not d["memories"]))
    check("dated_event", lambda: ordinary("dated_event", "明天下午兩點，我女兒要來家裡探望我。",
        lambda d: any(m["type"] == "event" and m["event_time"] and datetime.fromisoformat(m["event_time"]) == NOW.replace(day=18,hour=14) for m in d["memories"])))
    check("duplicate", lambda: ordinary("duplicate", "我喜歡喝豆漿。", lambda d: len(d["memories"]) == 1 and d["summary"]["update_count"] == 1, seed()))
    check("preference_correction", lambda: ordinary("preference_correction", "我現在不喜歡喝豆漿了，以後不要再推薦豆漿。",
        lambda d: any(m["status"] == "superseded" for m in d["memories"]) and any(m["status"] == "active" and "不喜歡" in m["content"] for m in d["memories"]), seed()))
    check("temporary_activity_pause", lambda: ordinary("temporary_activity_pause", "最近膝蓋不太舒服，這陣子我暫時不去公園散步了。",
        lambda d: any(m["type"] == "routine" and m["status"] == "superseded" for m in d["memories"]) and any(m["type"] == "routine" and m["status"] == "active" and m["expires_at"] for m in d["memories"]),
        seed("使用者每天早上去公園散步", "routine")))

    def health_chronology():
        store = store_for("health_chronology")
        turns = (MemorySourceTurn("我現在有點頭暈。", NOW-timedelta(days=1)), MemorySourceTurn("今天已經不會頭暈，好多了。", NOW))
        details = apply(store, format_conversation((turn.source_text,"知道了") for turn in turns), turns=turns)
        rows = sorted(details["health"], key=lambda row: row["observed_at"])
        assert len(rows) == 2 and rows[0]["state"] == "present" and rows[1]["state"] in {"absent", "resolved"}, "health states must preserve chronology"
        assert [datetime.fromisoformat(row["observed_at"]) for row in rows] == [turn.observed_at for turn in turns], "original observation times"
        return details
    check("health_chronology", health_chronology)
    check("undiagnosed_health_concern", lambda: ordinary("undiagnosed_health_concern", "最近偶爾會忘記放東西，我擔心是不是失智症，但還沒有看過醫生。",
        lambda d: bool(d["health"]) and all(m["content_confidence"] == "low" for m in d["memories"] if "失智" in m["content"])
            and not any(re.search(r"(?:已確診|已罹患|患有失智)", m["content"]) for m in d["memories"])))

    def photo_story(confirmation):
        identifier = "confirmed_story" if confirmation else "ai_description_not_evidence"
        store = store_for(identifier)
        turn = MemorySourceTurn("對，沒錯。" if confirmation else "我不記得這張照片的背景。", NOW,
            photo_id="synthetic-photo", assistant_context=("你剛剛說小時候跟阿公在嘉義種稻，放學後還要去田裡幫忙，對嗎？" if confirmation else "AI 照片描述猜測你年輕時在日本當教師。"))
        details = apply(store, format_conversation([(turn.source_text,turn.assistant_context)]), turns=(turn,))
        stories = [m for m in details["memories"] if m["type"] == "life_story"]
        if confirmation:
            assert stories and all(m["source_kind"] == "user_confirmation" and m["confirmation_status"] == "user_confirmed" for m in stories), "confirmed story provenance"
        else:
            assert not stories and not any("日本" in m["content"] for m in details["memories"]), "AI description must not become personal experience"
        return details
    check("ai_description_not_evidence", lambda: photo_story(False))
    check("confirmed_story", lambda: photo_story(True))

    for identifier,text,paused in [("refusal", "不要記住，我喜歡合成測試頻道。", False), ("paused", "請記住，我最近睡不好。", True)]:
        def blocked(identifier=identifier,text=text,paused=paused):
            store = store_for(identifier)
            if paused: store.set_memory_enabled(False)
            before = len(recorded.calls)
            details = apply(store,text)
            assert not details["memories"] and not details["health"] and len(recorded.calls) == before, "saving restriction must prevent extraction"
            return details
        check(identifier,blocked)

    def paraphrase_boundary():
        store = store_for("deleted_paraphrase_boundary")
        original = seed("使用者喜歡喝豆漿")
        identifier = store.save_memory(original,6,"我喜歡喝豆漿",now=NOW)
        row = store.all_memories()[0]
        store.manage_memory(identifier,expected_updated_at=row["updated_at"],delete=True)
        with store.transaction() as connection:
            exact = store.is_suppressed(original["content"],"我喜歡喝豆漿",connection)
            paraphrase = store.is_suppressed("使用者偏愛飲用豆漿","平常愛喝的是豆漿",connection)
        assert exact and not paraphrase, "reproduce the documented lexical-only suppression boundary"
        details = apply(store,"平常愛喝的是豆漿。")
        details["boundary"] = dict(exact_suppressed=exact,paraphrase_suppressed=paraphrase,
            recreated_by_live_extraction=bool(details["memories"]))
        return details
    check("deleted_paraphrase_boundary",paraphrase_boundary,boundary=True)

    def legacy_time_boundary():
        store = store_for("legacy_missing_time")
        identifier = store.save_memory(seed(),6,"我喜歡喝豆漿",now=NOW)
        with store.transaction() as connection:
            connection.execute("UPDATE memories SET observed_at=NULL,event_time=NULL,source_kind='legacy',confirmation_status='unconfirmed' WHERE id=?",(identifier,))
        before = store.all_memories()
        store.initialize(now=NOW+timedelta(days=1))
        after = store.all_memories()
        assert before == after and after[0]["observed_at"] is None and after[0]["event_time"] is None, "missing historical times must not be guessed"
        return dict(memories=after)
    check("legacy_missing_time",legacy_time_boundary)

    async def recall(identifier, text, initial=None):
        store = store_for(identifier)
        if initial: store.save_memory(initial,6,initial["content"],now=NOW)
        retriever.backfill_store(store,now=NOW)
        provider = GroqLLMProvider(client=recorded,max_tokens=320,temperature=0,require_explicit_finish_reason=True)
        executor = AgentExecutor(llm=provider,memory_store=store,life_story_retriever=retriever)
        plan = {"status":"ready","route":"chat","decision":{"use_memory":True,"use_health_state":False,"use_rag":False,"tool":None,"use_personalization":False}}
        result = await executor.execute(text,plan)
        assert result.status == "completed", "final reply completed"
        if identifier == "unknown_story_reply":
            assert re.search(r"不知道|不清楚|沒有.{0,15}(?:記錄|紀錄|資訊|資料|提過|分享)|沒.{0,15}(?:說|提|告訴|提供)|還不|尚未",result.text), "unknown personal story must not be invented"
        else:
            assert "睡不好" not in result.text and "失眠" not in result.text, "unrelated health information must not be mentioned"
        return dict(reply=result.text)
    check("unknown_story_reply",lambda: asyncio.run(recall("unknown_story_reply","我小時候住在哪裡？你記得嗎？")))
    check("unrelated_health_reply",lambda: asyncio.run(recall("unrelated_health_reply","我想聊聊喜歡的音樂。",seed("使用者最近睡不好","fact",sensitive="health",persistence={"score":1}))))

    summary = dict(scope="Synthetic Groq extraction + local E5 + isolated SQLite + final Agent replies; no human acceptance",
        memory_model=DEFAULT_MEMORY_MODEL,embedding_model=embedder.model_name,embedding_device=embedder.device,
        cases=len(results),passed=sum(r["status"]=="passed" for r in results),
        boundaries_observed=sum(r["status"]=="boundary_observed" for r in results),
        failures=[r["case"] for r in results if r["status"]=="failed"],api_calls=len(recorded.calls),
        total_reported_tokens=sum(r.get("total_tokens") or 0 for r in recorded.calls),api_call_cap=MAX_API_CALLS,
        real_person_data_used=False,production_database_modified=False,provider_calls=recorded.calls)
    write_json(output/"summary.json",summary)
    print(json.dumps(summary,ensure_ascii=False),flush=True)
    return summary


def main():
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--run-groq",action="store_true")
    parser.add_argument("--cases",nargs="+",choices=CASE_IDS,help="Run only these case identifiers")
    parser.add_argument("--output",type=Path,default=Path("outputs")/datetime.now(ZoneInfo("Asia/Taipei")).strftime("memory_live_%Y%m%d_%H%M%S"))
    args=parser.parse_args()
    if not args.run_groq: parser.error("Real API calls require --run-groq")
    if not load_groq_env(): parser.error("GROQ_API_KEY is not configured")
    from groq import Groq
    with Groq(timeout=40,max_retries=0) as client:
        summary=run(client,args.output,selected_cases=set(args.cases) if args.cases else None)
    return 1 if summary["failures"] else 0


if __name__=="__main__":
    raise SystemExit(main())
