"""Does a longer httpx keep-alive keep Groq connections warm across voice turns?

Two providers are compared: the current default (httpx keepalive_expiry 5 s)
and one whose sync and async clients keep idle connections for 120 s. Each trial
reproduces one turn -- planner-like sync call, then the Final LLM (streaming on
the async client, or non-streaming on the sync client). The four arms rotate, so
every provider sits idle ~20 s between its turns, like consecutive voice turns.
Development prompts only.

    .venv-companion/bin/python -m eval.groq_keepalive_probe [--reps 8] [--out FILE]
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time
from pathlib import Path

import groq
import httpx

from app.llm.env import load_groq_env
from app.llm.groq_provider import DEFAULT_SYSTEM_PROMPT, GroqLLMProvider

from .groq_connection_probe import PROMPTS, messages, planner_like_call

GAP_S = 5.0
LONG_KEEPALIVE_S = 120.0


def long_keepalive_provider() -> GroqLLMProvider:
    limits = httpx.Limits(max_connections=100, max_keepalive_connections=20, keepalive_expiry=LONG_KEEPALIVE_S)
    return GroqLLMProvider(
        client=groq.Groq(http_client=groq.DefaultHttpxClient(limits=limits)),
        async_client=groq.AsyncGroq(http_client=groq.DefaultAsyncHttpxClient(limits=limits)),
    )


async def run(reps: int) -> dict:
    load_groq_env()
    providers = {"default_5s": GroqLLMProvider(), "keepalive_120s": long_keepalive_provider()}
    for provider in providers.values():
        await asyncio.to_thread(planner_like_call, provider, "你好")
        async for _ in provider.stream_generate(messages("你好")):
            pass

    async def streaming(provider: GroqLLMProvider, text: str) -> dict:
        started = time.perf_counter()
        first = None
        async for chunk in provider.stream_generate(messages(text)):
            if chunk.text and first is None:
                first = (time.perf_counter() - started) * 1000
        return {"first_text_ms": first, "complete_ms": (time.perf_counter() - started) * 1000}

    async def sequential(provider: GroqLLMProvider, text: str) -> dict:
        started = time.perf_counter()
        await provider.generate(messages(text))
        total = (time.perf_counter() - started) * 1000
        return {"first_text_ms": total, "complete_ms": total}

    arms = (
        ("default_5s", "streaming", streaming),
        ("keepalive_120s", "streaming", streaming),
        ("keepalive_120s", "sequential", sequential),
        ("default_5s", "sequential", sequential),
    )
    last_used: dict[str, float] = {name: time.perf_counter() for name in providers}
    rows = []
    for rep in range(reps):
        for index, (provider_name, mode, arm) in enumerate(arms):
            provider = providers[provider_name]
            text = PROMPTS[(rep + index) % len(PROMPTS)]
            idle_s = time.perf_counter() - last_used[provider_name]
            planner_ms = await asyncio.to_thread(planner_like_call, provider, text)
            result = await arm(provider, text)
            last_used[provider_name] = time.perf_counter()
            rows.append(
                {"rep": rep, "provider": provider_name, "mode": mode, "idle_s": idle_s, "planner_ms": planner_ms, **result}
            )
            await asyncio.sleep(GAP_S)
    for provider in providers.values():
        await provider.close()
    summary = {}
    for provider_name, mode, _ in arms:
        subset = [r for r in rows if r["provider"] == provider_name and r["mode"] == mode]
        summary[f"{provider_name}/{mode}"] = {
            "planner_median_ms": statistics.median(r["planner_ms"] for r in subset),
            "first_text_median_ms": statistics.median(r["first_text_ms"] for r in subset),
            "planner_plus_first_text_median_ms": statistics.median(r["planner_ms"] + r["first_text_ms"] for r in subset),
            "idle_median_s": statistics.median(r["idle_s"] for r in subset),
            "n": len(subset),
        }
    return {"gap_s": GAP_S, "long_keepalive_s": LONG_KEEPALIVE_S, "rows": rows, "summary": summary}


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--reps", type=int, default=8)
    parser.add_argument("--out", type=Path)
    args = parser.parse_args()
    result = asyncio.run(run(args.reps))
    for name, s in result["summary"].items():
        print(
            f"{name:28s} planner {s['planner_median_ms']:6.1f}  first text {s['first_text_median_ms']:6.1f}  "
            f"planner+first {s['planner_plus_first_text_median_ms']:6.1f}  idle {s['idle_median_s']:4.1f}s  n={s['n']}"
        )
    if args.out:
        args.out.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
