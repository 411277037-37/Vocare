"""
Continuous keypoint kinematics fall detector for CareBot / VoCare.

Augments existing YOLO + MediaPipe static posture detection with:
- Partial-body tracking (head, shoulders, hips; no full-body requirement)
- Historical reliable torso-length normalization
- Timestamp-based vertical velocity & acceleration with FPS-independent smoothing
- Anchor-switch continuity & short occlusion handling
- Camera shake suppression (optional global frame motion + oscillatory bounce guard)
- Two-stage state machine (NORMAL -> SUSPECTED_FALL -> CONFIRMED_FALL) with
  multi-evidence fusion designed to reject sitting, squatting, bending over,
  and camera jitter.
"""

from __future__ import annotations

from collections import deque
from dataclasses import asdict, dataclass
import math
import os
import statistics
import time
from typing import Any, Dict, List, Optional, Sequence, Tuple

try:
    import cv2
except ImportError:  # pragma: no cover - optional for headless unit tests
    cv2 = None

try:
    import numpy as np
except ImportError:  # pragma: no cover - optional for headless unit tests
    np = None


# MediaPipe Pose landmark indices
HEAD_LANDMARK_INDICES = (0, 7, 8)  # nose, left_ear, right_ear
SHOULDER_LANDMARK_INDICES = (11, 12)  # left_shoulder, right_shoulder
HIP_LANDMARK_INDICES = (23, 24)  # left_hip, right_hip

STATE_NORMAL = "NORMAL"
STATE_SUSPECTED_FALL = "SUSPECTED_FALL"
STATE_CONFIRMED_FALL = "CONFIRMED_FALL"


def _env_float(name: str, default: float) -> float:
    raw = os.getenv(name)
    if raw is None or not raw.strip():
        return default
    try:
        value = float(raw.strip())
        if math.isfinite(value):
            return value
    except ValueError:
        pass
    return default


@dataclass
class FallKinematicsConfig:
    """All thresholds for kinematics-based fall detection are tunable."""

    # Core user-specified initial thresholds
    fall_velocity_threshold: float = 0.8       # torso lengths / s (downward)
    fall_accel_threshold: float = 2.0          # torso lengths / s^2 (downward)
    height_drop_ratio_threshold: float = 0.30  # 30% of estimated standing body height
    body_tilt_angle_threshold: float = 60.0    # degrees off vertical
    fall_observation_window: float = 0.5       # seconds after trigger before confirmation
    post_fall_still_seconds: float = 2.0       # seconds of post-fall stillness
    keypoint_confidence_threshold: float = 0.5 # minimum landmark visibility

    # Normalization & anatomical priors
    body_height_to_torso_ratio: float = 2.8    # standing height ~= 2.8x torso length
    head_to_shoulder_torso_ratio: float = 0.35 # fallback when hips never seen
    shoulder_width_torso_ratio: float = 0.72   # fallback when hips never seen
    min_torso_length: float = 0.06             # normalized image height
    max_torso_length: float = 0.75             # normalized image height
    upright_torso_max_tilt_deg: float = 45.0   # only learn reliable torso scale when upright
    torso_history_size: int = 30

    # Time-series smoothing (FPS-independent exponential time constants)
    pos_smooth_tau_s: float = 0.05
    vel_smooth_tau_s: float = 0.06
    accel_smooth_tau_s: float = 0.08
    min_dt_s: float = 0.005
    max_occlusion_gap_s: float = 2.0
    absence_reset_seconds: float = 8.0

    # State machine & anti-false-positive guards
    baseline_window_s: float = 2.0
    still_velocity_threshold: float = 0.25     # torso lengths / s
    min_downward_velocity_for_accel: float = 0.15
    min_suspected_drop_ratio: float = 0.14
    recovery_drop_ratio: float = 0.12
    recovery_hold_seconds: float = 0.4
    suspected_timeout_s: float = 6.0
    strong_impact_multiplier: float = 1.5
    upright_tilt_guard_deg: float = 35.0
    bending_hip_drop_guard: float = 0.08       # normalized by body height (hips stay stationary when bending)

    # Camera shake suppression
    camera_shake_shift_threshold: float = 0.03       # fraction of frame per frame
    camera_shake_shift_rate_threshold: float = 0.35  # fraction of frame per second
    camera_shake_cooldown_s: float = 0.35
    oscillation_window_s: float = 0.45
    oscillation_velocity_threshold: float = 0.65

    @classmethod
    def from_env(cls) -> "FallKinematicsConfig":
        defaults = cls()
        return cls(
            fall_velocity_threshold=max(
                0.1,
                _env_float("CAREBOT_FALL_VELOCITY_THRESHOLD", defaults.fall_velocity_threshold),
            ),
            fall_accel_threshold=max(
                0.2,
                _env_float("CAREBOT_FALL_ACCEL_THRESHOLD", defaults.fall_accel_threshold),
            ),
            height_drop_ratio_threshold=max(
                0.05,
                min(
                    0.9,
                    _env_float(
                        "CAREBOT_FALL_HEIGHT_DROP_RATIO",
                        defaults.height_drop_ratio_threshold,
                    ),
                ),
            ),
            body_tilt_angle_threshold=max(
                15.0,
                min(
                    89.0,
                    _env_float(
                        "CAREBOT_FALL_TILT_ANGLE_DEG",
                        defaults.body_tilt_angle_threshold,
                    ),
                ),
            ),
            fall_observation_window=max(
                0.1,
                _env_float(
                    "CAREBOT_FALL_OBSERVATION_WINDOW",
                    defaults.fall_observation_window,
                ),
            ),
            post_fall_still_seconds=max(
                0.2,
                _env_float(
                    "CAREBOT_FALL_POST_STILL_SECONDS",
                    defaults.post_fall_still_seconds,
                ),
            ),
            keypoint_confidence_threshold=max(
                0.05,
                min(
                    0.95,
                    _env_float(
                        "CAREBOT_FALL_KEYPOINT_CONFIDENCE",
                        defaults.keypoint_confidence_threshold,
                    ),
                ),
            ),
            body_height_to_torso_ratio=max(
                1.5,
                _env_float(
                    "CAREBOT_FALL_BODY_HEIGHT_RATIO",
                    defaults.body_height_to_torso_ratio,
                ),
            ),
            still_velocity_threshold=max(
                0.05,
                _env_float(
                    "CAREBOT_FALL_STILL_VELOCITY",
                    defaults.still_velocity_threshold,
                ),
            ),
            camera_shake_shift_rate_threshold=max(
                0.05,
                _env_float(
                    "CAREBOT_FALL_SHAKE_RATE",
                    defaults.camera_shake_shift_rate_threshold,
                ),
            ),
        )

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def _extract_landmark_list(pose_landmarks: Any) -> Optional[Sequence[Any]]:
    if pose_landmarks is None:
        return None
    if hasattr(pose_landmarks, "landmark"):
        return pose_landmarks.landmark
    if isinstance(pose_landmarks, (list, tuple)):
        return pose_landmarks
    return None


def _get_landmark_xyv(
    landmarks: Sequence[Any],
    index: int,
) -> Optional[Tuple[float, float, float]]:
    if index < 0 or index >= len(landmarks):
        return None
    lm = landmarks[index]
    if lm is None:
        return None

    if isinstance(lm, dict):
        x = lm.get("x")
        y = lm.get("y")
        vis = lm.get("visibility", lm.get("score", 1.0))
    else:
        x = getattr(lm, "x", None)
        y = getattr(lm, "y", None)
        vis = getattr(lm, "visibility", getattr(lm, "score", 1.0))

    if x is None or y is None or vis is None:
        return None

    xf = float(x)
    yf = float(y)
    vf = float(vis)
    if not (math.isfinite(xf) and math.isfinite(yf) and math.isfinite(vf)):
        return None
    if xf < -0.25 or xf > 1.25 or yf < -0.25 or yf > 1.25:
        return None
    return xf, yf, vf


def _average_visible_points(
    landmarks: Sequence[Any],
    indices: Sequence[int],
    confidence_threshold: float,
) -> Tuple[Optional[Tuple[float, float]], int, float]:
    xs: List[float] = []
    ys: List[float] = []
    confs: List[float] = []
    for idx in indices:
        pt = _get_landmark_xyv(landmarks, idx)
        if pt is None:
            continue
        x, y, vis = pt
        if vis >= confidence_threshold:
            xs.append(x)
            ys.append(y)
            confs.append(vis)

    if not xs:
        return None, 0, 0.0
    count = len(xs)
    return (sum(xs) / count, sum(ys) / count), count, sum(confs) / count


def compute_tilt_angle_deg(
    upper_pt: Tuple[float, float],
    lower_pt: Tuple[float, float],
) -> float:
    """
    Angle in degrees off the vertical axis.
    0 deg = upright (lower_pt directly below upper_pt in image coords, y down),
    90 deg = horizontal, >90 deg = inverted.
    """
    dx = abs(lower_pt[0] - upper_pt[0])
    dy = lower_pt[1] - upper_pt[1]
    if dy >= 0.0:
        return math.degrees(math.atan2(dx, max(dy, 1e-6)))
    return 90.0 + math.degrees(math.atan2(abs(dy), max(dx, 1e-6)))


def extract_partial_pose(
    pose_landmarks: Any,
    confidence_threshold: float = 0.5,
) -> Optional[Dict[str, Any]]:
    """
    Extract partial-body measurements from MediaPipe (or list-of-landmarks) pose.
    Does not require full body visibility — any visible head, shoulder, or hip
    group is sufficient.
    """
    landmarks = _extract_landmark_list(pose_landmarks)
    if not landmarks:
        return None

    head_pt, head_count, head_conf = _average_visible_points(
        landmarks, HEAD_LANDMARK_INDICES, confidence_threshold
    )
    shoulder_pt, shoulder_count, shoulder_conf = _average_visible_points(
        landmarks, SHOULDER_LANDMARK_INDICES, confidence_threshold
    )
    hip_pt, hip_count, hip_conf = _average_visible_points(
        landmarks, HIP_LANDMARK_INDICES, confidence_threshold
    )

    if head_pt is None and shoulder_pt is None and hip_pt is None:
        return None

    raw_torso_length: Optional[float] = None
    torso_tilt_deg: Optional[float] = None
    tilt_source: Optional[str] = None
    tilt_angle_deg: Optional[float] = None

    if shoulder_pt is not None and hip_pt is not None:
        raw_torso_length = math.hypot(
            hip_pt[0] - shoulder_pt[0],
            hip_pt[1] - shoulder_pt[1],
        )
        torso_tilt_deg = compute_tilt_angle_deg(shoulder_pt, hip_pt)
        tilt_angle_deg = torso_tilt_deg
        tilt_source = "torso"
    elif head_pt is not None and shoulder_pt is not None:
        tilt_angle_deg = compute_tilt_angle_deg(head_pt, shoulder_pt)
        tilt_source = "head_shoulder"

    head_shoulder_dist: Optional[float] = None
    if head_pt is not None and shoulder_pt is not None:
        head_shoulder_dist = math.hypot(
            shoulder_pt[0] - head_pt[0],
            shoulder_pt[1] - head_pt[1],
        )

    shoulder_width: Optional[float] = None
    left_sh = _get_landmark_xyv(landmarks, 11)
    right_sh = _get_landmark_xyv(landmarks, 12)
    if (
        left_sh is not None
        and right_sh is not None
        and left_sh[2] >= confidence_threshold
        and right_sh[2] >= confidence_threshold
    ):
        shoulder_width = math.hypot(right_sh[0] - left_sh[0], right_sh[1] - left_sh[1])

    visible_groups: List[str] = []
    if head_pt is not None:
        visible_groups.append("head")
    if shoulder_pt is not None:
        visible_groups.append("shoulders")
    if hip_pt is not None:
        visible_groups.append("hips")

    partial_body = not (shoulder_pt is not None and hip_pt is not None)

    return {
        "head": head_pt,
        "shoulders": shoulder_pt,
        "hips": hip_pt,
        "head_count": head_count,
        "shoulder_count": shoulder_count,
        "hip_count": hip_count,
        "mean_confidence": (
            sum(c for c in (head_conf, shoulder_conf, hip_conf) if c > 0.0)
            / max(1, len(visible_groups))
        ),
        "raw_torso_length": raw_torso_length,
        "head_shoulder_dist": head_shoulder_dist,
        "shoulder_width": shoulder_width,
        "torso_tilt_deg": torso_tilt_deg,
        "tilt_angle_deg": tilt_angle_deg,
        "tilt_source": tilt_source,
        "visible_groups": visible_groups,
        "partial_body": partial_body,
    }


def _downsample_gray_frame(frame: Any) -> Optional[Any]:
    if frame is None or cv2 is None or np is None:
        return None
    if not hasattr(frame, "shape") or len(frame.shape) < 2:
        return None
    if len(frame.shape) == 3:
        gray = cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY)
    else:
        gray = frame
    small = cv2.resize(gray, (64, 48), interpolation=cv2.INTER_AREA)
    return small.astype(np.float32)


def estimate_camera_shake(
    prev_gray_small: Any,
    curr_gray_small: Any,
    dt: float,
    shift_threshold: float = 0.03,
    shift_rate_threshold: float = 0.35,
) -> Tuple[bool, float]:
    """
    Lightweight global background translation estimator via 64x48 phase correlation.
    Returns (is_camera_shake, normalized_shift_magnitude).
    """
    if (
        prev_gray_small is None
        or curr_gray_small is None
        or cv2 is None
        or np is None
        or dt <= 1e-4
    ):
        return False, 0.0

    # Ignore nearly uniform / blank frames where phase correlation is ill-conditioned
    if float(np.std(prev_gray_small)) < 2.0 or float(np.std(curr_gray_small)) < 2.0:
        return False, 0.0

    (shift_x, shift_y), response = cv2.phaseCorrelate(prev_gray_small, curr_gray_small)
    if response < 0.15:
        return False, 0.0

    h, w = curr_gray_small.shape[:2]
    norm_shift = math.hypot(shift_x / max(float(w), 1.0), shift_y / max(float(h), 1.0))
    shift_rate = norm_shift / dt
    is_shake = (norm_shift >= shift_threshold) or (shift_rate >= shift_rate_threshold)
    return is_shake, norm_shift


class KinematicsFallDetector:
    """
    Stateful continuous-frame fall detector using partial-body keypoints,
    reliable historical torso-length normalization, and multi-evidence fusion.
    """

    def __init__(self, config: Optional[FallKinematicsConfig] = None) -> None:
        self.config = config if config is not None else FallKinematicsConfig.from_env()
        self.reset()

    def reset(self) -> None:
        self.state: str = STATE_NORMAL
        self._torso_samples: deque[float] = deque(maxlen=self.config.torso_history_size)
        self._reliable_torso_length: Optional[float] = None
        self._fallback_torso_length: Optional[float] = None

        # Learned vertical offsets into canonical torso-center frame (in torso units)
        self._offset_torso_from_shoulder: float = 0.50
        self._offset_hip_from_torso: float = 0.50
        self._offset_torso_from_head: float = 0.85

        # Smoothed kinematic state
        self._last_timestamp: Optional[float] = None
        self._last_seen_timestamp: Optional[float] = None
        self._active_anchor: Optional[str] = None
        self._x_smooth: Optional[float] = None
        self._y_smooth: Optional[float] = None
        self._vx_smooth: float = 0.0
        self._vy_smooth: float = 0.0
        self._ay_smooth: float = 0.0

        # Rolling history for pre-fall baseline & oscillation detection
        self._baseline_history: deque[Tuple[float, float, Optional[float]]] = deque()
        self._velocity_history: deque[Tuple[float, float]] = deque()

        # Suspected / confirmed fall state
        self._suspected_started_at: Optional[float] = None
        self._suspected_start_y: Optional[float] = None
        self._suspected_start_hip_y: Optional[float] = None
        self._peak_vy: float = 0.0
        self._peak_ay: float = 0.0
        self._max_y_since_trigger: Optional[float] = None
        self._still_seconds: float = 0.0
        self._recovery_seconds: float = 0.0
        self._confirmed_evidence: List[str] = []
        self._confirmed_reason: str = ""

        # Camera shake state
        self._prev_gray_small: Any = None
        self._prev_frame_timestamp: Optional[float] = None
        self._shake_until: float = float("-inf")
        self._last_global_shift: float = 0.0

    @property
    def torso_length(self) -> Optional[float]:
        if self._reliable_torso_length is not None:
            return self._reliable_torso_length
        return self._fallback_torso_length

    def _update_torso_scale(self, partial: Dict[str, Any], camera_shake: bool) -> Optional[float]:
        cfg = self.config
        raw_torso = partial["raw_torso_length"]
        torso_tilt = partial["torso_tilt_deg"]

        if (
            raw_torso is not None
            and not camera_shake
            and cfg.min_torso_length <= raw_torso <= cfg.max_torso_length
            and (torso_tilt is None or torso_tilt <= cfg.upright_torso_max_tilt_deg)
        ):
            self._torso_samples.append(raw_torso)
            self._reliable_torso_length = float(statistics.median(self._torso_samples))

            # Update anatomical offsets in torso-length units while upright
            sh = partial["shoulders"]
            hip = partial["hips"]
            head = partial["head"]
            if sh is not None and hip is not None and self._reliable_torso_length > 1e-4:
                torso_y = 0.5 * (sh[1] + hip[1])
                scale = self._reliable_torso_length
                obs_sh = (torso_y - sh[1]) / scale
                obs_hip = (hip[1] - torso_y) / scale
                if 0.15 <= obs_sh <= 0.85:
                    self._offset_torso_from_shoulder = (
                        0.8 * self._offset_torso_from_shoulder + 0.2 * obs_sh
                    )
                if 0.15 <= obs_hip <= 0.85:
                    self._offset_hip_from_torso = (
                        0.8 * self._offset_hip_from_torso + 0.2 * obs_hip
                    )
                if head is not None:
                    obs_head = (torso_y - head[1]) / scale
                    if 0.35 <= obs_head <= 1.6:
                        self._offset_torso_from_head = (
                            0.8 * self._offset_torso_from_head + 0.2 * obs_head
                        )

        # Fallback estimate if full torso has never been seen yet
        if self._reliable_torso_length is None:
            candidates: List[float] = []
            if partial["head_shoulder_dist"] is not None and partial["head_shoulder_dist"] > 0.01:
                candidates.append(partial["head_shoulder_dist"] / cfg.head_to_shoulder_torso_ratio)
            if partial["shoulder_width"] is not None and partial["shoulder_width"] > 0.01:
                candidates.append(partial["shoulder_width"] / cfg.shoulder_width_torso_ratio)
            if raw_torso is not None and raw_torso > 0.01:
                candidates.append(raw_torso)
            if candidates:
                est = max(cfg.min_torso_length, min(cfg.max_torso_length, statistics.median(candidates)))
                if self._fallback_torso_length is None:
                    self._fallback_torso_length = est
                else:
                    self._fallback_torso_length = 0.8 * self._fallback_torso_length + 0.2 * est

        return self.torso_length

    def _project_canonical_anchor(
        self,
        partial: Dict[str, Any],
        torso_len: float,
    ) -> Tuple[str, float, float]:
        """
        Project whichever keypoint group is visible into the canonical torso-center
        coordinate frame so anchor transitions stay vertically continuous.
        """
        sh = partial["shoulders"]
        hip = partial["hips"]
        head = partial["head"]

        if sh is not None and hip is not None:
            return "torso", 0.5 * (sh[0] + hip[0]), 0.5 * (sh[1] + hip[1])
        if sh is not None:
            return "shoulders", sh[0], sh[1] + self._offset_torso_from_shoulder * torso_len
        if hip is not None:
            return "hips", hip[0], hip[1] - self._offset_hip_from_torso * torso_len
        assert head is not None
        return "head", head[0], head[1] + self._offset_torso_from_head * torso_len

    def _detect_oscillation(self, now_s: float) -> bool:
        cfg = self.config
        cutoff = now_s - cfg.oscillation_window_s
        while self._velocity_history and self._velocity_history[0][0] < cutoff:
            self._velocity_history.popleft()

        if len(self._velocity_history) < 3:
            return False

        signs: List[int] = []
        max_down = 0.0
        max_up = 0.0
        for _, vy in self._velocity_history:
            if vy >= cfg.oscillation_velocity_threshold:
                max_down = max(max_down, vy)
                if not signs or signs[-1] != 1:
                    signs.append(1)
            elif vy <= -cfg.oscillation_velocity_threshold:
                max_up = max(max_up, -vy)
                if not signs or signs[-1] != -1:
                    signs.append(-1)

        # Rapid downward-upward reversal (>= 2 sign flips, or strong symmetric bounce)
        return len(signs) >= 3 or (
            len(signs) >= 2
            and max_down >= cfg.oscillation_velocity_threshold
            and max_up >= cfg.oscillation_velocity_threshold
        )

    def _reset_kinematic_track(self) -> None:
        self._last_timestamp = None
        self._active_anchor = None
        self._x_smooth = None
        self._y_smooth = None
        self._vx_smooth = 0.0
        self._vy_smooth = 0.0
        self._ay_smooth = 0.0
        self._baseline_history.clear()
        self._velocity_history.clear()

    def _clear_suspected_state(self) -> None:
        self.state = STATE_NORMAL
        self._suspected_started_at = None
        self._suspected_start_y = None
        self._suspected_start_hip_y = None
        self._peak_vy = 0.0
        self._peak_ay = 0.0
        self._max_y_since_trigger = None
        self._still_seconds = 0.0
        self._recovery_seconds = 0.0
        self._confirmed_evidence = []
        self._confirmed_reason = ""

    def _prune_baseline(self, now_s: float) -> None:
        cutoff = now_s - self.config.baseline_window_s
        while self._baseline_history and self._baseline_history[0][0] < cutoff:
            self._baseline_history.popleft()

    def _baseline_reference(self) -> Tuple[Optional[float], Optional[float]]:
        if not self._baseline_history:
            return None, None
        min_y = min(item[1] for item in self._baseline_history)
        hip_vals = [item[2] for item in self._baseline_history if item[2] is not None]
        min_hip_y = min(hip_vals) if hip_vals else None
        return min_y, min_hip_y

    def _is_posture_supporting_fall(self, posture_condition: Optional[Dict[str, Any]]) -> bool:
        if not posture_condition:
            return False
        if posture_condition.get("final_condition"):
            return True
        if posture_condition.get("fall_like") and posture_condition.get("candidate"):
            return True
        return False

    def _build_output(
        self,
        *,
        occluded: bool,
        partial_body: bool,
        camera_shake: bool,
        tilt_angle_deg: Optional[float],
        tilt_source: Optional[str],
        height_drop_ratio: float,
        hip_drop_ratio: Optional[float],
        visible_groups: List[str],
        evidence: List[str],
        reason: str,
    ) -> Dict[str, Any]:
        return {
            "state": self.state,
            "suspected": self.state == STATE_SUSPECTED_FALL,
            "confirmed": self.state == STATE_CONFIRMED_FALL,
            "velocity_torso_per_s": round(float(self._vy_smooth), 3),
            "accel_torso_per_s2": round(float(self._ay_smooth), 3),
            "peak_velocity_torso_per_s": round(float(self._peak_vy), 3),
            "peak_accel_torso_per_s2": round(float(self._peak_ay), 3),
            "height_drop_ratio": round(float(height_drop_ratio), 3),
            "hip_drop_ratio": round(float(hip_drop_ratio), 3) if hip_drop_ratio is not None else None,
            "tilt_angle_deg": round(float(tilt_angle_deg), 1) if tilt_angle_deg is not None else None,
            "tilt_source": tilt_source,
            "still_seconds": round(float(self._still_seconds), 2),
            "torso_length": round(float(self.torso_length), 4) if self.torso_length is not None else None,
            "torso_length_reliable": self._reliable_torso_length is not None,
            "active_anchor": self._active_anchor,
            "visible_groups": visible_groups,
            "partial_body": partial_body,
            "occluded": occluded,
            "camera_shake": camera_shake,
            "global_frame_shift": round(float(self._last_global_shift), 4),
            "evidence": evidence,
            "reason": reason,
        }

    def update(
        self,
        mp_result: Optional[Dict[str, Any]],
        posture_condition: Optional[Dict[str, Any]] = None,
        timestamp_s: Optional[float] = None,
        frame: Any = None,
    ) -> Dict[str, Any]:
        """
        Process one frame and return updated kinematic fall state.

        Parameters
        ----------
        mp_result:
            Dict returned by `carebot_detect.get_mediapipe_result(frame)` (or any dict
            containing `pose_landmarks`), or None when no pose is detected.
        posture_condition:
            Optional dict from `carebot_detect.get_final_condition(...)` used as
            corroborating posture evidence.
        timestamp_s:
            Actual frame capture timestamp in seconds (monotonic or video PTS).
        frame:
            Optional BGR image frame used for lightweight camera-shake suppression.
        """
        cfg = self.config
        now_s = float(timestamp_s) if timestamp_s is not None else time.monotonic()

        # 1. Optional global frame camera-shake check
        frame_shake = False
        if frame is not None:
            curr_gray = _downsample_gray_frame(frame)
            if curr_gray is not None and self._prev_gray_small is not None and self._prev_frame_timestamp is not None:
                frame_dt = now_s - self._prev_frame_timestamp
                if frame_dt > cfg.min_dt_s:
                    frame_shake, shift_mag = estimate_camera_shake(
                        self._prev_gray_small,
                        curr_gray,
                        frame_dt,
                        shift_threshold=cfg.camera_shake_shift_threshold,
                        shift_rate_threshold=cfg.camera_shake_shift_rate_threshold,
                    )
                    self._last_global_shift = shift_mag
                    if frame_shake:
                        self._shake_until = max(self._shake_until, now_s + cfg.camera_shake_cooldown_s)
            self._prev_gray_small = curr_gray
            self._prev_frame_timestamp = now_s

        camera_shake = frame_shake or (now_s < self._shake_until)

        # 2. Extract visible partial-body keypoints
        pose_landmarks = None
        if isinstance(mp_result, dict):
            pose_landmarks = mp_result.get("pose_landmarks")
        elif mp_result is not None:
            pose_landmarks = mp_result

        partial = extract_partial_pose(pose_landmarks, cfg.keypoint_confidence_threshold)

        # 3. Occlusion / person absent handling
        if partial is None:
            gap = (now_s - self._last_seen_timestamp) if self._last_seen_timestamp is not None else 0.0
            if self._last_seen_timestamp is not None and gap > cfg.absence_reset_seconds:
                self._reset_kinematic_track()
                self._clear_suspected_state()
                return self._build_output(
                    occluded=True,
                    partial_body=False,
                    camera_shake=camera_shake,
                    tilt_angle_deg=None,
                    tilt_source=None,
                    height_drop_ratio=0.0,
                    hip_drop_ratio=None,
                    visible_groups=[],
                    evidence=[],
                    reason="No person detected (state reset)",
                )

            if self.state == STATE_SUSPECTED_FALL and self._suspected_started_at is not None:
                if (now_s - self._suspected_started_at) > cfg.suspected_timeout_s:
                    self._clear_suspected_state()

            return self._build_output(
                occluded=True,
                partial_body=False,
                camera_shake=camera_shake,
                tilt_angle_deg=None,
                tilt_source=None,
                height_drop_ratio=0.0,
                hip_drop_ratio=None,
                visible_groups=[],
                evidence=[],
                reason="Occluded / keypoints temporarily missing",
            )

        # 4. Update torso normalization scale
        torso_len = self._update_torso_scale(partial, camera_shake)
        if torso_len is None or torso_len <= 1e-4:
            self._last_seen_timestamp = now_s
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=partial["tilt_angle_deg"],
                tilt_source=partial["tilt_source"],
                height_drop_ratio=0.0,
                hip_drop_ratio=None,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Waiting for reliable torso scale",
            )

        anchor_name, raw_x, raw_y = self._project_canonical_anchor(partial, torso_len)
        anchor_switched = (self._active_anchor is not None and anchor_name != self._active_anchor)

        # 5. Timestamp-based smoothing & kinematics
        if self._last_timestamp is None or self._y_smooth is None or self._x_smooth is None:
            self._x_smooth = raw_x
            self._y_smooth = raw_y
            self._vx_smooth = 0.0
            self._vy_smooth = 0.0
            self._ay_smooth = 0.0
            self._active_anchor = anchor_name
            self._last_timestamp = now_s
            self._last_seen_timestamp = now_s
            hip_y = partial["hips"][1] if partial["hips"] is not None else None
            self._baseline_history.append((now_s, self._y_smooth, hip_y))
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=partial["tilt_angle_deg"],
                tilt_source=partial["tilt_source"],
                height_drop_ratio=0.0,
                hip_drop_ratio=0.0 if hip_y is not None else None,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Tracking initialized",
            )

        dt = now_s - self._last_timestamp
        if dt <= cfg.min_dt_s:
            # Duplicate / near-zero timestamp: return current state without corrupting derivatives
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=partial["tilt_angle_deg"],
                tilt_source=partial["tilt_source"],
                height_drop_ratio=0.0,
                hip_drop_ratio=None,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Duplicate frame timestamp skipped",
            )

        # Long gap beyond occlusion limit: re-anchor cleanly without huge derivative spike
        if dt > cfg.max_occlusion_gap_s:
            self._x_smooth = raw_x
            self._y_smooth = raw_y
            self._vx_smooth = 0.0
            self._vy_smooth = 0.0
            self._ay_smooth = 0.0
            self._active_anchor = anchor_name
            self._last_timestamp = now_s
            self._last_seen_timestamp = now_s
            self._velocity_history.clear()
            if self.state == STATE_SUSPECTED_FALL:
                self._clear_suspected_state()
            hip_y = partial["hips"][1] if partial["hips"] is not None else None
            self._baseline_history.clear()
            self._baseline_history.append((now_s, self._y_smooth, hip_y))
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=partial["tilt_angle_deg"],
                tilt_source=partial["tilt_source"],
                height_drop_ratio=0.0,
                hip_drop_ratio=0.0 if hip_y is not None else None,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Re-initialized after long occlusion gap",
            )

        # FPS-independent exponential smoothing factors
        alpha_pos = 1.0 - math.exp(-dt / max(cfg.pos_smooth_tau_s, 1e-4))
        alpha_vel = 1.0 - math.exp(-dt / max(cfg.vel_smooth_tau_s, 1e-4))
        alpha_acc = 1.0 - math.exp(-dt / max(cfg.accel_smooth_tau_s, 1e-4))

        prev_x = self._x_smooth
        prev_y = self._y_smooth
        prev_vy = self._vy_smooth

        new_x = prev_x + alpha_pos * (raw_x - prev_x)
        new_y = prev_y + alpha_pos * (raw_y - prev_y)

        # When switching anchors while normal, suppress single-step offset residual spikes
        if anchor_switched and self.state == STATE_NORMAL:
            raw_vx = 0.0
            raw_vy = 0.0
        else:
            raw_vx = (new_x - prev_x) / (torso_len * dt)
            raw_vy = (new_y - prev_y) / (torso_len * dt)

        new_vx = self._vx_smooth + alpha_vel * (raw_vx - self._vx_smooth)
        new_vy = prev_vy + alpha_vel * (raw_vy - prev_vy)
        raw_ay = (new_vy - prev_vy) / dt
        new_ay = self._ay_smooth + alpha_acc * (raw_ay - self._ay_smooth)

        self._x_smooth = new_x
        self._y_smooth = new_y
        self._vx_smooth = new_vx
        self._vy_smooth = new_vy
        self._ay_smooth = new_ay
        self._active_anchor = anchor_name
        self._last_timestamp = now_s
        self._last_seen_timestamp = now_s

        # Update oscillation history
        self._velocity_history.append((now_s, new_vy))
        oscillation_shake = self._detect_oscillation(now_s)
        if oscillation_shake:
            camera_shake = True
            self._shake_until = max(self._shake_until, now_s + cfg.camera_shake_cooldown_s)

        body_height_scale = torso_len * cfg.body_height_to_torso_ratio
        hip_y = partial["hips"][1] if partial["hips"] is not None else None
        tilt_deg = partial["tilt_angle_deg"]
        tilt_source = partial["tilt_source"]
        posture_support = self._is_posture_supporting_fall(posture_condition)

        # 6. Maintain baseline while NORMAL
        if self.state == STATE_NORMAL:
            if not camera_shake:
                self._baseline_history.append((now_s, new_y, hip_y))
                self._prune_baseline(now_s)

            base_y, base_hip_y = self._baseline_reference()
            current_drop_ratio = (
                max(0.0, (new_y - base_y) / body_height_scale) if base_y is not None else 0.0
            )
            hip_drop_ratio = (
                max(0.0, (hip_y - base_hip_y) / body_height_scale)
                if (hip_y is not None and base_hip_y is not None)
                else None
            )

            vel_triggered = new_vy >= cfg.fall_velocity_threshold
            acc_triggered = (
                new_ay >= cfg.fall_accel_threshold
                and new_vy >= cfg.min_downward_velocity_for_accel
            )

            if (vel_triggered or acc_triggered) and not camera_shake and not anchor_switched:
                self.state = STATE_SUSPECTED_FALL
                self._suspected_started_at = now_s
                self._suspected_start_y = base_y if base_y is not None else prev_y
                self._suspected_start_hip_y = base_hip_y if base_hip_y is not None else hip_y
                self._peak_vy = max(0.0, new_vy)
                self._peak_ay = max(0.0, new_ay)
                self._max_y_since_trigger = new_y
                self._still_seconds = 0.0
                self._recovery_seconds = 0.0

                trigger_ev: List[str] = []
                if vel_triggered:
                    trigger_ev.append("velocity")
                if acc_triggered:
                    trigger_ev.append("acceleration")
                return self._build_output(
                    occluded=False,
                    partial_body=partial["partial_body"],
                    camera_shake=False,
                    tilt_angle_deg=tilt_deg,
                    tilt_source=tilt_source,
                    height_drop_ratio=current_drop_ratio,
                    hip_drop_ratio=hip_drop_ratio,
                    visible_groups=partial["visible_groups"],
                    evidence=trigger_ev,
                    reason="Entered suspected fall on downward kinematics",
                )

            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=tilt_deg,
                tilt_source=tilt_source,
                height_drop_ratio=current_drop_ratio,
                hip_drop_ratio=hip_drop_ratio,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Camera shake suppressed" if camera_shake else "Normal monitoring",
            )

        # 7. SUSPECTED_FALL & CONFIRMED_FALL evaluation
        ref_y = self._suspected_start_y if self._suspected_start_y is not None else new_y
        ref_hip_y = self._suspected_start_hip_y
        current_drop_ratio = max(0.0, (new_y - ref_y) / body_height_scale)
        hip_drop_ratio = (
            max(0.0, (hip_y - ref_hip_y) / body_height_scale)
            if (hip_y is not None and ref_hip_y is not None)
            else None
        )

        self._peak_vy = max(self._peak_vy, new_vy)
        self._peak_ay = max(self._peak_ay, new_ay)
        if self._max_y_since_trigger is None:
            self._max_y_since_trigger = new_y
        else:
            self._max_y_since_trigger = max(self._max_y_since_trigger, new_y)
        peak_drop_ratio = max(0.0, (self._max_y_since_trigger - ref_y) / body_height_scale)

        elapsed = (now_s - self._suspected_started_at) if self._suspected_started_at is not None else 0.0
        speed_torso = math.hypot(new_vx, new_vy)

        # Check upright recovery (used to cancel suspected fall or clear confirmed fall)
        is_recovered = (
            current_drop_ratio < cfg.recovery_drop_ratio
            and (tilt_deg is None or tilt_deg < cfg.upright_tilt_guard_deg)
            and not posture_support
        )

        if self.state == STATE_CONFIRMED_FALL:
            if is_recovered:
                self._recovery_seconds += dt
                if self._recovery_seconds >= cfg.recovery_hold_seconds:
                    self._clear_suspected_state()
                    self._baseline_history.clear()
                    self._baseline_history.append((now_s, new_y, hip_y))
                    return self._build_output(
                        occluded=False,
                        partial_body=partial["partial_body"],
                        camera_shake=camera_shake,
                        tilt_angle_deg=tilt_deg,
                        tilt_source=tilt_source,
                        height_drop_ratio=0.0,
                        hip_drop_ratio=0.0 if hip_y is not None else None,
                        visible_groups=partial["visible_groups"],
                        evidence=[],
                        reason="Recovered to upright posture",
                    )
            else:
                self._recovery_seconds = 0.0

            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=tilt_deg,
                tilt_source=tilt_source,
                height_drop_ratio=current_drop_ratio,
                hip_drop_ratio=hip_drop_ratio,
                visible_groups=partial["visible_groups"],
                evidence=list(self._confirmed_evidence) if self._confirmed_evidence else ["confirmed_fall"],
                reason=self._confirmed_reason or "Fall confirmed (monitoring until recovery)",
            )

        # --- STATE_SUSPECTED_FALL ---
        # Cancel on oscillation shake if no meaningful drop occurred
        if oscillation_shake and peak_drop_ratio < cfg.min_suspected_drop_ratio and not posture_support:
            self._clear_suspected_state()
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=True,
                tilt_angle_deg=tilt_deg,
                tilt_source=tilt_source,
                height_drop_ratio=current_drop_ratio,
                hip_drop_ratio=hip_drop_ratio,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Suspected fall cancelled (oscillation / camera shake)",
            )

        # Cancel on rapid recovery back near baseline (e.g. squat or bend & stand up)
        if is_recovered and elapsed >= 0.20:
            self._clear_suspected_state()
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=tilt_deg,
                tilt_source=tilt_source,
                height_drop_ratio=current_drop_ratio,
                hip_drop_ratio=hip_drop_ratio,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Suspected fall cancelled (upright recovery)",
            )

        # Accumulate post-fall stillness while low or heavily tilted
        ev_tilt = tilt_deg is not None and tilt_deg >= cfg.body_tilt_angle_threshold
        ev_height_drop = current_drop_ratio >= cfg.height_drop_ratio_threshold
        still_eligible = (
            current_drop_ratio >= cfg.min_suspected_drop_ratio
            or ev_tilt
            or posture_support
        )

        if still_eligible and speed_torso <= cfg.still_velocity_threshold:
            self._still_seconds += dt
        elif speed_torso > cfg.still_velocity_threshold * 1.8 or new_vy < -0.45:
            self._still_seconds = 0.0

        ev_stillness = self._still_seconds >= cfg.post_fall_still_seconds
        strong_impact = (
            self._peak_vy >= cfg.fall_velocity_threshold * cfg.strong_impact_multiplier
            or self._peak_ay >= cfg.fall_accel_threshold * cfg.strong_impact_multiplier
        )

        # Guard 1: Bending over (hips stay high near baseline, not a fall posture)
        bending_over_pattern = (
            hip_drop_ratio is not None
            and hip_drop_ratio < cfg.bending_hip_drop_guard
            and not ev_height_drop
            and not posture_support
        )

        # Guard 2: Upright sitting / crouching (torso visible & upright, not fall posture,
        # not a high-energy impact drop)
        upright_seated_pattern = (
            tilt_source == "torso"
            and tilt_deg is not None
            and tilt_deg < cfg.upright_tilt_guard_deg
            and not posture_support
            and not strong_impact
        )

        evidence: List[str] = []
        if self._peak_vy >= cfg.fall_velocity_threshold:
            evidence.append("velocity")
        if self._peak_ay >= cfg.fall_accel_threshold:
            evidence.append("acceleration")
        if ev_height_drop:
            evidence.append("height_drop")
        if ev_tilt:
            evidence.append("body_tilt")
        if ev_stillness:
            evidence.append("post_fall_stillness")
        if posture_support:
            evidence.append("posture_model")

        # Cancel after observation window if neither drop, tilt, nor posture appeared
        if (
            elapsed >= cfg.fall_observation_window
            and peak_drop_ratio < cfg.min_suspected_drop_ratio
            and not ev_tilt
            and not posture_support
        ):
            self._clear_suspected_state()
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=tilt_deg,
                tilt_source=tilt_source,
                height_drop_ratio=current_drop_ratio,
                hip_drop_ratio=hip_drop_ratio,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Suspected fall expired (insufficient drop/tilt evidence)",
            )

        # Multi-evidence confirmation (does NOT require full body or all conditions at once)
        confirmed = False
        confirm_reason = ""

        if elapsed >= cfg.fall_observation_window and not bending_over_pattern:
            # Path A: Horizontal/tilted body + height drop (or posture) + stillness
            if ev_tilt and (ev_height_drop or posture_support) and ev_stillness:
                confirmed = True
                confirm_reason = "Fall confirmed (kinematics + tilt + drop/posture + stillness)"
            # Path B: Partial-body or vertical collapse — height drop + post-fall stillness
            elif (
                ev_height_drop
                and ev_stillness
                and not upright_seated_pattern
                and (partial["partial_body"] or ev_tilt or posture_support or strong_impact)
            ):
                confirmed = True
                confirm_reason = "Fall confirmed (kinematics + height drop + post-fall stillness)"
            # Path C: Low-height / chair fall — strong tilt + stillness + moderate drop
            elif ev_tilt and ev_stillness and current_drop_ratio >= cfg.min_suspected_drop_ratio:
                confirmed = True
                confirm_reason = "Fall confirmed (kinematics + body tilt + post-fall stillness)"
            # Path D: Existing posture model corroborates kinematics + drop/tilt
            elif (
                posture_support
                and (ev_height_drop or ev_tilt)
                and (ev_stillness or elapsed >= cfg.post_fall_still_seconds * 0.5)
            ):
                confirmed = True
                confirm_reason = "Fall confirmed (kinematics + existing posture confirmation)"

        if confirmed:
            self.state = STATE_CONFIRMED_FALL
            self._recovery_seconds = 0.0
            self._confirmed_evidence = list(evidence)
            self._confirmed_reason = confirm_reason
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=tilt_deg,
                tilt_source=tilt_source,
                height_drop_ratio=current_drop_ratio,
                hip_drop_ratio=hip_drop_ratio,
                visible_groups=partial["visible_groups"],
                evidence=evidence,
                reason=confirm_reason,
            )

        # Timeout if suspected state lingers without confirming
        if elapsed > cfg.suspected_timeout_s:
            self._clear_suspected_state()
            return self._build_output(
                occluded=False,
                partial_body=partial["partial_body"],
                camera_shake=camera_shake,
                tilt_angle_deg=tilt_deg,
                tilt_source=tilt_source,
                height_drop_ratio=current_drop_ratio,
                hip_drop_ratio=hip_drop_ratio,
                visible_groups=partial["visible_groups"],
                evidence=[],
                reason="Suspected fall timed out without confirmation",
            )

        return self._build_output(
            occluded=False,
            partial_body=partial["partial_body"],
            camera_shake=camera_shake,
            tilt_angle_deg=tilt_deg,
            tilt_source=tilt_source,
            height_drop_ratio=current_drop_ratio,
            hip_drop_ratio=hip_drop_ratio,
            visible_groups=partial["visible_groups"],
            evidence=evidence,
            reason="Suspected fall: collecting corroborating evidence",
        )
