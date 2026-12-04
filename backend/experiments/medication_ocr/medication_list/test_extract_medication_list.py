import unittest

from backend.experiments.medication_ocr.medication_list.extract_medication_list import FIELDS, extract_image
from backend.experiments.medication_ocr.medication_list.score_medication_list import score
from backend.experiments.medication_ocr.medication_bag.test_extract_fields import line

LABELS = {"name": "藥名", "strength": "規格", "dosage": "每次劑量",
          "frequency": "服用頻率", "quantity": "總量"}


def table(*records, order=FIELDS, title="用藥清單"):
    return [line(title, 10, 0), *[line(LABELS[field], 10 + 200 * index, 45)
                                  for index, field in enumerate(order)], *records]


def extract(records):
    return extract_image({"image": "fixture.png", "lines": records}, 0.9)


class MedicationListTest(unittest.TestCase):
    def test_reordered_columns_keep_distinct_medication_rows(self):
        order = ("quantity", "frequency", "name", "strength", "dosage")
        records = table(line("1盒", 10, 95), line("每天兩次", 210, 95),
                        line("虛構霧錠", 410, 95), line("10 mg", 610, 95), line("1錠", 810, 95),
                        line("20粒", 10, 155), line("每日一次", 210, 155),
                        line("虛構雨膠囊", 410, 155), line("20 mg", 610, 155), line("2粒", 810, 155),
                        order=order)
        result = extract(records)
        self.assertEqual(result["lines"], records)
        one, two = result["medications"]
        self.assertEqual((one["dosage"]["value"], one["quantity"]["value"]), ("1錠", "1盒"))
        self.assertEqual((two["dosage"]["value"], two["frequency"]["value"]), ("2粒", "每日一次"))

    def test_wrapped_name_preserves_both_boxes_and_shared_threshold(self):
        records = table(line("虛構長效", 10, 82), line("膜衣錠", 10, 117),
                        line("20 mg", 210, 100), line("1錠", 410, 100),
                        line("每日一次", 610, 100))
        row, = extract(records)["medications"]
        self.assertEqual(row["name"]["value"], "虛構長效膜衣錠")
        self.assertEqual(row["name"]["candidates"][0]["source_line_indices"], [1, 6, 7])
        records[7]["confidence"] = 0.89
        row, = extract(records)["medications"]
        self.assertEqual(row["name"]["status"], "low_confidence")
        self.assertIsNone(row["dosage"]["value"])

    def test_explicit_merged_cells_can_be_split_but_unlabeled_boxes_cannot(self):
        for text, expected in (("規格：12 mg　劑量：2錠", ("12 mg", "2錠")),
                               ("12 mg　2錠", (None, None))):
            records = table(line("虛構晴錠", 10, 100),
                            line(text, 210, 100, width=350), line("每天兩次", 610, 100))
            row, = extract(records)["medications"]
            self.assertEqual((row["strength"]["value"], row["dosage"]["value"]), expected)
            if expected[0]:
                self.assertEqual(row["strength"]["candidates"][0]["source_line_indices"][-1],
                                 row["dosage"]["candidates"][0]["source_line_indices"][-1])

    def test_missing_or_vertically_merged_name_does_not_inherit_dosage(self):
        name = line("虛構長錠", 10, 95)
        for point in name["polygon"][2:]:
            point[1] += 54
        records = table(name, line("1錠", 410, 95), line("每日一次", 610, 95),
                        line("2錠", 410, 150), line("每日兩次", 610, 150))
        self.assertEqual(extract(records)["medications"], [])

    def test_between_rows_name_is_not_matched_by_guessing(self):
        records = table(line("虛構甲", 10, 114), line("1錠", 410, 95), line("每日一次", 610, 95),
                        line("2錠", 410, 133), line("每日兩次", 610, 133))
        self.assertEqual(extract(records)["medications"], [])

    def test_blank_document_and_prescription_do_not_output_rows(self):
        for records in (table(line("＿＿", 10, 95), line("□每天兩次", 610, 95)),
                        table(line("虛構錠", 10, 95), title="處方箋")):
            self.assertEqual(extract(records)["medications"], [])

    def test_scorer_penalizes_cross_assigned_dose(self):
        records = table(line("虛構甲", 10, 95), line("2錠", 410, 95),
                        line("虛構乙", 10, 155), line("1錠", 410, 155))
        actual = {"images": [extract(records)], "confidence_threshold": 0.9}
        expected = {"fixture.png": [dict(name=name, strength=None, dosage=dose, frequency=None, quantity=None)
                                    for name, dose in (("虛構甲", "1錠"), ("虛構乙", "2錠"))]}
        result = score(expected, actual)
        self.assertEqual(result["multi_medication_pairing_accuracy"], 0.0)
        self.assertEqual(result["wrong_fill_rate"], 0.5)


if __name__ == "__main__":
    unittest.main()
