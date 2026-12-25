"""One short straight walk of an asked length, forward or backward, over APV1.

Open loop: the length is commanded speed times time. So it is short and slow, and only for a walk that a person ordered and
confirmed. Forward the obstacle watch looks at the way (`look`) and ends the walk; backward nothing does. The controller keeps the heading and all its gates: the stick, START, the emergency stop, a
fall or 100 ms without a command end the walk there, and this side never opens it again by itself.
"""
import math
import time

LIMITS = {"forward": {"length_m": (.2, 1.), "speed_mps": .30, "accel_mps2": .25, "sign": 1.},
          "backward": {"length_m": (.2, .5), "speed_mps": .20, "accel_mps2": .15, "sign": -1.}}
# Forward the policy goes the commanded distance. Backward it stands still below about .12 m/s and then goes about two thirds of the
# speed: 0.50 m commanded were 0.27 m in MuJoCo. So the walk ends from LEAST_MPS instead of fading out. EXTRA could command more than
# was asked, but EXTRA_MAX_M is also how much too far a robot goes that follows perfectly, and nothing looks behind it. It stays 0
# until the distance was measured backwards on the robot: forward the real one went about 30 % too far on 2026-12-23, not too short.
LEAST_MPS = {"forward": 0., "backward": .12}
EXTRA = {"forward": (0., 0.), "backward": (.08, .5)}   # metres, and per asked metre
EXTRA_MAX_M = 0.
PERIOD_S = .05
ACK_MARGIN_S = .002   # the owner counts from its own receipt, which is before the ACK arrives


def check(direction, length_m):
    if direction not in LIMITS:
        raise ValueError("unknown direction")
    low, high = LIMITS[direction]["length_m"]
    if type(length_m) not in (int, float) or not math.isfinite(length_m) or not low <= length_m <= high:
        raise ValueError("length outside %.1f..%.1f m" % (low, high))


def commanded(direction, length_m):
    """The distance to command for an asked one."""
    fixed, part = EXTRA[direction]
    return length_m + min(EXTRA_MAX_M, fixed + part * length_m)


def next_speed(limits, speed, left_m, since_ack_s, least_mps=0.):
    """Magnitude of the next command: up by the slew that the owner allows, down in time to end at the asked length."""
    up = speed + limits["accel_mps2"] * max(0., min(since_ack_s - ACK_MARGIN_S, PERIOD_S))
    return max(0., min(limits["speed_mps"], up, math.sqrt(least_mps ** 2 + 2 * limits["accel_mps2"] * max(0., left_m))))


def walk(apv, direction, length_m, cancel, clock=time.monotonic, look=None):
    """Commands the walk on an open APV session, which the caller closes. Raises when the owner refuses a command.
    `look`(now, speed) says why the walk has to end at once, or None."""
    ended = None
    check(direction, length_m)
    limits, asked_m, length_m = LIMITS[direction], length_m, commanded(direction, length_m)
    began = acked = counted = clock()
    done = speed = 0.
    longest_s = length_m / limits["speed_mps"] + 2 * limits["speed_mps"] / limits["accel_mps2"] + 2.
    while not cancel.is_set() and clock() - began < longest_s:
        now = clock()
        done, counted = done + speed * (now - counted), now   # the last speed goes on while the next command is on its way
        ended = look(now, speed) if look else None
        if ended:
            break
        speed = next_speed(limits, speed, length_m - done, now - acked, LEAST_MPS[direction])
        if length_m - done < max(.005, LEAST_MPS[direction] * PERIOD_S):   # one more command would go too far
            break
        acked = apv.send(2, limits["sign"] * speed, 0.)["received_monotonic_s"]
        cancel.wait(max(0., now + PERIOD_S - clock()))
    return {"asked_m": asked_m, "commanded_m": round(done, 3), "seconds": round(clock() - began, 2), "complete": not ended and length_m - done < .05, **(ended or {})}
