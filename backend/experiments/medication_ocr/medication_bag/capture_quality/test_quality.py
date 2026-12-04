from dataclasses import replace
from unittest import TestCase

from backend.experiments.medication_ocr.medication_bag.capture_quality.quality import Limits, Observation, judge
from backend.experiments.medication_ocr.medication_bag.capture_quality.benchmark import safe_for_review


class QualityTest(TestCase):
    def setUp(self):
        self.rows=[{"name":"試樣青岫","dosage":"1 錠"},{"name":"試樣青岫","dosage":"2 錠"}]
        self.sources=[{"name":[0,1],"dosage":[2,3]},{"name":[4,5],"dosage":[6,7]}]
        self.obs=Observation({"width":900,"height":600,"laplacian_variance":100,"edge_text":0,
            "paper_at_edges":False,"readable_ratio":1},"medication_bag","medication_bag",
            self.rows,self.rows,self.sources,self.sources,False)

    def test_review_only(self):
        a=judge(self.obs,Limits())
        self.assertEqual(a["decision"],"review")
        self.assertTrue(a["human_confirmation_required"])
        self.assertFalse(a["creates_reminder"])

    def test_retake_and_manual(self):
        for mutation in ({"height":100},{"laplacian_variance":0},{"edge_text":1},{"readable_ratio":.3}):
            a=judge(replace(self.obs,metrics=self.obs.metrics|mutation),Limits())
            self.assertEqual(a["decision"],"retake")
            self.assertTrue(a["manual_entry_available"])
            self.assertEqual(a["rows"],[])

    def test_disagree_crossrow_and_other_document(self):
        altered=[*self.rows[:1],{"name":"試樣青岫","dosage":"9 錠"}]
        for change in ({"secondary_rows":altered},{"cross_document":True},
                       {"evidence":[self.sources[0],self.sources[0]]},
                       {"rows":[self.rows[0]]},{"evidence":[{"name":[1]},self.sources[1]]}):
            a=judge(replace(self.obs,**change),Limits())
            self.assertEqual(a["decision"],"unreliable")
            self.assertFalse(a["creates_reminder"])

    def test_agreement_does_not_prove_transcription(self):
        a=judge(self.obs,Limits())
        truth=[{"name":"試樣青峽","dosage":"1 錠"},self.rows[1]]
        self.assertEqual(a["decision"],"review")
        self.assertFalse(safe_for_review(a["rows"],truth))
