"""Build a neutral speaking motion template from a LivePortrait motion pickle.

The speaking template keeps eye blinks, smooths and reduces head movement, and
removes the driving person's mouth/cheek expressions so they do not fight the
audio-driven Wav2Lip result.
"""

from __future__ import annotations

import argparse
import copy
import pickle
from pathlib import Path

import numpy as np


EYE_EXPRESSION_INDICES = (11, 13, 15, 16, 18)
DEFAULT_DURATION_SECONDS = 7.81
DEFAULT_HEAD_SCALE = 0.42
DEFAULT_EYE_SCALE = 0.9
POSE_SMOOTHING_FRAMES = 15
EYE_SMOOTHING_FRAMES = 3


def _moving_average(values: np.ndarray, window: int) -> np.ndarray:
    if window <= 1:
        return values.copy()
    if window % 2 == 0:
        window += 1
    radius = window // 2
    padded = np.pad(values, ((radius, radius),) + ((0, 0),) * (values.ndim - 1), mode="edge")
    return np.stack(
        [padded[index : index + window].mean(axis=0) for index in range(len(values))]
    )


def _rotation_matrix(pitch: np.ndarray, yaw: np.ndarray, roll: np.ndarray) -> np.ndarray:
    pitch = np.deg2rad(pitch.reshape(-1, 1))
    yaw = np.deg2rad(yaw.reshape(-1, 1))
    roll = np.deg2rad(roll.reshape(-1, 1))
    ones = np.ones_like(pitch)
    zeros = np.zeros_like(pitch)
    rot_x = np.concatenate(
        (ones, zeros, zeros, zeros, np.cos(pitch), -np.sin(pitch), zeros, np.sin(pitch), np.cos(pitch)),
        axis=1,
    ).reshape(-1, 3, 3)
    rot_y = np.concatenate(
        (np.cos(yaw), zeros, np.sin(yaw), zeros, ones, zeros, -np.sin(yaw), zeros, np.cos(yaw)),
        axis=1,
    ).reshape(-1, 3, 3)
    rot_z = np.concatenate(
        (np.cos(roll), -np.sin(roll), zeros, np.sin(roll), np.cos(roll), zeros, zeros, zeros, ones),
        axis=1,
    ).reshape(-1, 3, 3)
    return np.transpose(rot_z @ (rot_y @ rot_x), (0, 2, 1)).astype(np.float32)


def build_natural_motion(
    source: Path,
    destination: Path,
    *,
    duration_seconds: float,
    head_scale: float,
    eye_scale: float,
) -> dict:
    with source.open("rb") as handle:
        template = pickle.load(handle)

    fps = int(template["output_fps"])
    frame_count = min(len(template["motion"]), max(1, round(duration_seconds * fps)))
    motions = copy.deepcopy(template["motion"][:frame_count])

    pitch = np.stack([motion["pitch"] for motion in motions])
    yaw = np.stack([motion["yaw"] for motion in motions])
    roll = np.stack([motion["roll"] for motion in motions])
    translation = np.stack([motion["t"] for motion in motions])
    expressions = np.stack([motion["exp"] for motion in motions])

    pitch_smooth = _moving_average(pitch, POSE_SMOOTHING_FRAMES)
    yaw_smooth = _moving_average(yaw, POSE_SMOOTHING_FRAMES)
    roll_smooth = _moving_average(roll, POSE_SMOOTHING_FRAMES)
    translation_smooth = _moving_average(translation, POSE_SMOOTHING_FRAMES)
    expression_smooth = _moving_average(expressions, EYE_SMOOTHING_FRAMES)

    pitch_natural = pitch[0] + (pitch_smooth - pitch_smooth[0]) * head_scale
    yaw_natural = yaw[0] + (yaw_smooth - yaw_smooth[0]) * head_scale
    roll_natural = roll[0] + (roll_smooth - roll_smooth[0]) * head_scale
    translation_natural = translation[0] + (
        translation_smooth - translation_smooth[0]
    ) * head_scale
    rotations = _rotation_matrix(pitch_natural, yaw_natural, roll_natural)

    neutral_expression = expressions[0].copy()
    for index, motion in enumerate(motions):
        expression = neutral_expression.copy()
        for eye_index in EYE_EXPRESSION_INDICES:
            expression[:, eye_index, :] += (
                expression_smooth[index, :, eye_index, :] - expressions[0, :, eye_index, :]
            ) * eye_scale
        motion["pitch"] = pitch_natural[index].astype(np.float32)
        motion["yaw"] = yaw_natural[index].astype(np.float32)
        motion["roll"] = roll_natural[index].astype(np.float32)
        motion["R"] = rotations[index : index + 1]
        motion["t"] = translation_natural[index].astype(np.float32)
        motion["exp"] = expression.astype(np.float32)

    output = {
        "n_frames": frame_count,
        "output_fps": fps,
        "motion": motions,
        "c_eyes_lst": copy.deepcopy(template.get("c_eyes_lst", [])[:frame_count]),
        "c_lip_lst": [copy.deepcopy(template.get("c_lip_lst", [])[0])] * frame_count
        if template.get("c_lip_lst")
        else [],
        "natural_speaking": {
            "source": str(source.resolve()),
            "head_scale": head_scale,
            "eye_scale": eye_scale,
            "mouth_expression": "neutralized",
            "pose_smoothing_frames": POSE_SMOOTHING_FRAMES,
            "eye_smoothing_frames": EYE_SMOOTHING_FRAMES,
        },
    }
    destination.parent.mkdir(parents=True, exist_ok=True)
    with destination.open("wb") as handle:
        pickle.dump(output, handle)
    return output


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--duration", type=float, default=DEFAULT_DURATION_SECONDS)
    parser.add_argument("--head-scale", type=float, default=DEFAULT_HEAD_SCALE)
    parser.add_argument("--eye-scale", type=float, default=DEFAULT_EYE_SCALE)
    args = parser.parse_args()
    result = build_natural_motion(
        args.source,
        args.destination,
        duration_seconds=args.duration,
        head_scale=args.head_scale,
        eye_scale=args.eye_scale,
    )
    print(f"Saved: {args.destination}")
    print(f"Frames: {result['n_frames']}")
    print(f"FPS: {result['output_fps']}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
