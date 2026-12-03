"""Make data/avatar/driving/idle_gentle.pkl from the recorded idle motion (idle_driver.mp4.pkl).

The recorded clip ends in a wide smile. On faces that are not straight to the camera that smile
turned into a crooked grimace, so the gentle version keeps only the head's small sway (about 2–4°)
and the eyes; mouth, cheeks and brows stay as they are in the photo. The clip has one blink in
8 seconds; it is copied 100 frames later too, so the loop blinks about every 3 seconds like a person.

Run with the FasterLivePortrait-MLX environment, whose numpy reads and writes these pickles:
    external/fasterliveportrait-mlx/.venv/bin/python scripts/make_gentle_idle_motion.py
"""

from pathlib import Path
import pickle

import numpy as np

DRIVING = Path(__file__).resolve().parents[1] / "data" / "avatar" / "driving"
EYE_KEYPOINTS = [11, 13, 15, 16, 18]  # FasterLivePortrait's eye expression keypoints (animation_region "eyes")


def main() -> None:
    with open(DRIVING / "idle_driver.mp4.pkl", "rb") as source:
        motion = pickle.load(source)
    frames = motion["motion"]
    first = frames[0]["exp"].copy()
    keep = np.zeros_like(first, dtype=bool)
    keep[:, EYE_KEYPOINTS, :] = True
    for frame in frames:
        frame["exp"] = np.where(keep, frame["exp"], first).astype(frame["exp"].dtype)
    # The blink: frames whose eye opening falls under 70% of the clip's usual opening.
    opening = np.array([float(np.mean(value)) for value in motion["c_eyes_lst"]])
    closed = np.nonzero(opening < 0.7 * np.median(opening))[0]
    start, end = max(0, closed.min() - 3), min(len(frames), closed.max() + 4)
    shift = 100 if end + 100 <= len(frames) else -100
    for index in range(start, end):
        target = index + shift
        frames[target]["exp"][:, EYE_KEYPOINTS, :] = frames[index]["exp"][:, EYE_KEYPOINTS, :]
        motion["c_eyes_lst"][target] = np.array(motion["c_eyes_lst"][index], copy=True)
    print(f"blink at frames {start}-{end - 1}, copied to {start + shift}-{end - 1 + shift}")
    # The lip-opening ratios are only read by lip retargeting, which is off; hold them closed anyway.
    motion["c_lip_lst"] = [np.zeros_like(np.asarray(value)) for value in motion["c_lip_lst"]]
    with open(DRIVING / "idle_gentle.pkl", "wb") as target:
        pickle.dump(motion, target)
    print(f"wrote {DRIVING / 'idle_gentle.pkl'} ({len(motion['motion'])} frames)")


if __name__ == "__main__":
    main()
