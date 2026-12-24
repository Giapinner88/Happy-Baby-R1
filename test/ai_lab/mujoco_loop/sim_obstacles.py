"""Things in the way of a simulated walk: solid in the physics, and seen by the real YOLO in true pictures of the robot's camera.

The pictures use the product's own fisheye calibration, camera angle and joint chain (as test/ai_lab/live_sim/eye.py does), so the floor
is seen from 0.60 m in front of the pelvis on, as on the robot. YOLO runs on the CPU here, a picture takes 0.15 to 0.4 s; the robot's GPU
is faster. Textured models: HB_SIM_MODELS, a folder of <name>.json (parts, size). A person is made of simple shapes, which YOLO does not
take for one, so that box alone comes from the true outline in the same picture, cut off where the picture ends.

A thing is KIND:AHEAD:LEFT[:AFTER], in metres from the start; AFTER: it is in the pictures only after this much progress of the robot.
"""
import json
import math
import os
from pathlib import Path
import sys

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
APP = REPO / "assistant/app"
POINTING = APP / "experiments/r1_target_control"
W, H, SIDES_DEG, SIDE_PX = 1280, 720, (-55, 0, 55), 1024   # three flat pictures of 90 deg cover the fisheye
MODELS = {"box": ("cardboard_box_01", 90), "chair": ("SchoolChair_01", 0), "low": ("plastic_bottle_gallon", 90), "toolbox": ("metal_toolbox", 90),
          "extinguisher": ("korean_fire_extinguisher_01", -90), "backpack": ("backpack", -90)}
PERSON = ((("capsule", "-.02 .10 .05 .05 .10 .05", ".045"), ".9 .9 .9 1"), (("capsule", "-.02 -.10 .05 .05 -.10 .05", ".045"), ".9 .9 .9 1"),
          (("capsule", "0 .10 .12 0 .09 .85", ".07"), ".12 .14 .22 1"), (("capsule", "0 -.10 .12 0 -.09 .85", ".07"), ".12 .14 .22 1"),
          (("capsule", "0 0 .95 0 0 1.30", ".15"), "{shirt}"), (("capsule", "0 .20 1.36 .02 .26 .95", ".05"), "{shirt}"),
          (("capsule", "0 -.20 1.36 .02 -.26 .95", ".05"), "{shirt}"), (("sphere", ".02 .26 .84", ".05"), ".80 .60 .48 1"),
          (("sphere", ".02 -.26 .84", ".05"), ".80 .60 .48 1"), (("capsule", "0 0 1.45 0 0 1.52", ".05"), ".80 .60 .48 1"),
          (("ellipsoid", "0 0 1.64", ".10 .08 .13"), ".80 .60 .48 1"), (("ellipsoid", "-.015 0 1.69", ".105 .09 .11"), ".08 .06 .05 1"))


START, TURNED = (.42, -.265), math.radians(-6.7)   # where the robot stands when the walk begins, after 14 s of settling (2 cm and 0.6 deg of spread)


def parse(text):
    kind, ahead, left, *after = text.split(":")
    if kind not in (*MODELS, "person"):
        raise ValueError("unknown thing " + kind)
    ahead, left = float(ahead), float(left)
    return {"kind": kind, "x": START[0] + ahead * math.cos(TURNED) - left * math.sin(TURNED),
            "y": START[1] + ahead * math.sin(TURNED) + left * math.cos(TURNED), "after_m": float(after[0]) if after else 0.}


def model(name):
    return json.loads((Path(os.environ["HB_SIM_MODELS"]) / (name + ".json")).read_text())


def size(kind):
    if kind == "person":
        return [.20, .60, 1.75]
    name, turn = MODELS[kind]
    x, y, z = model(name)["size"]
    return [y, x, z] if abs(turn) == 90 else [x, y, z]


def physics_xml(things):
    """Plain fixed boxes for the simulator."""
    out = []
    for i, t in enumerate(things):
        sx, sy, sz = size(t["kind"])
        out.append('<body name="hb_way%d" pos="%g %g %g"><geom name="hb_way%d" type="box" size="%g %g %g"/></body>' % (i, t["x"], t["y"], sz / 2, i, sx / 2, sy / 2, sz / 2))
    return "".join(out)


def picture_xml(things, target, dark):
    assets, bodies, folder = [], [], Path(os.environ["HB_SIM_MODELS"])
    for name, kind, x, y in [("way%d" % i, t["kind"], t["x"], t["y"]) for i, t in enumerate(things)] + [("target", "extinguisher", *target)]:
        if kind == "person":
            shirt = ".05 .05 .06 1" if dark else ".25 .42 .62 1"
            parts = "".join('<geom type="%s" %s rgba="%s"/>' % (shape, 'fromto="%s" size="%s"' % (at, r) if shape == "capsule" else 'pos="%s" size="%s"' % (at, r), color.format(shirt=shirt))
                            for (shape, at, r), color in PERSON)
            turn = 180
        else:
            mesh, turn = MODELS[kind]
            parts = ""
            for k, part in enumerate(model(mesh)["parts"]):
                key = "%s_%d" % (name, k)
                assets.append('<mesh name="%s" file="%s" inertia="shell"/>' % (key, folder / part["mesh"]))
                assets.append('<texture name="%s" type="2d" file="%s"/><material name="%s" texture="%s"/>' % (key, folder / part["texture"], key, key) if "texture" in part
                              else '<material name="%s" rgba="%s"/>' % (key, " ".join("%g" % v for v in part["rgba"])))
                parts += '<geom type="mesh" mesh="%s" material="%s"/>' % (key, key)
        a = math.radians(turn) / 2
        bodies.append('<body name="%s" mocap="true" pos="%g %g 0" quat="%g 0 0 %g">%s</body>' % (name, x, y, math.cos(a), math.sin(a), parts))
    # dark: the room of the evening of 2026-12-24, black mats on the floor and along the wall, little light
    floor, wall, light = (".11 .11 .12 1", ".10 .10 .11 1", .35) if dark else (".50 .40 .30 1", ".80 .80 .76 1", .62)
    end = max(4.5, target[0] + 1.5)   # the wall ahead stands behind the target, also for a long walk
    return """<mujoco><compiler angle="radian"/>
  <visual><global offwidth="1280" offheight="1024"/><headlight ambient="%g %g %g" diffuse=".2 .2 .2" specular="0 0 0"/><quality shadowsize="2048"/><map znear=".01" zfar="40"/></visual>
  <asset>%s</asset><worldbody><light pos="1 .5 2.6" dir="0 0 -1" diffuse="%g %g %g" cutoff="88" exponent="0" castshadow="true"/>
  <geom type="plane" size="%g 8 .1" rgba="%s"/><geom type="box" pos="%g 0 .7" size=".05 4 .7" rgba="%s"/><geom type="box" pos="%g 0 1.4" size=".05 4 1.4" rgba=".78 .8 .76 1"/>
  <geom type="box" pos="%g 3 1.4" size="%g .05 1.4" rgba=".78 .8 .76 1"/><geom type="box" pos="%g -3 1.4" size="%g .05 1.4" rgba=".78 .8 .76 1"/>
  %s<camera name="eye0" fovy="90"/><camera name="eye1" fovy="90"/><camera name="eye2" fovy="90"/></worldbody></mujoco>""" % (
        light, light, light, "".join(assets), light, light, light, max(8., end + 1.), floor, end, wall, end + .05, *(((end - 2.5) / 2, (end + 3.5) / 2) * 2), "".join(bodies))


def rotation(q):
    w, x, y, z = q
    return [[1 - 2 * (y * y + z * z), 2 * (x * y - w * z), 2 * (x * z + w * y)], [2 * (x * y + w * z), 1 - 2 * (x * x + z * z), 2 * (y * z - w * x)],
            [2 * (x * z - w * y), 2 * (y * z + w * x), 1 - 2 * (x * x + y * y)]]


class Eye:
    """The robot's camera in the room."""

    def __init__(self, things, target, dark=False):
        os.environ["MUJOCO_GL"] = "egl"
        import cv2
        import mujoco
        import numpy as np
        sys.path[:0] = [p for p in (str(POINTING), str(APP)) if p not in sys.path]
        import vision_geometry
        self.cv2, self.mj, self.np, self.geometry, self.things = cv2, mujoco, np, vision_geometry, things
        calibration = np.load(APP / "data/calibration/r1_camera.npz")
        self.K, self.D = calibration["camera_matrix"], calibration["dist_coeffs"].reshape(-1)
        self.config, self.urdf = json.loads((POINTING / "vision_config.json").read_text()), APP / "assets/R1.urdf"
        self.model = mujoco.MjModel.from_xml_string(picture_xml(things, target, dark))
        self.data = mujoco.MjData(self.model)
        self.gl = mujoco.GLContext(W, SIDE_PX)
        self.gl.make_current()
        self.scene, self.context = mujoco.MjvScene(self.model, maxgeom=2000), mujoco.MjrContext(self.model, mujoco.mjtFontScale.mjFONTSCALE_100)
        mujoco.mjr_setBuffer(mujoco.mjtFramebuffer.mjFB_OFFSCREEN, self.context)
        self.option, self.noise = mujoco.MjvOption(), np.random.default_rng(1)
        self.parts, self.which = self._sides()

    def _sides(self):
        np, D = self.np, self.D
        u, v = np.meshgrid(np.arange(W, dtype=float), np.arange(H, dtype=float))
        x, y = (u - self.K[0, 2]) / self.K[0, 0], (v - self.K[1, 2]) / self.K[1, 1]
        r = np.hypot(x, y)
        t = r.copy()
        for _ in range(12):
            t -= (t * (1 + D[0] * t**2 + D[1] * t**4 + D[2] * t**6 + D[3] * t**8) - r) / (1 + 3 * D[0] * t**2 + 5 * D[1] * t**4 + 7 * D[2] * t**6 + 9 * D[3] * t**8)
        s = np.where(r > 1e-9, np.sin(t) / np.maximum(r, 1e-9), 1.)
        rays, best, which, parts = np.stack([x * s, y * s, np.cos(t)], -1), np.full((H, W), -1.), np.full((H, W), -1), []
        for k, a in enumerate(map(math.radians, SIDES_DEG)):
            turn = np.array([[math.cos(a), 0, math.sin(a)], [0, 1, 0], [-math.sin(a), 0, math.cos(a)]])
            own = rays @ turn
            z, f = np.maximum(own[..., 2], 1e-6), SIDE_PX / 2
            u, v = own[..., 0] / z * f + f - .5, own[..., 1] / z * f + f - .5
            ok = (own[..., 2] > .05) & (u >= 0) & (u <= SIDE_PX - 1) & (v >= 0) & (v <= SIDE_PX - 1) & (own[..., 2] > best)
            best[ok], which[ok] = own[..., 2][ok], k
            parts.append((turn, u.astype(np.float32), v.astype(np.float32)))
        return parts, which

    def in_pelvis(self, qpos):
        """Camera pose in the pelvis frame, head straight ahead: the matrix the robot works out from its joints."""
        q = {"waist_roll_joint": qpos[19], "waist_yaw_joint": qpos[20], "head_pitch_joint": 0., "head_yaw_joint": 0.}
        return self.geometry.waist_transform(q, self.urdf) @ self.geometry.camera_pose(self.urdf, [0., 0.], self.config)

    def outline(self, qpos, thing):
        """The pixel box around a person, inside the picture."""
        np, T, D = self.np, self.in_pelvis(qpos), self.D
        R, (sx, sy, sz) = np.array(rotation(qpos[3:7])), size(thing["kind"])
        world = np.array([[thing["x"] + a * sx / 2, thing["y"] + b * sy / 2, z] for a in (-1, 1) for b in (-1, 1) for z in np.linspace(0, sz, 12)])
        p = ((world - np.array(qpos[:3])) @ R - T[:3, 3]) @ T[:3, :3]
        r = np.maximum(np.hypot(p[:, 0], p[:, 1]), 1e-9)
        t = np.arctan2(r, p[:, 2])
        k = t * (1 + D[0] * t**2 + D[1] * t**4 + D[2] * t**6 + D[3] * t**8) / r
        u, v = np.clip(self.K[0, 0] * p[:, 0] * k + self.K[0, 2], 0, W), np.clip(self.K[1, 1] * p[:, 1] * k + self.K[1, 2], 0, H)
        return tuple(float(x) for x in (u.min(), v.min(), u.max(), v.max()))

    def picture(self, qpos, progress=math.inf):
        np, mj = self.np, self.mj
        for i, t in enumerate(self.things):
            self.data.mocap_pos[i][2] = 0. if progress >= t["after_m"] else -50.
        mj.mj_forward(self.model, self.data)
        T, out = self.in_pelvis(qpos), np.zeros((H, W, 3), np.uint8)
        R = np.array(rotation(qpos[3:7]))
        at, turn = np.array(qpos[:3]) + R @ T[:3, 3], R @ T[:3, :3]
        for k, (side, u, v) in enumerate(self.parts):
            self.data.cam_xpos[k], self.data.cam_xmat[k] = at, (turn @ side @ np.diag([1., -1., -1.])).reshape(-1)
            cam = mj.MjvCamera()
            cam.type, cam.fixedcamid = mj.mjtCamera.mjCAMERA_FIXED, k
            mj.mjv_updateScene(self.model, self.data, self.option, None, cam, mj.mjtCatBit.mjCAT_ALL, self.scene)
            box, flat = mj.MjrRect(0, 0, SIDE_PX, SIDE_PX), np.empty((SIDE_PX, SIDE_PX, 3), np.uint8)
            mj.mjr_render(box, self.scene, self.context)
            mj.mjr_readPixels(flat, None, box, self.context)
            mine = self.which == k
            out[mine] = self.cv2.remap(flat[::-1, :, ::-1], u, v, self.cv2.INTER_LINEAR)[mine]
        return np.clip(out + self.noise.normal(0, 1.5, out.shape), 0, 255).astype(np.uint8)


class SimCamera:
    """Takes the place of obstacle_stop.Camera: the picture is drawn from the pose that travels with the frame."""

    def __init__(self, config):
        scenario = json.loads(os.environ["HB_SIM_SCENARIO"])
        self.start, self.way, self.shown = scenario["start"], scenario["way"], 0
        self.eye = Eye(self.way["things"], scenario["object"][:2], self.way["dark"])
        sys.path[:0] = [str(APP / "experiments/r1_object_grounding/p4_search")]
        import front_gate
        self.detector = front_gate.Yolo26Detector(os.environ["HB_SIM_YOLO"], threads=6)
        self.detector.everything(self.eye.np.zeros((H, W, 3), self.eye.np.uint8), [.35] * len(self.detector.names))   # the first run is slow

    def look(self, header, _jpeg, _poses):
        from ai_modules.navigation.obstacle_stop import MIN_SCORE
        from ai_modules.vision.range_calibration import ground_plane_distance
        q = header["sim_snapshot"]["qpos"]
        image, T = self.eye.picture(q, math.dist(q[:2], self.start)), self.eye.in_pelvis(q)
        if self.way.get("save"):
            self.shown += 1
            self.eye.cv2.imwrite("%s/%03d_%.3f.jpg" % (self.way["save"], self.shown, header["local_requested_monotonic_s"]), image)

        def floor(x, y):
            g = ground_plane_distance((x, y), self.eye.K, self.eye.D, T, imu_quaternion_wxyz=q[3:7])
            return tuple(g["point_body_m"][:2]) if g["status"] == "estimated" else None
        progress = math.dist(q[:2], self.start)
        people = [self.eye.outline(q, t) for t in self.way["things"] if t["kind"] == "person" and progress >= t["after_m"]]
        found = [f for f in self.detector.everything(image, [MIN_SCORE] * len(self.detector.names)) if not any(self._inside(f[1], p) for p in people)]
        return found + [(.6, p, "person") for p in people if p[2] - p[0] > 8], (W, H), floor

    @staticmethod
    def _inside(box, person):
        return person[0] - 20 < (box[0] + box[2]) / 2 < person[2] + 20 and box[2] - box[0] < 1.3 * (person[2] - person[0])


def watch(config, frames, poses, seen, cancel):
    from ai_modules.navigation import obstacle_stop
    obstacle_stop.watch(config, frames, poses, seen, cancel, camera=SimCamera)


def clearance(scene, trace, count):
    """For every thing in the way: the smallest distance to the robot in metres (0 = touched), and the distance at the end."""
    import mujoco
    import numpy as np
    model = mujoco.MjModel.from_xml_path(str(scene))
    data, out = mujoco.MjData(model), []
    robot = [g for g in range(model.ngeom) if model.body_rootid[model.geom_bodyid[g]] == model.body("pelvis").id and model.geom_contype[g]]

    def gap(row, thing):
        data.qpos[:] = row[2:33]
        mujoco.mj_kinematics(model, data)
        return min(mujoco.mj_geomDistance(model, data, g, thing, 3., np.zeros(6)) for g in robot)
    for i in range(count):
        thing = model.geom("hb_way%d" % i).id
        gaps = [gap(row, thing) for row in trace[::10]]
        out.append({"nearest_m": round(max(0., min(gaps)), 3), "end_m": round(gap(trace[-1], thing), 3)})
    return out
