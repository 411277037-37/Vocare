"""Explicit develop → validate → sealed runner. No provider, database or credentials."""
import argparse
from hashlib import sha256
import json
from pathlib import Path

from app import conversation_analysis, reply_preview
from experiments.persona_adaptation import fixtures, offline_adaptation as adaptation, offline_retrieval as retrieval


def digest():
    files = (Path(__file__), *(Path(module.__file__) for module in
             (adaptation, retrieval, fixtures, conversation_analysis, reply_preview)))
    return {file.name: sha256(file.read_bytes()).hexdigest() for file in files}


def write(path, value):
    with path.open("x", encoding="utf-8") as stream:
        json.dump(value, stream, ensure_ascii=False, indent=2, allow_nan=False)
        stream.write("\n")


def develop(directory):
    data = list(adaptation.corpus("development"))
    candidates, grid = adaptation.tune(data)
    score_floor, retrieval_grid = retrieval.tune()
    write(directory / "development.json", {"profiles": grid, "bm25": retrieval_grid,
          "overlap": retrieval.summarize(retrieval.evaluate("development", "overlap"))})
    frozen = {"profile_parameters": candidates, "bm25_floor": score_floor, "sha256": digest()}
    write(directory / "frozen.json", frozen)
    print(json.dumps(frozen, ensure_ascii=False))


def evaluate(split, directory):
    frozen = json.loads((directory / "frozen.json").read_text(encoding="utf-8"))
    if frozen["sha256"] != digest():
        raise SystemExit("Frozen code fingerprint changed")
    if split == "sealed" and not (directory / "validation.json").is_file():
        raise SystemExit("Run validation before opening the sealed split")
    if (directory / f"{split}.json").exists():
        raise SystemExit(f"{split} has already been evaluated")
    data = list(adaptation.corpus(split))
    profiles, retrievals = {}, {}
    for method, params in frozen["profile_parameters"].items():
        rows = adaptation.evaluate(data, method, params)
        profiles[method] = {"parameters": params, "summary": adaptation.summarize(rows), "cases": rows}
    for method, floor in (("overlap", 0), ("bm25", frozen["bm25_floor"])):
        rows = retrieval.evaluate(split, method, floor)
        retrievals[method] = {"score_floor": floor, "summary": retrieval.summarize(rows), "cases": rows}
    write(directory / f"{split}.json", {"profiles": profiles, "retrieval": retrievals,
          "profile_cases": len(data), "retrieval_queries": len(rows), "frozen": frozen})
    print(f"{split}: {len(data)} profile traces, {len(rows)} retrieval queries")


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("stage", choices=("development", "validation", "sealed"))
    parser.add_argument("--output", required=True, type=Path)
    args = parser.parse_args()
    if args.stage == "development":
        args.output.mkdir()
        develop(args.output)
    else:
        evaluate(args.stage, args.output)
