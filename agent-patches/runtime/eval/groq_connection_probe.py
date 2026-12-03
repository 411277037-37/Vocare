"""Groq connection reuse: does the Streaming request pay a fresh TLS handshake?

In the voice pipeline the unified planner calls Groq through the provider's
*sync* client (in a worker thread) and the Final LLM then runs either
non-streaming on that same sync client (Sequential) or streaming on the
provider's separate *AsyncGroq* client (Streaming). httpx closes idle pooled
connections after 5 s, and consecutive voice turns are further apart than that.

Every trial reproduces one turn: planner-like sync call -> Final LLM call,
followed by a 7 s idle gap. Arms are interleaved round-robin. Prompts are
generic development chat lines, not the formal benchmark inputs.

    .venv-companion/bin/python -m eval.groq_connection_probe [--reps 8] [--out FILE]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_SYSTEM_PROMPT, GroqLLMProvider

PROMPTS = (
    "最近晚上比較睡不好，你有什麼建議嗎？",
    "我今天去市場買了好多水果。",
    "孫子下個禮拜要來看我，好期待。",
    "早上起來覺得有點冷。",
)
IDLE_S = 7.0


def messages(text: str) -> list[dict[str, str]]:
    return [{"role": "system", "content": DEFAULT_SYSTEM_PROMPT}, {"role": "user", "content": text}]


def planner_like_call(provider: GroqLLMProvider, text: str) -> float:
    started = time.perf_counter()
    provider.sync_client().chat.completions.create(
        model=provider.model,
        messages=[{"role": "user", "content": f"用一個詞概括：{text}"}],
        max_completion_tokens=16,
        reasoning_effort="low",
        reasoning_format="hidden",
    )
    return (time.perf_counter() - started) * 1000


async def run(reps: int) -> dict:
    load_groq_env()
    provider = GroqLLMProvider()
    provider.validate_configuration()
    # Open both pools once so no arm pays first-ever client construction.
    await asyncio.to_thread(planner_like_call, provider, "你好")
    async for _ in provider.stream_generate(messages("你好")):
        pass
    await asyncio.sleep(IDLE_S)

    async def sequential_arm(text: str) -> dict:
        started = time.perf_counter()
        reply = await provider.generate(messages(text))
        total = (time.perf_counter() - started) * 1000
        return {"first_text_ms": total, "complete_ms": total, "chars": len(reply.text)}

    async def streaming_arm(text: str) -> dict:
        started = time.perf_counter()
        first = None
        chars = 0
        async for chunk in provider.stream_generate(messages(text)):
            if chunk.text and first is None:
                first = (time.perf_counter() - started) * 1000
            chars += len(chunk.text)
        return {"first_text_ms": first, "complete_ms": (time.perf_counter() - started) * 1000, "chars": chars}

    async def streaming_prewarmed_arm(text: str) -> dict:
        # Control: the async pool is touched right before, like the sync pool is
        # touched by the planner for the Sequential arm.
        await provider._ensure_async_client().models.list()
        return await streaming_arm(text)

    arms = {
        "sequential_sync_after_planner": sequential_arm,
        "streaming_async_idle_pool": streaming_arm,
        "streaming_async_warm_pool": streaming_prewarmed_arm,
    }
    rows = []
    for rep in range(reps):
        for index, (name, arm) in enumerate(arms.items()):
            text = PROMPTS[(rep + index) % len(PROMPTS)]
            planner_ms = await asyncio.to_thread(planner_like_call, provider, text)
            result = await arm(text)
            rows.append({"rep": rep, "arm": name, "prompt": text, "planner_ms": planner_ms, **result})
            await asyncio.sleep(IDLE_S)
    await provider.close()
    summary = {}
    for name in arms:
        subset = [r for r in rows if r["arm"] == name]
        summary[name] = {
            "first_text_median_ms": statistics.median(r["first_text_ms"] for r in subset),
            "complete_median_ms": statistics.median(r["complete_ms"] for r in subset),
            "planner_median_ms": statistics.median(r["planner_ms"] for r in subset),
            "n": len(subset),
        }
    return {"idle_s": IDLE_S, "rows": rows, "summary": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reps", type=int, default=8)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args.reps))
    for name, s in result["summary"].items():
        print(
            f"{name:34s} first text {s['first_text_median_ms']:7.1f}  complete {s['complete_median_ms']:7.1f}  "
            f"planner {s['planner_median_ms']:6.1f}  n={s['n']}"
        )
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
