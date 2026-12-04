"""Local, sealed OCR acceptance on authorized real photos. Only aggregate scores leave the dataset directory.

Drafts are masked with the production rules (app.ocr_privacy) before anything is written, so the stored run holds
the same masked text the application would store. Synthetic images are refused: every sample must be a sealed,
authorized real photo, and the scores describe only those photos.
"""
import argparse
from collections import Counter, defaultdict
from hashlib import sha256
from importlib.metadata import version
import json
import os
from pathlib import Path
import platform
import re
import subprocess
import sys
import unicodedata

ROOT = Path(__file__).resolve().parents[4]
EXP = Path(__file__).resolve().parents[1]
MODELS = EXP / "common/artifacts/models"
DET = MODELS / "official_models/PP-OCRv5_mobile_det"
REC = MODELS / "official_models/PP-OCRv5_mobile_rec"  # the recognition model the application deploys
TYPES = ("medication_bag", "medication_list", "prescription", "non_target")
FIELDS = ("name", "strength", "dosage", "frequency", "route", "duration", "quantity")
PICKUP = ("issued_date", "prescription_type", "pickup_count", "picked_up_count",
          "pickup_window_start", "pickup_window_end", "planned_pickup_date", "actual_pickup_date", "pickup_status")
IMAGES = {".png", ".jpg", ".jpeg", ".webp", ".tif", ".tiff", ".heic", ".bmp"}
CONDS = {"clear", "cropped", "blur", "glare", "low_resolution", "tilt"}
PERSONAL = {"name", "id_number", "phone", "address", "chart_number", "birth_date", "prescriber", "other"}
sys.path.insert(0, str(ROOT / "backend"))
from app.ocr_privacy import redact_draft  # noqa: E402  (standard library only for dict drafts)


def sha(path):
    return sha256(path.read_bytes()).hexdigest()


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def write(path, data):
    with os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w", encoding="utf-8") as out:
        json.dump(data, out, ensure_ascii=False, indent=2, sort_keys=True)
        out.write("\n")


def require(ok, message):
    if not ok:
        raise ValueError(message)


def snapshot():
    files = [ROOT / "backend/app/medication_document_worker.py", Path(__file__).resolve()]
    for part in ("common", "medication_bag", "medication_list", "prescription"):
        files.extend(path for path in (EXP / part).glob("*.py") if not path.name.startswith(("test_", "make_", "score_")))
    files.append(ROOT / "backend/app/ocr_privacy.py")
    files.extend(path for model in (DET, REC) for path in model.rglob("*") if path.is_file())
    require(all((model / "inference.pdiparams").is_file() for model in (DET, REC)), "缺少凍結用模型")
    return {"python": platform.python_version(), "platform": [platform.system(), platform.machine()],
            "packages": {name: version(name) for name in ("paddlepaddle", "paddleocr", "paddlex", "numpy")},
            "sha256": {str(path.relative_to(ROOT)): sha(path) for path in sorted(files)}}


def check_lock(path):
    require(read(path) == snapshot(), "模型、程式或執行環境與凍結版本不符")


def inventory(paths):
    hashes = set()
    for root in paths:
        require(root.exists(), "歷史來源路徑不存在")
        for image in root.rglob("*") if root.is_dir() else [root]:
            if image.is_file() and image.suffix.lower() in IMAGES:
                hashes.add(sha(image))
    return sorted(hashes)


def outside(path):
    require(not path.resolve().is_relative_to(ROOT), "私人資料及驗收結果須放在 Git 工作區外")


def fields(record, keys):
    require(set(record) == set(keys), "標註欄位須完整")
    for val in record.values():
        status = val["status"]
        value = val["value"]
        require(status in {"visible", "absent", "unreadable"} and
                (type(value) in (str, int) and str(value).strip() != "" if status == "visible" else value is None),
                "可讀欄位須填入答案，其餘用 null")


def validate(manifest, excluded):
    outside(manifest)
    root = manifest.parent.resolve()
    data = read(manifest)
    require(data["version"] == 1 and data["samples"], "資料集版本或筆數不符")
    ids, hashes = set(), set(excluded)
    photo_formats = {".jpg", ".jpeg", ".png", ".webp"}
    for sample in data["samples"]:
        ident = sample["id"]
        require(re.fullmatch(r"[A-Za-z0-9_-]+", ident) and ident not in ids, "樣本 ID 重複或無效")
        ids.add(ident)
        path = (root / sample["image"]).resolve()
        require(path.is_relative_to(root) and path.is_file() and path.suffix.lower() in photo_formats, f"{ident} 圖片無效")
        digest = sha(path)
        require(digest == sample["sha256"] and digest not in hashes, f"{ident} 雜湊不符、重複或已用過")
        hashes.add(digest)
        require(sample["capture"] == "real_photo" and sample["prior_use"] is False and
                sample["group_clearance"] is True and sample["deidentified"] is True and
                sample["authorization_scope"] == "local_ocr_acceptance" and
                all(sample[k] for k in ("authorization_ref", "institution_group", "layout_group", "document_group")),
                f"{ident} 授權、去識別或來源隔離未確認")
        require(sample["file_type"] in TYPES and sample["conditions"] and set(sample["conditions"]) <= CONDS and
                sample["truth_reviewed"] is True and sample["human_decision"] in {"accept", "reject"} and
                (sample["human_decision"] != "reject" or sample["reject_reason"]), f"{ident} 標註或人工拒判狀態無效")
        rows = sample["rows"]
        require(len({row["id"] for row in rows}) == len(rows), f"{ident} 標準列重複")
        require(sample["file_type"] != "non_target" or not rows, f"{ident} 非目標文件不可有用藥標準列")
        for row in rows:
            fields(row["fields"], FIELDS)
        # Printed personal data visible on the photo (consented or substituted text), to measure masking.
        personal = sample.get("personal_data", [])
        require(isinstance(personal, list) and all(
            isinstance(item, dict) and item.get("category") in PERSONAL and isinstance(item.get("text"), str)
            and len(item["text"].strip()) >= 2 for item in personal), f"{ident} 個資標註須有類別與至少兩字的文字")
        if sample["file_type"] == "prescription":
            fields(sample["pickup"], PICKUP)
        else:
            require(sample["pickup"] is None, f"{ident} 非處方箋的領藥欄位須為 null")
    return data["samples"]


def _compact(value):
    return "".join(normalized(value).split())


def _ocr_text(draft):
    return " ".join(_compact(line.get("raw_text", "")) for key in ("ocr_lines", "corroborating_ocr_lines")
                    for line in draft.get(key) or [])


def privacy(sample, raw, masked):
    """Masking outcome of one photo, without any of its text: what OCR read, what survived, what was over-masked."""
    before, after = _ocr_text(raw), _ocr_text(masked)
    seen = [item for item in sample.get("personal_data", []) if _compact(item["text"]) in before]
    leaked = [item["category"] for item in seen if _compact(item["text"]) in after]
    candidates = {_compact(field.get("candidate_value")) for row in masked.get("medications") or []
                  for field in row["fields"].values() if field.get("candidate_value") not in (None, "")}
    names = [row["fields"]["name"]["value"] for row in sample["rows"] if row["fields"]["name"]["status"] == "visible"]
    over = [name for name in names if _compact(name) in before and _compact(name) not in after
            and _compact(name) not in candidates]
    return {"personal_annotated": len(sample.get("personal_data", [])), "personal_read_by_ocr": len(seen),
            "personal_leaked": len(leaked), "leaked_categories": sorted(leaked), "drug_names_masked": len(over)}


def ratio(n, d):
    return round(n / d, 6) if d else None


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", str(value)).strip().casefold().split())


def compare(stats, gold, value, others=()):
    status = gold["status"]
    filled = value is not None and str(value).strip() != ""
    stats[status] += 1
    stats["filled"] += filled
    if status == "visible":
        stats["visible_filled"] += filled
        stats["correct"] += filled and normalized(value) == normalized(gold["value"])
        wrong = filled and normalized(value) != normalized(gold["value"])
        stats["wrong"] += wrong
        stats["cross_row"] += wrong and any(normalized(value) == normalized(other) for other in others)
    elif filled:
        stats["wrong"] += 1


def metrics(stats):
    return {**dict(stats), "field_accuracy": ratio(stats["correct"], stats["visible_filled"]),
            "coverage": ratio(stats["visible_filled"], stats["visible"]),
            "wrong_fill_rate": ratio(stats["wrong"], stats["filled"]),
            "cross_row_rate": ratio(stats["cross_row"], stats["visible_filled"])}


def score(samples, runs, maps):
    groups = defaultdict(Counter)
    confusion = defaultdict(Counter)
    by_type = defaultdict(Counter)
    for sample in samples:
        ident, expected = sample["id"], sample["file_type"]
        run = runs[ident]
        classified = run["document_type"]
        actual = "non_target" if classified == "receipt_detail" else classified
        confusion[expected][actual] += 1
        stats = by_type[expected]
        stats["n"] += 1
        stats["correct"] += actual == expected
        stats["unknown"] += actual == "unknown"
        stats["worker_error"] += actual == "worker_error"
        stats["human_reject"] += sample["human_decision"] == "reject"
        stats["non_target_routed_as_medical"] += expected == "non_target" and actual in TYPES[:3]
        rows = {row["id"]: row["fields"] for row in sample["rows"]}
        pred = {str(row["row_id"]): row["fields"] for row in run["medications"]}
        mapping = maps[ident]
        mapped = [key for key in mapping.values() if key is not None]
        require(set(mapping) == set(pred) and set(mapped) <= set(rows) and len(mapped) == len(set(mapped)),
                f"{ident} 列對照未完成或有重複")
        aligned = {target: pred[key] for key, target in mapping.items() if target is not None}
        for rid, truth in rows.items():
            for key in FIELDS:
                value = aligned.get(rid, {}).get(key, {}).get("candidate_value")
                others = [other[key]["value"] for oid, other in rows.items()
                          if oid != rid and other[key]["status"] == "visible"]
                compare(groups[(expected, key)], truth[key], value, others)
        stats["missing_rows"] += len(set(rows) - set(mapped))
        stats["expected_rows"] += len(rows)
        mask = run.get("privacy") or {}
        for key in ("personal_annotated", "personal_read_by_ocr", "personal_leaked", "drug_names_masked"):
            stats[key] += mask.get(key, 0)
        for category in mask.get("leaked_categories", []):
            stats["leaked/" + category] += 1
        for key, target in mapping.items():
            if target is None:
                stats["extra_rows"] += 1
                for field in FIELDS:
                    compare(groups[(expected, field)], {"status": "absent"}, pred[key].get(field, {}).get("candidate_value"))
        if sample["pickup"]:
            for key in PICKUP:
                compare(groups[(expected, key)], sample["pickup"][key], (run.get("prescription") or {}).get(key, {}).get("candidate_value"))
    return {"confusion": dict(confusion), "documents": {
        label: {**dict(c), "classification_accuracy": ratio(c["correct"], c["n"]),
                "human_reject_rate": ratio(c["human_reject"], c["n"]),
                "missing_row_rate": ratio(c["missing_rows"], c["expected_rows"]),
                "personal_leak_rate": ratio(c["personal_leaked"], c["personal_read_by_ocr"])}
        for label, c in by_type.items()},
        "fields": {f"{label}/{key}": metrics(c) for (label, key), c in groups.items()}}


def template(kind):
    def blank(keys):
        return {key: {"status": "", "value": None} for key in keys}
    return {"version": 1, "samples": [{
        "id": "", "image": "", "sha256": "", "capture": "real_photo", "prior_use": None,
        "authorization_scope": "local_ocr_acceptance", "authorization_ref": "",
        "group_clearance": False, "deidentified": False, "file_type": kind,
        "institution_group": "", "layout_group": "", "document_group": "", "conditions": [],
        "truth_reviewed": False, "human_decision": "", "reject_reason": "",
        "personal_data": [],  # add {"category": ..., "text": ...} for each printed personal item
        "rows": [] if kind == "non_target" else [{"id": "r1", "fields": blank(FIELDS)}],
        "pickup": blank(PICKUP) if kind == "prescription" else None,
    }]}


def main():
    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("action", choices=("freeze", "inventory", "template", "seal", "run", "map-template", "score"))
    p.add_argument("--output", type=Path, required=True)
    p.add_argument("--history", type=Path, action="append", default=[])
    p.add_argument("--kind", choices=TYPES)
    for option in ("manifest", "excluded", "lock", "seal", "runs", "mapping"):
        p.add_argument("--" + option, type=Path)
    args = p.parse_args()
    if args.action == "freeze":
        result = snapshot()
    elif args.action == "inventory":
        result = inventory([EXP, *args.history])
    elif args.action == "template":
        require(args.kind, "樣板須指定 --kind")
        result = template(args.kind)
    else:
        require(args.manifest and args.excluded and args.lock, "須指定 manifest、excluded 和 lock")
        check_lock(args.lock)
        samples = validate(args.manifest, read(args.excluded))
        binding = {key: sha(getattr(args, key)) for key in ("manifest", "excluded", "lock")}
        if args.action == "seal":
            result = {"binding": binding, "counts": dict(Counter(s["file_type"] for s in samples)),
                      "conditions": dict(Counter(c for s in samples for c in s["conditions"])),
                      "institution_count": len({s["institution_group"] for s in samples}),
                      "document_count": len({s["document_group"] for s in samples})}
        else:
            require(args.seal and read(args.seal)["binding"] == binding, "封存識別不符")
            if args.action == "run":
                outside(args.output)
                args.output.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
                from tempfile import TemporaryDirectory
                runs = {}
                with TemporaryDirectory(dir=args.output.parent) as scratch:
                    for sample in samples:
                        raw = Path(scratch) / "draft.json"
                        raw.unlink(missing_ok=True)
                        image = args.manifest.resolve().parent / sample["image"]
                        require(sha(image) == sample["sha256"], "圖片封存後已變更")
                        try:
                            subprocess.run([sys.executable, "-B", "-m", "backend.app.medication_document_worker",
                                            str(image), str(raw), str(DET), str(REC)], cwd=ROOT, timeout=90,
                                           check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
                            draft = read(raw)
                            raw.unlink()  # unmasked OCR text exists only in memory from here on
                            masked, _ = redact_draft(draft)
                            runs[sample["id"]] = {**masked, "privacy": privacy(sample, draft, masked)}
                        except (subprocess.SubprocessError, ValueError, OSError):
                            raw.unlink(missing_ok=True)
                            runs[sample["id"]] = {"document_type": "worker_error", "medications": [], "prescription": None}
                result = {"binding": binding, "drafts": runs}
            else:
                require(args.runs, "須指定 --runs")
                outside(args.runs)
                run = read(args.runs)
                require(run["binding"] == binding, "OCR 結果與封存不符")
                drafts = run["drafts"]
                if args.action == "map-template":
                    result = {"runs_sha256": sha(args.runs), "rows": {ident: {
                        str(row["row_id"]): "" for row in draft["medications"]} for ident, draft in drafts.items()}}
                else:
                    require(args.mapping, "須指定 --mapping")
                    outside(args.mapping)
                    adjudicated = read(args.mapping)
                    require(adjudicated["runs_sha256"] == sha(args.runs), "列對照與 OCR 結果不符")
                    result = score(samples, drafts, adjudicated["rows"])
    if args.action not in {"freeze", "inventory"}:
        outside(args.output)
    write(args.output, result)


if __name__ == "__main__":
    try:
        main()
    except (ValueError, KeyError, OSError, TypeError) as error:
        sys.exit(str(error) if isinstance(error, ValueError) else f"驗收檔無法處理（{type(error).__name__}）")
