"""Fall detection for one upstream-tracked person in one video stream.

Supply capture timestamps in seconds and landmarks in image pixels (positive y
down). Supply background-derived camera translation in pixels when available,
or mark frames unstable when camera motion cannot be compensated. Reset on
stream or person changes. The optional lying pose comes from the pose provider.
"""

from __future__ import annotations

from collections import deque
from dataclasses import dataclass
from math import atan2, degrees, exp, hypot, isfinite
from statistics import median
from typing import Callable, Mapping


@dataclass(frozen=True)
class FallConfig:
    descent_speed: float = 0.8
    descent_acceleration: float = 2.0
    height_drop: float = 0.30  # Fraction of the historical torso length
    tilt_degrees: float = 60.0
    descent_seconds: float = 0.5
    still_seconds: float = 2.0
    confidence: float = 0.5
    smoothing_seconds: float = 0.07
    still_speed: float = 0.15
    max_gap_seconds: float = 0.25
    torso_history_size: int = 31
    torso_scale_tolerance: float = 0.30
    max_tracking_step: float = 1.0
    drop_without_lying_pose: float = 0.90
    max_unconfirmed_seconds: float = 5.0


@dataclass(frozen=True)
class Keypoint:
    x: float
    y: float
    confidence: float


@dataclass(frozen=True)
class PoseFrame:
    timestamp: float
    keypoints: Mapping[str, Keypoint]
    lying: bool | None = None
    camera_dx: float = 0.0
    camera_dy: float = 0.0
    camera_unstable: bool = False


@dataclass
class _Candidate:
    started_at: float
    baseline: float
    drop: float = 0.0
    lying: bool = False
    still_since: float | None = None


_SHOULDERS = ("left_shoulder", "right_shoulder")
_HIPS = ("left_hip", "right_hip")
_LANDMARKS = (*_SHOULDERS, *_HIPS, "head", "nose")


class FallDetector:
    """Keep one instance per track; update returns True once per confirmed fall."""

    def __init__(self, config: FallConfig = FallConfig()):
        self.config = config
        self.reset()

    def reset(self) -> None:
        self._torso_lengths: deque[float] = deque(maxlen=self.config.torso_history_size)
        self._timestamp: float | None = None
        self._observed_at: float | None = None
        self._points: dict[str, Keypoint] = {}
        self._baseline_samples: deque[tuple[float, float]] = deque()
        self._height = self._velocity = self._horizontal_velocity = 0.0
        self._camera_x = self._camera_y = 0.0
        self._has_velocity = False
        self._candidate: _Candidate | None = None
        self.state = "normal"

    def _break_motion(self) -> None:
        self._points.clear()
        self._observed_at = None
        self._has_velocity = False
        self._baseline_samples.clear()
        if self._candidate:
            self._candidate.still_since = None

    def _cancel_candidate(self) -> None:
        self._candidate = None
        self.state = "normal"

    def update(self, frame: PoseFrame) -> bool:
        now = frame.timestamp
        if not isfinite(now) or (self._timestamp is not None and now <= self._timestamp):
            return False
        self._timestamp = now
        config = self.config
        if self._candidate and now - self._candidate.started_at > config.max_unconfirmed_seconds:
            self._cancel_candidate()

        if frame.camera_unstable or not all(map(isfinite, (frame.camera_dx, frame.camera_dy))):
            self._break_motion()
            if self._candidate:
                self._cancel_candidate()
            return False

        self._camera_x += frame.camera_dx
        self._camera_y += frame.camera_dy
        points = {
            name: Keypoint(point.x - self._camera_x, point.y - self._camera_y, point.confidence)
            for name, point in frame.keypoints.items()
            if name in _LANDMARKS and point.confidence >= config.confidence
            and all(map(isfinite, (point.x, point.y, point.confidence)))
        }
        if self._observed_at is not None and now - self._observed_at > config.max_gap_seconds:
            self._break_motion()
        if not points:
            # Missing frames never count towards verified stillness.
            if self._candidate:
                self._candidate.still_since = None
            return False

        scale = median(self._torso_lengths) if self._torso_lengths else None
        vectors = [
            (points[hip].x - points[shoulder].x, points[hip].y - points[shoulder].y)
            for shoulder, hip in zip(_SHOULDERS, _HIPS)
            if shoulder in points and hip in points
        ]
        tilt = median(degrees(atan2(abs(dx), max(0.0, dy))) for dx, dy in vectors) if vectors else None
        lying = frame.lying is True or (tilt is not None and tilt >= config.tilt_degrees)
        if self.state == "fallen" and not lying and (tilt is not None or frame.lying is False):
            self._cancel_candidate()
            self._break_motion()

        previous, previous_at = self._points, self._observed_at
        self._points, self._observed_at = points, now
        common = points.keys() & previous.keys()
        # Prefer hips when both hips and upper-body points are tracked, so a
        # forward bend alone does not look like a whole-body descent.
        motion_points = common.intersection(_HIPS) or common
        if previous_at is not None and motion_points and scale:
            dx = median(points[name].x - previous[name].x for name in motion_points) / scale
            dy = median(points[name].y - previous[name].y for name in motion_points) / scale
            if hypot(dx, dy) > config.max_tracking_step:
                self._break_motion()
                if self._candidate:
                    self._cancel_candidate()
                return False
            if self._update_motion(now, now - previous_at, dx, dy, lying):
                return True
        elif previous_at is not None:
            self._break_motion()
            self._points, self._observed_at = points, now

        if self.state == "normal" and not lying and vectors:
            length = median(hypot(dx, dy) for dx, dy in vectors)
            if length > 0 and (scale is None or abs(length / scale - 1) <= config.torso_scale_tolerance):
                self._torso_lengths.append(length)
        return False

    def _update_motion(self, now: float, dt: float, dx: float, dy: float, lying: bool) -> bool:
        config = self.config
        alpha = 1 - exp(-dt / config.smoothing_seconds)
        previous_velocity = self._velocity if self._has_velocity else 0.0
        previous_horizontal = self._horizontal_velocity if self._has_velocity else 0.0
        self._velocity = previous_velocity + alpha * (dy / dt - previous_velocity)
        self._horizontal_velocity = previous_horizontal + alpha * (dx / dt - previous_horizontal)
        acceleration = (self._velocity - previous_velocity) / dt if self._has_velocity else 0.0
        self._has_velocity = True
        previous_height = self._height
        self._height += self._velocity * dt

        if self.state == "fallen":
            return False
        if self._candidate is None:
            self._baseline_samples.append((now - dt, previous_height))
            while self._baseline_samples and now - self._baseline_samples[0][0] > config.descent_seconds:
                self._baseline_samples.popleft()
            if self._velocity >= config.descent_speed or (
                self._velocity > 0 and acceleration >= config.descent_acceleration
            ):
                baseline = min((height for _, height in self._baseline_samples), default=previous_height)
                self._candidate = _Candidate(now, baseline)
                self.state = "suspected"

        candidate = self._candidate
        if candidate is None:
            return False

        drop = self._height - candidate.baseline
        if now - candidate.started_at <= config.descent_seconds:
            candidate.drop = max(candidate.drop, drop)
            candidate.lying |= lying
        if candidate.drop < config.height_drop:
            if now - candidate.started_at > config.descent_seconds:
                self._cancel_candidate()
            return False

        speed = hypot(self._velocity, self._horizontal_velocity)
        if speed <= config.still_speed and drop >= config.height_drop:
            if candidate.still_since is None:
                candidate.still_since = now
        else:
            candidate.still_since = None

        if drop < config.height_drop and now - candidate.started_at > config.descent_seconds:
            self._cancel_candidate()
            return False
        if (
            (candidate.lying and lying and now - candidate.started_at >= config.descent_seconds)
            or (candidate.still_since is not None
                and now - candidate.still_since >= config.still_seconds
                and (lying or candidate.drop >= config.drop_without_lying_pose))
        ):
            self._candidate = None
            self.state = "fallen"
            return True
        return False


class AlertingFallDetector:
    """Submit confirmed events with an authenticated POST /api/v1/alerts client.

    The transport is injected so the pose producer retains control of its
    existing credentials and HTTP client. Report failures propagate to it.
    """

    def __init__(
        self, senior_id: int, create_alert: Callable[[dict], object],
        config: FallConfig = FallConfig(),
    ):
        self.detector = FallDetector(config)
        self._senior_id = senior_id
        self._create_alert = create_alert

    def update(self, frame: PoseFrame) -> bool:
        if not self.detector.update(frame):
            return False
        self._create_alert({
            "senior_id": self._senior_id,
            "alert_type": "fall",
            "severity": "critical",
            "title": "偵測到疑似跌倒",
            "message": "影像中的動作符合跌倒特徵，請確認長者狀況。",
        })
        return True
