import math
import os
import sys
import tempfile
import unittest
from unittest.mock import patch

import cv2
import numpy as np

PROJECT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
BACKEND_DIR = os.path.join(PROJECT_DIR, "backend")
if PROJECT_DIR not in sys.path:
    sys.path.insert(0, PROJECT_DIR)
if BACKEND_DIR not in sys.path:
    sys.path.insert(0, BACKEND_DIR)

import carebot_detect as cd  # noqa: E402
from fall_kinematics import (  # noqa: E402
    FallKinematicsConfig,
    KinematicsFallDetector,
    STATE_CONFIRMED_FALL,
    STATE_NORMAL,
    STATE_SUSPECTED_FALL,
)


def make_pose_landmarks(
    *,
    shoulder_xy=(0.50, 0.30),
    hip_xy=(0.50, 0.52),
    head_xy=None,
    torso_len=0.22,
    tilt_deg=None,
    shoulder_vis=0.95,
    hip_vis=0.95,
    head_vis=0.95,
    shoulder_half_width=0.075,
):
    """
    Build a 33-point MediaPipe-compatible landmark list for deterministic physics tests.
    If tilt_deg is provided, shoulder_xy is computed relative to hip_xy (or head_xy
    relative to shoulder_xy when hips are hidden) using the given angle off vertical.
    """
    landmarks = [{"x": 0.5, "y": 0.5, "visibility": 0.0} for _ in range(33)]

    hx, hy = hip_xy
    if tilt_deg is not None:
        rad = math.radians(tilt_deg)
        sx = hx + torso_len * math.sin(rad)
        sy = hy - torso_len * math.cos(rad)
    else:
        sx, sy = shoulder_xy

    if head_xy is None:
        if tilt_deg is not None:
            rad = math.radians(tilt_deg)
            head_x = sx + 0.35 * torso_len * math.sin(rad)
            head_y = sy - 0.35 * torso_len * math.cos(rad)
        else:
            head_x = sx
            head_y = sy - 0.35 * torso_len
    else:
        head_x, head_y = head_xy

    # Head: nose (0), ears (7, 8)
    landmarks[0] = {"x": head_x, "y": head_y, "visibility": head_vis}
    landmarks[7] = {"x": head_x - 0.02, "y": head_y, "visibility": head_vis}
    landmarks[8] = {"x": head_x + 0.02, "y": head_y, "visibility": head_vis}

    # Shoulders (11, 12)
    landmarks[11] = {"x": sx - shoulder_half_width, "y": sy, "visibility": shoulder_vis}
    landmarks[12] = {"x": sx + shoulder_half_width, "y": sy, "visibility": shoulder_vis}

    # Hips (23, 24)
    landmarks[23] = {"x": hx - shoulder_half_width * 0.85, "y": hy, "visibility": hip_vis}
    landmarks[24] = {"x": hx + shoulder_half_width * 0.85, "y": hy, "visibility": hip_vis}

    return {"pose_detected": True, "pose_complete": hip_vis >= 0.5, "pose_landmarks": landmarks}


def make_textured_frame(shift_x=0, shift_y=0, width=160, height=120):
    """Create a deterministic high-texture BGR frame shifted by (shift_x, shift_y) pixels."""
    rng = np.random.default_rng(42)
    base = rng.integers(30, 225, size=(height, width, 3), dtype=np.uint8)
    cv2.rectangle(base, (20, 20), (140, 100), (240, 200, 180), 3)
    cv2.circle(base, (80, 60), 25, (60, 180, 240), -1)
    mat = np.float32([[1, 0, shift_x], [0, 1, shift_y]])
    return cv2.warpAffine(base, mat, (width, height), borderMode=cv2.BORDER_REFLECT)


class FallKinematicsConfigTests(unittest.TestCase):
    def test_default_initial_parameters_match_specification(self):
        cfg = FallKinematicsConfig()
        self.assertAlmostEqual(cfg.fall_velocity_threshold, 0.8)
        self.assertAlmostEqual(cfg.fall_accel_threshold, 2.0)
        self.assertAlmostEqual(cfg.height_drop_ratio_threshold, 0.30)
        self.assertAlmostEqual(cfg.body_tilt_angle_threshold, 60.0)
        self.assertAlmostEqual(cfg.fall_observation_window, 0.5)
        self.assertAlmostEqual(cfg.post_fall_still_seconds, 2.0)
        self.assertAlmostEqual(cfg.keypoint_confidence_threshold, 0.5)

    def test_from_env_overrides_all_tunable_thresholds(self):
        env_overrides = {
            "CAREBOT_FALL_VELOCITY_THRESHOLD": "1.1",
            "CAREBOT_FALL_ACCEL_THRESHOLD": "2.6",
            "CAREBOT_FALL_HEIGHT_DROP_RATIO": "0.35",
            "CAREBOT_FALL_TILT_ANGLE_DEG": "55",
            "CAREBOT_FALL_OBSERVATION_WINDOW": "0.6",
            "CAREBOT_FALL_POST_STILL_SECONDS": "2.5",
            "CAREBOT_FALL_KEYPOINT_CONFIDENCE": "0.6",
        }
        with patch.dict(os.environ, env_overrides, clear=False):
            cfg = FallKinematicsConfig.from_env()
        self.assertAlmostEqual(cfg.fall_velocity_threshold, 1.1)
        self.assertAlmostEqual(cfg.fall_accel_threshold, 2.6)
        self.assertAlmostEqual(cfg.height_drop_ratio_threshold, 0.35)
        self.assertAlmostEqual(cfg.body_tilt_angle_threshold, 55.0)
        self.assertAlmostEqual(cfg.fall_observation_window, 0.6)
        self.assertAlmostEqual(cfg.post_fall_still_seconds, 2.5)
        self.assertAlmostEqual(cfg.keypoint_confidence_threshold, 0.6)


class FallKinematicsTruePositiveTests(unittest.TestCase):
    def test_full_body_sudden_fall_confirms_and_recovers(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        fps = 20
        dt = 1.0 / fps
        t = 0.0
        torso = 0.20

        # 1. Standing upright for 1.0s
        for _ in range(20):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48), torso_len=torso, tilt_deg=4.0),
                timestamp_s=t,
            )
            self.assertEqual(res["state"], STATE_NORMAL)
            t += dt

        # 2. Sudden fall over 0.5s: hip drops 0.26 (torso center drops ~0.34 -> 60% body height), tilt 4 -> 80 deg
        saw_suspected = False
        for step in range(1, 11):
            frac = step / 10.0
            hip_y = 0.48 + 0.26 * (frac ** 1.4)
            tilt = 4.0 + 76.0 * frac
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, hip_y), torso_len=torso, tilt_deg=tilt),
                timestamp_s=t,
            )
            if res["suspected"]:
                saw_suspected = True
            t += dt

        self.assertTrue(saw_suspected, "Expected SUSPECTED_FALL during sudden downward acceleration")

        # 3. Lying still on floor for 2.2s -> should confirm around 2.0s stillness
        confirmed_at = None
        for _ in range(48):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.74), torso_len=torso, tilt_deg=80.0),
                timestamp_s=t,
            )
            if res["confirmed"] and confirmed_at is None:
                confirmed_at = t
            t += dt

        self.assertIsNotNone(confirmed_at, f"Expected CONFIRMED_FALL, last state={res}")
        self.assertEqual(res["state"], STATE_CONFIRMED_FALL)
        self.assertGreaterEqual(res["height_drop_ratio"], 0.30)
        self.assertGreaterEqual(res["tilt_angle_deg"], 60.0)
        self.assertGreaterEqual(res["still_seconds"], 2.0)

        # 4. Person stands back up for 0.8s -> clears confirmed fall back to NORMAL
        for _ in range(20):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48), torso_len=torso, tilt_deg=5.0),
                timestamp_s=t,
            )
            t += dt
        self.assertEqual(res["state"], STATE_NORMAL)

    def test_partial_body_fall_with_occluded_hips_confirms_using_historical_torso(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        # 1. Brief full torso visibility (0.6s) to learn reliable torso length
        for _ in range(12):
            res = detector.update(
                make_pose_landmarks(shoulder_xy=(0.50, 0.28), hip_xy=(0.50, 0.48), torso_len=torso),
                timestamp_s=t,
            )
            t += dt
        self.assertTrue(res["torso_length_reliable"])
        self.assertAlmostEqual(res["torso_length"], torso, places=2)

        # 2. Person walks behind sofa/table -> hips occluded (vis=0.05), only head + shoulders visible
        for _ in range(10):
            res = detector.update(
                make_pose_landmarks(
                    shoulder_xy=(0.50, 0.28),
                    hip_xy=(0.50, 0.48),
                    torso_len=torso,
                    hip_vis=0.05,
                ),
                timestamp_s=t,
            )
            self.assertEqual(res["state"], STATE_NORMAL)
            self.assertTrue(res["partial_body"])
            t += dt

        # 3. Partial upper body collapses downward by 0.24 (1.2 torso lengths -> 43% drop) in 0.5s
        for step in range(1, 11):
            frac = step / 10.0
            sh_y = 0.28 + 0.24 * (frac ** 1.3)
            res = detector.update(
                make_pose_landmarks(
                    shoulder_xy=(0.50, sh_y),
                    hip_xy=(0.50, sh_y + torso),
                    torso_len=torso,
                    hip_vis=0.05,
                ),
                timestamp_s=t,
            )
            t += dt

        self.assertEqual(res["state"], STATE_SUSPECTED_FALL)

        # 4. Remains low & still for 2.3s (still only head + shoulders visible)
        for _ in range(48):
            res = detector.update(
                make_pose_landmarks(
                    shoulder_xy=(0.50, 0.52),
                    hip_xy=(0.50, 0.72),
                    torso_len=torso,
                    hip_vis=0.05,
                ),
                timestamp_s=t,
            )
            t += dt

        self.assertEqual(res["state"], STATE_CONFIRMED_FALL)
        self.assertTrue(res["partial_body"])
        self.assertIn("height_drop", res["evidence"])
        self.assertIn("post_fall_stillness", res["evidence"])

    def test_upper_body_only_from_start_estimates_torso_and_detects_fall(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        # Hips NEVER visible from frame 1
        for _ in range(15):
            res = detector.update(
                make_pose_landmarks(
                    shoulder_xy=(0.50, 0.26),
                    hip_xy=(0.50, 0.46),
                    torso_len=torso,
                    hip_vis=0.0,
                ),
                timestamp_s=t,
            )
            self.assertEqual(res["state"], STATE_NORMAL)
            t += dt

        self.assertIsNotNone(res["torso_length"])

        for step in range(1, 11):
            sh_y = 0.26 + 0.25 * (step / 10.0)
            res = detector.update(
                make_pose_landmarks(
                    shoulder_xy=(0.50, sh_y),
                    hip_xy=(0.50, sh_y + torso),
                    torso_len=torso,
                    hip_vis=0.0,
                ),
                timestamp_s=t,
            )
            t += dt

        for _ in range(50):
            res = detector.update(
                make_pose_landmarks(
                    shoulder_xy=(0.50, 0.51),
                    hip_xy=(0.50, 0.71),
                    torso_len=torso,
                    hip_vis=0.0,
                ),
                timestamp_s=t,
            )
            t += dt

        self.assertEqual(res["state"], STATE_CONFIRMED_FALL)

    def test_variable_fps_timestamps_and_mid_fall_occlusion(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        torso = 0.20

        # Irregular timestamps (mix of 5 FPS, 15 FPS, 30 FPS)
        standing_ts = [0.0, 0.20, 0.233, 0.30, 0.50, 0.55, 0.75, 0.90]
        for ts in standing_ts:
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48), torso_len=torso, tilt_deg=3.0),
                timestamp_s=ts,
            )
            self.assertEqual(res["state"], STATE_NORMAL)

        # Start falling (1.0s -> 1.18s)
        res = detector.update(
            make_pose_landmarks(hip_xy=(0.50, 0.54), torso_len=torso, tilt_deg=25.0),
            timestamp_s=1.05,
        )
        res = detector.update(
            make_pose_landmarks(hip_xy=(0.50, 0.62), torso_len=torso, tilt_deg=48.0),
            timestamp_s=1.18,
        )
        self.assertEqual(res["state"], STATE_SUSPECTED_FALL)

        # Complete occlusion for 0.45s during fall
        for ts in [1.28, 1.40, 1.55]:
            res = detector.update(None, timestamp_s=ts)
            self.assertTrue(res["occluded"])
            self.assertEqual(res["state"], STATE_SUSPECTED_FALL)

        # Reappears on floor at t=1.65s, stays still across variable frame intervals up to 4.1s
        ts = 1.65
        for step_dt in [0.15, 0.20, 0.08, 0.22, 0.15, 0.25, 0.18, 0.20, 0.25, 0.25, 0.25, 0.25, 0.20]:
            ts += step_dt
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.74), torso_len=torso, tilt_deg=76.0),
                timestamp_s=ts,
            )

        self.assertEqual(res["state"], STATE_CONFIRMED_FALL)

    def test_chair_fall_with_moderate_drop_and_strong_tilt_confirms(self):
        """Even if height drop is < 30% (e.g. falling from a chair), tilt >= 60 + stillness >= 2s confirms."""
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        # Seated upright baseline
        for _ in range(16):
            detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.60), torso_len=torso, tilt_deg=6.0),
                timestamp_s=t,
            )
            t += dt

        # Falls sideways off chair: hip drops 0.08, torso center drops ~0.13 (23% < 30%), tilt -> 80 deg
        for step in range(1, 9):
            frac = step / 8.0
            detector.update(
                make_pose_landmarks(
                    hip_xy=(0.50, 0.60 + 0.08 * frac),
                    torso_len=torso,
                    tilt_deg=6.0 + 74.0 * frac,
                ),
                timestamp_s=t,
            )
            t += dt

        # Lies still for 2.3s
        for _ in range(48):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.68), torso_len=torso, tilt_deg=80.0),
                timestamp_s=t,
            )
            t += dt

        self.assertEqual(res["state"], STATE_CONFIRMED_FALL)
        self.assertLess(res["height_drop_ratio"], 0.30)
        self.assertIn("body_tilt", res["evidence"])
        self.assertIn("post_fall_stillness", res["evidence"])


class FallKinematicsFalsePositiveRejectionTests(unittest.TestCase):
    def test_normal_sitting_down_does_not_trigger_fall(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        # Standing for 1s
        for _ in range(20):
            detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48), torso_len=torso, tilt_deg=4.0),
                timestamp_s=t,
            )
            t += dt

        # Controlled sit down over 1.3s: drops 0.12 (0.6 torso -> 21.4%), upright torso (10 deg)
        for step in range(1, 27):
            frac = step / 26.0
            res = detector.update(
                make_pose_landmarks(
                    hip_xy=(0.50, 0.48 + 0.12 * frac),
                    torso_len=torso,
                    tilt_deg=4.0 + 6.0 * frac,
                ),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        # Sitting quietly for 4.0s
        for _ in range(80):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.60), torso_len=torso, tilt_deg=10.0),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        self.assertEqual(res["state"], STATE_NORMAL)

    def test_brisk_sitting_down_does_not_confirm_fall(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        for _ in range(20):
            detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48), torso_len=torso, tilt_deg=5.0),
                timestamp_s=t,
            )
            t += dt

        # Brisk sit down in 0.6s (triggers brief suspected velocity ~1.0 torso/s, drop ~22%, upright 14 deg)
        for step in range(1, 13):
            frac = step / 12.0
            res = detector.update(
                make_pose_landmarks(
                    hip_xy=(0.50, 0.48 + 0.125 * frac),
                    torso_len=torso,
                    tilt_deg=5.0 + 9.0 * frac,
                ),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        # Remains seated upright for 4.0s
        for _ in range(80):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.605), torso_len=torso, tilt_deg=14.0),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"], f"Brisk sitting falsely confirmed: {res}")
            t += dt

    def test_normal_squatting_and_standing_up_does_not_confirm_fall(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        # Standing
        for _ in range(20):
            detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.46), torso_len=torso, tilt_deg=5.0),
                timestamp_s=t,
            )
            t += dt

        # Squatting down over 0.9s (drops 0.19 -> 34%, upright 22 deg)
        for step in range(1, 19):
            frac = step / 18.0
            res = detector.update(
                make_pose_landmarks(
                    hip_xy=(0.50, 0.46 + 0.19 * frac),
                    torso_len=torso,
                    tilt_deg=5.0 + 17.0 * frac,
                ),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        # Hold squat for 1.2s
        for _ in range(24):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.65), torso_len=torso, tilt_deg=22.0),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        # Stand back up over 0.8s
        for step in range(1, 17):
            frac = step / 16.0
            res = detector.update(
                make_pose_landmarks(
                    hip_xy=(0.50, 0.65 - 0.19 * frac),
                    torso_len=torso,
                    tilt_deg=22.0 - 17.0 * frac,
                ),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        self.assertEqual(res["state"], STATE_NORMAL)

    def test_bending_over_to_pick_up_object_does_not_confirm_fall(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        # Standing upright
        for _ in range(20):
            detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.50), torso_len=torso, tilt_deg=3.0),
                timestamp_s=t,
            )
            t += dt

        # Rapid bend over (hip stays at 0.50-0.52, torso tilts to 72 deg!)
        for step in range(1, 11):
            frac = step / 10.0
            res = detector.update(
                make_pose_landmarks(
                    hip_xy=(0.50, 0.50 + 0.02 * frac),
                    torso_len=torso,
                    tilt_deg=3.0 + 69.0 * frac,
                ),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        # Stay bent over for 2.5s (e.g. tying shoes / picking up items)
        for _ in range(50):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.52), torso_len=torso, tilt_deg=72.0),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"], f"Bending over falsely confirmed: {res}")
            t += dt

        # Stand back up
        for step in range(1, 11):
            frac = step / 10.0
            res = detector.update(
                make_pose_landmarks(
                    hip_xy=(0.50, 0.52 - 0.02 * frac),
                    torso_len=torso,
                    tilt_deg=72.0 - 69.0 * frac,
                ),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        self.assertEqual(res["state"], STATE_NORMAL)

    def test_camera_shake_with_global_frame_motion_is_suppressed(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        # Stable frames first
        stable_frame = make_textured_frame(0, 0)
        for _ in range(12):
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48), torso_len=torso, tilt_deg=3.0),
                timestamp_s=t,
                frame=stable_frame,
            )
            self.assertEqual(res["state"], STATE_NORMAL)
            t += dt

        # Sudden camera jolt downward by 14 px (shifts both background and landmarks!)
        saw_shake = False
        shifts = [(0, 14), (10, -12), (-10, 14), (8, -14), (0, 0), (0, 0)]
        for dx, dy in shifts:
            frame = make_textured_frame(dx, dy)
            norm_dy = dy / 120.0
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48 + norm_dy), torso_len=torso, tilt_deg=3.0),
                timestamp_s=t,
                frame=frame,
            )
            if res["camera_shake"]:
                saw_shake = True
            self.assertFalse(res["confirmed"])
            t += dt

        self.assertTrue(saw_shake, "Expected global frame shift to be detected as camera shake")
        self.assertEqual(res["state"], STATE_NORMAL)

    def test_camera_shake_oscillatory_landmarks_without_frames_is_suppressed(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        for _ in range(12):
            detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48), torso_len=torso, tilt_deg=3.0),
                timestamp_s=t,
            )
            t += dt

        # Rapid oscillatory camera bump without raw frames
        offsets = [0.06, -0.05, 0.07, -0.06, 0.05, -0.04, 0.0, 0.0, 0.0, 0.0]
        for dy in offsets:
            res = detector.update(
                make_pose_landmarks(hip_xy=(0.50, 0.48 + dy), torso_len=torso, tilt_deg=3.0),
                timestamp_s=t,
            )
            self.assertFalse(res["confirmed"])
            t += dt

        self.assertEqual(res["state"], STATE_NORMAL)

    def test_anchor_switch_while_standing_does_not_spike_velocity(self):
        detector = KinematicsFallDetector(FallKinematicsConfig())
        dt = 0.05
        t = 0.0
        torso = 0.20

        # Standing with full torso
        for _ in range(12):
            detector.update(
                make_pose_landmarks(shoulder_xy=(0.50, 0.28), hip_xy=(0.50, 0.48), torso_len=torso),
                timestamp_s=t,
            )
            t += dt

        # Hips disappear -> switch to shoulders; then shoulders disappear -> head only; then back to full
        sequence = [
            {"hip_vis": 0.1, "shoulder_vis": 0.95, "head_vis": 0.95},
            {"hip_vis": 0.1, "shoulder_vis": 0.1, "head_vis": 0.95},
            {"hip_vis": 0.95, "shoulder_vis": 0.95, "head_vis": 0.95},
        ]
        for vis_cfg in sequence:
            for _ in range(5):
                res = detector.update(
                    make_pose_landmarks(
                        shoulder_xy=(0.50, 0.28),
                        hip_xy=(0.50, 0.48),
                        torso_len=torso,
                        **vis_cfg,
                    ),
                    timestamp_s=t,
                )
                self.assertEqual(res["state"], STATE_NORMAL)
                self.assertLess(abs(res["velocity_torso_per_s"]), 0.3)
                t += dt

    def test_low_confidence_keypoints_below_threshold_are_ignored(self):
        detector = KinematicsFallDetector(FallKinematicsConfig(keypoint_confidence_threshold=0.5))
        res = detector.update(
            make_pose_landmarks(
                shoulder_xy=(0.50, 0.80),
                hip_xy=(0.50, 0.95),
                shoulder_vis=0.35,
                hip_vis=0.40,
                head_vis=0.45,
            ),
            timestamp_s=1.0,
        )
        self.assertTrue(res["occluded"])
        self.assertEqual(res["state"], STATE_NORMAL)


class FallDecisionAndBackendIntegrationTests(unittest.TestCase):
    def test_evaluate_fall_decision_preserves_posture_and_fuses_kinematics(self):
        # 1. Existing static posture path alone still triggers fall
        static_res = cd.evaluate_fall_decision(
            condition={"final_condition": True, "candidate": True, "fall_like": True, "reason": "YOLO + MediaPipe"},
            fall_frame_count=6,
            required_fall_frames=6,
            kinematics_result={"confirmed": False, "suspected": False, "evidence": []},
        )
        self.assertTrue(static_res["fall_detected"])
        self.assertEqual(static_res["source"], "posture")
        self.assertEqual(static_res["note"], "YOLO + MediaPipe 判斷疑似跌倒")

        # 2. Kinematics confirmation triggers fall even when static posture is incomplete
        kin_res = cd.evaluate_fall_decision(
            condition={"final_condition": False, "candidate": False, "fall_like": False, "reason": "Pose incomplete"},
            fall_frame_count=0,
            required_fall_frames=6,
            kinematics_result={"confirmed": True, "suspected": False, "evidence": ["velocity", "height_drop", "post_fall_stillness"]},
        )
        self.assertTrue(kin_res["fall_detected"])
        self.assertEqual(kin_res["source"], "kinematics")

    def test_backend_detect_frame_and_reset_integrate_kinematics_cleanly(self):
        import app as backend_app

        temp_dir = tempfile.TemporaryDirectory()
        self.addCleanup(temp_dir.cleanup)

        orig_db = backend_app.DB_PATH
        orig_img_dir = backend_app.IMAGE_DIR
        orig_kin = backend_app._detector_kinematics
        backend_app.DB_PATH = os.path.join(temp_dir.name, "carebot_test.db")
        backend_app.IMAGE_DIR = os.path.join(temp_dir.name, "images")
        backend_app._detector_kinematics = KinematicsFallDetector(FallKinematicsConfig())
        backend_app.init_db()

        def restore_globals():
            backend_app.DB_PATH = orig_db
            backend_app.IMAGE_DIR = orig_img_dir
            backend_app._detector_kinematics = orig_kin
            backend_app._detector_fall_window.clear()
            backend_app._detector_last_fall_alert_at = 0.0

        self.addCleanup(restore_globals)

        # Prepare a dummy JPEG frame
        frame = np.zeros((120, 160, 3), dtype=np.uint8)
        ok, encoded = cv2.imencode(".jpg", frame)
        self.assertTrue(ok)
        jpg_bytes = encoded.tobytes()

        # Sequence: standing (10 frames) -> partial-body collapse (10 frames) -> still (46 frames)
        torso = 0.20
        pose_stream = []
        for i in range(10):
            pose_stream.append((
                i * 50,
                make_pose_landmarks(shoulder_xy=(0.50, 0.28), hip_xy=(0.50, 0.48), torso_len=torso),
            ))
        for step in range(1, 11):
            frac = step / 10.0
            sh_y = 0.28 + 0.24 * frac
            pose_stream.append((
                (9 + step) * 50,
                make_pose_landmarks(shoulder_xy=(0.50, sh_y), hip_xy=(0.50, sh_y + torso), torso_len=torso, hip_vis=0.05),
            ))
        for j in range(46):
            pose_stream.append((
                (20 + j) * 50,
                make_pose_landmarks(shoulder_xy=(0.50, 0.52), hip_xy=(0.50, 0.72), torso_len=torso, hip_vis=0.05),
            ))

        stream_iter = iter(pose_stream)

        class DummyCD:
            FALL_EVENT_TYPE = "疑似跌倒"
            INACTIVITY_EVENT_TYPE = "長時間未活動"
            FALL_RATIO_THRESHOLD = 1.5
            evaluate_fall_decision = staticmethod(cd.evaluate_fall_decision)

            @staticmethod
            def get_yolo_detections(_frame):
                return [], None

            @staticmethod
            def get_mediapipe_result(_frame):
                return current_pose["mp"]

            @staticmethod
            def get_final_condition(_best_yolo, _mp):
                return {
                    "candidate": False,
                    "fall_like": False,
                    "final_condition": False,
                    "reason": "Pose incomplete",
                }

            @staticmethod
            def draw_yolo_detections(_frame, _detections):
                return None

        class DummyTracker:
            def update(self, _detections, _now):
                return []

            def alert_candidates(self, _tracks, _now):
                return []

        current_pose = {"mp": None}
        client = backend_app.app.test_client()

        with patch.object(backend_app, "_ensure_detector_ready", return_value=(DummyCD(), DummyTracker())):
            statuses = []
            created_events = []
            for ts_ms, mp_payload in stream_iter:
                current_pose["mp"] = mp_payload
                resp = client.post(
                    f"/api/detect/frame?timestamp_ms={ts_ms}&area=客廳",
                    data=jpg_bytes,
                    content_type="application/octet-stream",
                )
                self.assertEqual(resp.status_code, 200)
                body = resp.get_json()
                # Existing contract keys remain intact
                for key in ("success", "detections", "mediapipe", "condition", "status", "status_label", "kinematics"):
                    self.assertIn(key, body)
                statuses.append(body["status"])
                if body.get("event_created"):
                    created_events.append(body["event_created"])

            self.assertIn("warning", statuses)
            self.assertEqual(statuses[-1], "fall")
            self.assertEqual(len(created_events), 1)
            self.assertEqual(created_events[0]["type"], "疑似跌倒")

            # Verify /api/detect/reset clears kinematics state back to NORMAL
            reset_resp = client.post("/api/detect/reset")
            self.assertEqual(reset_resp.status_code, 200)
            self.assertEqual(backend_app._detector_kinematics.state, STATE_NORMAL)


if __name__ == "__main__":
    unittest.main()

