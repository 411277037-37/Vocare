"""Check formal-result numbers and provenance across reports and figures."""

from __future__ import annotations

import csv
import hashlib
import json
import math
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Iterable

from evaluation.common import latency_statistics


ROOT = Path(__file__).resolve().parents[1]
FORMAL = ROOT / "evaluation/figures/formal"
RUNS = {
    "router": ROOT / "evaluation/results/router_20260922_152435_241599",
    "rag": ROOT / "evaluation/results/rag_20260922_165253_720664",
    "memory": ROOT / "evaluation/results/memory_20260922_171000_206109",
    "memory_expiration": ROOT
    / "evaluation/results/memory_expiration_20260922_213624_640077",
    "stt": ROOT / "evaluation/results/stt_20260922_115607_170647",
    "voice": ROOT / "evaluation/results/voice_e2e_20260922_125930_207115",
    "voice_paired": ROOT
    / "evaluation/results/voice_paired_e2e_20260922_213743_740478",
    "barge_in": ROOT / "evaluation/results/barge_in_20260922_214917_102660",
    "uncertainty": ROOT
    / "evaluation/results/formal_uncertainty_20260923_124014_638651",
    "statistical_validation": ROOT
    / "evaluation/results/statistical_validation_20260923_153045_673811",
}


@dataclass
class Check:
    section: str
    item: str
    passed: bool
    detail: str


def _json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _close(actual: float, expected: float, tolerance: float = 1e-6) -> bool:
    return math.isclose(float(actual), float(expected), abs_tol=tolerance, rel_tol=0)


def _contains_all(text: str, groups: Iterable[Iterable[str]]) -> tuple[bool, list[str]]:
    missing = []
    for alternatives in groups:
        values = list(alternatives)
        if not any(value in text for value in values):
            missing.append(" / ".join(values))
    return not missing, missing


def check_frozen_csv_markdown(formal: Path = FORMAL) -> Check:
    """Catch a newer result pasted into only one half of the frozen bundle."""
    text = (formal / "evaluation_summary.md").read_text(encoding="utf-8")
    with (formal / "evaluation_summary.csv").open(encoding="utf-8", newline="") as handle:
        rows = list(csv.DictReader(handle))
    missing = [
        row["Module"]
        for row in rows
        if not all(value.replace("|", "\\|") in text for value in row.values())
    ]
    return Check(
        "Historical bundle", "CSV / Markdown rows", not missing,
        "all rows agree" if not missing else "row mismatch: " + ", ".join(missing),
    )


def check_paper_results(root: Path = ROOT) -> list[Check]:
    """Validate preserved paper evidence offline, not current-model accuracy."""
    manifest = _json(root / "evaluation/PAPER_RESULTS_MANIFEST.json")
    checks: list[Check] = []
    for name, expected in manifest["files_sha256"].items():
        path = root / name
        actual = hashlib.sha256(path.read_bytes()).hexdigest() if path.exists() else None
        checks.append(Check("Paper evidence SHA-256", name, actual == expected,
                            "unchanged measured artifact" if actual == expected else "missing or changed artifact"))

    fig = root / manifest["sources"]["fig5"]
    summary = _json(fig / "summary.json")
    config = _json(fig / "config.json")
    rows = [json.loads(line) for line in (fig / "raw.jsonl").read_text(encoding="utf-8").splitlines() if line.strip()]
    matrix = {route: {outcome: 0 for outcome in config["system_outcome_order"]}
              for route in config["true_route_order"]}
    for row in rows:
        matrix[row["true_route"]][row["system_outcome"]] += 1
    correct = sum(row["true_route"] == row["system_outcome"] for row in rows)
    routing_ok = (
        len(rows) == summary["total"] == config["total"]
        and correct == summary["correct"]
        and _close(correct / len(rows), summary["accuracy"])
        and matrix == summary["confusion_matrix"]
        and sum(row["system_outcome"] == "safety blocked" for row in rows) == summary["safety_blocked"]
        and sum(row["tool_misfire"] for row in rows) == summary["tool_misfire"]
    )
    checks.append(Check("Paper evidence", "Fig. 5 raw / summary", routing_ok,
                        f"{correct}/{len(rows)}; matrix and safety/tool-selection counts"))

    voice = root / manifest["sources"]["table_iv"]
    summary_voice = _json(voice / "summary.json")
    with (voice / "streaming_validation_raw.csv").open(encoding="utf-8", newline="") as handle:
        voice_rows = list(csv.DictReader(handle))
    pair_rows: dict[str, dict[str, dict[str, str]]] = {}
    voice_ok = len(voice_rows) == summary_voice["design"]["attempted_runs"]
    for row in voice_rows:
        voice_ok &= row["status"] == "ok"
        value = (float(row["first_audio_playback_ts"]) - float(row["speech_end_ts"])) * 1000
        voice_ok &= _close(value, float(row["response_latency_ms"]), tolerance=1e-4)
        pair_rows.setdefault(row["pair_id"], {})[row["mode"]] = row
    for mode in ("sequential", "streaming"):
        values = [float(row["response_latency_ms"]) for row in voice_rows if row["mode"] == mode]
        stats = latency_statistics(values)
        stored = summary_voice["by_mode"][mode]["response_latency_ms"]
        voice_ok &= stats["n"] == stored["n"]
        voice_ok &= all(_close(stats[key], stored[key]) for key in ("median", "p95"))
    deltas = []
    for pair in pair_rows.values():
        if set(pair) != {"sequential", "streaming"}:
            voice_ok = False
            continue
        sequential, streaming = pair["sequential"], pair["streaming"]
        voice_ok &= all(sequential[key] == streaming[key] for key in ("input_id", "input_text", "audio_file", "repeat"))
        deltas.append(float(streaming["response_latency_ms"]) - float(sequential["response_latency_ms"]))
    stats = latency_statistics(deltas)
    stored = summary_voice["paired_streaming_minus_sequential_ms"]
    voice_ok &= stats["n"] == stored["n"] == summary_voice["design"]["valid_pairs"]
    voice_ok &= _close(stats["median"], stored["median"])
    checks.append(Check("Paper evidence", "Table IV raw / summary", bool(voice_ok),
                        f"{len(voice_rows)} runs; {len(deltas)} pairs; actual playback timestamps"))

    document = (root / "evaluation/PAPER_RESULTS.md").read_text(encoding="utf-8")
    ci = summary_voice["paired_median_delta_ci95"]
    expected = [f"{correct}/{len(rows)}", f"{summary['accuracy_percent']:.1f}%",
                f"{stored['median']:.1f} ms", f"[{ci['lower']:.1f}, {ci['upper']:.1f}] ms",
                manifest["sources"]["fig5"], manifest["sources"]["table_iv"]]
    for mode in ("sequential", "streaming"):
        item = summary_voice["by_mode"][mode]["response_latency_ms"]
        expected.extend([f"{item['median']:.1f} ms", f"{item['p95']:.1f} ms"])
    checks.append(Check("Paper evidence", "Paper index / source summaries",
                        all(value in document for value in expected), "display values derived from identified runs"))
    checks.append(Check("Paper evidence", "Version and tool-measurement scope",
                        manifest.get("revalidated_after_20261003_fixes") is False
                        and "尚未重跑" in document and "不執行" in document,
                        "pre-fix measurements; tool selection is not tool execution"))
    return checks


def run_checks() -> list[Check]:
    checks: list[Check] = []
    summary = {name: _json(path / "summary.json") for name, path in RUNS.items()}

    structured = [
        ("Router correct", summary["router"]["correct"] == 93, "93/96"),
        ("Router N", summary["router"]["n"] == 96, "N=96"),
        (
            "Router accuracy",
            _close(summary["router"]["accuracy"], 93 / 96),
            f"{summary['router']['accuracy']:.8f}",
        ),
        ("RAG Top-1", summary["rag"]["top1_hits"] == 17, "17/18"),
        ("RAG Top-3", summary["rag"]["top3_hits"] == 18, "18/18"),
        (
            "RAG MRR",
            _close(summary["rag"]["mean_reciprocal_rank"], 0.9722222222222222),
            f"{summary['rag']['mean_reciprocal_rank']:.8f}",
        ),
        (
            "Memory full pipeline",
            summary["memory"]["passed_case_count"] == 24
            and summary["memory"]["case_count"] == 25,
            "24/25",
        ),
        (
            "Memory isolated expiration",
            summary["memory_expiration"]["passed_case_count"] == 5
            and summary["memory_expiration"]["case_count"] == 5,
            "5/5",
        ),
        (
            "STT median RTF",
            _close(summary["stt"]["rtf"]["median"], 0.09932309377382781),
            f"{summary['stt']['rtf']['median']:.6f}",
        ),
        (
            "STT final latency median",
            _close(
                summary["stt"]["final_stt_latency_ms"]["median"],
                359.5115414937027,
            ),
            f"{summary['stt']['final_stt_latency_ms']['median']:.3f} ms",
        ),
        (
            "Voice E2E median",
            _close(
                summary["voice"]["speech_end_to_first_audio_ms"]["median"],
                4507.421645976137,
            ),
            f"{summary['voice']['speech_end_to_first_audio_ms']['median']:.3f} ms",
        ),
        (
            "Barge-in median",
            _close(
                summary["barge_in"]["barge_in_latency_ms"]["median"],
                616.8437505257316,
            ),
            f"{summary['barge_in']['barge_in_latency_ms']['median']:.3f} ms",
        ),
        (
            "Paired median difference",
            _close(
                summary["voice_paired"][
                    "paired_difference_streaming_minus_sequential_ms"
                ]["median"],
                -114.37274992931634,
            ),
            "-114.4 ms",
        ),
        (
            "Paired difference CI",
            _close(
                summary["voice_paired"]["paired_difference_median_ci95"]["lower"],
                -611.7054590722546,
            )
            and _close(
                summary["voice_paired"]["paired_difference_median_ci95"]["upper"],
                374.3122079176828,
            ),
            "[-611.7, +374.3] ms",
        ),
        (
            "Repeated-measure structure",
            summary["statistical_validation"]["stt"]["rtf"][
                "clip_cluster_median_ci95"
            ]["cluster_n"]
            == 14
            and summary["statistical_validation"]["stt"]["rtf"][
                "clip_cluster_median_ci95"
            ]["observation_n"]
            == 42,
            "14 clips / 42 observations",
        ),
        (
            "STT cluster median CI",
            _close(
                summary["statistical_validation"]["stt"]["rtf"]
                ["clip_cluster_median_ci95"]["lower"],
                0.06119847201080324,
            )
            and _close(
                summary["statistical_validation"]["stt"]["rtf"]
                ["clip_cluster_median_ci95"]["upper"],
                0.15233135749315097,
            ),
            "[0.061, 0.152]",
        ),
        (
            "Voice cluster median CI",
            _close(
                summary["statistical_validation"]["voice"]
                ["speech_end_to_first_audio_ms"]["clip_cluster_median_ci95"]
                ["lower"],
                4107.9287704778835,
            )
            and _close(
                summary["statistical_validation"]["voice"]
                ["speech_end_to_first_audio_ms"]["clip_cluster_median_ci95"]
                ["upper"],
                4908.917166991159,
            ),
            "[4107.9, 4908.9] ms",
        ),
    ]
    checks.extend(Check("Structured sources", item, passed, detail) for item, passed, detail in structured)

    documents: dict[Path, list[list[str]]] = {
        ROOT / "evaluation/FORMAL_RESULTS.md": [
            ["93/96"], ["96.88%"], ["17/18"], ["18/18"], ["0.9722"],
            ["24/25"], ["5/5"], ["0.099"], ["359.5"], ["4507.4", "4.51"],
            ["616.8"], ["−114.4", "-114.4"], ["−611.7", "-611.7"],
            ["+374.3", "374.3"], ["509 passed"], ["511 passed"], ["701 passed"],
        ],
        ROOT / "evaluation/RESULTS_AND_DISCUSSION.md": [
            ["93/96", "93 題"], ["96.88%"], ["17/18"], ["18/18"], ["0.9722"],
            ["24/25"], ["5/5"], ["0.099"], ["359.5"], ["4507.4", "4.51"],
            ["616.8"], ["−114.4", "-114.4"], ["−611.7", "-611.7"],
            ["+374.3", "374.3"], ["509 passed"], ["511 passed"], ["701 passed"],
        ],
        FORMAL / "evaluation_summary.md": [
            ["93/96"], ["96.88%"], ["Top-1 94.44%"], ["Top-3 100%"],
            ["0.9722"], ["24/25"], ["5/5"], ["0.099"], ["359.5"], ["4507.4"],
            ["616.8"], ["−114.4", "-114.4"], ["−611.7", "-611.7"],
            ["+374.3", "374.3"], ["509 passed"], ["511 passed"], ["701 passed"],
        ],
        FORMAL / "CAPTIONS.md": [
            ["96 manually labeled"], ["18 manually labeled"], ["24 of 25"],
            ["0.099"], ["359.5"], ["4.51-s"], ["Nine complete pairs"],
            ["20-trial"],
        ],
    }
    for path, groups in documents.items():
        text = path.read_text(encoding="utf-8")
        passed, missing = _contains_all(text, groups)
        checks.append(
            Check(
                "Cross-document values",
                str(path.relative_to(ROOT)),
                passed,
                "all required values present" if passed else "missing: " + "; ".join(missing),
            )
        )

    with (FORMAL / "evaluation_summary.csv").open(encoding="utf-8", newline="") as handle:
        csv_rows = {row["Module"]: row for row in csv.DictReader(handle)}
    csv_text = "\n".join(" | ".join(row.values()) for row in csv_rows.values())
    csv_ok, csv_missing = _contains_all(
        csv_text,
        [
            ["93/96"], ["96.88%"], ["Top-1 94.44%"], ["Top-3 100%"],
            ["0.9722"], ["24/25"], ["5/5"], ["0.099"], ["4507.4"],
            ["359.5"],
            ["616.8"], ["−114.4", "-114.4"], ["−611.7", "-611.7"],
            ["+374.3", "374.3"],
        ],
    )
    checks.append(
        Check(
            "Cross-document values",
            "evaluation/figures/formal/evaluation_summary.csv",
            csv_ok,
            "all required values present" if csv_ok else "missing: " + "; ".join(csv_missing),
        )
    )

    manifest = _json(FORMAL / "SOURCE_MANIFEST.json")
    expected_sources = {
        name: str(path.relative_to(ROOT)) for name, path in RUNS.items()
    }
    manifest_sources = manifest.get("sources", {})
    manifest_ok = all(manifest_sources.get(key) == value for key, value in expected_sources.items())
    checks.append(
        Check(
            "Provenance",
            "SOURCE_MANIFEST.json",
            manifest_ok,
            "all formal run IDs match" if manifest_ok else "source run mismatch",
        )
    )

    plot_text = (ROOT / "evaluation/plot_formal_results.py").read_text(encoding="utf-8")
    plot_ok = all(path.name in plot_text for path in RUNS.values())
    plot_ok = plot_ok and "barge_in_combined_" not in plot_text
    plot_ok = plot_ok and "np.random.normal" not in plot_text
    hard_coded_metrics = (
        "93/96",
        "96.88%",
        "94.44%",
        "0.9722",
        "24/25",
        "4507.4",
        "616.8",
        "-114.4",
        "-611.7",
        "+374.3",
    )
    plot_ok = plot_ok and not any(value in plot_text for value in hard_coded_metrics)
    checks.append(
        Check(
            "Provenance",
            "evaluation/plot_formal_results.py",
            plot_ok,
            (
                "uses frozen run IDs and derived display values; no combined Barge-in run or synthetic normal samples"
                if plot_ok
                else "plot source/run reference requires review"
            ),
        )
    )
    checks.append(check_frozen_csv_markdown())
    checks.extend(check_paper_results())
    return checks


def write_report(checks: list[Check], output_path: Path) -> None:
    failures = [check for check in checks if not check.passed]
    lines = [
        "# Formal Result Consistency Check",
        "",
        "This check compares frozen summary JSON, formal reports, figure captions, the "
        "summary table, source manifest, and plotting source. Paper Fig. 5 / Table IV "
        "are separately checked against persisted raw data and SHA-256 manifests; "
        "this is NOT revalidation of the fixed production build. Equivalent unit formatting "
        "such as `4507.4 ms` and `4.51 s` is accepted.",
        "",
        f"**Overall status: {'PASS' if not failures else 'FAIL'}**",
        "",
        "| Section | Item | Status | Detail |",
        "|---|---|---:|---|",
    ]
    for check in checks:
        detail = check.detail.replace("|", "\\|")
        lines.append(
            f"| {check.section} | `{check.item}` | "
            f"{'PASS' if check.passed else 'FAIL'} | {detail} |"
        )
    lines.extend(
        [
            "",
            "## Interpretation",
            "",
            "A PASS establishes internal consistency among the checked project artifacts. "
            "It does not establish population-level generalization, clinical validity, or "
            "real-user effectiveness.",
            "",
        ]
    )
    output_path.write_text("\n".join(lines), encoding="utf-8")


def main() -> int:
    checks = run_checks()
    output = ROOT / "evaluation/CONSISTENCY_CHECK.md"
    write_report(checks, output)
    failures = [check for check in checks if not check.passed]
    print(f"Report: {output.relative_to(ROOT)}")
    print(f"Checks: {len(checks) - len(failures)}/{len(checks)} passed")
    return 1 if failures else 0


if __name__ == "__main__":
    raise SystemExit(main())
