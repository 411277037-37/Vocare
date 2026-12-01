#!/usr/bin/env python3
import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from dataclasses import dataclass
from pathlib import Path


IMAGE_EXTENSIONS = {".jpg", ".jpeg", ".png", ".bmp", ".webp"}
ROBOFLOW_SUFFIX = re.compile(r"\.rf\.[^.]+$")


@dataclass(frozen=True)
class ImageRecord:
    split: str
    image_path: Path
    label_path: Path
    image_hash: str
    source_key: str
    classes: tuple
    errors: tuple


def sha256(path):
    digest = hashlib.sha256()

    with path.open("rb") as file:
        for chunk in iter(lambda: file.read(1024 * 1024), b""):
            digest.update(chunk)

    return digest.hexdigest()


def get_label_path(dataset_dir, image_path):
    relative = image_path.relative_to(dataset_dir / "images")
    return (dataset_dir / "labels" / relative).with_suffix(".txt")


def get_source_key(image_path, image_hash):
    if ".rf." in image_path.name:
        source_name = ROBOFLOW_SUFFIX.sub("", image_path.stem)
        return f"roboflow:{source_name}"

    return f"hash:{image_hash}"


def parse_label(label_path, class_count):
    errors = []
    classes = []

    if not label_path.is_file():
        return (), ("missing label",)

    lines = label_path.read_text(encoding="utf-8", errors="replace").splitlines()

    if not any(line.strip() for line in lines):
        return (), ("empty label",)

    for line_number, line in enumerate(lines, 1):
        if not line.strip():
            continue

        parts = line.split()

        if len(parts) != 5:
            errors.append(f"line {line_number}: expected 5 columns")
            continue

        try:
            class_id = int(parts[0])
            coordinates = tuple(float(value) for value in parts[1:])
        except ValueError:
            errors.append(f"line {line_number}: non-numeric label")
            continue

        if not 0 <= class_id < class_count:
            errors.append(f"line {line_number}: invalid class {class_id}")

        if any(value < 0 or value > 1 for value in coordinates):
            errors.append(f"line {line_number}: coordinates outside 0..1")

        if coordinates[2] <= 0 or coordinates[3] <= 0:
            errors.append(f"line {line_number}: box width/height must be positive")

        classes.append(class_id)

    return tuple(sorted(set(classes))), tuple(errors)


def scan_dataset(dataset_dir, class_count):
    records = []

    for split in ("train", "val"):
        image_dir = dataset_dir / "images" / split

        for image_path in sorted(image_dir.iterdir()):
            if image_path.suffix.lower() not in IMAGE_EXTENSIONS:
                continue

            image_hash = sha256(image_path)
            label_path = get_label_path(dataset_dir, image_path)
            classes, errors = parse_label(label_path, class_count)
            records.append(
                ImageRecord(
                    split=split,
                    image_path=image_path,
                    label_path=label_path,
                    image_hash=image_hash,
                    source_key=get_source_key(image_path, image_hash),
                    classes=classes,
                    errors=errors,
                )
            )

    return records


def deduplicate_train(records):
    grouped = defaultdict(list)

    for record in records:
        grouped[record.image_hash].append(record)

    included = []
    excluded = []
    conflicts = []

    for duplicate_group in grouped.values():
        valid_group = [record for record in duplicate_group if not record.errors]

        if not valid_group:
            excluded.extend((record, "invalid label") for record in duplicate_group)
            continue

        canonical = min(valid_group, key=lambda record: record.image_path.name)
        included.append(canonical)

        label_contents = {
            record.label_path.read_text(encoding="utf-8", errors="replace").strip()
            for record in valid_group
        }

        if len(label_contents) > 1:
            conflicts.append([str(record.image_path) for record in valid_group])

        for record in duplicate_group:
            if record != canonical:
                reason = "invalid label" if record.errors else "duplicate image"
                excluded.append((record, reason))

    return included, excluded, conflicts


def build_clean_splits(records, test_ratio, seed):
    train_records = [record for record in records if record.split == "train"]
    val_records = [record for record in records if record.split == "val"]
    clean_train, excluded, conflicts = deduplicate_train(train_records)

    train_hashes = {record.image_hash for record in clean_train}
    train_roboflow_sources = {
        record.source_key
        for record in clean_train
        if record.source_key.startswith("roboflow:")
    }
    clean_val_candidates = []

    for record in val_records:
        if record.errors:
            excluded.append((record, "invalid label"))
        elif record.image_hash in train_hashes:
            excluded.append((record, "duplicate of train image"))
        elif (
            record.source_key.startswith("roboflow:")
            and record.source_key in train_roboflow_sources
        ):
            excluded.append((record, "augmented source also exists in train"))
        else:
            clean_val_candidates.append(record)

    val_groups = defaultdict(list)

    for record in clean_val_candidates:
        val_groups[record.source_key].append(record)

    clean_val = []
    clean_test = []

    for source_key, group in sorted(val_groups.items()):
        score_bytes = hashlib.sha256(f"{seed}:{source_key}".encode()).digest()[:8]
        score = int.from_bytes(score_bytes, "big") / (2**64 - 1)
        target = clean_test if score < test_ratio else clean_val
        target.extend(group)

    return clean_train, clean_val, clean_test, excluded, conflicts


def relative_manifest_path(dataset_dir, record):
    relative = record.image_path.relative_to(dataset_dir)
    return f"./{relative.as_posix()}"


def write_manifest(path, dataset_dir, records):
    lines = [
        relative_manifest_path(dataset_dir, record)
        for record in sorted(records, key=lambda item: str(item.image_path))
    ]
    path.write_text("\n".join(lines) + "\n", encoding="utf-8")


def class_counts(records):
    counts = Counter()

    for record in records:
        counts.update(record.classes)

    return {str(class_id): count for class_id, count in sorted(counts.items())}


def main():
    parser = argparse.ArgumentParser(
        description="Audit the CareBot YOLO dataset and build clean split manifests."
    )
    parser.add_argument(
        "--dataset",
        type=Path,
        default=Path(__file__).resolve().parents[1] / "fall_dataset",
    )
    parser.add_argument("--class-count", type=int, default=3)
    parser.add_argument("--test-ratio", type=float, default=0.2)
    parser.add_argument("--seed", default="carebot-v1")
    parser.add_argument("--write-manifests", action="store_true")
    args = parser.parse_args()

    if not 0 < args.test_ratio < 1:
        parser.error("--test-ratio must be between 0 and 1")

    dataset_dir = args.dataset.resolve()
    records = scan_dataset(dataset_dir, args.class_count)
    train, val, test, excluded, conflicts = build_clean_splits(
        records,
        args.test_ratio,
        args.seed,
    )
    report = {
        "source_counts": dict(Counter(record.split for record in records)),
        "clean_counts": {
            "train": len(train),
            "val": len(val),
            "test": len(test),
        },
        "class_presence_counts": {
            "train": class_counts(train),
            "val": class_counts(val),
            "test": class_counts(test),
        },
        "excluded": [
            {
                "image": str(record.image_path.relative_to(dataset_dir)),
                "reason": reason,
                "label_errors": list(record.errors),
            }
            for record, reason in sorted(
                excluded,
                key=lambda item: str(item[0].image_path),
            )
        ],
        "duplicate_label_conflicts": [
            [
                str(Path(image_path).relative_to(dataset_dir))
                for image_path in conflict
            ]
            for conflict in conflicts
        ],
    }

    if args.write_manifests:
        write_manifest(dataset_dir / "train.txt", dataset_dir, train)
        write_manifest(dataset_dir / "val.txt", dataset_dir, val)
        write_manifest(dataset_dir / "test.txt", dataset_dir, test)
        (dataset_dir / "audit_report.json").write_text(
            json.dumps(report, ensure_ascii=False, indent=2) + "\n",
            encoding="utf-8",
        )

    print(json.dumps(report, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
