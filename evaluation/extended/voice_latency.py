"""E6 voice end-to-end latency (PROTOCOL.md §6): 60 synthetic utterances, cloud vs local fallback, paired.

    cd agent-patches/runtime; PY=<voice project>/.venv-companion/bin/python
    $PY ../../evaluation/extended/voice_latency.py prepare                 # 60 WAVs from macOS zh_TW voices
    HF_HUB_OFFLINE=1 caffeinate -dims $PY ../../evaluation/extended/voice_latency.py run [--dev]
    $PY ../../evaluation/extended/voice_latency.py analyze

Input audio: macOS built-in Taiwanese Mandarin voices (`say`), test material only, not people. Each utterance goes
through both paths in an alternating order: cloud = Gemini STT → Agent → Gemini TTS; local = MLX Whisper
large-v3-turbo → the same Agent code → Kokoro. The Agent is the production text stack (app.agent.cli.build_text_stack,
real Groq planner and reply, local E5/reranker), one empty SQLite data directory per path.
Timing starts when the WAV is complete (the person has finished speaking):
  stt = transcription; agent = session.respond until the full reply text; first_audio = stt + agent + TTS of the first
  sentence; complete_audio = first_audio + TTS of the remaining text (sentence pipeline, no overlap).
Cold start (provider load and the first call) is recorded apart; three warm-up utterances are not scored.
Power state, network round trip and model versions are recorded; a run on battery or Low Power Mode is marked invalid.
"""
from __future__ import annotations

import argparse
import asyncio
import json
import os
import random
import re
import socket
import statistics
import subprocess
import sys
import time
import unicodedata
from datetime import datetime
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parent.parent
RUNTIME = REPO / "agent-patches" / "runtime"
sys.path.insert(0, str(RUNTIME))
sys.path.insert(0, str(HERE))
import stats  # noqa: E402

DATA = HERE / "data" / "voice_v1"
OUT = REPO / "docs/final-research/extended-evaluation/results/voice"
VOICES = ["Meijia", "Eddy (中文（台灣）)", "Flo (中文（台灣）)", "Grandma (中文（台灣）)", "Grandpa (中文（台灣）)"]
SEED = 20261203
UTTERANCES = {  # task: (short, medium, long) × 4, developer-written
    "chat": (["早安。", "我回來了。", "今天好冷喔。", "你在嗎？"],
             ["今天天氣很好，我想出去走走。", "我剛剛吃了一碗熱湯麵。", "孫子下午要來看我，我好開心。", "最近在看一齣很好笑的連續劇。"],
             ["我今天早上去公園散步，遇到以前的老同事，我們聊了很久，好懷念以前一起上班的日子。",
              "昨天女兒打電話來，說過年要帶孫子回來住幾天，我已經開始想要準備什麼菜了。",
              "隔壁鄰居送我一袋自己種的芭樂，我想做成果汁，可是不知道要怎麼弄比較好喝。",
              "我最近開始學用手機拍照，拍了很多花的照片，想傳給住在台北的兒子看看。"]),
    "memory": (["我喜歡喝什麼？", "我女兒住哪裡？", "我養的狗叫什麼？", "我生日是哪天？"],
               ["我上次說我最喜歡吃什麼水果？", "你還記得我孫子讀幾年級嗎？", "我以前是做什麼工作的？", "我每週幾去社區上課？"],
               ["你記不記得我之前跟你說過，我年輕時候在哪裡當兵，那時候發生過什麼有趣的事？",
                "我上次跟你說過下禮拜要去醫院回診，是禮拜幾、幾點，你可以再提醒我一次嗎？",
                "我記得我跟你說過我對一種藥過敏，可是我現在想不起來是哪一種了，你知道嗎？",
                "之前我好像說過我老伴喜歡聽什麼歌，我想放給他聽，你還記得是哪一首嗎？"]),
    "reminder": (["提醒我吃藥。", "明天八點叫我。", "取消提醒。", "三點提醒我喝水。"],
                 ["明天早上八點提醒我吃血壓藥。", "下午三點提醒我去接孫子。", "每天晚上九點提醒我量血壓。", "禮拜六早上提醒我去市場。"],
                 ["下禮拜二早上九點我要去醫院回診，請你前一天晚上先提醒我準備健保卡和藥袋。",
                  "我每天早上七點跟晚上七點都要吃降血壓藥，你可以幫我設定每天兩次的提醒嗎？",
                  "這個月十五號要去郵局領退休金，順便繳水電費，請你那天早上十點提醒我。",
                  "明天下午兩點我女兒會來接我去吃飯，請你一點半提醒我先換好衣服。"]),
    "health": (["失眠怎麼辦？", "血壓多少算高？", "怎麼預防跌倒？", "便秘怎麼辦？"],
               ["高血壓的人可以喝咖啡嗎？", "長輩一天要喝多少水才夠？", "膝蓋痛還可以去散步嗎？", "流感疫苗每年都要打嗎？"],
               ["我最近晚上常常睡不著，半夜醒來就很難再睡回去，有沒有什麼方法可以改善睡眠？",
                "我有糖尿病，醫生說要控制飲食，可是我很喜歡吃水果，哪些水果比較適合我吃？",
                "我家浴室地板很滑，我很怕洗澡的時候跌倒，有什麼方法可以讓浴室比較安全？",
                "我最近記性好像變差了，常常忘記東西放在哪裡，這樣是不是失智的前兆？"]),
    "info": (["現在幾點？", "今天幾號？", "今天星期幾？", "明天會下雨嗎？"],
             ["今天台南的天氣怎麼樣？", "現在是早上還是下午？", "這個禮拜六是幾號？", "離過年還有幾天？"],
             ["我等一下要出門去市場買菜，你可以告訴我今天外面的天氣怎麼樣，需不需要帶傘嗎？",
              "我想知道今天是幾月幾號星期幾，因為我要寫在記事本上，記錄今天量的血壓。",
              "我孫子說這個禮拜六要來看我，你可以幫我算一下從今天到禮拜六還有幾天嗎？",
              "我想去社區活動中心參加活動，可是忘記今天是禮拜幾了，你可以告訴我嗎？"]),
}
WARMUP = ["你好。", "我想聊聊天。", "今天天氣不錯。"]


def manifest() -> list[dict]:
    items, index = [], 0
    for task, groups in UTTERANCES.items():
        for length, texts in zip(("short", "medium", "long"), groups):
            for text in texts:
                items.append({"id": f"V{index + 1:02d}", "task": task, "length": length, "text": text,
                              "voice": VOICES[index % len(VOICES)]})
                index += 1
    return items


def step_prepare():
    DATA.mkdir(parents=True, exist_ok=True)
    items = manifest()
    for item in items + [{"id": f"W{i}", "text": t, "voice": "Meijia"} for i, t in enumerate(WARMUP)]:
        aiff, wav = DATA / f"{item['id']}.aiff", DATA / f"{item['id']}.wav"
        subprocess.run(["say", "-v", item["voice"], "-o", str(aiff), item["text"]], check=True)
        subprocess.run(["ffmpeg", "-y", "-v", "error", "-i", str(aiff), "-ar", "16000", "-ac", "1", str(wav)], check=True)
        aiff.unlink()
        item["seconds"] = round(float(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "format=duration", "-of",
                                                      "csv=p=0", str(wav)], capture_output=True, text=True).stdout), 2)
    (DATA / "manifest.json").write_text(json.dumps({"source": "macOS built-in zh_TW voices (say); synthetic test audio",
                                                    "items": items}, ensure_ascii=False, indent=1))
    print(len(items), "utterances;", statistics.median(i["seconds"] for i in items), "s median")


def normalize(text: str, converter=None) -> str:
    if converter is not None:
        text = converter.convert(text)
    return "".join(ch for ch in unicodedata.normalize("NFKC", text) if unicodedata.category(ch)[0] in "LN").lower()


def edits(a: str, b: str) -> int:
    previous = list(range(len(b) + 1))
    for i, ca in enumerate(a, 1):
        current = [i]
        for j, cb in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (ca != cb)))
        previous = current
    return previous[-1]


def first_sentence(text: str) -> tuple[str, str]:
    match = re.search(r"^(.{4,}?[。！？!?])", text.strip(), flags=re.S)
    if not match:
        return text.strip(), ""
    return match.group(1), text.strip()[match.end():].strip()


def power_state() -> dict:
    batt = subprocess.run(["pmset", "-g", "batt"], capture_output=True, text=True).stdout
    custom = subprocess.run(["pmset", "-g"], capture_output=True, text=True).stdout
    mode = re.search(r"powermode\s+(\d)", custom)
    return {"ac_power": "AC Power" in batt, "low_power_mode": bool(mode and mode.group(1) == "1"), "raw": batt.strip()}


def rtt(host: str) -> float | None:
    try:
        started = time.perf_counter()
        socket.create_connection((host, 443), timeout=5).close()
        return round((time.perf_counter() - started) * 1000, 1)
    except OSError:
        return None


async def run(args):
    from app.agent import cli
    from app.stt.gemini_stt_provider import GeminiSTTProvider, read_env_setting
    from app.stt.mlx_whisper_provider import MLXWhisperProvider
    from app.tts.gemini_tts_provider import GeminiTTSProvider
    from app.tts.kokoro_provider import KokoroProvider
    import opencc
    from llm import load_keys
    load_keys()
    out = OUT / ("dev" if args.dev else "holdout")
    if (out / "raw.json").exists() and not args.dev:
        raise SystemExit("results exist; run once")
    before = power_state()
    if not args.dev and (not before["ac_power"] or before["low_power_mode"]):
        raise SystemExit(f"power state not valid for latency: {before}")
    env = Path("/Users/tiffany/Projects/語音模型/.env")
    gemini_key = read_env_setting("GEMINI_API_KEY", path=env)
    tmp = Path(args.work)
    tmp.mkdir(parents=True, exist_ok=True)
    items = json.loads((DATA / "manifest.json").read_text())["items"]
    if args.dev:
        items = items[::15]
    cold = {}
    started = time.perf_counter()
    retrieval_models = cli.build_retrieval_models(cli.build_parser().parse_args([])) if hasattr(cli, "build_retrieval_models") else None
    cold["retrieval_models_load_ms"] = round((time.perf_counter() - started) * 1000, 1)
    stacks = {}
    for path in ("cloud", "local"):
        data_dir = tmp / f"agent_{path}"
        data_dir.mkdir(parents=True, exist_ok=True)
        namespace = cli.build_parser().parse_args(["--data-dir", str(data_dir), "--memory-idle-seconds", "600"])
        stacks[path] = await cli.build_text_stack(namespace, retrieval_models=retrieval_models)
    stt = {"cloud": GeminiSTTProvider(api_key=gemini_key, timeout_seconds=20.0), "local": MLXWhisperProvider(language="zh")}
    tts = {"cloud": GeminiTTSProvider(api_key=gemini_key, timeout_seconds=20.0, output_dir=tmp),
           "local": KokoroProvider(output_dir=tmp)}
    for name in ("local",):
        t0 = time.perf_counter()
        await stt[name].load()
        cold[f"{name}_stt_load_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    for path in ("cloud", "local"):  # cold: the first call of each provider after start
        wav = DATA / "W0.wav"
        if path == "cloud":
            await asyncio.sleep(args.cloud_gap)
        t0 = time.perf_counter()
        await stt[path].transcribe(str(wav))
        cold[f"{path}_stt_first_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        t0 = time.perf_counter()
        await tts[path].synthesize("你好，我在這裡。")
        cold[f"{path}_tts_first_ms"] = round((time.perf_counter() - t0) * 1000, 1)
        t0 = time.perf_counter()
        await stacks[path].session.respond("你好。", deliver=lambda _: None)
        cold[f"{path}_agent_first_ms"] = round((time.perf_counter() - t0) * 1000, 1)
    for wav in ("W1", "W2"):  # warm-up, not scored; a warm-up failure is recorded, not fatal
        for path in ("cloud", "local"):
            try:
                await pace(path)
                heard = await stt[path].transcribe(str(DATA / f"{wav}.wav"))
                result = await stacks[path].session.respond(heard.text or "你好", deliver=lambda _: None)
                await pace(path)
                await tts[path].synthesize(first_sentence(result.text)[0] or "好的。")
            except Exception as exc:  # noqa: BLE001
                cold.setdefault("warmup_errors", []).append(f"{path} {wav}: {type(exc).__name__}")
    converter = opencc.OpenCC("s2twp")
    last_cloud = [0.0]

    async def pace(path):
        """Gemini allows only a few requests a minute (dev run: 429 after ~8 calls in a minute). Waiting is outside
        every timer; latency is the sum of the stage durations."""
        if path != "cloud":
            return
        wait = args.cloud_gap - (time.monotonic() - last_cloud[0])
        if wait > 0:
            await asyncio.sleep(wait)
        last_cloud[0] = time.monotonic()
    order = list(items)
    random.Random(SEED).shuffle(order)
    rows = []
    for index, item in enumerate(order):
        paths = ("cloud", "local") if index % 2 == 0 else ("local", "cloud")
        row = {**item, "order": index, "paths": {}}
        for path in paths:
            record = {}
            try:
                await pace(path)
                t0 = time.perf_counter()
                heard = await stt[path].transcribe(str(DATA / f"{item['id']}.wav"))
                record["stt_ms"] = (time.perf_counter() - t0) * 1000
                record["transcript"] = heard.text
                ref = normalize(item["text"])
                record["cer"] = edits(ref, normalize(heard.text)) / max(1, len(ref))
                record["cer_s2t"] = edits(ref, normalize(heard.text, converter)) / max(1, len(ref))
                t1 = time.perf_counter()
                result = await stacks[path].session.respond(heard.text or item["text"], deliver=lambda _: None)
                record["agent_ms"] = (time.perf_counter() - t1) * 1000
                record["reply"] = result.text
                record["route"] = result.route
                head, rest = first_sentence(result.text)
                await pace(path)
                t2 = time.perf_counter()
                await tts[path].synthesize(head)
                record["tts_first_ms"] = (time.perf_counter() - t2) * 1000
                record["first_audio_ms"] = record["stt_ms"] + record["agent_ms"] + record["tts_first_ms"]
                record["tts_rest_ms"] = 0.0
                if rest:
                    await pace(path)
                    t3 = time.perf_counter()
                    await tts[path].synthesize(rest)
                    record["tts_rest_ms"] = (time.perf_counter() - t3) * 1000
                record["complete_audio_ms"] = record["first_audio_ms"] + record["tts_rest_ms"]
                record["ok"] = True
            except Exception as exc:  # recorded as a failure, not retried
                record.update(ok=False, error=f"{type(exc).__name__}: {exc}"[:300])
            row["paths"][path] = record
        rows.append(row)
        print(item["id"], {p: round(r.get("complete_audio_ms", -1)) for p, r in row["paths"].items()}, flush=True)
    after = power_state()
    for stack in stacks.values():
        await stack.session.memory.shutdown()
        await stack.groq.close()
    out.mkdir(parents=True, exist_ok=True)
    (out / "raw.json").write_text(json.dumps({
        "run_at": datetime.now().astimezone().isoformat(timespec="seconds"), "power_before": before, "power_after": after,
        "valid": before["ac_power"] and after["ac_power"] and not before["low_power_mode"] and not after["low_power_mode"],
        "network_rtt_ms": {"groq": rtt("api.groq.com"), "gemini": rtt("generativelanguage.googleapis.com")},
        "models": {"cloud_stt": getattr(stt["cloud"], "model", None), "local_stt": getattr(stt["local"], "model", None),
                   "cloud_tts": getattr(tts["cloud"], "model", None), "local_tts": getattr(tts["local"], "model_name", None)},
        "cold": cold, "rows": rows, "command": " ".join(sys.argv), "cloud_gap_s": args.cloud_gap,
        "timing": "sum of stage durations; pacing waits excluded"}, ensure_ascii=False, indent=1))
    analyze(out)


def analyze(out: Path = OUT / "holdout"):
    data = json.loads((out / "raw.json").read_text())
    rows = data["rows"]
    summary = {"valid": data["valid"], "power": [data["power_before"], data["power_after"]], "cold": data["cold"],
               "models": data["models"], "paths": {}}
    for path in ("cloud", "local"):
        ok = [r["paths"][path] for r in rows if r["paths"][path].get("ok")]
        entry = {"n": len(rows), "failures": len(rows) - len(ok), "failure_rate": stats.wilson(len(rows) - len(ok), len(rows))}
        for metric in ("stt_ms", "agent_ms", "tts_first_ms", "first_audio_ms", "complete_audio_ms"):
            values = [r[metric] for r in ok]
            entry[metric] = {"p50": stats.bootstrap_quantile(values, 0.5), "p95": stats.bootstrap_quantile(values, 0.95),
                             "mean": statistics.fmean(values) if values else None}
        entry["cer"] = statistics.fmean(r["cer"] for r in ok) if ok else None
        entry["cer_s2t"] = statistics.fmean(r["cer_s2t"] for r in ok) if ok else None
        group = lambda key, value: [r["paths"][path]["first_audio_ms"] for r in rows
                                    if r[key] == value and r["paths"][path].get("ok")]
        entry["by_length"] = {length: {"n": len(group("length", length)), "first_audio_p50":
                                       statistics.median(group("length", length)) if group("length", length) else None}
                              for length in ("short", "medium", "long")}
        entry["by_task"] = {task: {"n": len(group("task", task)), "first_audio_p50":
                                   statistics.median(group("task", task)) if group("task", task) else None}
                            for task in UTTERANCES}
        summary["paths"][path] = entry
    both = [r for r in rows if r["paths"]["cloud"].get("ok") and r["paths"]["local"].get("ok")]
    for metric in ("stt_ms", "first_audio_ms", "complete_audio_ms"):
        summary[f"paired_local_minus_cloud_{metric}"] = stats.paired_diff(
            [r["paths"]["local"][metric] for r in both], [r["paths"]["cloud"][metric] for r in both])
    (out / "summary.json").write_text(json.dumps(summary, ensure_ascii=False, indent=1))
    for path, e in summary["paths"].items():
        print(path, "fail", e["failures"], "| first p50", round(e["first_audio_ms"]["p50"]["estimate"]),
              "p95", round(e["first_audio_ms"]["p95"]["estimate"]), "| complete p50", round(e["complete_audio_ms"]["p50"]["estimate"]),
              "| stt", round(e["stt_ms"]["p50"]["estimate"]), "agent", round(e["agent_ms"]["p50"]["estimate"]),
              "| cer", round(e["cer"], 3), round(e["cer_s2t"], 3))


if __name__ == "__main__":
    parser = argparse.ArgumentParser()
    sub = parser.add_subparsers(dest="cmd", required=True)
    sub.add_parser("prepare")
    r = sub.add_parser("run")
    r.add_argument("--dev", action="store_true")
    r.add_argument("--work", default="/private/tmp/claude-501/vocare-voice")
    r.add_argument("--cloud-gap", type=float, default=10.0)
    a = sub.add_parser("analyze")
    a.add_argument("--run", default=str(OUT / "holdout"))
    args = parser.parse_args()
    if args.cmd == "prepare":
        step_prepare()
    elif args.cmd == "run":
        os.environ.setdefault("HF_HUB_OFFLINE", "1")
        asyncio.run(run(args))
    else:
        analyze(Path(args.run))
