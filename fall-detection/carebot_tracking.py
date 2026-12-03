from dataclasses import dataclass
from math import hypot


LABEL_PRIORITY = {
    "fall": 3,
    "sitting": 2,
    "walking": 1,
}


def select_primary_detection(detections):
    """Choose the detection that represents the highest safety risk."""

    if not detections:
        return {
            "label": None,
            "conf": 0.0,
            "box": None,
            "track_id": None,
        }

    return max(
        detections,
        key=lambda detection: (
            LABEL_PRIORITY.get(detection["label"], 0),
            detection["conf"],
        ),
    )


def box_center(box):
    x1, y1, x2, y2 = box
    return ((x1 + x2) / 2, (y1 + y2) / 2)


@dataclass
class ActivityTrack:
    track_id: int
    box: tuple
    anchor: tuple
    last_seen: float
    last_activity: float
    label: str
    last_alert_attempt: float = float("-inf")

    def inactive_seconds(self, now):
        return max(0.0, now - self.last_activity)


class InactivityTracker:
    """Keep independent inactivity timers for every tracked person."""

    def __init__(
        self,
        inactivity_seconds,
        movement_px,
        absence_reset_seconds,
        retry_seconds=5,
        fallback_match_distance_px=150,
    ):
        self.inactivity_seconds = inactivity_seconds
        self.movement_px = movement_px
        self.absence_reset_seconds = absence_reset_seconds
        self.retry_seconds = retry_seconds
        self.fallback_match_distance_px = fallback_match_distance_px
        self.tracks = {}
        self._next_fallback_track_id = -1

    def _new_fallback_track_id(self):
        track_id = self._next_fallback_track_id
        self._next_fallback_track_id -= 1
        return track_id

    def _nearest_unmatched_track(self, center, matched_track_ids):
        candidates = []

        for track_id, track in self.tracks.items():
            if track_id in matched_track_ids:
                continue

            track_center = box_center(track.box)
            distance = hypot(
                center[0] - track_center[0],
                center[1] - track_center[1],
            )

            if distance <= self.fallback_match_distance_px:
                candidates.append((distance, track_id))

        if not candidates:
            return None

        return min(candidates)[1]

    def update(self, detections, now):
        """Update all tracks and return the people visible in this frame."""

        expired_track_ids = [
            track_id
            for track_id, track in self.tracks.items()
            if now - track.last_seen > self.absence_reset_seconds
        ]

        for track_id in expired_track_ids:
            del self.tracks[track_id]

        visible_tracks = []
        matched_track_ids = set()

        for detection in detections:
            box = detection.get("box")

            if box is None:
                continue

            center = box_center(box)
            track_id = detection.get("track_id")

            if track_id is None:
                track_id = self._nearest_unmatched_track(
                    center,
                    matched_track_ids,
                )

            if track_id is None:
                track_id = self._new_fallback_track_id()

            track = self.tracks.get(track_id)

            if track is None:
                track = ActivityTrack(
                    track_id=track_id,
                    box=box,
                    anchor=center,
                    last_seen=now,
                    last_activity=now,
                    label=detection.get("label") or "unknown",
                )
                self.tracks[track_id] = track
            else:
                moved = (
                    abs(center[0] - track.anchor[0]) > self.movement_px
                    or abs(center[1] - track.anchor[1]) > self.movement_px
                )
                label = detection.get("label") or "unknown"

                if label == "walking" or moved:
                    track.anchor = center
                    track.last_activity = now

                track.box = box
                track.last_seen = now
                track.label = label

            matched_track_ids.add(track_id)
            visible_tracks.append(track)

        return visible_tracks

    def alert_candidates(self, visible_tracks, now):
        return [
            track
            for track in visible_tracks
            if track.inactive_seconds(now) >= self.inactivity_seconds
            and now - track.last_alert_attempt >= self.retry_seconds
        ]

    def record_alert_attempt(self, track_id, now, sent):
        track = self.tracks.get(track_id)

        if track is None:
            return

        track.last_alert_attempt = now

        if sent:
            track.last_activity = now
            track.anchor = box_center(track.box)

