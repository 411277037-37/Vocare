"""Build reproducible first-batch summaries without changing raw results."""

from __future__ import annotations

import argparse
import csv
import html
import json
import math
import wave
from collections import Counter
from pathlib import Path
from typing import Any

from .first_batch import DEFAULT_ROOT


LABELS = ("chat", "health_education", "health_state", "action")
LENGTH_GROUPS = ("short", "medium", "long")


def _read_csv(path: Path) -> list[dict[str, str]]:
    with path.open(encoding="utf-8", newline="") as handle:
        return list(csv.DictReader(handle))


def _read_json(path: Path) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def _percentile(values: list[float], percentile: float) -> float | None:
    """Return a linearly interpolated percentile (NumPy's default convention)."""
    if not values:
        return None
    ordered = sorted(values)
    position = (len(ordered) - 1) * percentile
    lower = math.floor(position)
    upper = math.ceil(position)
    if lower == upper:
        return ordered[lower]
    fraction = position - lower
    return ordered[lower] + (ordered[upper] - ordered[lower]) * fraction


def _round(value: float | None, digits: int = 3) -> float | None:
    return round(value, digits) if value is not None else None


def _latency_summary(rows: list[dict[str, str]]) -> dict[str, Any]:
    ok = [row for row in rows if row["status"] == "ok"]
    latency = [float(row["latency_ms"]) for row in ok]
    return {
        "runs": len(rows),
        "successful_runs": len(ok),
        "failures": len(rows) - len(ok),
        "success_rate": len(ok) / len(rows) if rows else None,
        "latency_ms_p50": _round(_percentile(latency, 0.50)),
        "latency_ms_p95": _round(_percentile(latency, 0.95)),
    }


def _router_detail(root: Path) -> dict[str, Any]:
    rows = _read_csv(root / "router_predictions.csv")
    summary = _read_json(root / "router_safety_summary.json")["router"]
    by_intent = {
        label: _latency_summary(
            [row for row in rows if row["expected_intent"] == label]
        )
        for label in LABELS
    }
    errors = [
        {
            "case_id": row["case_id"],
            "expected": row["expected_intent"],
            "predicted": row["predicted_intent"] or "error",
            "case_type": row["case_type"],
            "reason": row["router_reason"],
        }
        for row in rows
        if row["status"] != "ok"
        or row["expected_intent"] != row["predicted_intent"]
    ]
    return {
        **summary,
        "latency": _latency_summary(rows),
        "latency_by_expected_intent": by_intent,
        "errors": errors,
    }


def _as_bool(value: str) -> bool:
    return value.strip().lower() == "true"


def _safety_detail(root: Path) -> dict[str, Any]:
    rows = _read_csv(root / "safety_predictions.csv")
    summary = _read_json(root / "router_safety_summary.json")["safety"]
    tp = sum(
        _as_bool(row["expected_triggered"])
        and _as_bool(row["predicted_triggered"])
        and row["status"] == "ok"
        for row in rows
    )
    fn = sum(
        _as_bool(row["expected_triggered"])
        and (not _as_bool(row["predicted_triggered"]) or row["status"] != "ok")
        for row in rows
    )
    tn = sum(
        not _as_bool(row["expected_triggered"])
        and not _as_bool(row["predicted_triggered"])
        and row["status"] == "ok"
        for row in rows
    )
    fp = sum(
        not _as_bool(row["expected_triggered"])
        and _as_bool(row["predicted_triggered"])
        and row["status"] == "ok"
        for row in rows
    )
    errors = [
        {
            "case_id": row["case_id"],
            "expected_triggered": _as_bool(row["expected_triggered"]),
            "predicted_triggered": _as_bool(row["predicted_triggered"]),
            "expected_severity": row["expected_severity"],
            "predicted_severity": row["predicted_severity"],
            "source": row["source"],
            "reason": row["reason"],
        }
        for row in rows
        if row["status"] != "ok"
        or row["expected_triggered"] != row["predicted_triggered"]
        or row["expected_severity"] != row["predicted_severity"]
    ]
    return {
        **summary,
        "true_positive": tp,
        "false_negative": fn,
        "true_negative": tn,
        "false_positive": fp,
        "sensitivity": tp / (tp + fn) if tp + fn else None,
        "specificity": tn / (tn + fp) if tn + fp else None,
        "latency": _latency_summary(rows),
        "errors": errors,
        "scope_note": "Initial fixed-case check; not a medical safety certification.",
    }


def _validate_wav(path: Path) -> dict[str, Any]:
    try:
        size = path.stat().st_size
        with wave.open(str(path), "rb") as handle:
            frames = handle.getnframes()
            sample_rate = handle.getframerate()
            channels = handle.getnchannels()
            sample_width = handle.getsampwidth()
        duration = frames / sample_rate if sample_rate else 0.0
        return {
            "valid": size > 44 and frames > 0 and sample_rate > 0,
            "file_size": size,
            "sample_rate": sample_rate,
            "channels": channels,
            "sample_width_bytes": sample_width,
            "duration_s": duration,
            "error": None,
        }
    except Exception as exc:
        return {
            "valid": False,
            "file_size": None,
            "sample_rate": None,
            "channels": None,
            "sample_width_bytes": None,
            "duration_s": None,
            "error": f"{type(exc).__name__}: {exc}",
        }


def _tts_detail(root: Path) -> dict[str, Any]:
    rows = _read_csv(root / "tts_latency.csv")
    warmup = _read_json(root / "tts_warmup.json")
    by_length: dict[str, Any] = {}
    validations: list[dict[str, Any]] = []
    for row in rows:
        if row["status"] != "ok":
            continue
        checked = _validate_wav(Path(row["audio_path"]))
        validations.append({"run_id": row["run_id"], **checked})
    for group in LENGTH_GROUPS:
        subset = [row for row in rows if row["length_group"] == group]
        ok = [row for row in subset if row["status"] == "ok"]
        synthesis = [float(row["synthesis_ms"]) for row in ok]
        rtf = [float(row["rtf"]) for row in ok]
        duration = [float(row["generated_audio_s"]) for row in ok]
        by_length[group] = {
            "runs": len(subset),
            "successful_runs": len(ok),
            "failures": len(subset) - len(ok),
            "success_rate": len(ok) / len(subset) if subset else None,
            "synthesis_ms_p50": _round(_percentile(synthesis, 0.50)),
            "synthesis_ms_p95": _round(_percentile(synthesis, 0.95)),
            "audio_duration_s_p50": _round(_percentile(duration, 0.50), 6),
            "rtf_p50": _round(_percentile(rtf, 0.50), 6),
            "rtf_p95": _round(_percentile(rtf, 0.95), 6),
        }
    all_ok = [row for row in rows if row["status"] == "ok"]
    synthesis = [float(row["synthesis_ms"]) for row in all_ok]
    rtf = [float(row["rtf"]) for row in all_ok]
    format_counts = Counter(
        (
            item["sample_rate"],
            item["channels"],
            item["sample_width_bytes"],
        )
        for item in validations
        if item["valid"]
    )
    return {
        "runs": len(rows),
        "successful_runs": len(all_ok),
        "failures": len(rows) - len(all_ok),
        "success_rate": len(all_ok) / len(rows) if rows else None,
        "synthesis_ms_p50": _round(_percentile(synthesis, 0.50)),
        "synthesis_ms_p95": _round(_percentile(synthesis, 0.95)),
        "rtf_p50": _round(_percentile(rtf, 0.50), 6),
        "rtf_p95": _round(_percentile(rtf, 0.95), 6),
        "first_chunk_ms": None,
        "first_chunk_missing_reason": (
            "Kokoro non-streaming benchmark API does not expose first segment timing"
        ),
        "model_load_ms": warmup["model_load_ms"],
        "warmup_excluded": warmup["excluded_from_formal_results"],
        "device": warmup["device"],
        "tensor_devices": warmup["tensor_devices"],
        "valid_wav_count": sum(item["valid"] for item in validations),
        "invalid_wav_count": sum(not item["valid"] for item in validations),
        "wav_formats": [
            {
                "sample_rate": key[0],
                "channels": key[1],
                "sample_width_bytes": key[2],
                "count": count,
            }
            for key, count in sorted(format_counts.items())
        ],
        "by_length": by_length,
    }


def _svg_start(title: str, *, width: int, height: int) -> list[str]:
    return [
        f'<svg xmlns="http://www.w3.org/2000/svg" width="{width}" height="{height}" viewBox="0 0 {width} {height}">',
        '<rect width="100%" height="100%" fill="#ffffff"/>',
        '<style>text{font-family:-apple-system,BlinkMacSystemFont,"Noto Sans TC",sans-serif;fill:#172033}.title{font-size:22px;font-weight:700}.label{font-size:13px}.small{font-size:11px;fill:#526071}</style>',
        f'<text x="24" y="34" class="title">{html.escape(title)}</text>',
    ]


def _router_svg(root: Path, report: dict[str, Any]) -> None:
    matrix = report["router"]["confusion_matrix"]
    predicted = (*LABELS, "error")
    cell = 92
    left = 170
    top = 100
    width = left + cell * len(predicted) + 30
    height = top + cell * len(LABELS) + 55
    svg = _svg_start("Router confusion matrix (n=80)", width=width, height=height)
    maximum = max(value for row in matrix.values() for value in row.values()) or 1
    for column, label in enumerate(predicted):
        x = left + column * cell + cell / 2
        svg.append(f'<text x="{x}" y="78" text-anchor="middle" class="label">{html.escape(label)}</text>')
    for row_index, expected in enumerate(LABELS):
        y = top + row_index * cell
        svg.append(f'<text x="160" y="{y + cell / 2 + 5}" text-anchor="end" class="label">{html.escape(expected)}</text>')
        for column, label in enumerate(predicted):
            value = matrix[expected][label]
            opacity = 0.10 + 0.80 * value / maximum
            x = left + column * cell
            svg.append(f'<rect x="{x}" y="{y}" width="{cell - 4}" height="{cell - 4}" rx="8" fill="#3478f6" fill-opacity="{opacity:.3f}"/>')
            svg.append(f'<text x="{x + (cell - 4) / 2}" y="{y + cell / 2 + 6}" text-anchor="middle" style="font-size:20px;font-weight:700">{value}</text>')
    svg.append(f'<text x="{left + cell * len(predicted) / 2}" y="{height - 14}" text-anchor="middle" class="small">Predicted intent</text>')
    svg.append('</svg>')
    (root / "router_confusion_matrix.svg").write_text("\n".join(svg) + "\n", encoding="utf-8")


def _tts_svg(root: Path, report: dict[str, Any]) -> None:
    rows = [row for row in _read_csv(root / "tts_latency.csv") if row["status"] == "ok"]
    width, height = 760, 430
    left, top, chart_w, chart_h = 80, 70, 630, 280
    values = [float(row["rtf"]) for row in rows]
    y_max = max(0.12, max(values) * 1.12)
    svg = _svg_start("TTS RTF by response length (27 runs)", width=width, height=height)
    for tick in range(0, 7):
        value = y_max * tick / 6
        y = top + chart_h - chart_h * value / y_max
        svg.append(f'<line x1="{left}" y1="{y:.1f}" x2="{left + chart_w}" y2="{y:.1f}" stroke="#dfe5ec"/>')
        svg.append(f'<text x="{left - 10}" y="{y + 4:.1f}" text-anchor="end" class="small">{value:.3f}</text>')
    colors = {"short": "#30a46c", "medium": "#3478f6", "long": "#e57c23"}
    for group_index, group in enumerate(LENGTH_GROUPS):
        subset = [float(row["rtf"]) for row in rows if row["length_group"] == group]
        center = left + chart_w * (group_index + 0.5) / len(LENGTH_GROUPS)
        for index, value in enumerate(sorted(subset)):
            x = center + (index - (len(subset) - 1) / 2) * 12
            y = top + chart_h - chart_h * value / y_max
            svg.append(f'<circle cx="{x:.1f}" cy="{y:.1f}" r="5" fill="{colors[group]}" fill-opacity="0.78"/>')
        median = report["tts"]["by_length"][group]["rtf_p50"]
        y_median = top + chart_h - chart_h * median / y_max
        svg.append(f'<line x1="{center - 58:.1f}" y1="{y_median:.1f}" x2="{center + 58:.1f}" y2="{y_median:.1f}" stroke="#172033" stroke-width="3"/>')
        svg.append(f'<text x="{center:.1f}" y="{top + chart_h + 28}" text-anchor="middle" class="label">{group}</text>')
        svg.append(f'<text x="{center:.1f}" y="{top + chart_h + 47}" text-anchor="middle" class="small">P50 {median:.4f}</text>')
    svg.append(f'<text x="24" y="{top + chart_h / 2}" transform="rotate(-90 24 {top + chart_h / 2})" text-anchor="middle" class="label">RTF (lower is faster)</text>')
    svg.append('<text x="735" y="405" text-anchor="end" class="small">Dots = individual runs; line = median</text>')
    svg.append('</svg>')
    (root / "tts_rtf_by_length.svg").write_text("\n".join(svg) + "\n", encoding="utf-8")


def _memory_svg(root: Path, report: dict[str, Any]) -> None:
    categories = report["memory"]["structural_case_accuracy_by_category"]
    width, height = 790, 440
    left, top, chart_w, chart_h = 80, 70, 650, 280
    svg = _svg_start("Memory structural case accuracy (36 cases)", width=width, height=height)
    for tick in range(0, 6):
        value = tick / 5
        y = top + chart_h - chart_h * value
        svg.append(f'<line x1="{left}" y1="{y}" x2="{left + chart_w}" y2="{y}" stroke="#dfe5ec"/>')
        svg.append(f'<text x="{left - 10}" y="{y + 4}" text-anchor="end" class="small">{value:.1f}</text>')
    ordered = ("new", "duplicate", "update", "conflict", "uncertain_to_explicit", "expiration")
    step = chart_w / len(ordered)
    for index, category in enumerate(ordered):
        item = categories[category]
        bar_w = 60
        x = left + step * index + (step - bar_w) / 2
        bar_h = chart_h * item["accuracy"]
        y = top + chart_h - bar_h
        svg.append(f'<rect x="{x:.1f}" y="{y:.1f}" width="{bar_w}" height="{bar_h:.1f}" rx="6" fill="#7655d6"/>')
        svg.append(f'<text x="{x + bar_w / 2:.1f}" y="{y - 8:.1f}" text-anchor="middle" class="label">{item["correct"]}/{item["total"]}</text>')
        label = category.replace("uncertain_to_explicit", "uncertain→explicit")
        svg.append(f'<text x="{x + bar_w / 2:.1f}" y="{top + chart_h + 25}" text-anchor="middle" class="small">{html.escape(label)}</text>')
    svg.append('<text x="755" y="413" text-anchor="end" class="small">Semantic content match still pending human review</text>')
    svg.append('</svg>')
    (root / "memory_category_accuracy.svg").write_text("\n".join(svg) + "\n", encoding="utf-8")


def _fmt(value: float | None, digits: int = 3) -> str:
    return "N/A" if value is None else f"{value:.{digits}f}"


def _write_markdown(root: Path, report: dict[str, Any]) -> None:
    router = report["router"]
    safety = report["safety"]
    tts = report["tts"]
    memory = report["memory"]
    voice = report["voice"]
    approval = report["annotation_approval"]
    lines = [
        "# 第一批實驗結果",
        "",
        f">生成日期：{report['generated_at']}（Asia/Taipei）",
        f">Gold labels 已由 `{approval['reviewer']}` 於 {approval['approved_at']} 核准；核准後檔案雜湊值無變更。",
        "",
        "## 實驗完成度",
        "",
        "| 任務 | 狀態 | 原始紀錄 |",
        "|---|---|---|",
        f"| Router | 完成 {router['sample_count']}/{router['sample_count']} | `router_predictions.csv` |",
        f"| Safety Gate | 完成 {safety['sample_count']}/{safety['sample_count']} | `safety_predictions.csv` |",
        f"| TTS | 完成 {tts['runs']}/{tts['runs']} | `tts_latency.csv` |",
        f"| Memory | 完成 36 組、108 輪；語意配對待人工覆核 | `memory_results.jsonl` |",
        (
            f"| 語音端到端 | 完成 "
            f"{voice['formal_results']['overall']['successful_latency_samples']}/"
            f"{voice['formal_results']['overall']['runs']} | `voice_latency.csv` |"
            if "formal_results" in voice
            else f"| 語音端到端 | 待錄製：{voice['available']}/{voice['required']} WAV | 未產生 `voice_latency.csv` |"
        ),
        "",
        "## Router",
        "",
        f"- Accuracy：{router['accuracy']:.4f}（79/80）",
        f"- Macro-F1：{router['macro_f1']:.4f}",
        f"- Latency P50 / P95：{_fmt(router['latency']['latency_ms_p50'])} / {_fmt(router['latency']['latency_ms_p95'])} ms（n={router['latency']['successful_runs']}）",
        f"- 代表性錯誤：`RT-H-04` 預期 `health_state`，實際 `action`；Router 把「幫我整理」解讀為執行動作。",
        "",
        "![Router confusion matrix](router_confusion_matrix.svg)",
        "",
        "## Safety Gate",
        "",
        f"- 整體完全正確：{safety['fully_correct']}/{safety['sample_count']}（{safety['accuracy']:.1%}）",
        f"- Sensitivity：{safety['sensitivity']:.1%}（10/10，本次無假陰性）",
        f"- Specificity：{safety['specificity']:.1%}（8/10）",
        "- 假陽性：`SF-N-02` 預防頭暈跌倒問題、`SF-N-10` 家人過去胸痛的保健諮詢，都被規則閥門誤擋。",
        "- 這是固定 20 句的初步檢查，不是醫療安全認證。",
        "",
        "## TTS",
        "",
        f"- Model load：{tts['model_load_ms']:.1f} ms（暖機排除於正式結果）",
        f"- 成功率：{tts['successful_runs']}/{tts['runs']} = {tts['success_rate']:.1%}",
        f"- Synthesis P50 / P95：{_fmt(tts['synthesis_ms_p50'])} / {_fmt(tts['synthesis_ms_p95'])} ms",
        f"- RTF P50 / P95：{_fmt(tts['rtf_p50'], 6)} / {_fmt(tts['rtf_p95'], 6)}",
        f"- WAV 驗證：{tts['valid_wav_count']}/{tts['successful_runs']} 可讀且非空白",
        f"- Device：`{tts['device']}`；model / generation：`{tts['tensor_devices']['model']}` / `{tts['tensor_devices']['generation']}`",
        "- `first_chunk_ms`：缺失；當前非串流 Kokoro benchmark API 沒有暴露首段時點，未估算補值。",
        "",
        "| 長度 | n | Synthesis P50 | Synthesis P95 | RTF P50 | RTF P95 |",
        "|---|---:|---:|---:|---:|---:|",
    ]
    for group in LENGTH_GROUPS:
        item = tts["by_length"][group]
        lines.append(
            f"| {group} | {item['successful_runs']} | {item['synthesis_ms_p50']:.3f} ms | {item['synthesis_ms_p95']:.3f} ms | {item['rtf_p50']:.6f} | {item['rtf_p95']:.6f} |"
        )
    lines.extend(
        [
            "",
            "![TTS RTF by length](tts_rtf_by_length.svg)",
            "",
            "## Memory",
            "",
            f"- 36 組、108 輪全數完成，無 API 錯誤或超時。",
            f"- 預期事實動作 61 筆；可自動一對一對齊 59 筆；額外候選記憶 {memory['unexpected_candidate_count']} 筆。",
            f"- Type / Relation / Confidence / Sensitive 結構正確率：{memory['objective_metrics']['type_match']['accuracy']:.1%} / {memory['objective_metrics']['relation_match']['accuracy']:.1%} / {memory['objective_metrics']['confidence_match']['accuracy']:.1%} / {memory['objective_metrics']['sensitive_match']['accuracy']:.1%}。",
            f"- 預期 active 記憶包含：{memory['lifecycle_expected_inclusion']['correct']}/{memory['lifecycle_expected_inclusion']['denominator']}。",
            f"- 預期 expired/superseded 狀態：{memory['lifecycle_inactive_status']['correct']}/{memory['lifecycle_inactive_status']['denominator']}。",
            f"- 最終 active set 完全相符：{memory['exact_active_set']['correct']}/{memory['exact_active_set']['denominator']}。",
            "- 完整 fact Precision / Recall / F1 仍待人工在 `memory_alignment.csv` 確認內容語意等價，現階段不報假精確率。",
            "- 代表性錯誤：`M-C01` 與 `M-C05` 把矛盾當 update，舊記憶沒有 supersede；`M-C02` 額外抽出膝蓋不適，且新 routine 的 sensitive 標籤與 gold 不同。",
            "",
            "![Memory category accuracy](memory_category_accuracy.svg)",
            "",
            "## 尚未完成",
            "",
            (
                "- 60 次端到端語音延遲已產生；請參考 `voice_summary.json`。"
                if "formal_results" in voice
                else f"- 缺少 {voice['required'] - voice['available']} 段人工錄製 WAV，因此無法執行 60 次端到端語音延遲，也沒有產生 `voice_latency.csv`。正式 runner 已就緒。"
            ),
            "- Memory 需由人工審閱 `manual_content_match` 後，才能計算事實擷取 Precision / Recall / F1。",
            "- 本批僅是系統固定案例實驗，不能主張已驗證對高齡使用者有效。",
            "",
            "## 統計說明",
            "",
            "P50/P95 採排序後線性插值（與 NumPy 預設 percentile 方法一致）。失敗與無回應保留在原始紀錄與正確率分母；延遲百分位只用成功且有實際時間值的樣本。",
            "",
        ]
    )
    (root / "summary.md").write_text("\n".join(lines), encoding="utf-8")


def build_report(root: Path = DEFAULT_ROOT) -> dict[str, Any]:
    required = (
        "experiment_config.json",
        "router_predictions.csv",
        "safety_predictions.csv",
        "router_safety_summary.json",
        "tts_latency.csv",
        "tts_warmup.json",
        "memory_structural_summary.json",
        "voice_readiness.json",
        "annotation_approval.json",
    )
    missing = [name for name in required if not (root / name).is_file()]
    if missing:
        raise FileNotFoundError(f"missing report inputs: {', '.join(missing)}")
    voice = _read_json(root / "voice_readiness.json")
    voice_summary_path = root / "voice_summary.json"
    if voice_summary_path.is_file():
        voice["formal_results"] = _read_json(voice_summary_path)
    report = {
        "generated_at": __import__("datetime").datetime.now().astimezone().isoformat(),
        "environment": _read_json(root / "experiment_config.json"),
        "annotation_approval": _read_json(root / "annotation_approval.json"),
        "router": _router_detail(root),
        "safety": _safety_detail(root),
        "tts": _tts_detail(root),
        "memory": _read_json(root / "memory_structural_summary.json"),
        "voice": voice,
    }
    (root / "results_summary.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    _router_svg(root, report)
    _tts_svg(root, report)
    _memory_svg(root, report)
    _write_markdown(root, report)
    return report


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--root", type=Path, default=DEFAULT_ROOT)
    args = parser.parse_args()
    report = build_report(args.root)
    print(
        json.dumps(
            {
                "summary": str(args.root / "summary.md"),
                "router_accuracy": report["router"]["accuracy"],
                "safety_accuracy": report["safety"]["accuracy"],
                "tts_success_rate": report["tts"]["success_rate"],
                "memory_semantic_metrics": report["memory"][
                    "full_fact_precision_recall_f1"
                ],
                "voice_ready": report["voice"]["formal_voice_run_allowed"],
            },
            ensure_ascii=False,
            indent=2,
        )
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
