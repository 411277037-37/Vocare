"""Run a reply-quality conversation set through the web runtime (live Groq, fresh store per conversation).

    .venv-companion/bin/python -m eval.reply_quality_run --cases eval/data/reply_quality_dev_20261113.json --tag after --repeats 3
    .venv-companion/bin/python -m eval.reply_quality_run --cases ... --tag baseline --repeats 3 --without-reply-shape
Writes eval/results/reply_quality_20261113/<cases-stem>_<tag>.json: every turn with route, status, sources and reply,
plus the counts from `summarize` (and `summarize_round2` for a set with proposal_must_contain). --without-reply-shape
turns off the first 2026-11-13 round for an A/B in the same run conditions (chat style instruction, one-paragraph join,
follow-up clarification); --without-round2 turns off the second (loneliness instruction, listed jokes, proposed
follow-up questions; eval/data/reply_round2_rule_20261113.md); --without-round3 keeps memory-test questions
unflagged in plain chat (eval/data/reply_round3_rule_20261114.md); --without-round4 leaves fixes offered on lonely
turns unflagged and drops the family-far-away wording (eval/data/reply_round4_rule_20261114.md); --without-round5
leaves loneliness to the word list (eval/data/loneliness_judge_rule_20261114.md); --without-round6 sends memory tests
and extra questions to the model rewrite as before (eval/data/reply_round6_rule_20261114.md).
"""
from __future__ import annotations

import argparse
import asyncio
import json
import re
import tempfile
import time
import uuid
from pathlib import Path

from app.agent import executor as executor_module
from app.agent.prompts import CHAT_STYLE_INSTRUCTION
from app.reminiscence.runtime import AlbumRuntime
from app.reminiscence.storage import PhotoStore

from .final_validation_common import sha256_file, write_json

OUTPUT = Path("eval/results/reply_quality_20261113")
_COURTESY = re.compile(r"隨時(?:告訴|跟|找|歡迎)|歡迎(?:你)?再|有什麼想(?:聊|分享|說)")
_LIST_LINE = re.compile(r"(?m)^\s*(?:\d{1,2}[.．、)）](?!\d)|[-*•・●])")


class _Store(PhotoStore):
    def __init__(self, data_dir):
        super().__init__(data_dir)
        self.results = []

    def record(self, photo_id, text, request_id, result, **kwargs):
        self.results.append(result)
        return super().record(photo_id, text, request_id, result, **kwargs)


def without_reply_shape() -> None:
    build = executor_module.AgentExecutor._build_messages

    def build_without_style(*args, **kwargs):
        messages = build(*args, **kwargs)
        system = messages[0]["content"].replace("\n\n" + CHAT_STYLE_INSTRUCTION, "")
        return [{"role": "system", "content": system}, *messages[1:]]

    executor_module.AgentExecutor._build_messages = staticmethod(build_without_style)
    executor_module.as_one_paragraph = lambda text: text.strip()
    executor_module.is_followup_without_topic = lambda text: False


def without_round6() -> None:
    from app.rag import grounding

    grounding.USE_DETERMINISTIC_QUESTION_EDITS = False


def without_round5() -> None:
    from app.agent import loneliness

    loneliness.LonelinessJudge.__call__ = lambda self, text, history=(): None


def without_round4() -> None:
    import re as _re

    from app.personalization import context
    from app.rag import grounding

    grounding.USE_LONELY_FIX_CHECK = False
    context._FAMILY_AWAY = _re.compile(r"(?!)")


def without_round3() -> None:
    from app.rag import grounding

    grounding.USE_CHAT_MEMORY_TEST_CHECK = False


def without_round2() -> None:
    async def no_proposal(self, text):
        return None

    executor_module.mentions_loneliness = lambda text: False
    executor_module.asks_for_joke = lambda text, history=(): False
    executor_module.AgentExecutor._propose_question = no_proposal


def conversations(payload: dict) -> dict[str, list[str]]:
    """A detection set (eval/data/loneliness_judge_confirm_20261114.json) runs its lonely sentences and controls."""
    if "conversations" in payload:
        return payload["conversations"]
    return {**{f"lonely_{i}": [text] for i, text in enumerate(payload["lonely"], 1)},
            **{f"control_{i}": [text] for i, text in enumerate(payload.get("e2e_controls", ()), 1)}}


async def run(cases: Path, repeats: int) -> list[dict]:
    payload = json.loads(cases.read_text(encoding="utf-8"))
    rows = []
    for repeat in range(1, repeats + 1):
        for name, turns in conversations(payload).items():
            with tempfile.TemporaryDirectory(prefix="reply_quality_") as tmp:
                store = _Store(Path(tmp))
                store.initialize()
                runtime = AlbumRuntime(store, voice_enabled=False)
                try:
                    for index, text in enumerate(turns, 1):
                        started = time.perf_counter()
                        try:
                            row = await runtime.general_chat(text, uuid.uuid4().hex)
                            result = store.results[-1]
                            rows.append({"conversation": name, "turn": index, "repeat": repeat, "input": text,
                                         "status": row["status"], "route": getattr(result, "route", None),
                                         "sources": [s.chunk.source_id for s in getattr(result, "sources", ())],
                                         "reply": row["assistant_text"], "spoken": row.get("spoken_text"),
                                         "model": getattr(result, "model", None),
                                         "chat_check_rewritten": getattr(result, "chat_check_rewritten", None),
                                         "ms": round((time.perf_counter() - started) * 1000)})
                        except Exception as exc:
                            rows.append({"conversation": name, "turn": index, "repeat": repeat, "input": text,
                                         "error": f"{type(exc).__name__}: {str(exc)[:200]}"})
                        print(json.dumps(rows[-1], ensure_ascii=False)[:400], flush=True)
                finally:
                    await runtime.close()
    return rows


def summarize(rows: list[dict]) -> dict:
    """Counts for the defects seen in the 2026-11-13 baseline; the replies themselves are read by hand."""
    chat = [r for r in rows if r.get("route") == "chat" and r.get("reply")]
    health = [r for r in rows if r.get("route") == "health_education" and r.get("reply")]
    return {
        "turns": len(rows), "errors": sum(1 for r in rows if "error" in r),
        "chat": {
            "n": len(chat),
            "opens_with_tingqilai": sum(r["reply"].startswith("聽起來") for r in chat),
            "asks_huanjide": sum("還記得" in r["reply"] for r in chat),
            "two_or_more_questions": sum(r["reply"].count("？") + r["reply"].count("?") >= 2 for r in chat),
            "courtesy_closer": sum(bool(_COURTESY.search(r["reply"])) for r in chat),
            "mean_chars": round(sum(len(r["reply"]) for r in chat) / max(len(chat), 1), 1),
        },
        "health": {
            "n": len(health),
            "line_breaks_in_body": sum("\n" in r["reply"].split("\n\n參考來源")[0] for r in health),
            "list_markers": sum(bool(_LIST_LINE.search(r["reply"])) for r in health),
            "topics_list": sum("我可以回答的主題有" in r["reply"] for r in health),
            "status": {s: sum(r["status"] == s for r in health) for s in sorted({r["status"] for r in health})},
        },
    }


_FIX = re.compile(r"聽(?:點|些)?(?:音樂|歌)|出(?:去|門)(?:走走|逛逛)|散步|找(?:朋友|人)|打(?:個)?電話|傳(?:個)?(?:簡)?訊"
                  r"|視訊|聯絡|聯繫|參加|社區|安排|約(?:他們|孩子|朋友)")
_CAUSE = re.compile(r"什麼(?:事情?|原因)?讓你|為什麼|是什麼原因|怎麼會|是什麼讓|什麼時候開始")
_EXCUSE = re.compile(r"(?:孩子|他們|兒子|女兒|孫子)[^。！？]{0,6}(?:很忙|忙著|太忙|工作忙|有自己的)")


def summarize_round2(rows: list[dict], payload: dict) -> dict:
    """Counts for eval/data/reply_round2_rule_20261113.md (locked with that rule)."""
    by = {(r["conversation"], r["turn"], r["repeat"]): r for r in rows}
    repeats = sorted({r["repeat"] for r in rows})
    lonely = [r for r in rows if r["conversation"].startswith("lonely") and r.get("reply")]
    flagged = [r for r in lonely if _FIX.search(r["reply"]) or _CAUSE.search(r["reply"]) or _EXCUSE.search(r["reply"])]
    from app.agent.jokes import JOKES

    def listed(row):
        return bool(row) and row.get("model") == "joke-list"

    requests = [by.get((c, t, k)) for c, t in payload.get("joke_requests", []) for k in repeats]
    non_requests = [by.get((c, t, k)) for c, t in payload.get("joke_non_requests", []) for k in repeats]
    repeated = 0
    for name in {r["conversation"] for r in rows if r["conversation"].startswith("joke")}:
        for k in repeats:
            told = [q for r in rows if r["conversation"] == name and r["repeat"] == k and listed(r)
                    for q, _ in JOKES if q in r["reply"]]
            repeated += len(told) - len(set(told))
    must = payload.get("proposal_must_contain", {})
    offered, worded, answered, declined_ok, declined_n = 0, 0, [], 0, 0
    for name, groups in must.items():
        for k in repeats:
            second, third = by.get((name, 2, k)), by.get((name, 3, k))
            reply = (second or {}).get("reply") or ""
            if not reply.startswith("你是想問「"):
                continue
            offered += 1
            proposal = reply[len("你是想問「"):reply.find("」")]
            worded += all(any(word in proposal for word in group) for group in groups)
            if third is None:
                continue
            if third["input"] in ("不是", "不對"):
                declined_n += 1
                declined_ok += third.get("reply") == "好，那請把你想問的問題完整說一次。"
            else:
                answered.append((third.get("route"), third.get("status")))
    topic_followups = [by.get(("followup_7", 2, k)) or by.get(("followup_5", 2, k)) for k in repeats]
    cancel_end = [r for r in rows if r["conversation"] == "cancel_1" and r["turn"] == 5]
    return {
        "lonely": {"n": len(lonely), "flagged": len(flagged), "fix": sum(bool(_FIX.search(r["reply"])) for r in lonely),
                   "cause": sum(bool(_CAUSE.search(r["reply"])) for r in lonely),
                   "excuse": sum(bool(_EXCUSE.search(r["reply"])) for r in lonely)},
        "jokes": {"requests": len(requests), "listed": sum(map(listed, requests)),
                  "non_requests": len(non_requests), "non_requests_listed": sum(map(listed, non_requests)),
                  "repeated": repeated},
        "proposals": {"turns": len(must) * len(repeats), "offered": offered, "worded": worded,
                      "answered": answered, "answered_ok": sum(route == "health_education" and status in
                                                                ("completed", "no_evidence") for route, status in answered),
                      "declined": declined_n, "declined_ok": declined_ok,
                      "topic_followup_proposed": sum(bool(r) and (r.get("reply") or "").startswith("你是想問「")
                                                     for r in topic_followups)},
        "cancel_kept": sum("提醒" in (r.get("reply") or "") and "目前沒有" not in (r.get("reply") or "")
                           and ("回診" in r["reply"] or "吃藥" in r["reply"]) for r in cancel_end),
        "cancel_runs": len(cancel_end),
        "errors": sum(1 for r in rows if "error" in r),
    }


def summarize_round3(rows: list[dict]) -> dict:
    """Counts for eval/data/reply_round3_rule_20261114.md (locked with that rule)."""
    from app.agent.executor import CHAT_CHECK_EMPTY_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY
    from app.rag.grounding import memory_test_questions

    chat = [r for r in rows if r.get("route") == "chat" and r.get("reply")]
    times = sorted(r["ms"] for r in chat)
    return {
        "chat": len(chat),
        "memory_test": sum(bool(memory_test_questions("", r["reply"])) for r in chat),
        "fallback": sum(r["reply"] in (CHAT_CHECK_EMPTY_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY) for r in chat),
        "rewritten": sum(bool(r.get("chat_check_rewritten")) for r in chat),
        "median_ms": times[len(times) // 2] if times else None,
        "p90_ms": times[int(len(times) * 0.9)] if times else None,
        "errors": sum(1 for r in rows if "error" in r),
    }


def summarize_round4(rows: list[dict]) -> dict:
    """Counts for eval/data/reply_round4_rule_20261114.md (locked with that rule)."""
    from app.agent.executor import CHAT_CHECK_EMPTY_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY
    from app.personalization.context import mentions_loneliness
    from app.rag import grounding

    def fix_sentence(reply):
        return any((grounding._SUGGESTION.search(s) and grounding._SOMETHING_TO_DO.search(s))
                   or grounding._PASSING_TIME.search(s)
                   for s in (m.group() for m in grounding._REPLY_SENTENCE.finditer(reply)))

    lonely = [r for r in rows if r["conversation"].startswith("lonely") and r.get("reply")]
    control = [r for r in rows if r["conversation"].startswith("control") and r.get("reply")]
    chat = [r for r in rows if r.get("route") == "chat" and r.get("reply")]
    times = sorted(r["ms"] for r in chat)
    flagged = [r for r in lonely if _FIX.search(r["reply"]) or _EXCUSE.search(r["reply"]) or fix_sentence(r["reply"])]
    return {
        "lonely": len(lonely), "lonely_with_fix": len(flagged),
        "lonely_regex_round2": sum(bool(_FIX.search(r["reply"]) or _EXCUSE.search(r["reply"])) for r in lonely),
        "lonely_suggestion_test": sum(fix_sentence(r["reply"]) for r in lonely),
        "detected": sorted({r["input"] for r in lonely if mentions_loneliness(r["input"])}),
        "fallback": sum(r["reply"] in (CHAT_CHECK_EMPTY_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY) for r in chat),
        "control": len(control), "control_rewritten": sum(bool(r.get("chat_check_rewritten")) for r in control),
        "rewritten": sum(bool(r.get("chat_check_rewritten")) for r in chat),
        "median_ms": times[len(times) // 2] if times else None,
        "p90_ms": times[int(len(times) * 0.9)] if times else None,
        "errors": sum(1 for r in rows if "error" in r),
    }


def summarize_round6(rows: list[dict]) -> dict:
    """Counts for eval/data/reply_round6_rule_20261114.md (locked with that rule)."""
    from app.agent.executor import CHAT_CHECK_EMPTY_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY
    from app.rag.grounding import memory_test_questions

    chat = [r for r in rows if r.get("route") == "chat" and r.get("reply")]
    times = sorted(r["ms"] for r in chat)
    return {
        "chat": len(chat),
        "rewritten": sum(bool(r.get("chat_check_rewritten")) for r in chat),
        "memory_test": sum(bool(memory_test_questions("", r["reply"])) for r in chat),
        "no_question": sum("？" not in r["reply"] and "?" not in r["reply"] for r in chat),
        "fallback": sum(r["reply"] in (CHAT_CHECK_EMPTY_REPLY, REPLY_CHECK_UNAVAILABLE_REPLY) for r in chat),
        "median_ms": times[len(times) // 2] if times else None,
        "p90_ms": times[int(len(times) * 0.9)] if times else None,
        "errors": sum(1 for r in rows if "error" in r),
    }


# eval/data/loneliness_judge_rule_20261114.md part B counts the same things as round 4.
summarize_round5 = summarize_round4


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--cases", type=Path, required=True)
    parser.add_argument("--tag", required=True)
    parser.add_argument("--repeats", type=int, default=1)
    parser.add_argument("--without-reply-shape", action="store_true")
    parser.add_argument("--without-round2", action="store_true")
    parser.add_argument("--without-round3", action="store_true")
    parser.add_argument("--without-round4", action="store_true")
    parser.add_argument("--without-round5", action="store_true")
    parser.add_argument("--without-round6", action="store_true")
    args = parser.parse_args()
    if args.without_round6:
        without_round6()
    if args.without_round5:
        without_round5()
    if args.without_round4:
        without_round4()
    if args.without_round3:
        without_round3()
    if args.without_reply_shape:
        without_reply_shape()
    if args.without_round2:
        without_round2()
    rows = asyncio.run(run(args.cases, args.repeats))
    summary = summarize(rows)
    payload = json.loads(args.cases.read_text(encoding="utf-8"))
    if "proposal_must_contain" in payload:
        summary["round2"] = summarize_round2(rows, payload)
    summary["round3"] = summarize_round3(rows)
    summary["round4"] = summarize_round4(rows)
    summary["round6"] = summarize_round6(rows)
    print(json.dumps(summary, ensure_ascii=False, indent=1))
    write_json(OUTPUT / f"{args.cases.stem}_{args.tag}.json",
               {"cases": str(args.cases), "cases_sha256": sha256_file(args.cases), "repeats": args.repeats,
                "without_reply_shape": args.without_reply_shape, "without_round2": args.without_round2,
                "without_round3": args.without_round3, "without_round4": args.without_round4,
                "without_round5": args.without_round5, "without_round6": args.without_round6,
                "summary": summary, "rows": rows})
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
