from dataclasses import replace
from unittest import TestCase

from backend.experiments.medication_ocr.medication_bag.capture_quality.quality import Limits, Observation
from backend.experiments.medication_ocr.medication_bag.row_recovery.gate import judge_recovered
from backend.experiments.medication_ocr.medication_bag.row_recovery.recover import parts,recover
from backend.experiments.medication_ocr.medication_bag.synthetic_realistic.test_candidate import image


def form(title="用藥藥袋",dose="1 錠",wide=False):
    rows=[
        [(45,"藥名：試樣甲藥！藥品規格：5 mg"),(510,"藥名：試樣甲藥！藥品規格：10 mg")],
        [(45,f"單次劑量：{dose}！頻率：每日兩次"),(510,"單次劑量：2 錠！頻率：每日兩次")],
    ]
    result=image(title,rows)
    # The test fixture's boxes are deliberately contained in each card.
    for line in result["lines"][1:]:
        x=line["polygon"][0][0]
        line["polygon"][1][0]=line["polygon"][2][0]=x+300
    if wide:
        result["lines"][3]["polygon"][1][0]=result["lines"][3]["polygon"][2][0]=535
    return result


def observation():
    return Observation({"width":980,"height":675,"laplacian_variance":150,"readable_ratio":.1,
                        "edge_text":0,"paper_at_edges":True},"unknown","unknown",[],[],[],[],False)


class RecoveryTest(TestCase):
    def test_split_requires_explicit_boundary_and_leaves_uncertain_name(self):
        self.assertEqual(parts("藥名：試樣甲藥1藥品規格：5 mg"),[])
        self.assertEqual(parts("單次劑量：1 錠1頻率：每日兩次")[0],("dosage","1 錠"))
        self.assertEqual(parts("單次劑量：1 錠！單次劑量：2 錠"),[])
        a=form()
        kind,rows,traces,_=recover(a)
        self.assertEqual(kind,"medication_bag")
        self.assertEqual([r["strength"] for r in rows],["5 mg","10 mg"])
        self.assertEqual(traces[0]["name"],traces[0]["strength"])

    def test_invalid_unit_crossing_and_disagreement_block_review(self):
        for a in (form(dose="1 m%"),form(wide=True)):
            decision=judge_recovered(observation(),a,a,Limits())[0]
            self.assertEqual(decision["decision"],"unreliable")
            self.assertEqual(decision["rows"],[])
        # Retain the review requirement even when both views support the rows.
        a=form()
        decision=judge_recovered(observation(),a,a,Limits())[0]
        self.assertEqual(decision["decision"],"review")
        self.assertTrue(decision["human_confirmation_required"])

    def test_clear_parse_failure_does_not_request_retake(self):
        a=image("未確認文件")
        o=observation()
        self.assertEqual(judge_recovered(o,a,a,Limits())[0]["decision"],"unreliable")
        self.assertEqual(judge_recovered(replace(o,metrics={**o.metrics,"height":200}),a,a,Limits())[0]["decision"],"retake")

    def test_secondary_nonbag_does_not_become_medication_bag(self):
        for title in ("藥單","處方箋","門診收據"):
            with self.subTest(title=title):
                other=form(title)
                self.assertNotEqual(recover(other)[0],"medication_bag")
