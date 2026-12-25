#!/usr/bin/env python3
"""Tạo 10 cử chỉ nhỏ khi trò chuyện cho Unitree R1, có biến đổi biên độ, tốc độ và trái/phải trong giới hạn đã kiểm.

  python3 tools/make_manners.py OUT                  10 động tác chuẩn (npz)
  python3 tools/make_manners.py OUT --bien-the 5     thêm 5 biến thể ngẫu nhiên của mỗi động tác
  python3 tools/make_manners.py OUT --bo 3           bộ cho robot (policies/gestures/tro_chuyen): 3 bản mỗi động tác, tên listen_, think_, talk_
  python3 tools/make_manners.py OUT --noi 20 --seed 3   một chuỗi nói chuyện khoảng 20 giây

Định dạng giống controller/policies/gestures: fps (1,), joint_pos (N, 24), head_pos (N, 2) = lệnh (pitch, yaw), rad.
Cần numpy và make_manners_source.npz (hai đoạn ghi thật) nằm cạnh tệp này.
"""
import argparse
from pathlib import Path
import numpy as np

FPS, DT = 50., .02
DEF = np.array([.35, .18, 0, .87, 0, .35, -.18, 0, .87, 0])
STAND = np.array([-.1, 0, 0, .3, -.2, 0, -.1, 0, 0, .3, -.2, 0, 0, 0, *DEF])
SIGN = np.array([1, -1, -1, 1, -1.])                      # một tay sang tay kia
LOW = np.array([-3.1416, -.22689, -1.9199, -.97564, -1.9199, -3.1416, -2.47849, -1.9199, -.97564, -1.9199])
HIGH = np.array([2.0944, 2.4784, 1.9199, 2.1852, 1.9199, 2.0944, .2268, 1.9199, 2.1852, 1.9199])
MARGIN, V_MAX, A_MAX = .15, 2.2, 12.                      # rad, rad/s, rad/s2. Trần của run_r1 là 4 và 14
HEAD_CMD = np.array([[-.14, .64], [-.60, .40]])           # RobotSpec: pitch -0.14..0.64, yaw -0.65..0.44
HEAD_AIM = np.array([[-.13, .34], [-.38, .36]])           # góc đầu thật sự muốn tới
HEAD_RATE, HEAD_TAU = 1.4, np.array([.5, .1])             # kd/kp của khớp đầu trong audio.yaml (10/20 và 1/10)
AMP, SPEED, AMP_CHIN = (.80, 1.10), (.88, 1.12), (.85, 1.0)                     # khoảng biến đổi đã kiểm va chạm
SRC = np.load(Path(__file__).with_name("make_manners_source.npz"))

ease = lambda u: (lambda u: u ** 3 * (10 - 15 * u + 6 * u * u))(np.clip(u, 0, 1))


def path(keys, t, late=0.):
    """Qua các mốc (giây, giá trị...) bằng chuyển động minimum jerk. late: trễ thêm của từng cột."""
    keys = [np.atleast_1d(np.asarray(k, float)) for k in keys]
    T, V = np.array([k[0] for k in keys]), np.array([k[1:] for k in keys])
    late = np.broadcast_to(late, V.shape[1])
    out = np.tile(V[0], (len(t), 1))
    for j in range(V.shape[1]):
        for k in range(len(T) - 1):
            out[:, j] += (V[k + 1, j] - V[k, j]) * ease((t - late[j] - T[k]) / (T[k + 1] - T[k]))
    return out


def smooth(x, sigma_s):
    n = int(4 * sigma_s / DT); k = np.exp(-.5 * (np.arange(-n, n + 1) * DT / sigma_s) ** 2); k /= k.sum()
    p = np.pad(x, ((n, n), (0, 0)), mode="edge")
    return np.stack([np.convolve(p[:, j], k, "valid") for j in range(x.shape[1])], 1)


def record(name, a, b, t, begin, seconds):
    """Đoạn ghi thật từ giây a tới b, đứng ở a trước `begin`, đi hết trong `seconds` giây."""
    q, f = SRC[name], float(SRC[name + "_fps"]); u = a + (b - a) * np.clip((t - begin) / seconds, 0, 1)
    # vào và ra đoạn ghi êm: thời gian của đoạn ghi cũng tăng và giảm dần
    u = smooth(u[:, None], .12)[:, 0]
    return np.stack([np.interp(u, np.arange(len(q)) / f, q[:, j]) for j in range(10)], 1)


LATE = np.array([0, .02, .05, .08, .14])                  # vai đi trước, khuỷu rồi cổ tay theo sau
RIGHT = lambda *v: np.array(v) - DEF[5:]


class Make:
    """Trả về (độ lệch tay so với thế đứng, góc đầu mong muốn). r: nhiễu nhỏ cho mốc, 0 = bản chuẩn."""

    def __init__(self, rng=None):
        self.rng = rng

    def j(self, x, s):
        return x if self.rng is None else x + self.rng.uniform(-s, s)

    def life(self, t, size, columns):
        """Dao động rất nhỏ khi giữ tư thế, để không đứng cứng."""
        r = self.rng or np.random.default_rng(7); w = ease(t / .8) * ease((t[-1] - t) / .8)
        return np.stack([w * size * (np.sin(2 * np.pi * (r.uniform(.22, .38) * t + r.random())) + .5 * np.sin(2 * np.pi * (r.uniform(.5, .8) * t + r.random()))) for _ in range(columns)], 1)

    def head(self, t, *keys):
        return path([(k[0], *(self.j(v, .015) if v else v for v in k[1:])) for k in keys], t)

    def gat_nhe(self):
        t = np.arange(0, 2.1, DT)
        return 0, self.head(t, (.1, 0, 0), (.72, .22, .03), (.80, .22, .03), (1.75, 0, 0))

    def gat_doi(self):
        t = np.arange(0, 3.0, DT)
        return 0, self.head(t, (.1, 0, 0), (.68, .19, -.02), (1.28, .04, -.02), (1.80, .15, -.03), (2.75, 0, 0))

    def chu_y(self):
        t = np.arange(0, 3.6, DT)
        return 0, self.head(t, (.1, 0, 0), (.95, .09, .27), (2.35, .07, .24), (3.35, 0, 0)) + self.life(t, .008, 2)

    def nghi_nhin_len(self):
        t = np.arange(0, 3.9, DT)
        return 0, self.head(t, (.1, 0, 0), (1.05, -.12, -.33), (2.0, -.12, -.27), (2.6, -.11, -.29), (3.6, 0, 0)) + self.life(t, .006, 2) * [.3, 1]

    def nghi_nhin_xuong(self):
        t = np.arange(0, 4.2, DT)
        return 0, self.head(t, (.1, 0, 0), (1.25, .29, .07), (2.1, .27, .09), (3.2, -.05, .02), (3.95, 0, 0)) + self.life(t, .006, 2)

    def nghi_tay_cam(self):
        t = np.arange(0, 5.0, DT); arm = np.zeros((len(t), 10)); top = RIGHT(-.68, -.17, .60, -.62, -.8)
        w = path([(.25, 0), (1.55, 1), (3.35, 1), (4.75, 0)], t, 0)[:, 0]
        for j in range(5):
            arm[:, 5 + j] = top[j] * path([(.25, 0), (1.55, 1), (3.35, 1), (4.75, 0)], t, LATE[j])[:, 0]
        arm[:, 5:] += self.life(t, .012, 5) * w[:, None]; arm[:, 3] -= .06 * w
        return arm, self.head(t, (.1, 0, 0), (1.15, .03, .26), (2.3, .06, .21), (3.4, .05, .24), (4.5, 0, 0)) + self.life(t, .006, 2)

    def nhan_mot_tay(self):
        t = np.arange(0, 3.7, DT); arm = np.zeros((len(t), 10)); up, down = RIGHT(-.12, -.22, .02, -.08, .5), RIGHT(-.02, -.24, -.05, .24, .55)
        small = up + (down - up) * self.j(.62, .12)
        arm[:, 5:] = path([(.15, *np.zeros(5)), (.95, *up), (1.35, *down), (1.82, *(up * .97)), (2.22, *small), (3.45, *np.zeros(5))], t, LATE)
        arm[:, 3] -= .10 * path([(.3, 0), (1.2, 1), (2.2, 1), (3.3, 0)], t)[:, 0]
        return smooth(arm, .05), self.head(t, (.1, 0, 0), (.85, 0, -.05), (1.38, .09, -.06), (1.85, .02, -.05), (2.3, .07, -.03), (3.2, 0, 0))

    def hai_tay_mo(self):
        t = np.arange(0, 4.3, DT); w = path([(.1, 0), (1.35, 1), (2.75, 1), (4.05, 0)], t)
        arm = (record("noichuyen", 13.62, 14.42, t, .75, 1.45) - DEF) * .92 * w
        arm[:, 5:] = np.roll(arm[:, 5:], 3, 0)            # tay phải sau tay trái 0.06 giây
        return smooth(arm, .06), self.head(t, (.1, 0, 0), (1.1, .07, .04), (2.0, -.03, 0), (2.7, .05, -.04), (3.8, 0, 0))

    def luan_phien(self):
        t = np.arange(0, 5.9, DT); w = path([(.1, 0), (1.15, 1), (4.45, 1), (5.65, 0)], t)
        arm = (record("tay_noichuyen", 10.62, 14.1, t, .8, 3.9) - DEF) * np.array([.85, 1, .62, .85, 1] * 2) * w
        return smooth(arm, .07), self.head(t, (.1, 0, 0), (1.5, .03, -.12), (2.5, .05, -.09), (3.8, .03, .12), (4.5, .06, .08), (5.4, 0, 0))

    def giai_thich(self):
        t = np.arange(0, 4.7, DT); arm = np.zeros((len(t), 10))
        a, b, c = RIGHT(-.32, -.17, .24, -.02, .8), RIGHT(-.40, -.24, -.20, .02, 1.15), RIGHT(-.33, -.25, -.24, .17, 1.05)
        arm[:, 5:] = path([(.15, *np.zeros(5)), (1.15, *a), (2.0, *b), (2.5, *c), (3.1, *(b * .98)), (4.45, *np.zeros(5))], t, LATE)
        arm[:, :5] = path([(.4, *np.zeros(5)), (1.5, -.16, .02, -.05, -.24, 0), (3.0, -.14, .02, -.05, -.20, 0), (4.3, *np.zeros(5))], t)
        return smooth(arm, .05), self.head(t, (.1, 0, 0), (1.1, .06, -.07), (1.95, .03, -.04), (2.5, .17, -.02), (3.15, .02, 0), (4.0, 0, 0))


# số, tên tệp, hàm, tên tiếng Việt, khi dùng
MOTIONS = [(1, "gat_nhe", "Gật nhẹ", "nghe"), (2, "gat_doi", "Gật nhẹ hai cái", "nghe"), (3, "chu_y", "Nghiêng nhẹ, chú ý", "nghe"),
           (4, "nghi_nhin_len", "Nhìn lên suy nghĩ", "nghi"), (5, "nghi_nhin_xuong", "Nhìn xuống rồi ngẩng lên", "nghi"), (6, "nghi_tay_cam", "Đưa tay gần cằm suy nghĩ", "nghi"),
           (7, "nhan_mot_tay", "Nhấn nhẹ một tay", "noi"), (8, "hai_tay_mo", "Hai tay mở nhẹ", "noi"), (9, "luan_phien", "Hai tay luân phiên", "noi"), (10, "giai_thich", "Giải thích kèm gật đầu", "noi")]


def head_command(aim, follow=True):
    """Lệnh đầu để khớp (giảm chấn lớn, theo chậm kd/kp giây) đi gần đường mong muốn. Trả về lệnh và góc dự đoán."""
    aim = np.clip(aim, *HEAD_AIM.T); cmd = np.zeros_like(aim); real = np.zeros_like(aim); c, q = np.zeros(2), np.zeros(2)
    speed = np.gradient(aim, DT, axis=0)
    for i in range(len(aim)):
        want = np.clip(aim[i] + (HEAD_TAU * speed[i] + .35 * (aim[i] - q) if follow else 0), *HEAD_CMD.T)
        c = c + np.clip(want - c, -HEAD_RATE * DT, HEAD_RATE * DT)
        q = q + (c - q) * (1 - np.exp(-DT / HEAD_TAU)); cmd[i], real[i] = c, q
    w = ease((np.arange(len(cmd))[::-1] * DT) / .25)[:, None]
    return smooth(cmd, .03) * w, real


def warp(x, speed):
    n = int(round((len(x) - 1) / speed)) + 1
    return np.stack([np.interp(np.linspace(0, len(x) - 1, n), np.arange(len(x)), x[:, j]) for j in range(x.shape[1])], 1)


def build(name, amp=1., speed=1., mirror=False, rng=None):
    arm, head = getattr(Make(rng), name)()
    arm = np.zeros((len(head), 10)) + arm
    arm, head = warp(arm * amp, speed), warp(head * (1 + .8 * (amp - 1)), speed)
    if mirror:
        arm = np.concatenate([arm[:, 5:] * SIGN, arm[:, :5] * SIGN], 1); head = head * [1, -1]
    return arm, head


def check(arm, cmd):
    q = arm + DEF; v = np.gradient(q, DT, axis=0); a = np.gradient(v, DT, axis=0)
    out = dict(margin=float(np.minimum(q - LOW, HIGH - q).min()), v=float(abs(v).max()), a=float(abs(a).max()), head_v=float(abs(np.gradient(cmd, DT, axis=0)).max()))
    ok = out["margin"] >= MARGIN - 1e-6 and out["v"] <= V_MAX and out["a"] <= A_MAX and (cmd >= HEAD_CMD[:, 0] - 1e-6).all() and (cmd <= HEAD_CMD[:, 1] + 1e-6).all() and out["head_v"] <= 1.5
    ok = ok and abs(arm[[0, -1]]).max() < 5e-3 and abs(cmd[[0, -1]]).max() < 5e-3
    return ok, out


def save(path_, arm, cmd):
    q = np.tile(STAND, (len(arm), 1)); q[:, 14:] += arm
    np.savez(path_, fps=np.array([FPS], np.float32), joint_pos=q.astype(np.float32), head_pos=cmd.astype(np.float32))


def variant(name, rng):
    for _ in range(50):
        arm, head = build(name, rng.uniform(*(AMP_CHIN if name == "nghi_tay_cam" else AMP)), rng.uniform(*SPEED), bool(rng.integers(2)), rng); cmd, real = head_command(head)
        if check(arm, cmd)[0]: return arm, head, cmd
    raise RuntimeError("no variant of %s within the limits" % name)


def talk(seconds, rng, names=("nhan_mot_tay", "hai_tay_mo", "luan_phien", "giai_thich"), overlap=.55):
    """Nối các động tác nói: động tác sau bắt đầu khi động tác trước đang hạ tay, không lặp liền nhau, thỉnh thoảng nghỉ tay."""
    arm, head, last = np.zeros((1, 10)), np.zeros((1, 2)), None
    order = []
    while len(arm) * DT < seconds - 2.5:
        name = rng.choice([n for n in names if n != last]); last = name; a, h, _ = variant(name, rng); order.append((round(len(arm) * DT, 1), str(name)))
        gap = 0 if rng.random() < .7 else rng.uniform(.4, 1.); k = int(overlap / DT) if len(arm) > 1 else 0
        if gap: k = -int(gap / DT)
        start = len(arm) - k; n = start + len(a); A, H = np.zeros((n, 10)), np.zeros((n, 2))
        A[:len(arm)] += arm; H[:len(head)] += head; A[start:] += a; H[start:] += h; arm, head = A, H
    return arm, head, head_command(head)[0], order


if __name__ == "__main__":
    p = argparse.ArgumentParser(); p.add_argument("out", type=Path); p.add_argument("--bien-the", type=int, default=0); p.add_argument("--bo", type=int, default=0); p.add_argument("--noi", type=float); p.add_argument("--seed", type=int, default=1)
    a = p.parse_args(); a.out.mkdir(parents=True, exist_ok=True); rng = np.random.default_rng(a.seed)
    if a.bo:
        when = {"nghe": "listen", "nghi": "think", "noi": "talk"}
        use = [(name, when[w]) for _, name, _, w in MOTIONS] + [("gat_nhe", "talk"), ("chu_y", "talk")]   # khi nói cũng có lúc chỉ gật
        for name, state in use:
            for i in range(a.bo):   # bản đầu là bản chuẩn đã được duyệt
                arm, head, cmd = variant(name, rng) if i else (*build(name), head_command(build(name)[1])[0]); save(a.out / ("%s_%s_%d.npz" % (state, name, i + 1)), arm, cmd)
        raise SystemExit
    if a.noi:
        arm, head, cmd, order = talk(a.noi, rng); ok, n = check(arm, cmd); print(ok, n, order)
        if not ok: raise SystemExit("ngoài giới hạn")
        save(a.out / ("11_noi_%d_giay.npz" % round(a.noi)), arm, cmd); raise SystemExit
    for k, name, title, when in MOTIONS:
        arm, head = build(name); cmd, real = head_command(head); ok, n = check(arm, cmd)
        print("%2d %-16s %.1fs ok=%s %s | dau muon %s that %s" % (k, name, len(arm) * DT, ok, {x: round(y, 2) for x, y in n.items()}, np.r_[head.min(0), head.max(0)].round(2), np.r_[real.min(0), real.max(0)].round(2)))
        if not ok: raise SystemExit("ngoài giới hạn")
        save(a.out / ("%02d_%s.npz" % (k, name)), arm, cmd)
        for i in range(a.bien_the):
            arm, head, cmd = variant(name, rng); save(a.out / ("%02d_%s_v%d.npz" % (k, name, i + 1)), arm, cmd)
