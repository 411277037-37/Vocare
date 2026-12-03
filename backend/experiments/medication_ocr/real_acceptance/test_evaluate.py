import importlib.util
from pathlib import Path
import tempfile
import unittest

spec = importlib.util.spec_from_file_location("real_ocr_evaluator", Path(__file__).with_name("evaluate.py"))
e = importlib.util.module_from_spec(spec)
spec.loader.exec_module(e)


class AcceptanceTest(unittest.TestCase):
    def test_visible_blank_wrong_row_and_extra_row(self):
        def truth(name):
            return {key: {"status": "visible" if key == "name" else "absent",
                          "value": name if key == "name" else None} for key in e.FIELDS}
        sample = {"id": "test", "file_type": "medication_list", "human_decision": "reject", "pickup": None,
                  "rows": [{"id": "r1", "fields": truth("A")}, {"id": "r2", "fields": truth("B")}]}
        run = {"document_type": "medication_list", "medications": [
            {"row_id": 1, "fields": {"name": {"candidate_value": "B"}}},
            {"row_id": 2, "fields": {"dosage": {"candidate_value": "1"}}}]}
        result = e.score([sample], {"test": run}, {"test": {"1": "r1", "2": None}})
        name = result["fields"]["medication_list/name"]
        self.assertEqual((name["coverage"], name["wrong_fill_rate"], name["cross_row_rate"]), (.5, 1., 1.))
        self.assertEqual(result["documents"]["medication_list"]["human_reject_rate"], 1.)
        self.assertEqual(result["fields"]["medication_list/dosage"]["wrong_fill_rate"], 1.)
        with self.assertRaises(ValueError):
            e.score([sample], {"test": run}, {"test": {"1": "r1", "2": "r1"}})

    def test_requires_grant_and_rejects_duplicate_and_image_edits(self):
        with tempfile.TemporaryDirectory() as folder:
            root = Path(folder)
            image = root / "sample.png"
            image.write_bytes(b"format fixture")
            m = e.template("non_target")
            row = m["samples"][0]
            row.update(id="test", image=image.name, sha256=e.sha(image), prior_use=False,
                       institution_group="i1", layout_group="l1", document_group="p1",
                       conditions=["clear"], truth_reviewed=True, human_decision="reject", reject_reason="non_target")
            manifest = root / "manifest.json"
            e.write(manifest, m)
            with self.assertRaisesRegex(ValueError, "授權"):
                e.validate(manifest, [])
            manifest.unlink()
            row.update(authorization_ref="local-fixture", group_clearance=True, deidentified=True)
            e.write(manifest, m)
            self.assertEqual(len(e.validate(manifest, [])), 1)
            with self.assertRaisesRegex(ValueError, "雜湊"):
                e.validate(manifest, [e.sha(image)])
            image.write_bytes(b"changed")
            with self.assertRaisesRegex(ValueError, "雜湊"):
                e.validate(manifest, [])
