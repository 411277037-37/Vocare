from unittest import TestCase
from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.candidate import evaluate


def image(title, rows=None):
    records = []
    for y, entries in enumerate([[(50, title)], *(rows or [
            [(50, "藥品名稱"), (180, "規格"), (300, "每次劑量"), (430, "服用頻率"),
             (570, "給藥途徑"), (680, "天數"), (780, "總量")],
            [(50, "試樣甲藥"), (180, "5 mg"), (300, "1 錠"), (430, "每日一次"),
             (570, "口服"), (680, "5 天"), (780, "5 錠")],
            [(50, "試樣甲藥"), (180, "10 mg"), (300, "2 錠"), (430, "每日兩次"),
             (570, "口服"), (680, "3 天"), (780, "12 錠")],
    ])]):
        for x, text in entries:
            width, top = len(text)*15, 42*y
            records.append({"text":text,"confidence":.99,"polygon":[[x,top],[x+width,top],
                            [x+width,top+22],[x,top+22]]})
    return {"lines":records}


class Regression(TestCase):
    def test_same_name_distinct_strength_and_no_low_confidence_fill(self):
        a = image("藥袋｜調劑標籤")
        a["lines"][-1]["confidence"] = .7
        kind, rows = evaluate(a)
        self.assertEqual(kind, "medication_bag")
        self.assertEqual([row["strength"] for row in rows], ["5 mg","10 mg"])
        self.assertEqual(len(rows[0]), 7)
        self.assertNotIn("quantity", rows[1])

    def test_other_documents_with_same_seven_columns(self):
        for title, expected in (("用藥清單","medication_list"), ("處方箋","prescription"),
                                ("門診收據","receipt_detail"),("費用記錄","unknown")):
            with self.subTest(title=title):
                payload = image(title)
                if expected == "medication_list":
                    payload["lines"] = [r for r in payload["lines"] if r["polygon"][0][0] not in {570,680}]
                self.assertEqual(evaluate(payload), (expected,[]))

    def test_conflicting_no_upgrade(self):
        a = image("藥袋｜調劑標籤")
        a["lines"].append({"text":"處方箋","confidence":.99,"polygon":[[220,0],[280,0],[280,22],[220,22]]})
        self.assertNotEqual(evaluate(a)[0], "medication_bag")

    def test_parallel_same_name_uses_geometry(self):
        lab = [("藥品名稱","試樣雙組"),("規格","5 mg"),("每次劑量","1 錠"),("服用頻率","每日一次"),
               ("給藥途徑","口服"),("天數","5 天"),("總量","5 錠")]
        rows = [[(45,k),(152,v),(463,k),(570,"10 mg" if k=="規格" else v)] for k,v in lab]
        kind, medicines = evaluate(image("藥袋｜調劑標籤", rows))
        self.assertEqual(kind, "medication_bag")
        self.assertEqual([row["strength"] for row in medicines], ["5 mg","10 mg"])

    def test_second_view_does_not_override_nonbag_evidence(self):
        from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.candidate import evaluate_views
        rx = image("用藥清單")
        self.assertNotEqual(evaluate_views(rx,image("藥袋｜調劑標籤"))[0], "medication_bag")
