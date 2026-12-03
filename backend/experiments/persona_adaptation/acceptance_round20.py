"""Local human review and frozen plan for VoCare round 20."""
import argparse
from collections import Counter
from contextlib import contextmanager
from hashlib import sha256
import fcntl
import json
import os
from pathlib import Path
import sys
from tempfile import NamedTemporaryFile
import unicodedata
from zoneinfo import ZoneInfo

from app.config import settings
from app.persona_agent_runtime import build_interaction
from experiments.persona_adaptation import diagnose_chat_round18 as previous
from experiments.persona_adaptation import improve_chat_round19 as candidates
from experiments.persona_adaptation.chat_import import PAIR, import_chat
from experiments.persona_adaptation.evaluate_chat_import import _context, flatten, sessions, split_sessions

REPO = Path(__file__).resolve().parents[3]
RUBRIC = {
    "situation": "情境。檢查所有情境標籤是否合理且無關鍵遺漏。空清單代表未知。",
    "needs": "互動需求。檢查是否有分享、陪伴、尋求建議或希望延續。無充分證據可以留空。",
    "strategy": "回覆策略。檢查實際採取的回覆動作。簡短、笑聲及 Emoji 本身屬於表達。",
    "expression": "表達方式。檢查長短、笑聲及 Emoji 標記。",
    "rag": "歷史範例是否能幫助回應本次話題或互動需求。只有字面相同、策略不適用可判不符。",
}
JUDGMENTS = {"y": "agree", "n": "disagree", "u": "uncertain"}


def private_path(path):
    path = path.resolve()
    if path.is_relative_to(REPO):
        raise ValueError("評分與盲測產物請放在 Git 工作區外的本機目錄")
    return path


def save_private(path, value):
    with NamedTemporaryFile(dir=path.parent, mode="w", encoding="utf-8", delete=False) as stream:
        temp = Path(stream.name)
        try:
            json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
            stream.write("\n")
            stream.flush()
            os.fsync(stream.fileno())
            os.replace(temp, path)
        finally:
            temp.unlink(missing_ok=True)


@contextmanager
def review_lock(path):
    lock = path.with_name(path.name + ".lock")
    with os.fdopen(os.open(lock, os.O_CREAT | os.O_RDWR, 0o600), "w") as stream:
        try:
            fcntl.flock(stream, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            raise ValueError("另一個本機評分程序正在使用此評分檔") from None
        yield


def load_folds(input_path, consent_path):
    data = import_chat(input_path, consent_path, "A", format="json", zone=ZoneInfo("Asia/Taipei"))
    folds = split_sessions(sessions(data.messages))
    return folds["training"], folds["validation"]


def samples(train, validation):
    result = {}
    for learner in ("A", "B"):
        source, target = (train, validation) if learner == "A" else (previous.swapped(train), previous.swapped(validation))
        training = flatten(source)
        history = previous.full_interaction(training)
        engine = candidates.Hybrid(build_interaction(_context(training), PAIR), history)
        queries = candidates.eligible(previous.full_interaction(flatten(target)))
        result[learner] = candidates.sample_for_review(engine, queries)
    return result


def sample_fingerprint(data_hash, cases):
    mapping = {key: [(query.ref, [item.ref for item in examples]) for query, examples in items]
               for key, items in cases.items()}
    return sha256(json.dumps([data_hash, mapping], sort_keys=True).encode()).hexdigest()


def summary(fingerprint, cases, scores):
    result = {}
    for learner, items in cases.items():
        rows = scores[learner]
        counts = {}
        for axis in RUBRIC:
            tallies = Counter(row[axis] for row in rows.values() if axis in row)
            applicable = len(items) if axis != "rag" else sum(bool(examples) for _, examples in items)
            decided = tallies["agree"] + tallies["disagree"]
            counts[axis] = {"applicable": applicable, "agreed": tallies["agree"],
                            "disagreed": tallies["disagree"], "uncertain": tallies["uncertain"],
                            "pending": applicable - tallies.total(),
                            "agreement_decided": tallies["agree"] / decided if decided else None}
        result[learner] = {"samples": len(items), "without_candidate": sum(not items for _, items in items),
                           "rubric": counts}
    return {"tracked_sample": fingerprint, "learners": result}


def read_scores(path, fingerprint, cases):
    if not path.exists():
        return {"sample": fingerprint, "scores": {key: {} for key in cases}}
    if path.stat().st_mode & 0o077:
        raise ValueError("評分檔權限須限定本人")
    value = json.loads(path.read_text(encoding="utf-8"))
    if value.get("sample") != fingerprint:
        raise ValueError("評分檔與本次原始資料及抽樣不符")
    return value


def terminal_json(value):
    text = json.dumps(value, ensure_ascii=False)
    return "".join(char if unicodedata.category(char) not in {"Cc", "Cf"}
                   else f"\\u{ord(char):04x}" for char in text)


def review_cases(cases, path, fingerprint, terminal, *, learner=None, revisit=None):
    with review_lock(path):
        state = read_scores(path, fingerprint, cases)
        scores = state["scores"]
        selected = [learner] if learner else list(cases)
        for person in selected:
            for number, (query, examples) in enumerate(cases[person], 1):
                if revisit is not None and revisit != number:
                    continue
                row = scores[person].setdefault(str(number), {})
                applicable = [axis for axis in RUBRIC if axis != "rag" or examples]
                pending = [axis for axis in applicable if axis not in row or revisit is not None]
                if not pending:
                    continue
                f = candidates.facets(query)
                terminal.write("\n" + f"{person} {number}/{len(cases[person])}\n"
                               + terminal_json({"訊息": query.senior, "歷史回覆": query.family}) + "\n")
                for axis in pending:
                    if axis == "rag":
                        choice = {"訊息": examples[0].senior, "歷史回覆": examples[0].family}
                    else:
                        choice = sorted(getattr(f, axis))
                    terminal.write(RUBRIC[axis] + "\n" + terminal_json(choice)
                                   + "\ny 符合 / n 不符 / u 不確定 / s 跳過 / q 存檔離開 > ")
                    terminal.flush()
                    while True:
                        answer = terminal.readline()
                        if not answer or answer.strip().lower() == "q":
                            return summary(fingerprint, cases, scores)
                        answer = answer.strip().lower()
                        if answer == "s":
                            break
                        if answer in JUDGMENTS:
                            row[axis] = JUDGMENTS[answer]
                            save_private(path, state)
                            break
                        terminal.write("請輸入 y/n/u/s/q > ")
                        terminal.flush()
        return summary(fingerprint, cases, scores)


class Terminal:
    def __init__(self, reader, writer):
        self.readline = reader.readline
        self.write = writer.write
        self.flush = writer.flush


def add_archive_args(parser):
    parser.add_argument("--input", type=Path, required=True)
    parser.add_argument("--consent", type=Path, required=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    sub = parser.add_subparsers(dest="command", required=True)
    for command in ("review", "summary"):
        run = sub.add_parser(command)
        add_archive_args(run)
        run.add_argument("--scores", type=Path, required=True)
        if command == "review":
            run.add_argument("--learner", choices=("A", "B"))
            run.add_argument("--sample", type=int, help="重新評分指定筆，搭配 --learner")
    sub.add_parser("status")
    args = parser.parse_args()
    if args.command == "status":
        print(json.dumps({"responses_key_configured": bool(settings.openai_api_key.strip()),
                          "provider_calls": 0, "human_scores_generated": 0}))
        return
    if args.command == "review" and not sys.stdin.isatty():
        parser.error("請在本機互動終端開啟人工複核")
    path = private_path(args.scores)
    cases = samples(*load_folds(args.input, args.consent))
    fingerprint = sample_fingerprint(sha256(args.input.read_bytes()).hexdigest(), cases)
    if args.command == "review":
        if args.sample is not None and (not args.learner or not 1 <= args.sample <= len(cases[args.learner])):
            parser.error("--sample 須與 --learner 搭配，且樣本編號有效")
        with open("/dev/tty", encoding="utf-8") as reader, open("/dev/tty", "w", encoding="utf-8") as writer:
            report = review_cases(cases, path, fingerprint, Terminal(reader, writer),
                                  learner=args.learner, revisit=args.sample)
    else:
        report = summary(fingerprint, cases, read_scores(path, fingerprint, cases)["scores"])
    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
