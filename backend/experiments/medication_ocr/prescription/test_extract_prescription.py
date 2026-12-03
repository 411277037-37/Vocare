import unittest

from backend.experiments.medication_ocr.medication_bag.test_extract_fields import line
from backend.experiments.medication_ocr.prescription.extract_prescription import FIELDS, extract_image
from backend.experiments.medication_ocr.prescription.score_prescription import score

LABELS = dict(name="藥名", strength="規格", dosage="每次劑量", frequency="服用頻率",
              route="途徑", duration="處方天數", quantity="總量")


def header(title="處方箋", order=FIELDS, confidence=.99):
    return [line(title, 10, 0, confidence=confidence),
            *[line(LABELS[field], 12 + 200*i, 46) for i, field in enumerate(order)]]


def run(records):
    return extract_image({"image": "fixture.png", "lines": records})


class PrescriptionTests(unittest.TestCase):
    def test_conflicting_types_and_missing_title_never_extract(self):
        extra = [line("虛構甲", 12, 100), line("1錠", 412, 100)]
        for title in ("收據", "藥袋", "用藥清單", "門診紀錄"):
            result = run(header(title) + extra)
            self.assertNotEqual(result["document_type"], "prescription")
            self.assertEqual(result["medications"], [])
        result = run(header() + [line("收據", 250, 0, confidence=.84)] + extra)
        self.assertEqual(result["document_type"], "unknown")
        self.assertEqual(result["medications"], [])

    def test_moderate_title_needs_route_and_duration_corroboration(self):
        self.assertEqual(run(header(confidence=.86))["document_type"], "prescription")
        order = ("name", "dosage", "frequency", "strength")
        self.assertEqual(run(header(order=order, confidence=.86))["document_type"], "unknown")
        self.assertEqual(run(header(confidence=.84))["document_type"], "unknown")

    def test_weak_title_requires_strong_table_and_valid_row(self):
        head = header(title="杏安診所門診處方箋", confidence=.81)
        body = [line(value, 12 + 200 * i, 100) for i, value in
                enumerate(("合成甲", "5 mg", "1錠", "每日一次", "口服", "7天", "7錠"))]
        self.assertEqual(run(head + body[:-3])["document_type"], "unknown")
        self.assertEqual(run(head + body)["document_type"], "prescription")
        self.assertEqual(run(head + [line("收據", 500, 0)] + body)["document_type"], "unknown")

    def test_seven_fields_reordered_and_paired(self):
        order = ("route", "dosage", "name", "duration", "quantity", "frequency", "strength")
        records = header(order=order)
        for y, entries in ((100, ("PO", "1錠", "合成甲", "5天", "10錠", "每日兩次", "15 mg")),
                           (165, ("外用", "2滴", "合成乙", "3日", "1瓶", "每八小時一次", "5 mg/mL"))):
            records.extend(line(value, 12+200*i, y) for i, value in enumerate(entries))
        result = run(records)
        self.assertEqual(result["lines"], records)
        one, two = result["medications"]
        self.assertEqual([one[f]["value"] for f in FIELDS],
                         ["合成甲", "15 mg", "1錠", "每日兩次", "PO", "5天", "10錠"])
        self.assertEqual((two["name"]["value"], two["frequency"]["value"]), ("合成乙", "每八小時一次"))

    def test_unqualified_numbers_and_low_confidence_stay_empty(self):
        result = run(header() + [line("虛構甲", 12, 100), line("15 mg", 212, 100),
                     line("1", 412, 100), line("每日兩次", 612, 100, confidence=.89),
                     line("內服", 812, 100), line("3", 1012, 100), line("28", 1212, 100)])
        record, = result["medications"]
        for key in ("dosage", "frequency", "duration", "quantity"):
            self.assertIsNone(record[key]["value"])
        self.assertEqual(record["frequency"]["status"], "low_confidence")
        self.assertEqual(record["frequency"]["candidates"][0]["source_line_indices"], [4, 11])

    def test_wrapped_name_and_merged_cell_provenance(self):
        records = header() + [
            line("虛構緩釋", 12, 84), line("膜衣錠", 12, 116),
            line("規格：9 mg　每次劑量：2錠", 212, 100, width=350),
            line("每天兩次", 612, 100), line("5天", 1012, 100),
        ]
        row, = run(records)["medications"]
        self.assertEqual(row["name"]["value"], "虛構緩釋膜衣錠")
        self.assertEqual(row["strength"]["value"], "9 mg")
        self.assertEqual(row["dosage"]["value"], "2錠")
        self.assertIn(10, row["dosage"]["candidates"][0]["source_line_indices"])
        records[10]["text"] = "9 mg 2錠"
        row, = run(records)["medications"]
        self.assertIsNone(row["strength"]["value"])
        self.assertIsNone(row["dosage"]["value"])

    def test_missing_name_cannot_inherit_prior_medication(self):
        rows = run(header() + [line("合成甲", 12, 100), line("1錠", 412, 100),
                               line("2錠", 412, 165), line("每天兩次", 612, 165)])["medications"]
        self.assertEqual(len(rows), 1)
        self.assertEqual(rows[0]["dosage"]["value"], "1錠")

    def test_institution_layout_keeps_duplicate_names_and_split_units(self):
        labels = ("學名", "商品名", "次量", "單位", "用法", "天數", "總量")
        records = [line("新河醫院 連續處方箋", 12, 0)]
        records.extend(line(label, 12+200*i, 46) for i, label in enumerate(labels))
        for y, amount, frequency in ((100, "2", "QD"), (165, "1", "HS")):
            for i, value in enumerate(("虛構成分", "合成甲", amount, "TAB", frequency, "6", "12 TAB")):
                records.append(line(value, 12+200*i, y))
        result = run(records)
        self.assertEqual(result["document_type"], "prescription")
        self.assertEqual([(r["name"]["value"], r["dosage"]["value"], r["frequency"]["value"])
                          for r in result["medications"]],
                         [("合成甲", "2 TAB", "QD"), ("合成甲", "1 TAB", "HS")])
        self.assertEqual(len(result["medications"][0]["dosage"]["candidates"][0]["source_line_indices"]), 4)
        expected = [{"name":"合成甲", "strength":None, "dosage":amount, "frequency":freq,
                     "route":None, "duration":"6", "quantity":"12 TAB"}
                    for amount, freq in (("2 TAB", "QD"), ("1 TAB", "HS"))]
        scored = score({"fixture.png": {"document_type":"prescription","medications":expected}},
                       {"images":[result],"confidence_threshold":.90})
        self.assertEqual(scored["multi_medication_pairing_accuracy"], 1.0)

    def test_long_title_regimen_needs_page_evidence_and_does_not_correct_od(self):
        title = line("全民健康保險門診交付詢劑處方線", 12, 0)
        records = [title, line("藥品名稱及規格", 12, 95), line("用量及用法", 230, 95),
                   line("總數量", 448, 95), line("合成甲 5 mg", 12, 155),
                   line("0.50 OD *6", 230, 155), line("3", 448, 155)]
        self.assertEqual(run(records)["document_type"], "unknown")
        records.append(line("給藥日份：6天", 448, 48))
        result = run(records)
        row, = result["medications"]
        self.assertEqual(row["duration"]["value"], "6")
        self.assertEqual(row["dosage"]["value"], "0.50")
        self.assertEqual(row["quantity"]["value"], "3")
        self.assertIsNone(row["frequency"]["value"])
        self.assertEqual(row["frequency"]["candidates"][0]["text"], "OD")
        records.append(line("門診費用明細", 300, 0))
        self.assertEqual(run(records)["medications"], [])

    def test_tall_or_concatenated_days_are_unusable(self):
        records = header()
        tall = line("282828", 1012, 100)
        for point in tall["polygon"][2:]:
            point[1] += 74
        records.extend([line("合成甲", 12, 100), line("1錠", 412, 100), tall,
                        line("合成乙", 12, 165), line("2錠", 412, 165)])
        self.assertTrue(all(r["duration"]["value"] is None for r in run(records)["medications"]))

    def test_score_penalizes_cross_medication_assignment(self):
        result = run(header() + [line("合成甲", 12, 100), line("2錠", 412, 100),
                                 line("合成乙", 12, 165), line("1錠", 412, 165)])
        truth = [{**dict.fromkeys(FIELDS), "name": name, "dosage": dose}
                 for name, dose in [("合成甲", "1錠"), ("合成乙", "2錠")]]
        scored = score({"fixture.png": {"document_type": "prescription", "medications": truth}},
                       {"images": [result], "confidence_threshold": .90})
        self.assertEqual(scored["wrong_fill_rate"], .50)
        self.assertEqual(scored["multi_medication_pairing_accuracy"], 0)


if __name__ == "__main__":
    unittest.main()
