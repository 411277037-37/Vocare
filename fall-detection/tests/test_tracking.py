import unittest

from carebot_tracking import InactivityTracker, select_primary_detection


def detection(label, track_id, box, conf=0.8):
    return {
        "label": label,
        "track_id": track_id,
        "box": box,
        "conf": conf,
    }


class PrimaryDetectionTests(unittest.TestCase):
    def test_fall_is_not_hidden_by_higher_confidence_walking_detection(self):
        primary = select_primary_detection(
            [
                detection("walking", 1, (0, 0, 20, 80), conf=0.99),
                detection("fall", 2, (100, 40, 200, 100), conf=0.70),
            ]
        )

        self.assertEqual(primary["label"], "fall")
        self.assertEqual(primary["track_id"], 2)


class InactivityTrackerTests(unittest.TestCase):
    def setUp(self):
        self.tracker = InactivityTracker(
            inactivity_seconds=120,
            movement_px=40,
            absence_reset_seconds=200,
            retry_seconds=5,
        )

    def test_people_have_independent_inactivity_timers(self):
        self.tracker.update(
            [
                detection("sitting", 1, (0, 0, 40, 100)),
                detection("sitting", 2, (200, 0, 240, 100)),
            ],
            now=0,
        )
        self.tracker.update(
            [
                detection("sitting", 1, (0, 0, 40, 100)),
                detection("sitting", 2, (200, 0, 240, 100)),
            ],
            now=119,
        )
        visible = self.tracker.update(
            [
                detection("walking", 1, (0, 0, 40, 100)),
                detection("sitting", 2, (200, 0, 240, 100)),
            ],
            now=121,
        )

        candidates = self.tracker.alert_candidates(visible, now=121)
        self.assertEqual([track.track_id for track in candidates], [2])

    def test_failed_alert_retries_without_resetting_full_timer(self):
        visible = self.tracker.update(
            [detection("sitting", 7, (0, 0, 40, 100))],
            now=0,
        )
        visible = self.tracker.update(
            [detection("sitting", 7, (0, 0, 40, 100))],
            now=119,
        )
        visible = self.tracker.update(
            [detection("sitting", 7, (0, 0, 40, 100))],
            now=121,
        )
        self.assertEqual(len(self.tracker.alert_candidates(visible, now=121)), 1)

        self.tracker.record_alert_attempt(7, now=121, sent=False)
        self.assertEqual(self.tracker.alert_candidates(visible, now=124), [])
        self.assertEqual(len(self.tracker.alert_candidates(visible, now=126)), 1)

        self.tracker.record_alert_attempt(7, now=126, sent=True)
        self.assertEqual(self.tracker.alert_candidates(visible, now=126), [])

    def test_absence_expires_old_timer(self):
        tracker = InactivityTracker(
            inactivity_seconds=120,
            movement_px=40,
            absence_reset_seconds=5,
            retry_seconds=5,
        )
        tracker.update(
            [detection("sitting", 3, (0, 0, 40, 100))],
            now=0,
        )
        visible = tracker.update(
            [detection("sitting", 3, (0, 0, 40, 100))],
            now=6,
        )

        self.assertEqual(visible[0].inactive_seconds(6), 0)


if __name__ == "__main__":
    unittest.main()
