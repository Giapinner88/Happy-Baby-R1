"""Is there room for the arms of a gesture? On 2026-12-24 the robot stood 0.16 m from a desk and hit it with "quyết tâm": it was pushed back 0.39 m.

The watcher of the YOLO process looks at the open camera twice a second while nothing else runs. It hands over what it found, so a gesture
waits for no picture. The places are those of obstacle_stop, kept while the robot stands: the camera sees the floor only from 0.6 m on, and
furniture that is nearer shows its top alone. No camera, no fresh picture or a single one means that nothing is known, not that it is free.
"""
import math
from pathlib import Path

from ai_modules.navigation import obstacle_stop

# How far the arms go to the front of the pelvis, in metres: the recorded motions on the MuJoCo model, 2026-12-24. All stay above 0.54 m.
REACH_M = {"determined": .51, "give_gift": .50, "handshake": .42, "cool_pose": .40, "wave": .38, "heart": .22}
MARGIN_M = .10
BELOW_M = .30    # a thing whose foot was only ever below the picture, or a person whose foot has left it, is somewhere between the robot and 0.58 m:
#                  room for none of them
SIDE_M = .30      # nothing of an arm that is more than 0.2 m ahead is farther to the side, except the hands of the heart
FRESH_S = 5.      # the watcher makes two pictures a second
TURNED_DEG = 5.
FLOOR_FOOTWEAR = frozenset({"slippers", "shoes", "shoe", "sandal", "sandals", "flip-flops", "sock", "socks"})


def hit(gesture, things):
    """The nearest of `things` ({'distance_m', ...}) that the arms would reach, or None. They pass over what is low."""
    room = REACH_M.get(gesture, max(REACH_M.values())) + MARGIN_M
    return min((t for t in things if t["distance_m"] < room and not t.get("low")
                and not (t.get("word") in FLOOR_FOOTWEAR and "person" not in t.get("votes", {}))),
               key=lambda t: t["distance_m"], default=None)


class Front:
    """What stands before a robot that stands."""

    def __init__(self, body, lens, root):
        from ai_modules.vision.camera_frames import CameraFrames
        self.frames, self.lens = CameraFrames(body, root), lens
        self.forget()

    @classmethod
    def load(cls, approach_config):
        import json
        import numpy as np
        root = Path(__file__).resolve().parents[2]
        config = json.loads(Path(approach_config).read_text())
        with np.load(root / config["grounding"]["calibration"], allow_pickle=False) as calibration:
            return cls(config["body"], (calibration["camera_matrix"], calibration["dist_coeffs"]), root)

    def forget(self):
        """The robot stands somewhere else now."""
        self.corridor, self.seen_s, self.heading = obstacle_stop.Corridor(), -math.inf, None

    def see(self, record, heading_deg, found, size, moved_s=-math.inf, left_edge=0):
        """One picture of the watcher with the state of the robot. `moved_s`: when it was last moved by somebody else."""
        from ai_modules.vision.range_calibration import ground_plane_distance
        stamp = record["rpc_midpoint_proxy_monotonic_s"]
        if self.seen_s < moved_s or self.heading is not None and abs((heading_deg - self.heading + 180.) % 360. - 180.) > TURNED_DEG:
            self.forget()
        pose = self.frames.pose_only(record)
        if pose["status"] != "diagnostic_pose" or stamp <= moved_s:
            return

        def floor(x, y):
            g = ground_plane_distance((x, y), *self.lens, pose["T_body_camera"], imu_quaternion_wxyz=pose["imu_quaternion_wxyz"])
            return tuple(g["point_body_m"][:2]) if g["status"] == "estimated" else None
        if self.heading is None:
            self.heading = heading_deg
        self.corridor.move(stamp, 0., 0.)
        self.corridor.see(stamp, obstacle_stop.things_on_floor(found, size, floor, left_edge=left_edge), stamp)
        self.seen_s = stamp

    def things(self, now):
        """What two pictures showed right in front: [{'word', 'score', 'votes', 'distance_m', 'wide'}], with 'low' when an arm passes over it.
        None: nobody knows, for there are no two pictures of this place or the last one is old. An empty list means that it is free."""
        if now - self.seen_s > FRESH_S or self.corridor.pictures < obstacle_stop.CONFIRM:
            return None
        out = []
        for t in self.corridor.things:
            (ahead_a, right), (ahead_b, left) = t["right"], t["left"]
            if t["hits"] >= obstacle_stop.CONFIRM and right < SIDE_M and left > -SIDE_M:
                out.append({"word": t["word"], "score": t["score"], "votes": t["votes"], "wide": t["wide"], **({"low": True} if t["low"] else {}), "distance_m": round(min((ahead_a + ahead_b) / 2, BELOW_M) if t["cut"] else (ahead_a + ahead_b) / 2, 3)})
        return out
