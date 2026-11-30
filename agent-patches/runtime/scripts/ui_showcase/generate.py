"""Generate real system output for the VoCare-style screenshot pages.

Everything shown by index.html comes from this run of the production stack:
- Past sessions go through the production memory extractor with an explicit
  simulated `now` (same method as eval/health_trend_e2e.py), so the 7/14/30-day
  health windows and memory lifecycle (active/superseded/expired) have history.
  Their assistant line is the neutral placeholder used by that evaluation.
- Today's turns go through the real text Agent (build_text_stack): unified
  planner, memory, health trend, reminder tools and RAG, at the real clock.
Databases are isolated under outputs/ui_showcase/<stamp>/; data/ is untouched.

Run from the project root:
    HF_HUB_OFFLINE=1 .venv-companion/bin/python -m scripts.ui_showcase.generate
Re-copy the page only (after editing index.html):
    .venv-companion/bin/python -m scripts.ui_showcase.generate --render-only outputs/ui_showcase/<stamp>
"""

from __future__ import annotations

import argparse
import asyncio
import json
import shutil
import sqlite3
import time
from dataclasses import asdict
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any

HERE = Path(__file__).resolve().parent
OUTPUT_ROOT = Path("outputs/ui_showcase")
NEUTRAL_REPLY = "嗯，謝謝你跟我說。"
SESSION_HOUR = 10
MEMORY_HEADING = "以下是過去對話中保存的使用者資訊："

# (days_ago, user text). Written for the demo persona; not evaluation data.
HISTORY = (
    (24, "下週三要去榮總骨科回診。"),
    (21, "我每天早上都會去公園散步，大概走半小時。"),
    (19, "我右邊膝蓋最近有點痛，走樓梯的時候特別明顯。"),
    (16, "我女兒美玲住在台中，每個禮拜天都會打電話給我。"),
    (15, "明天下午兩點要去社區活動中心量血壓。"),
    (13, "這幾天晚上都睡不好，半夜會醒來兩三次。"),
    (11, "我年輕的時候在台糖做了三十年，每天騎腳踏車去上班。"),
    (8, "因為膝蓋會痛，我現在早上改成在家附近散步十分鐘就好。"),
    (5, "早上起床膝蓋很僵硬，要動一動才比較好。"),
    (2, "最近失眠好多了，晚上比較睡得著。"),
)

# (screen, user text). Run in order through one real Agent session.
TODAY = (
    ("chat", "我膝蓋還是有點痛，跟之前比好像沒有比較好"),
    ("trend", "幫我整理一下最近的身體狀況"),
    ("reminder", "今天晚上八點提醒我吃藥"),
    ("reminder", "等等，改成九點"),
    ("rag", "膝蓋疼痛平常有哪些照護方式？"),
)


# Adaptive-strategy demo. Past interactions are simulated: the production
# context builder, guardrails, LinUCB and reward classifier run unchanged, and
# only the user's reply comes from this fixed rule. (days_ago, hour, text)
SIM_HISTORY = (
    (3, 9, "早上起來精神還不錯"),
    (3, 15, "下午有點無聊"),
    (3, 21, "晚上有點睡不著"),
    (2, 10, "今天好累喔"),
    (2, 16, "下午沒什麼事做"),
    (2, 20, "剛吃完晚飯"),
    (1, 11, "今天有點累"),
    (1, 15, "下午好安靜"),
    (1, 21, "晚上看完電視了"),
)
SIM_USER_REPLY = {
    "rest_suggestion": "好，那我先休息一下。",
    "conversation": "還好。",
    "music_suggestion": "不想聽，算了。",
    "walk_suggestion": "不要，膝蓋會痛。",
}
ADAPTIVE_TEXT = "今天有點累，不太想動。"


class RecordingLLM:
    """Keep each final-LLM prompt so the page can show which memories were used."""

    def __init__(self, provider: Any) -> None:
        self.provider = provider
        self.calls: list[list[dict[str, str]]] = []

    async def generate(self, messages: list[dict[str, str]]) -> Any:
        self.calls.append(messages)
        return await self.provider.generate(messages)


def memories_in_prompt(messages: list[dict[str, str]]) -> list[str]:
    text = "\n".join(message.get("content", "") for message in messages if message.get("role") == "system")
    if MEMORY_HEADING not in text:
        return []
    lines = []
    for line in text.split(MEMORY_HEADING, 1)[1].splitlines()[1:]:
        if not line.startswith("- "):
            break
        lines.append(line[2:])
    return lines


def rows(db: Path, table: str) -> list[dict[str, Any]]:
    connection = sqlite3.connect(db)
    connection.row_factory = sqlite3.Row
    try:
        return [dict(row) for row in connection.execute(f"SELECT * FROM {table} ORDER BY id")]
    except sqlite3.OperationalError:
        return []
    finally:
        connection.close()


def session_time(now: datetime, days_ago: int) -> datetime:
    day = (now - timedelta(days=days_ago)).date()
    return datetime(day.year, day.month, day.day, SESSION_HOUR, tzinfo=now.tzinfo)


def serialize_result(result: Any) -> dict[str, Any]:
    # Citation [n] refers to the n-th retrieved chunk (app/rag/context.py), so keep order and duplicates.
    sources = [{
        "citation": index, "source_id": item.chunk.source_id, "title": item.chunk.title,
        "organization": item.chunk.organization, "url": item.chunk.source_url,
        "section": item.chunk.section, "excerpt": item.chunk.content[:160],
        "cosine_similarity": item.cosine_similarity, "reranker_score": item.reranker_score,
    } for index, item in enumerate(result.sources, start=1)]
    tool = result.tool_result
    selection = result.personalization_selection
    return {
        "text": result.text, "spoken_text": result.spoken_text, "status": result.status, "route": result.route,
        "decision": result.decision, "memory_count": result.memory_count,
        "health_state_context": result.health_state_context, "sources": sources,
        "tool_result": None if tool is None else {
            "tool": tool.tool, "success": tool.success, "message": tool.message,
            "error": tool.error, "data": tool.data,
        },
        "personalization": None if selection is None else {"action": selection.action, "score": selection.score},
        "retrieval_ms": result.retrieval_ms, "generation_ms": result.generation_ms,
    }


async def seed_history(session: Any, now: datetime) -> list[dict[str, Any]]:
    from app.memory.runtime import PendingConversationTurn, format_pending_conversation
    from app.memory.service import extract_pending_memories

    store = session.memory.store
    out = []
    for days_ago, user in HISTORY:
        at = session_time(now, days_ago)
        before = {row["id"] for row in rows(store.db_path, "memories")}
        source = format_pending_conversation([PendingConversationTurn(user, NEUTRAL_REPLY, observed_at=at)])
        summary = await asyncio.to_thread(
            extract_pending_memories, [source], store=store,
            extractor=session.memory.extractor, now=at, retriever=session.memory.retriever,
        )
        new = [row for row in rows(store.db_path, "memories") if row["id"] not in before]
        out.append({
            "days_ago": days_ago, "at": at.isoformat(), "user": user, "assistant": NEUTRAL_REPLY,
            "stored": [{"id": row["id"], "type": row["type"], "content": row["content"], "relation": row["relation"]} for row in new],
            "health_observation_count": summary.health_observation_count,
        })
        print(f"[history -{days_ago}d] stored {summary.stored_count}: {[row['content'] for row in new]}", flush=True)
    return out


async def run(root: Path) -> dict[str, Any]:
    from app.agent.cli import build_parser, build_text_stack
    from app.health.analyzer import HealthTrendAnalyzer
    from app.health.storage import HealthObservationStore
    from app.reminders.storage import ReminderStore

    args = build_parser().parse_args(["--data-dir", str(root / "isolated_data"), "--memory-idle-seconds", "600"])
    stack = await build_text_stack(args)
    session = stack.session
    recorder = RecordingLLM(session.executor.llm)
    session.executor.llm = recorder
    now = datetime.now().astimezone()
    turns = []
    try:
        history = await seed_history(session, now)
        for screen, text in TODAY:
            calls_before = len(recorder.calls)
            memories_before = rows(session.memory.store.db_path, "memories")
            started = time.perf_counter()
            result = await session.respond(text, deliver=lambda _: None)
            elapsed = (time.perf_counter() - started) * 1000
            new_calls = recorder.calls[calls_before:]
            turn = {
                "screen": screen, "user": text, "at": datetime.now().astimezone().isoformat(),
                "elapsed_ms": elapsed, "result": serialize_result(result),
                "memories_in_prompt": memories_in_prompt(new_calls[-1]) if new_calls else [],
                "memories_before": memories_before,
                "reminders_after": [asdict(item) for item in ReminderStore(stack.reminder_db).list(status=None)],
            }
            turns.append(turn)
            print(f"[{screen}] {text} -> route={result.route} status={result.status}\n  {result.text}", flush=True)
            if screen == "chat":
                # Persist today's mention before the trend/memory screens read the DB.
                await session.memory.extract_now()
        await session.memory.extract_now()
        db = session.memory.store.db_path
        report = HealthTrendAnalyzer(HealthObservationStore(db)).analyze("最近的身體狀況", now=datetime.now().astimezone())
    finally:
        await session.memory.shutdown()
        await stack.groq.close()
    return {
        "generated_at": now.isoformat(), "model": args.model, "rag_index": str(args.rag_index),
        "rag_reranker": args.rag_reranker, "session_hour_simulated": SESSION_HOUR,
        "history": history, "turns": turns,
        "memories": rows(db, "memories"), "health_observations": rows(db, "health_observations"),
        "trend_report": report.to_dict(),
    }


def _arm_scores(provider: Any, context: Any) -> dict[str, dict[str, float]]:
    from app.personalization.context import eligible_actions

    arms = provider.store.load_arms(eligible_actions(context), user_id=provider.user_id)
    out = {}
    for arm in arms:
        item = provider.bandit.score(arm, context.to_vector())
        out[arm.action] = {"score": item.score, "exploitation": item.exploitation, "exploration": item.exploration,
                           "updates": arm.pull_count, "reward_sum": arm.reward_sum}
    return out


def _feature_evidence(provider: Any, now: datetime) -> dict[str, list[str]]:
    """Which stored rows produced the health/walking features (display only)."""
    from app.memory.storage import content_confidence
    from app.personalization import context as features

    health = [
        item for item in provider.context_builder.health_store.list_recent(now=now, days=7)
        if item.category in features._PHYSICAL_HEALTH_CATEGORIES and item.state in {"present", "uncertain"}
    ]
    walking = [
        row["content"] for row in provider.context_builder.memory_store.retrieve_active()
        if row["type"] in {"preference", "routine"} and row["sensitive"] == "none"
        and features._WALKING.search(row["content"]) and content_confidence(row) != "low"
    ]
    return {
        "health_categories": sorted({item.category for item in health}),
        "health_records": [{"content": item.content, "category": item.category, "observed_at": item.observed_at}
                           for item in sorted(health, key=lambda item: item.observed_at, reverse=True)],
        "walking_memories": walking,
    }


async def run_adaptive(run_dir: Path) -> dict[str, Any]:
    """Simulated past feedback, then one real Agent turn and its real feedback turn."""
    from app.agent.cli import build_parser, build_text_stack
    from app.personalization.context import eligible_actions
    from app.personalization.linucb import DEFAULT_ALPHA
    from app.personalization.schemas import ACTIONS, ACTION_INSTRUCTIONS
    from app.personalization.service import PersonalizationService

    data_dir = run_dir / "adaptive_data"
    shutil.rmtree(data_dir, ignore_errors=True)
    shutil.copytree(run_dir / "isolated_data", data_dir)
    (data_dir / "personalization.db").unlink(missing_ok=True)  # Strategy history starts from the simulation below.
    args = build_parser().parse_args(["--data-dir", str(data_dir), "--memory-idle-seconds", "600"])
    stack = await build_text_stack(args)
    session = stack.session
    provider = session.executor.personalization_provider
    now = datetime.now().astimezone()
    history = []
    try:
        for days_ago, hour, text in SIM_HISTORY:
            day = (now - timedelta(days=days_ago)).date()
            at = datetime(day.year, day.month, day.day, hour, tzinfo=now.tzinfo)
            simulated = PersonalizationService(
                store=provider.store, context_builder=provider.context_builder,
                bandit=provider.bandit, now_provider=lambda at=at: at, user_id=provider.user_id,
            )
            selection = await simulated.select(text)
            await simulated.mark_delivered(selection.selection_id)
            reply = SIM_USER_REPLY[selection.action]
            feedback = await simulated.observe_feedback(reply)
            history.append({
                "at": at.isoformat(), "user": text, "context": selection.context.to_dict(),
                "eligible": list(eligible_actions(selection.context)), "action": selection.action,
                "feedback_text": reply, "reward": None if feedback is None else feedback.reward,
            })
            print(f"[sim {at:%m/%d %H}h] {text} -> {selection.action} -> {reply} ({history[-1]['reward']})", flush=True)

        result = await session.respond(ADAPTIVE_TEXT, deliver=lambda _: None)
        selection = result.personalization_selection
        if selection is None:
            raise RuntimeError(f"No strategy was selected (route={result.route}); the demo needs the chat route.")
        before = _arm_scores(provider, selection.context)
        assert max(before, key=lambda action: before[action]["score"]) == selection.action
        evidence = _feature_evidence(provider, datetime.fromisoformat(selection.created_at))
        interaction = next(row for row in provider.store.list_interactions(user_id=provider.user_id)
                           if row["id"] == selection.selection_id)
        delivered = interaction["delivery_status"] == "delivered"
        print(f"[turn] {ADAPTIVE_TEXT} -> {selection.action} delivered={delivered}\n  {result.text}", flush=True)

        feedback_text = SIM_USER_REPLY[selection.action]
        follow = await session.respond(feedback_text, deliver=lambda _: None)
        feedback = follow.personalization_feedback
        after = _arm_scores(provider, selection.context)
        print(f"[feedback] {feedback_text} -> {None if feedback is None else feedback.reward}", flush=True)
    finally:
        await session.memory.shutdown()
        await stack.groq.close()
    return {
        "generated_at": now.isoformat(), "model": args.model, "alpha": DEFAULT_ALPHA,
        "actions": list(ACTIONS), "instructions": ACTION_INSTRUCTIONS,
        "simulated_history": history, "simulated_user_reply": SIM_USER_REPLY,
        "turn": {
            "user": ADAPTIVE_TEXT, "reply": result.text, "route": result.route,
            "selection": selection.to_dict(), "eligible": list(eligible_actions(selection.context)),
            "scores_before": before, "delivered": delivered, "evidence": evidence,
        },
        "feedback": {
            "user": feedback_text, "reply": follow.text,
            "reward": None if feedback is None else feedback.reward,
            "scores_after": after,
            "acceptance_rate_after": provider.store.acceptance_rate(user_id=provider.user_id),
        },
    }


def render(root: Path, screens: dict[str, Path] | None = None) -> Path:
    """Copy the page next to a run's data; `screens` swaps in other runs per screen."""
    shutil.copy2(HERE / "index.html", root / "index.html")
    shutil.copy2(HERE / "architecture.html", root / "architecture.html")
    shutil.copytree(HERE / "assets", root / "assets", dirs_exist_ok=True)
    load = lambda run: json.dumps(json.loads((run / "raw.json").read_text(encoding="utf-8")), ensure_ascii=False, default=str)
    overrides = ",".join(f'"{screen}": {load(run)}' for screen, run in (screens or {}).items())
    (root / "data.js").write_text(
        f"window.SHOWCASE = {load(root)};\nwindow.SHOWCASE_SCREENS = {{{overrides}}};\n", encoding="utf-8",
    )
    return root / "index.html"


def combine(out: Path, specs: list[str]) -> Path:
    """One page from several real runs, e.g. default=<run> chat=<run>; each screen keeps its own provenance."""
    runs = dict(spec.split("=", 1) for spec in specs)
    out.mkdir(parents=True, exist_ok=True)
    shutil.copy2(Path(runs.pop("default")) / "raw.json", out / "raw.json")
    return render(out, {screen: Path(run) for screen, run in runs.items()})


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--render-only", type=Path, help="existing run folder; re-copy page and data.js only")
    parser.add_argument("--combine", nargs="+", metavar="SCREEN=RUN",
                        help="build one page from runs: default=<run> plus overrides such as chat=<run>")
    parser.add_argument("--out", type=Path, default=OUTPUT_ROOT / "showcase", help="folder for --combine")
    parser.add_argument("--adaptive", type=Path, metavar="RUN",
                        help="add the adaptive-strategy demo to an existing run (on a copy of its databases)")
    args = parser.parse_args()
    if args.adaptive:
        raw_path = args.adaptive / "raw.json"
        data = json.loads(raw_path.read_text(encoding="utf-8"))
        data["adaptive"] = asyncio.run(run_adaptive(args.adaptive))
        raw_path.write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
        print(render(args.adaptive))
        return 0
    if args.render_only:
        print(render(args.render_only))
        return 0
    if args.combine:
        print(combine(args.out, args.combine))
        return 0
    root = OUTPUT_ROOT / datetime.now().strftime("%Y%m%d_%H%M%S")
    root.mkdir(parents=True, exist_ok=True)
    data = asyncio.run(run(root))
    (root / "raw.json").write_text(json.dumps(data, ensure_ascii=False, indent=2, default=str), encoding="utf-8")
    print(render(root))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
