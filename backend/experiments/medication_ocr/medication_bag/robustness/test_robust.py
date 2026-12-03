from unittest import TestCase

from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.test_candidate import image
from backend.experiments.medication_ocr.medication_bag.robustness.assess import decide
from backend.experiments.medication_ocr.medication_bag.robustness.candidate import evaluate


class RobustRules(TestCase):
    def test_aliases_and_source_tracing_do_not_force_weak_strength(self):
        a = image("用藥藥袋")
        a["lines"][1]["text"] = "藥名"
        a["lines"][2]["text"] = "藥品規格"
        a["lines"][9]["confidence"] = .89
        evidence=[]
        kind, rows = evaluate(a,evidence=evidence)
        self.assertEqual(kind,"medication_bag")
        self.assertNotIn("strength",rows[0])
        self.assertEqual(rows[1]["strength"],"10 mg")
        for row, sources in zip(rows,evidence):
            self.assertEqual(set(row),set(sources))
            self.assertTrue(all(a["lines"][i]["confidence"]>=.90 for ids in sources.values() for i in ids))

    def test_nonbag_title_blocks_fallback_across_views(self):
        enhanced={"upscale":image("用藥藥袋")}
        for label in ("用藥清單","處方箋","門診收據"):
            with self.subTest(label=label):
                original=image(label)
                self.assertNotEqual(decide(original,original,enhanced,"upscale")[0][0],"medication_bag")
