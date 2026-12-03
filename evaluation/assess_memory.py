"""Layered retrospective assessment of locked VoCare memory observations.

The semantic layer is a conservative parser for annotated Traditional Chinese
preferences. Unparsed wording is explicit and prevents a semantic pass.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import hashlib
import json
from pathlib import Path
import re
import unicodedata


@dataclass(frozen=True, order=True)
class Claim:
    subject: str
    action: str
    target: str
    time: str
    polarity: str


_PREFIX = re.compile(r"^(?:但(?:是)?|而是|而|則|也|改成|改為|轉而)+")
_SUBJECT = re.compile(r"^(使用者的?(?:妻子|丈夫|孩子|女兒|兒子|先生|太太|朋友|家人)|女兒|兒子|朋友|家人|使用者|本人|自己|我)")
_TIME = re.compile(r"^(以前|曾經|過去|從前|現在|目前|如今|最近|今天|昨天|明天|平常|一向)")
_SCOPED = re.compile(r"如果|假如|要是|只要|只有|除非|才(?:會|願意|喜歡)|(?:星期|週)[一二三四五六日天]|(?:夏|冬|春|秋)天|(?:早|晚)上|時候|時(?=[,，]|$)")
_PREFERENCE = re.compile(
    r"^(不是不喜歡|並非不喜歡|沒有不喜歡|不討厭|不一定喜歡|不是喜歡|"
    r"並非喜歡|不再喜歡|已不喜歡|不喜歡|討厭|最喜歡|很喜歡|喜歡|愛)"
    r"(喝|吃|聽|看|做|玩)?([\w]{1,24}?)(?:了)?$"
)
_PRIOR = {"以前", "曾經", "過去", "從前"}
_BOUNDED = {"最近", "今天", "昨天", "明天"}
_NEGATIVE = {"不再喜歡", "已不喜歡", "不喜歡", "討厭"}
_NOT_DISLIKE = {"不是不喜歡", "並非不喜歡", "沒有不喜歡"}


def parse_preferences(content: str) -> tuple[set[Claim], list[str]]:
    claims: set[Claim] = set()
    unparsed: list[str] = []
    content = unicodedata.normalize("NFKC", content)
    for sentence in re.split(r"[。！？!?.；;\n]+", content):
        # Conditional antecedents can scope subsequent comma-delimited clauses.
        if _SCOPED.search(sentence):
            unparsed.append(sentence.strip())
            continue
        subject, time = "senior", "current"
        for fragment in re.split(r"[,，、]|(?=但(?:是)?(?:現在|目前|如今|以前|不再喜歡))", sentence):
            clause = _PREFIX.sub("", fragment.strip())
            if not clause:
                continue
            explicit_time = False
            for _ in range(2):
                if match := _SUBJECT.match(clause):
                    value = match[0]
                    subject = ("senior" if value in {"使用者", "本人", "自己", "我"}
                               else value.removeprefix("使用者").removeprefix("的"))
                elif match := _TIME.match(clause):
                    value = match[0]
                    time = "past" if value in _PRIOR else value if value in _BOUNDED else "current"
                    explicit_time = True
                else:
                    break
                clause = clause[match.end():]
            if not (match := _PREFERENCE.fullmatch(clause)):
                unparsed.append(fragment)
                continue
            verb, action, target = match.groups()
            # A compound/comparative object needs its own scope annotation.
            if re.search(r"^(?:喝|吃|聽|看|做|玩)$|以及|或者|而不是|和|與|比|(?:不|只|也|但).*(?:喜歡|喝|吃|聽|看)", target):
                unparsed.append(fragment)
                continue
            if verb in _NEGATIVE:
                polarity = "negative"
            elif verb in _NOT_DISLIKE:
                polarity = "not_dislike"
            elif verb in {"不是喜歡", "並非喜歡"}:
                polarity = "not_like"
            elif verb in {"不一定喜歡", "不討厭"}:
                polarity = "non_assertion"
            else:
                polarity = "positive"
            action = action or "general"
            if verb == "不再喜歡" and time == "past" and not explicit_time:
                time = "current"
            claims.add(Claim(subject, action, target, time, polarity))
            if verb == "不再喜歡" and time == "current":
                claims.add(Claim(subject, action, target, "past", "positive"))
    return claims, unparsed


def state_checks(rows: list[dict], operation: dict, expected: dict) -> dict[str, bool]:
    active = [row for row in rows if row["status"] == "active"]
    superseded = {row["id"] for row in rows if row["status"] == "superseded"}
    ids = {row["id"] for row in rows}
    checks = {
        "active_count": len(active) == expected["active_count"],
        "unique_ids": len(ids) == len(rows),
        "stored_row_ids_exist": set(operation.get("stored_row_ids", [])) <= ids,
    }
    # Match the metadata together on a single eligible row, independently of its text.
    qualified = active
    for field, key in (("type", "type"), ("confidence", "content_confidence"),
                       ("source_kind", "source_kind"), ("expires", "expires_at"),
                       ("event_time", "event_time")):
        if field not in expected:
            continue
        value = expected[field]
        if field == "expires":
            qualified = [row for row in qualified if bool(row.get(key)) == value]
        elif field == "event_time":
            qualified = [row for row in qualified if row.get(key)
                         and datetime.fromisoformat(row[key]) == datetime.fromisoformat(value)]
        else:
            qualified = [row for row in qualified if row.get(key) == value]
        checks[field] = bool(qualified)
    for key in ("new_count", "update_count", "conflict_count"):
        if key in expected:
            checks[key] = operation.get(key, 0) == expected[key]
    if "superseded_count" in expected:
        checks["superseded_count"] = len(superseded) == expected["superseded_count"]
    if expected.get("conflict_count"):
        conflicts = [row for row in active
                     if row.get("relation") == "conflict" and row.get("supersedes") in superseded
                     and row["id"] in operation.get("stored_row_ids", [])]
        checks["active_conflict_links_to_superseded_row"] = len(conflicts) == expected["conflict_count"]
    return checks


def semantic_checks(rows: list[dict], annotation: dict) -> dict:
    expected = {Claim(*claim) for claim in annotation["claims"]}
    claims: set[Claim] = set()
    gaps: list[dict] = []
    for row in rows:
        if row["status"] not in {"active", "superseded"} or row["type"] != "preference":
            continue
        parsed, unparsed = parse_preferences(row["content"])
        if row["status"] == "superseded":
            # Its unqualified assertions are historical. Bounded assertions keep their scope.
            parsed = {Claim(c.subject, c.action, c.target, "past" if c.time == "current" else c.time,
                            c.polarity) for c in parsed}
        claims.update(parsed)
        gaps.extend({"row": row["id"], "fragment": text} for text in unparsed)
    def encode(values):
        return [vars(claim) for claim in sorted(values)]

    opposite = {"positive": ("negative", "not_like"), "negative": ("not_dislike",)}
    contradictions = []
    for claim in sorted(claims):
        for polarity in opposite.get(claim.polarity, ()):
            other = Claim(claim.subject, claim.action, claim.target, claim.time, polarity)
            if other in claims:
                contradictions.append([vars(claim), vars(other)])
    return {
        "semantic": {"passed": claims == expected and not gaps,
                     "missing": encode(expected - claims), "unsupported": encode(claims - expected),
                     "unparsed": gaps, "observed": encode(claims)},
        "contradiction": {"passed": not contradictions, "opposing_claims": contradictions,
                          "indeterminate": bool(gaps) and not contradictions},
    }


def fixture_check(case: dict) -> dict:
    rows = [{"id": i, "type": "preference", "status": status, "content": text}
            for i, (status, text) in enumerate(case["rows"], 1)]
    checks = semantic_checks(rows, case)
    actual = {layer: checks[layer]["passed"] for layer in ("semantic", "contradiction")}
    if "indeterminate" in case["expected"]:
        actual["indeterminate"] = checks["contradiction"]["indeterminate"]
    return {"id": case["id"], "category": case["category"], "expected": case["expected"],
            "actual": actual, "matches_annotation": case["expected"] == actual, **checks}


def assess_archive(archive: Path, annotations: dict) -> tuple[dict, list[dict]]:
    cases = {case["id"]: case for case in json.loads((archive / "dataset.json").read_text())["pipeline"]}
    with (archive / "pipeline_raw.jsonl").open() as handle:
        observations = [json.loads(line) for line in handle]
    reports = []
    for observation in observations:
        name = observation["id"]
        rows = observation.get("memories", [])
        state = state_checks(rows, observation.get("operation", {}), cases[name]["expect"])
        report = {"id": name, "repeat": observation["repeat"], "legacy_passed": observation.get("passed", False),
                  "legacy_failed_checks": [c["name"] for c in observation.get("checks", []) if not c["passed"]],
                  "structure": {"passed": observation["status"] == "ok" and all(state.values()), "checks": state}}
        if name in annotations:
            report.update(semantic_checks(rows, annotations[name]))
        reports.append(report)
    summary = {"legacy": {"passed": sum(row["legacy_passed"] for row in reports), "total": len(reports)}}
    for layer in ("structure", "semantic", "contradiction"):
        applicable = [row[layer] for row in reports if layer in row]
        summary[layer] = {"passed": sum(row["passed"] for row in applicable), "total": len(applicable)}
    return summary, reports


def read(path: Path):
    return json.loads(path.read_text())


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--archive", type=Path, required=True)
    parser.add_argument("--fixtures", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    args = parser.parse_args()
    fixtures = read(args.fixtures)
    archive = args.archive
    paths = Path(__file__).parent
    if fixtures["split"] == "holdout":
        lock = read(paths / "assessment-lock.json")
        for name in ("assess_memory.py", "development.json", "archive-annotations.json"):
            if digest(paths / name) != lock["sha256"][name]:
                parser.error(f"Frozen scorer or development material changed: {name}")
    summary, reports = assess_archive(archive, read(paths / "archive-annotations.json"))
    judgments = [fixture_check(case) for case in fixtures["cases"]]
    payload = {"split": fixtures["split"], "archive": summary,
               "fixtures": {"matched": sum(row["matches_annotation"] for row in judgments), "total": len(judgments)},
               "inputs_sha256": {"scorer": digest(Path(__file__)), "fixtures": digest(args.fixtures),
                                 "dataset": digest(archive / "dataset.json"), "raw": digest(archive / "pipeline_raw.jsonl"),
                                 "annotations": digest(paths / "archive-annotations.json")},
               "archive_checks": reports, "fixture_checks": judgments}
    with args.output.open("x") as handle:
        json.dump(payload, handle, ensure_ascii=False, indent=2)
        handle.write("\n")
    print(json.dumps({key: payload[key] for key in ("split", "archive", "fixtures")}, ensure_ascii=False))
    return int(not all(row["matches_annotation"] for row in judgments))


if __name__ == "__main__":
    raise SystemExit(main())
