"""Coming closer changes the view of an object. The tracker keeps the same object, and still refuses another one. Drawn pictures only."""
import json
from pathlib import Path
import sys

import pytest

np, cv2 = pytest.importorskip("numpy"), pytest.importorskip("cv2")
ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "assistant/app"))
from ai_modules.vision import feature_target  # noqa: E402

TRACKER = json.loads((ROOT / "assistant/config/approach.json").read_text())["tracker"]
W, H, OBJECT = 80, 160, (300, 200)


def texture(seed, shape=(H, W), size=6):
    rng = np.random.default_rng(seed)
    small = rng.integers(20, 235, (shape[0] // size + 2, shape[1] // size + 2)).astype(np.uint8)
    return cv2.resize(small, (shape[1], shape[0]), interpolation=cv2.INTER_CUBIC)


def frame(k, seed=1):
    """The object after `k` steps: larger, lower part stretched and leaning, as seen from nearer and above."""
    grow, lean = 1 + .012 * k, .0075 * k
    corners = np.float32([[0, 0], [W, 0], [W, H], [0, H]])
    x, y = OBJECT
    seen = np.float32([[x + 30 * lean, y + 210 * lean], [x + W * grow, y + 210 * lean], [x + W * grow, y + H * grow], [x - 30 * lean, y + H * grow]])
    picture = cv2.resize(texture(99, (480, 640), 40), (640, 480)) // 4 + 60
    warp = cv2.getPerspectiveTransform(corners, seen)
    mask = cv2.warpPerspective(np.full((H, W), 255, np.uint8), warp, (640, 480))
    picture[mask > 127] = cv2.warpPerspective(texture(seed), warp, (640, 480))[mask > 127]
    return cv2.cvtColor(picture, cv2.COLOR_GRAY2BGR)


def follow(steps):
    target = feature_target.FeatureTarget(TRACKER, frame(0), (OBJECT[0], OBJECT[1], OBJECT[0] + W, OBJECT[1] + H))
    results = []
    for k in range(1, steps):
        results.append(target.observe(frame(k), 10 + k / 6, 10 + k / 6 + .02)[0])
        if results[-1]["status"] == "lost":
            break
    return target, results


def below_the_floor(results):
    return next(k for k, r in enumerate(results) if r["seed_template_score"] is not None and r["seed_template_score"] < TRACKER["seed_floor_score"])


def test_the_same_object_seen_from_nearer_and_above_is_kept():
    _, results = follow(50)
    first = below_the_floor(results)   # here the walk ended before
    assert results[first]["status"] == "tracked" and results[first]["seed_view_score"] >= feature_target.VIEW_SCORE


def test_the_floor_still_holds_when_the_first_picture_does_not_fit_either(monkeypatch):
    monkeypatch.setattr(feature_target.FeatureTarget, "view_score", lambda *a: feature_target.VIEW_SCORE - .01)
    _, results = follow(50)
    assert results[-1]["status"] == "lost" and results[-1]["reason"] == "appearance_mismatch"


@pytest.mark.parametrize("seed", range(2, 14))
def test_another_object_at_the_same_place_does_not_fit(seed):
    target, _ = follow(12)
    score = target.view_score(cv2.cvtColor(frame(12, seed), cv2.COLOR_BGR2GRAY), target.cumulative)
    assert score is None or score < feature_target.VIEW_SCORE


def test_the_plain_floor_is_unchanged():
    assert TRACKER["seed_floor_score"] == .3
