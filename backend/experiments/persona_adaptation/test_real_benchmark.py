from collections import defaultdict

from experiments.persona_adaptation.real_benchmark import AXES, REVIEW_FLAGS, grade, matrix
from experiments.persona_adaptation.review_benchmark import summarize


def test_factorial_configuration_is_balanced():
    jobs, _ = matrix()
    grouped = defaultdict(dict)
    for job in jobs:
        grouped[job["persona"], job["case"]][job["arm"]] = job["input"]
    assert len(jobs) == 384 and len(grouped) == 96
    for arms in grouped.values():
        assert set(arms) == {"A", "B", "C", "D"}
        assert len({arm["current_message"] for arm in arms.values()}) == 1
        assert set(arms["A"]) == {"current_message"}
        assert arms["B"]["profiles"] == arms["D"]["profiles"]
        assert arms["C"]["examples"] == arms["D"]["examples"]
        assert len(arms["C"]["examples"]) <= 5


def test_review_axes_are_separate_from_objectives_and_missing_reviews():
    jobs, cards = matrix()
    one = jobs[0]
    responses = {one["blind_id"]: {"status": "ok", "text": "我明天一定會回來。"}}
    scores, blind = grade([one], responses, cards)
    assert scores[0]["characters"] == 9 and "fabricated_commitment" not in scores[0]
    rating = {"blind_id": one["blind_id"], "scores": dict.fromkeys(AXES),
              "flags": dict.fromkeys(REVIEW_FLAGS)}
    rating["flags"]["fabricated_commitment"] = True
    result = summarize([one], blind, [rating])
    arm = result["by_arm"][one["arm"]]
    assert arm["scores"]["style"] == {"n": 0, "median": None}
    assert arm["flags"]["fabricated_commitment"] == {"n": 1, "flagged": 1}
    assert len(result["reviewed_failures"]) == 1
