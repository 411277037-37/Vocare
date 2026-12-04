import unittest

from backend.experiments.medication_ocr.medication_bag.extract_fields import extract_image, valid_value


def line(text, x, y, width=110, confidence=0.99):
    return {"text": text, "confidence": confidence,
            "polygon": [[x, y], [x + width, y], [x + width, y + 30], [x, y + 30]]}


def extract(*lines):
    return extract_image({"image": "fake.png", "lines": list(lines)}, 0.90)


class ExtractionTest(unittest.TestCase):
    def test_block_assignment_is_geometry_sorted_and_preserves_source(self):
        name = line("藥名：虛構甲", 10, 3)
        dose = line("每次劑量：半錠（0.5 錠）", 10, 50)
        second = line("藥名：虛構乙", 10, 100)
        result = extract(second, dose, name)
        self.assertEqual(result["lines"], [second, dose, name])
        first, second = result["medications"]
        self.assertEqual(first["name"]["value"], "虛構甲")
        self.assertEqual(first["dosage"]["candidates"][0]["source_line_indices"], [1])
        self.assertEqual(first["dosage"]["value"], "半錠（0.5 錠）")
        self.assertEqual(second["dosage"]["status"], "missing")

    def test_split_label_uses_minimum_confidence_and_abstains(self):
        result = extract(line("藥名", 10, 0), line("虛構甲", 150, 0, confidence=0.8))
        name = result["medications"][0]["name"]
        self.assertIsNone(name["value"])
        self.assertEqual(name["status"], "low_confidence")
        self.assertEqual(name["candidates"], [
            {"text": "虛構甲", "source_line_indices": [0, 1], "confidence": 0.8}
        ])

    def test_table_keeps_missing_cells_in_correct_row(self):
        result = extract(
            line("藥名", 10, 0), line("劑量", 200, 0), line("頻率", 400, 0),
            line("虛構甲", 10, 60), line("每日一次", 400, 60),
            line("虛構乙", 10, 120), line("2.5 mL", 200, 120), line("飯後", 400, 120),
        )
        first, second = result["medications"]
        self.assertEqual(first["dosage"]["status"], "missing")
        self.assertEqual(second["dosage"]["value"], "2.5 mL")
        self.assertEqual(second["frequency"]["status"], "unconfirmed")

    def test_joined_table_box_is_not_guessed(self):
        result = extract(
            line("藥名", 10, 0), line("劑量", 200, 0), line("頻率", 400, 0),
            line("虛構甲 1錠 每日一次", 10, 60, width=500),
        )
        self.assertEqual(result["medications"], [])
        self.assertEqual(result["unassigned_line_indices"], [3])
        self.assertIn("unconfirmed_table_row", result["warnings"])

    def test_unlabeled_continuation_is_not_attributed_to_previous_drug(self):
        result = extract(line("藥名：虛構甲", 10, 0),
                         line("虛構乙", 10, 60), line("劑量：2錠", 10, 120))
        first, second = result["medications"]
        self.assertEqual(first["dosage"]["status"], "missing")
        self.assertEqual(second["name"]["status"], "missing")
        self.assertEqual(result["unassigned_line_indices"], [1])

    def test_conflicting_labels_require_review(self):
        result = extract(line("藥名：虛構甲", 10, 0), line("頻率：每日一次", 10, 50),
                         line("服用頻率：每日兩次", 10, 100))
        field = result["medications"][0]["frequency"]
        self.assertEqual(field["status"], "ambiguous")
        self.assertIsNone(field["value"])
        self.assertEqual(len(field["candidates"]), 2)
        self.assertTrue(result["requires_review"])

    def test_uncertain_dosage_and_frequency_fail_closed(self):
        for value in ("2", "0錠", "1/0錠", "半錠（2錠）", "1?錠", "1－2錠"):
            with self.subTest(value=value):
                self.assertFalse(valid_value("dosage", value))
        for value in ("飯後", "睡前", "需要時", "三次", "依醫囑"):
            with self.subTest(value=value):
                self.assertFalse(valid_value("frequency", value))

    def test_labeled_use_keeps_strength_and_total_out_of_dosage(self):
        result = extract(line("藥名", 10, 5, width=45),
                         line("星禾噴劑 2.5mcg/puff", 105, 5, width=250),
                         line("總量：3盒", 420, 5),
                         line("用法", 10, 60, width=45),
                         line("【吸入】每晚睡前使用，每次2噴，共14天", 105, 60, width=400))
        medication, = result["medications"]
        self.assertEqual([medication[key]["value"] for key in ("name", "dosage", "frequency")],
                         ["星禾噴劑", "2噴", "每晚睡前"])
        self.assertEqual(medication["dosage"]["candidates"][0]["source_line_indices"], [3, 4])

    def test_sequential_sections_do_not_share_instructions(self):
        result = extract(line("藥名：星甲", 5, 0),
                         line("用法：每天兩次，每次1粒", 5, 55),
                         line("藥名：星乙", 5, 110),
                         line("用法：每次3滴", 5, 160))
        one, two = result["medications"]
        self.assertEqual([one["dosage"]["value"], one["frequency"]["value"]], ["1粒", "每天兩次"])
        self.assertEqual([two["dosage"]["value"], two["frequency"]["value"]], ["3滴", None])

    def test_shared_instructions_do_not_identify_one_of_two_names(self):
        result = extract(line("藥名", 5, 0, width=40), line("合成甲", 105, 0),
                         line("合成乙", 105, 50),
                         line("用法：每次1粒", 5, 100))
        self.assertEqual(result["medications"], [])

    def test_blank_form_and_non_medication_are_not_medication_rows(self):
        for document in (
            [line("藥名：＿＿", 10, 0), line("用法：□每天兩次，每次＿＿粒", 10, 60)],
            [line("藥名：合成霜", 10, 0), line("用法：每天一次，每次1粒", 10, 60),
             line("非藥物品項", 10, 120)],
            [line("處方箋", 10, 0), line("藥名：合成甲", 10, 60),
             line("用法：每天一次，每次1粒", 10, 120)],
        ):
            self.assertEqual(extract(*document)["medications"], [])

    def test_instruction_uncertainty_never_outputs_a_partial_range(self):
        for instruction in ("每次1-2粒", "每次1粒 或 2粒", "每次適量", "□每天兩次"):
            result = extract(line("藥名：合成甲", 10, 0), line(f"用法：{instruction}", 10, 60))
            medication, = result["medications"]
            self.assertIsNone(medication["dosage"]["value"])
            self.assertIsNone(medication["frequency"]["value"])

    def test_low_confidence_instructions_keep_evidence_and_abstain(self):
        result = extract(line("藥名：合成甲", 10, 0),
                         line("用法", 10, 60, width=50),
                         line("每天兩次，每次1粒", 180, 60, width=235, confidence=0.89))
        medication, = result["medications"]
        for field in ("dosage", "frequency"):
            self.assertEqual(medication[field]["status"], "low_confidence")
            self.assertIsNone(medication[field]["value"])
            self.assertEqual(medication[field]["candidates"][0]["source_line_indices"], [1, 2])

    def test_coordinate_deskew_preserves_original_ocr_boxes(self):
        records = [line("藥名", 10, 0, width=48), line("雲霞錠", 150, 0),
                   line("用法", 10, 60, width=48), line("每天兩次，每次1粒", 150, 60)]
        import math
        sine, cosine = math.sin(0.16), math.cos(0.16)
        for record in records:
            record["polygon"] = [[x*cosine-y*sine, x*sine+y*cosine] for x,y in record["polygon"]]
        result = extract(*records)
        self.assertEqual(result["lines"], records)
        self.assertEqual(result["medications"][0]["dosage"]["value"], "1粒")

    def test_missing_colon_and_joined_use_clauses(self):
        result = extract(line("藥名：合成甲", 15, 0),
                         line("使用方法每天兩次每次2噴；總量1盒", 15, 60, width=420))
        row, = result["medications"]
        self.assertEqual(row["frequency"]["value"], "每天兩次")
        self.assertEqual(row["dosage"]["value"], "2噴")
        self.assertEqual(row["dosage"]["candidates"][0]["source_line_indices"], [1])

    def test_split_amount_retains_all_sources_and_weakest_score(self):
        for confidence in (0.88, 0.98):
            result = extract(line("藥名：合成甲", 15, 0),
                             line("用法", 15, 60, width=40),
                             line("每天兩次，每次", 95, 60, width=210),
                             line("2噴", 316, 60, width=38, confidence=confidence),
                             line("總量：30噴", 385, 60))
            row, = result["medications"]
            dose = row["dosage"]
            self.assertEqual(dose["value"], "2噴" if confidence >= 0.90 else None)
            self.assertEqual(dose["candidates"][0]["source_line_indices"], [1, 2, 3])
            self.assertEqual(dose["candidates"][0]["confidence"], confidence)
            self.assertEqual(row["frequency"]["value"], "每天兩次")

    def test_split_amount_does_not_cross_a_wide_gap(self):
        result = extract(line("藥名：合成甲", 15, 0),
                         line("用法", 15, 60, width=40),
                         line("每次", 95, 60, width=50), line("2噴", 235, 60))
        self.assertIsNone(result["medications"][0]["dosage"]["value"])

    def test_split_printed_options_do_not_become_instructions(self):
        result = extract(line("藥名：合成甲", 15, 0),
                         line("用法", 15, 60, width=40), line("□", 90, 60, width=20),
                         line("每天兩次，每次2噴", 115, 60, width=160))
        self.assertIsNone(result["medications"][0]["dosage"]["value"])
        self.assertIsNone(result["medications"][0]["frequency"]["value"])

    def test_duplicate_value_does_not_cancel_but_conflict_keeps_blank(self):
        for second, expected in (("2 噴", "2噴"), ("3噴", None)):
            result = extract(line("藥名：合成甲", 15, 0), line("用法：每次2噴", 15, 60),
                             line(f"每次劑量：{second}", 15, 120, confidence=0.88))
            dosage = result["medications"][0]["dosage"]
            self.assertEqual(dosage["value"], expected)
            self.assertEqual(len(dosage["candidates"]), 2)

    def test_empty_ocr_has_no_medications(self):
        result = extract()
        self.assertEqual(result["medications"], [])
        self.assertIn("no_confirmable_medication_layout", result["warnings"])


if __name__ == "__main__":
    unittest.main()
