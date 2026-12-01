import tempfile
import unittest
from pathlib import Path

from scripts.audit_dataset import build_clean_splits, scan_dataset


class DatasetAuditTests(unittest.TestCase):
    def test_synthetic_splits_are_valid_and_do_not_overlap(self):
        with tempfile.TemporaryDirectory() as tmp:
            dataset_dir = Path(tmp)
            for split in ("train", "val"):
                (dataset_dir / "images" / split).mkdir(parents=True)
                (dataset_dir / "labels" / split).mkdir(parents=True)

            # Create distinct valid train & val samples plus one train duplicate
            for idx in range(4):
                img = dataset_dir / "images" / "train" / f"train_{idx}.jpg"
                lbl = dataset_dir / "labels" / "train" / f"train_{idx}.txt"
                img.write_bytes(f"train-image-{idx}".encode("utf-8"))
                lbl.write_text(f"{idx % 3} 0.5 0.5 0.4 0.4\n", encoding="utf-8")

            dup_img = dataset_dir / "images" / "train" / "train_dup.jpg"
            dup_lbl = dataset_dir / "labels" / "train" / "train_dup.txt"
            dup_img.write_bytes(b"train-image-0")
            dup_lbl.write_text("0 0.5 0.5 0.4 0.4\n", encoding="utf-8")

            for idx in range(10):
                img = dataset_dir / "images" / "val" / f"val_{idx}.jpg"
                lbl = dataset_dir / "labels" / "val" / f"val_{idx}.txt"
                img.write_bytes(f"val-image-{idx}".encode("utf-8"))
                lbl.write_text(f"{idx % 3} 0.5 0.5 0.3 0.6\n", encoding="utf-8")

            records = scan_dataset(dataset_dir, class_count=3)
            train, val, test, excluded, _conflicts = build_clean_splits(
                records,
                test_ratio=0.2,
                seed="carebot-v1",
            )

            self.assertTrue(train)
            self.assertTrue(val)
            self.assertTrue(test)
            self.assertEqual(len(excluded), 1)
            self.assertFalse(any(record.errors for record in train + val + test))

            train_hashes = {record.image_hash for record in train}
            val_hashes = {record.image_hash for record in val}
            test_hashes = {record.image_hash for record in test}
            self.assertTrue(train_hashes.isdisjoint(val_hashes))
            self.assertTrue(train_hashes.isdisjoint(test_hashes))
            self.assertTrue(val_hashes.isdisjoint(test_hashes))

    def test_generated_splits_are_valid_when_raw_dataset_present(self):
        dataset_dir = Path(__file__).resolve().parents[1] / "fall_dataset"
        if not (dataset_dir / "images").is_dir():
            self.skipTest("精簡版未納入原始訓練圖片集 fall_dataset/images")

        records = scan_dataset(dataset_dir, class_count=3)
        train, val, test, _excluded, _conflicts = build_clean_splits(
            records,
            test_ratio=0.2,
            seed="carebot-v1",
        )

        self.assertTrue(train)
        self.assertTrue(val)
        self.assertTrue(test)
        self.assertFalse(any(record.errors for record in train + val + test))

        train_hashes = {record.image_hash for record in train}
        val_hashes = {record.image_hash for record in val}
        test_hashes = {record.image_hash for record in test}
        self.assertTrue(train_hashes.isdisjoint(val_hashes))
        self.assertTrue(train_hashes.isdisjoint(test_hashes))
        self.assertTrue(val_hashes.isdisjoint(test_hashes))


if __name__ == "__main__":
    unittest.main()
