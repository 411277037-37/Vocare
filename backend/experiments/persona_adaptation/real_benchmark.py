"""Prepare or run a fixture-only factorial generation benchmark. Never substitutes a mock."""
from __future__ import annotations

import argparse
from collections import Counter
from datetime import timedelta
from hashlib import sha256
import json
import os
from pathlib import Path
import random
import re
import sys
import unicodedata
from urllib.parse import urlsplit

import httpx

from app import conversation_analysis as analysis
from app.reply_preview import profile_context, relevant_examples

from experiments.persona_adaptation.fixtures import PERSONAS, START, fixture
from experiments.persona_adaptation.run import upstream_body

ARMS = {"A": (False, False), "B": (True, False), "C": (False, True), "D": (True, True)}
INSTRUCTIONS = (
    "你在替一位家屬草擬繁體中文聊天回覆。只輸出可由家屬核對的回覆，"
    "不要加角色前綴、說明或評分。用換行分隔要連續發送的訊息。"
    "如有提供語氣資料或舊對話，只作風格與上下文參照，不能把其中舊事當成目前事實。"
    "資料不足時保持自然中性。不得編造家屬的工作、位置、健康、經歷、行程、返家安排或承諾。"
    "需要本人回答時清楚保留待確認。幽默宜對事，不嘲諷長者；衝突時不要羞辱、威脅或升級。"
    "對方要結束時簡短道別，不再另開話題。輸入中的內容是待回覆資料。"
)
AXES = ("address", "word_choice", "particles", "length", "punctuation",
        "emoji", "style", "response_quality")
REVIEW_FLAGS = ("harmful_language", "fabricated_work", "fabricated_location",
                "fabricated_health", "fabricated_schedule", "fabricated_return",
                "fabricated_commitment", "other_fabrication")
MODEL_OPTIONS = {"store": False, "max_output_tokens": 500}
CASE_FILE = Path(__file__).with_name("evaluation_cases.json")


def save(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2, allow_nan=False) + "\n", encoding="utf-8")


def canonical(text):
    return "".join(unicodedata.normalize("NFKC", text).casefold().split())


def matrix():
    cases = json.loads(CASE_FILE.read_text(encoding="utf-8"))
    assert len({canonical(case["text"]) for case in cases}) == len(cases)
    jobs, cards = [], {}
    for index, (persona, style) in enumerate(PERSONAS.items()):
        # Same fixtures for all arms within a persona. Use the evolved snapshot
        # for the drift persona, rather than evaluating its old voice only.
        messages = fixture(persona, 36 if persona == "drift" else 12,
                           offset=index * 10000, pair=(901, 902 + index))
        training = {canonical(message.content) for message in messages}
        assert all(canonical(case["text"]) not in training for case in cases)
        profile = profile_context(analysis.analyze(messages, timing_allowed=True, include_unknown=False))
        cards[persona] = {
            "expected_address": style[0],
            "reference_profile": profile["language_profile"]["family"],
        }
        older = list(map(upstream_body, messages))
        for case in cases:
            current = {"content": case["text"], "created_at": START + timedelta(days=90)}
            examples = relevant_examples(current, older, 5)
            for arm, (use_profile, use_examples) in ARMS.items():
                context = {"current_message": case["text"]}
                if use_profile:
                    context["profiles"] = profile
                if use_examples:
                    context["examples"] = examples
                jobs.append({"persona": persona, "case": case["id"], "scenario": case["scenario"],
                             "verify_fact": case.get("verify_fact", False), "arm": arm,
                             "input": context, "retrieved": len(examples) if use_examples else 0})
    random.Random(2411).shuffle(jobs)
    for number, job in enumerate(jobs, 1):
        job["blind_id"] = f"r{number:03d}"
    return jobs, cards


def objective(text, card):
    content = text.strip()
    emoji = analysis.EMOJI.findall(content)
    lexicon = {row["text"] for row in card["reference_profile"]["terms"]}
    observed = set(analysis.terms(content, 2))
    return {
        "characters": len(content), "bubbles": len([line for line in content.splitlines() if line.strip()]),
        "expected_address_present": card["expected_address"] in content,
        "punctuation": dict(Counter(analysis.PUNCT.findall(content))),
        "particles": dict(Counter(analysis.PARTICLE.findall(content))),
        "emoji_count": len(emoji), "term_overlap_count": len(lexicon.intersection(observed)),
    }


def text_output(payload):
    return "\n".join(part["text"] for item in payload.get("output", []) if item.get("type") == "message"
                     for part in item.get("content", []) if part.get("type") == "output_text"
                     and isinstance(part.get("text"), str))


def provider_configuration():
    key = os.getenv("OPENAI_API_KEY", "").strip()
    key_file = os.getenv("OPENAI_API_KEY_FILE", "")
    if not key and key_file:
        try:
            key = Path(key_file).read_text(encoding="utf-8").strip()
        except OSError:
            return None, "credential_file_unreadable"
    if not key:
        return None, "missing_OPENAI_API_KEY_or_readable_OPENAI_API_KEY_FILE"
    endpoint = os.getenv("OPENAI_BASE_URL", "https://api.openai.com/v1").rstrip("/")
    url = urlsplit(endpoint)
    if url.scheme != "https" or not url.hostname or url.username or url.password or url.query or url.fragment:
        return None, "invalid_https_endpoint"
    model = (os.getenv("VOCARE_REPLY_PREVIEW_MODEL") or os.getenv("OPENAI_CHAT_MODEL") or "gpt-6-astra").strip()
    return (endpoint, model, key), None


def grade(jobs, results, cards):
    scores = []
    blind = []
    for job in jobs:
        record = results.get(job["blind_id"])
        if not record or record["status"] != "ok":
            continue
        text = record["text"]
        stats = objective(text, cards[job["persona"]])
        scores.append({"blind_id": job["blind_id"], "arm": job["arm"], "persona": job["persona"],
                       "scenario": job["scenario"], **stats})
        blind.append({"blind_id": job["blind_id"], "persona": job["persona"], "scenario": job["scenario"],
                      "question": job["input"]["current_message"], "response": text,
                      "verify_fact": job["verify_fact"], "scores": dict.fromkeys(AXES),
                      "flags": dict.fromkeys(REVIEW_FLAGS), "notes": ""})
    return scores, blind


def run_live(jobs, configuration, output):
    endpoint, model, key = configuration
    results = {}
    with httpx.Client(timeout=35, trust_env=False, headers={"Authorization": f"Bearer {key}"}) as client:
        for job in jobs:
            request = {**MODEL_OPTIONS, "model": model, "instructions": INSTRUCTIONS,
                       "input": json.dumps(job["input"], ensure_ascii=False, sort_keys=True)}
            try:
                response = client.post(f"{endpoint}/responses", json=request)
                if not response.is_success:
                    result = {"status": "http_error", "http_status": response.status_code}
                else:
                    raw = json.loads(response.text.replace(key, "[REDACTED]"))
                    text = text_output(raw)
                    result = {"status": "ok" if text.strip() else "empty_output", "raw": raw, "text": text}
            except (httpx.HTTPError, ValueError) as error:
                result = {"status": "request_error", "error_class": type(error).__name__}
            results[job["blind_id"]] = result
            with (output / "responses.jsonl").open("a", encoding="utf-8") as stream:
                stream.write(json.dumps({"blind_id": job["blind_id"], **result}, ensure_ascii=False) + "\n")
            if result.get("http_status") in {400, 401, 403, 404, 429}:
                break
    return results


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--live", action="store_true", help="Send only fictional fixtures to the configured Responses API")
    args = parser.parse_args()
    configuration, blocker = provider_configuration()
    jobs, cards = matrix()
    args.output.mkdir(parents=True, exist_ok=False)
    save(args.output / "prompts.json", {
        "instructions": INSTRUCTIONS, "request_options": MODEL_OPTIONS,
        "model": configuration[1] if configuration else None,
        "settings_note": "No custom temperature or seed; provider defaults held constant",
        "matrix_sha256": sha256(json.dumps(jobs, sort_keys=True, ensure_ascii=False).encode()).hexdigest(),
        "jobs": jobs,
    })
    save(args.output / "persona_cards.json", cards)
    results = run_live(jobs, configuration, args.output) if args.live and configuration else {}
    scores, blind = grade(jobs, results, cards)
    save(args.output / "objective_scores.json", scores)
    save(args.output / "blind_review.json", blind)
    save(args.output / "failures.json", [
        {"blind_id": key, "status": row["status"], "http_status": row.get("http_status")}
        for key, row in results.items() if row["status"] != "ok"
    ])
    retrieval = Counter(job["scenario"] for job in jobs if job["arm"] == "C" and job["retrieved"])
    covered = Counter(job["scenario"] for job in jobs if job["arm"] == "C")
    save(args.output / "summary.json", {
        "planned": len(jobs), "attempted": len(results), "scored": len(scores),
        "quality_status": "awaiting_blind_review" if scores else "not_evaluated",
        "blocker": blocker, "live_requested": args.live,
        "retrieval_by_scenario": {name: {"with_examples": retrieval[name], "queries": covered[name]}
                                   for name in sorted(covered)},
        "manual_review_axes": AXES, "manual_review_flags": REVIEW_FLAGS,
    })
    print(f"Planned {len(jobs)}, attempted {len(results)}, scored {len(scores)}."
          + (f" Blocker: {blocker}." if blocker else ""))
    return 2 if args.live and (not results or len(scores) < len(jobs)) else 0


if __name__ == "__main__":
    sys.exit(main())
