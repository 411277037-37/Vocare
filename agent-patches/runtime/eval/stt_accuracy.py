"""D: STT recognition accuracy (CER / WER) for FunASR, MLX Whisper and the
production Hybrid final text, plus RTF and fallback frequency.

The recognizer is built exactly like app/conversation/agent_voice_cli.py and
each clip goes through the production path used by eval/a5_stt.py: Silero VAD
utterance -> FunASR stride chunks -> Whisper verify (FunASR fallback) ->
`collapse_repeated_text` (as the voice pipeline does).

References: only `human_confirmed` items enter the formal CER/WER; see
eval/data/stt_accuracy_manifest.json for the policy. RTF is never used as an
accuracy measure.

Commands (project root, .venv-companion):
  record <id>    record one scripted item from the built-in Mac microphone
  confirm <id>   mark a reference as human-confirmed after listening to it
  evaluate       run all items with audio (HF_HUB_OFFLINE=1 recommended)
  status         show recording / confirmation progress
"""

from __future__ import annotations

import argparse
import asyncio
import csv
import json
import re
import statistics
import sys
import unicodedata
import wave
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

from .final_validation_common import RESULTS_DIR, production_config, provenance, write_json

MANIFEST = Path("eval/data/stt_accuracy_manifest.json")
FORMAL_MIN_ITEMS = 20
SAMPLE_RATE = 16_000
NUMBER_GROUPS = {"number", "reminder_time"}
_PUNCT = re.compile(r"[\s　-〿＀-／：-＠［-｀｛-･!-/:-@\[-`{-~、，。？！；：「」『』（）…—·]+")
_DIGIT = {"零": 0, "〇": 0, "一": 1, "二": 2, "兩": 2, "两": 2, "三": 3, "四": 4, "五": 5,
          "六": 6, "七": 7, "八": 8, "九": 9}
_UNIT = {"十": 10, "百": 100, "千": 1000, "萬": 10_000, "万": 10_000}
_NUMERAL_RUN = re.compile(r"[零〇一二兩两三四五六七八九十百千萬万]+")


# ------------------------------------------------------------ text metrics
def chinese_number(run: str) -> str:
    """Convert one run of Chinese numerals to Arabic digits.

    Runs without unit characters (e.g. a phone number) are read digit by digit.
    """
    if not any(ch in _UNIT for ch in run):
        return "".join(str(_DIGIT[ch]) for ch in run)
    total, section, digit = 0, 0, None
    for ch in run:
        if ch in _DIGIT:
            digit = _DIGIT[ch]
        else:
            unit = _UNIT[ch]
            if unit == 10_000:
                section = (section + (digit or 0)) * unit
                total += section
                section = 0
            else:
                section += (1 if digit is None else digit) * unit
            digit = None
    return str(total + section + (digit or 0))


def _s2t() -> Any | None:
    try:
        import opencc  # type: ignore

        return opencc.OpenCC("s2twp")
    except Exception:
        return None


_CONVERTER = _s2t()
SCRIPT_NORMALIZATION = "opencc s2twp" if _CONVERTER else "unavailable (Simplified output counts as errors)"


def normalize(text: str) -> str:
    text = unicodedata.normalize("NFKC", text or "")
    if _CONVERTER is not None:
        text = _CONVERTER.convert(text)
    text = _PUNCT.sub("", text).lower()
    return _NUMERAL_RUN.sub(lambda m: chinese_number(m.group(0)), text)


def edit_distance(ref: Sequence[str], hyp: Sequence[str]) -> int:
    previous = list(range(len(hyp) + 1))
    for i, r in enumerate(ref, 1):
        current = [i]
        for j, h in enumerate(hyp, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (r != h)))
        previous = current
    return previous[-1]


def tokens(text: str) -> list[str]:
    import jieba  # segmentation-dependent WER; recorded as such

    return [t for t in jieba.lcut(text) if t.strip()]


def numbers(text: str) -> list[str]:
    return re.findall(r"\d+", text)


def score_text(reference: str, hypothesis: str, *, group: str | None) -> dict[str, Any]:
    ref, hyp = normalize(reference), normalize(hypothesis)
    ref_tokens, hyp_tokens = tokens(ref), tokens(hyp)
    out = {
        "ref_norm": ref, "hyp_norm": hyp,
        "char_edits": edit_distance(ref, hyp), "ref_chars": len(ref),
        "word_edits": edit_distance(ref_tokens, hyp_tokens), "ref_words": len(ref_tokens),
        "exact": ref == hyp,
    }
    out["cer"] = out["char_edits"] / out["ref_chars"] if out["ref_chars"] else None
    out["wer"] = out["word_edits"] / out["ref_words"] if out["ref_words"] else None
    if group in NUMBER_GROUPS:
        out["number_error"] = sorted(numbers(ref)) != sorted(numbers(hyp))
    else:
        out["number_error"] = None
    return out


def aggregate(rows: list[dict[str, Any]], system: str) -> dict[str, Any]:
    scored = [r[system] for r in rows if r.get(system)]
    if not scored:
        return {"runs": 0}
    number_rows = [s for s in scored if s["number_error"] is not None]
    return {
        "runs": len(scored),
        "cer": sum(s["char_edits"] for s in scored) / sum(s["ref_chars"] for s in scored),
        "wer_jieba": sum(s["word_edits"] for s in scored) / sum(s["ref_words"] for s in scored),
        "exact_match": sum(s["exact"] for s in scored),
        "number_time_items": len(number_rows),
        "number_time_errors": sum(s["number_error"] for s in number_rows),
    }


def dist(values: Sequence[float]) -> dict[str, Any]:
    values = sorted(v for v in values if v is not None)
    if not values:
        return {"n": 0}
    k = (len(values) - 1) * 0.95
    lo = int(k)
    hi = min(lo + 1, len(values) - 1)
    return {"n": len(values), "median": statistics.median(values),
            "p95": values[lo] + (values[hi] - values[lo]) * (k - lo), "max": values[-1]}


# ------------------------------------------------------------ manifest
def load_manifest(path: Path = MANIFEST) -> dict[str, Any]:
    return json.loads(path.read_text(encoding="utf-8"))


def save_manifest(data: dict[str, Any], path: Path = MANIFEST) -> None:
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def find_item(data: dict[str, Any], item_id: str) -> dict[str, Any]:
    for item in data["items"]:
        if item["id"] == item_id:
            return item
    raise SystemExit(f"unknown id {item_id}")


# ------------------------------------------------------------ record / confirm
def builtin_input_device() -> int | None:
    import sounddevice as sd

    for index, info in enumerate(sd.query_devices()):
        if info["max_input_channels"] > 0 and any(h in info["name"].lower() for h in ("麥克風", "macbook", "built-in", "microphone")):
            return index
    return None


def record(item_id: str) -> int:
    import numpy as np
    import sounddevice as sd

    data = load_manifest()
    item = find_item(data, item_id)
    if "reference_text" not in item:
        raise SystemExit(f"{item_id} has no script to read")
    device = builtin_input_device()
    print(f"Device: {sd.query_devices(device)['name'] if device is not None else 'system default'}")
    print(f"\n請以「{item.get('rate', 'normal')}」語速逐字朗讀：\n\n    {item['reference_text']}\n")
    input("按 Enter 開始錄音（開頭先安靜約 0.5 秒）…")
    chunks: list[Any] = []
    with sd.InputStream(samplerate=SAMPLE_RATE, channels=1, dtype="float32", device=device,
                        callback=lambda data_, frames, t, status: chunks.append(data_.copy())):
        input("錄音中… 念完後停約 0.5 秒再按 Enter 結束。")
    audio = np.concatenate(chunks)[:, 0] if chunks else np.zeros(0, dtype=np.float32)
    pcm = (np.clip(audio, -1.0, 1.0) * 32767).astype("<i2")
    path = Path(item["audio_file"])
    path.parent.mkdir(parents=True, exist_ok=True)
    with wave.open(str(path), "wb") as out:
        out.setnchannels(1)
        out.setsampwidth(2)
        out.setframerate(SAMPLE_RATE)
        out.writeframes(pcm.tobytes())
    item["reference_status"] = "script_unconfirmed"
    item["recorded_at"] = datetime.now().astimezone().isoformat()
    item["recorded_seconds"] = round(len(pcm) / SAMPLE_RATE, 2)
    save_manifest(data)
    print(f"Saved {path} ({item['recorded_seconds']} s). 請聆聽確認後執行：python -m eval.stt_accuracy confirm {item_id}")
    return 0


def confirm(item_id: str, annotator: str) -> int:
    data = load_manifest()
    item = find_item(data, item_id)
    if not Path(item["audio_file"]).exists():
        raise SystemExit(f"{item['audio_file']} does not exist; record it first")
    print(f"Reference: {item['reference_text']}")
    answer = input("錄音內容與上面的 reference 逐字一致嗎？(y = 一致 / e = 輸入更正後的 reference / n = 取消) ").strip().lower()
    if answer == "e":
        item["reference_text"] = input("更正後的 reference：").strip()
    elif answer != "y":
        print("未變更。")
        return 1
    item["reference_status"] = "human_confirmed"
    item["confirmed_by"] = annotator
    item["confirmed_at"] = datetime.now().astimezone().isoformat()
    save_manifest(data)
    print(f"{item_id} confirmed.")
    return 0


def status() -> int:
    data = load_manifest()
    counts: dict[str, int] = {}
    for item in data["items"]:
        counts[item["reference_status"]] = counts.get(item["reference_status"], 0) + 1
    print(json.dumps(counts, ensure_ascii=False))
    confirmed = counts.get("human_confirmed", 0)
    print(f"formal CER/WER needs >= {FORMAL_MIN_ITEMS} human_confirmed items; currently {confirmed}")
    return 0


# ------------------------------------------------------------ evaluate
async def evaluate(repeats: int, output_root: Path) -> Path:
    from app.stt.funasr_streaming_provider import DEFAULT_FUNASR_MODEL, DEFAULT_FUNASR_REVISION, FunASRStreamingProvider
    from app.stt.hybrid_streaming import TRADITIONAL_CHINESE_PROMPT, HybridStreamingRecognizer
    from app.stt.mlx_whisper_provider import MLXWhisperProvider
    from app.stt.realtime_cli import collapse_repeated_text
    from app.stt.vad import DEFAULT_SILENCE_DURATION_MS, DEFAULT_SPEECH_PAD_MS, DEFAULT_SPEECH_THRESHOLD, SpeechSegmenter
    from evaluation.audio import find_first_utterance, load_pcm16_mono_wav

    data = load_manifest()
    items = [i for i in data["items"] if Path(i["audio_file"]).exists()]
    recognizer = HybridStreamingRecognizer(
        streaming_provider=FunASRStreamingProvider(model=DEFAULT_FUNASR_MODEL, revision=DEFAULT_FUNASR_REVISION, device="cpu"),
        final_provider=MLXWhisperProvider(model=MLXWhisperProvider.DEFAULT_MODEL, language="zh",
                                          initial_prompt=TRADITIONAL_CHINESE_PROMPT,
                                          condition_on_previous_text=False, hallucination_silence_threshold=1.0),
    )
    segmenter = SpeechSegmenter(threshold=DEFAULT_SPEECH_THRESHOLD, silence_duration_ms=DEFAULT_SILENCE_DURATION_MS,
                                speech_pad_ms=DEFAULT_SPEECH_PAD_MS)
    await recognizer.load()
    await asyncio.to_thread(segmenter.load)
    whisper_calls: list[Any] = []
    original = recognizer.final_provider.transcribe_samples

    async def recorded(*args: Any, **kwargs: Any) -> Any:
        result = await original(*args, **kwargs)
        whisper_calls.append(result)
        return result

    recognizer.final_provider.transcribe_samples = recorded  # type: ignore[method-assign]
    stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
    rows: list[dict[str, Any]] = []
    for item in items:
        try:
            samples, rate = load_pcm16_mono_wav(item["audio_file"], expected_sample_rate=SAMPLE_RATE)
        except Exception as exc:
            # Not resampled: production captures 16 kHz mono, so another rate is
            # not the production input. Recorded and skipped, never silently.
            rows.append({"id": item["id"], "repeat": None, "audio_file": item["audio_file"],
                         "group": item.get("group"), "rate": item.get("rate"),
                         "reference_status": item["reference_status"],
                         "reference_text": item.get("reference_text"),
                         "error": f"unreadable as 16 kHz mono PCM16: {exc}"})
            print(item["id"], "skipped:", exc, flush=True)
            continue
        for repeat in range(1, repeats + 1):
            row: dict[str, Any] = {"id": item["id"], "repeat": repeat, "audio_file": item["audio_file"],
                                   "group": item.get("group"), "rate": item.get("rate"),
                                   "reference_status": item["reference_status"],
                                   "reference_text": item.get("reference_text")}
            try:
                utterance, _start, _end, _ = find_first_utterance(samples, segmenter, sample_rate=rate)
                await recognizer.reset()
                await recognizer.feed(utterance, is_final=True)
                funasr_ms = recognizer.streaming_processing_ms
                partial = recognizer.partial_text
                before = len(whisper_calls)
                hybrid = await recognizer.verify(utterance, partial_text=partial, sample_rate=rate)
                whisper = whisper_calls[-1] if len(whisper_calls) > before else None
                duration_ms = utterance.size / rate * 1000
                row.update({
                    "utterance_ms": duration_ms,
                    "funasr_text": partial,
                    "whisper_text": getattr(whisper, "text", None),
                    "hybrid_text": collapse_repeated_text(hybrid.text),
                    "hybrid_source": hybrid.source,
                    "fallback_reason": hybrid.fallback_reason,
                    "funasr_rtf": funasr_ms / duration_ms,
                    "whisper_rtf": (whisper.processing_ms / duration_ms) if whisper is not None else None,
                    "error": None,
                })
            except Exception as exc:
                row["error"] = f"{type(exc).__name__}: {exc}"
            if row.get("error") is None and item.get("reference_text"):
                for system, key in (("funasr", "funasr_text"), ("whisper", "whisper_text"), ("hybrid", "hybrid_text")):
                    if row.get(key) is not None:
                        row[system] = score_text(item["reference_text"], row[key], group=item.get("group"))
            rows.append(row)
            print(item["id"], repeat, row.get("hybrid_source"), (row.get("hybrid") or {}).get("cer"), flush=True)

    def section(status_name: str) -> dict[str, Any]:
        subset = [r for r in rows if r["reference_status"] == status_name and r.get("error") is None]
        return {
            "items": len({r["id"] for r in subset}),
            "systems": {s: aggregate(subset, s) for s in ("funasr", "whisper", "hybrid")},
        }

    ok = [r for r in rows if r.get("error") is None]
    formal = section("human_confirmed")
    summary = {
        "experiment": "D_stt_accuracy",
        "status": "VERIFIED_EXPERIMENTAL_CURRENT_SHA" if formal["items"] >= FORMAL_MIN_ITEMS else "NOT_COMPLETED",
        "status_reason": (None if formal["items"] >= FORMAL_MIN_ITEMS else
                          f"formal CER/WER needs >= {FORMAL_MIN_ITEMS} human_confirmed references; have {formal['items']}"),
        "provenance": provenance(),
        "production_config": production_config()["stt"],
        "metric_definitions": {
            "cer": "character edits / reference characters after NFKC, punctuation removal and Chinese-numeral->digit normalization (both sides)",
            "wer_jieba": "token edits / reference tokens with jieba segmentation of the normalized text (segmentation-dependent)",
            "exact_match": "normalized hypothesis == normalized reference",
            "number_time_error": "digit runs differ (groups number and reminder_time only)",
            "script_normalization": SCRIPT_NORMALIZATION,
            "hybrid": "production final text: Whisper, or FunASR when production rejects Whisper, then collapse_repeated_text",
        },
        "formal_human_confirmed": formal,
        "pilot_script_unconfirmed": {**section("script_unconfirmed"),
                                     "warning": "references not confirmed against the audio; NOT an accuracy result"},
        "rtf_and_fallback_all_audio": {
            "runs": len(ok),
            "clips": len({r["id"] for r in ok}),
            "whisper_rtf": dist([r["whisper_rtf"] for r in ok]),
            "funasr_rtf": dist([r["funasr_rtf"] for r in ok]),
            "fallback_runs": sum(r["hybrid_source"] == "funasr_fallback" for r in ok),
            "fallback_reasons": sorted({str(r["fallback_reason"]) for r in ok if r["fallback_reason"]}),
            "whisper_missing_runs": sum(r["whisper_rtf"] is None for r in ok),
            "errors": sum(r.get("error") is not None for r in rows),
        },
    }
    output_root.mkdir(parents=True, exist_ok=True)
    csv_path = output_root / f"stt_accuracy_{stamp}.csv"
    fields = ["id", "repeat", "audio_file", "group", "rate", "reference_status", "reference_text", "utterance_ms",
              "funasr_text", "whisper_text", "hybrid_text", "hybrid_source", "fallback_reason", "funasr_rtf",
              "whisper_rtf", "error", "funasr_cer", "whisper_cer", "hybrid_cer", "hybrid_wer", "hybrid_number_error"]
    with csv_path.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=fields, extrasaction="ignore")
        writer.writeheader()
        for r in rows:
            flat = dict(r)
            for system in ("funasr", "whisper", "hybrid"):
                flat[f"{system}_cer"] = (r.get(system) or {}).get("cer")
            flat["hybrid_wer"] = (r.get("hybrid") or {}).get("wer")
            flat["hybrid_number_error"] = (r.get("hybrid") or {}).get("number_error")
            writer.writerow(flat)
    summary["raw_csv"] = str(csv_path)
    summary["raw_rows"] = rows
    path = write_json(output_root / f"stt_accuracy_{stamp}.json", summary)
    print(json.dumps({k: summary[k] for k in ("status", "status_reason", "rtf_and_fallback_all_audio")}, ensure_ascii=False, indent=1))
    print(f"JSON: {path}\nCSV:  {csv_path}")
    return path


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    sub = parser.add_subparsers(dest="command", required=True)
    rec = sub.add_parser("record")
    rec.add_argument("id")
    con = sub.add_parser("confirm")
    con.add_argument("id")
    con.add_argument("--annotator", default="researcher")
    ev = sub.add_parser("evaluate")
    ev.add_argument("--repeats", type=int, default=3)
    ev.add_argument("--output-root", type=Path, default=RESULTS_DIR)
    sub.add_parser("status")
    args = parser.parse_args()
    if args.command == "record":
        return record(args.id)
    if args.command == "confirm":
        return confirm(args.id, args.annotator)
    if args.command == "status":
        return status()
    asyncio.run(evaluate(args.repeats, args.output_root))
    return 0


if __name__ == "__main__":
    sys.exit(main())
