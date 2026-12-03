import types
import unittest

from human_perception import build_human_perception_payload, classify_horizontal_zone


def _fake_landmarks(visible_count=33, cx=0.5, cy=0.5):
    landmarks = []
    for idx in range(33):
        vis = 0.9 if idx < visible_count else 0.05
        landmarks.append(types.SimpleNamespace(x=cx, y=cy, visibility=vis))
    return types.SimpleNamespace(landmark=landmarks)


class HumanPerceptionTests(unittest.TestCase):
    def test_classify_horizontal_zone_boundaries(self):
        self.assertEqual(classify_horizontal_zone(0.0), "left")
        self.assertEqual(classify_horizontal_zone(0.30), "left")
        self.assertEqual(classify_horizontal_zone(0.50), "center")
        self.assertEqual(classify_horizontal_zone(0.66), "center")
        self.assertEqual(classify_horizontal_zone(0.80), "right")
        self.assertEqual(classify_horizontal_zone(1.0), "right")

    def test_no_person_state(self):
        payload = build_human_perception_payload(
            frame_width=640,
            frame_height=480,
            detections=[],
            best_yolo=None,
            mp_result={"pose_detected": False, "pose_complete": False, "ratio": None, "pose_landmarks": None},
            condition={"candidate": False, "fall_like": False, "final_condition": False, "reason": "No pose"},
        )
        self.assertFalse(payload["detected"])
        self.assertEqual(payload["status"], "no_person")
        self.assertEqual(payload["person_count"], 0)
        self.assertIsNone(payload["primary_target"])

    def test_multiple_persons_and_zones(self):
        det_left = {"label": "walking", "conf": 0.91, "box": (40, 80, 160, 420)}
        det_right = {"label": "sitting", "conf": 0.84, "box": (460, 120, 600, 440)}
        payload = build_human_perception_payload(
            frame_width=640,
            frame_height=480,
            detections=[det_left, det_right],
            best_yolo=det_left,
            mp_result={
                "pose_detected": True,
                "pose_complete": True,
                "ratio": 0.45,
                "pose_landmarks": _fake_landmarks(33, cx=0.16, cy=0.52),
            },
            condition={"candidate": False, "fall_like": False, "final_condition": False, "reason": "Not fall condition"},
        )
        self.assertTrue(payload["detected"])
        self.assertEqual(payload["status"], "multiple_persons")
        self.assertEqual(payload["person_count"], 2)
        self.assertEqual(payload["primary_target"]["zone"], "left")
        self.assertEqual(payload["primary_target"]["relative_direction"], "左側")
        self.assertEqual(payload["persons"][1]["zone"], "right")
        self.assertEqual(payload["persons"][1]["relative_direction"], "右側")

    def test_partial_occlusion_fallback_when_yolo_misses(self):
        payload = build_human_perception_payload(
            frame_width=640,
            frame_height=480,
            detections=[],
            best_yolo=None,
            mp_result={
                "pose_detected": True,
                "pose_complete": False,
                "ratio": None,
                "pose_landmarks": _fake_landmarks(14, cx=0.78, cy=0.40),
            },
            condition={"candidate": False, "fall_like": False, "final_condition": False, "reason": "Pose incomplete"},
        )
        self.assertTrue(payload["detected"])
        self.assertEqual(payload["status"], "partial_occlusion")
        self.assertEqual(payload["person_count"], 1)
        self.assertEqual(payload["primary_target"]["zone"], "right")
        self.assertTrue(payload["primary_target"]["partially_occluded"])


if __name__ == "__main__":
    unittest.main()

