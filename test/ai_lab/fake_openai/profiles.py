"""Seeded provider-only timings in milliseconds for paired lab runs."""
import math
import random
from collections.abc import Mapping
from types import MappingProxyType

from .core import DelayProfile, PROVIDER_FIELDS


def lognormal_ms(p50: float, p95: float, rng: random.Random) -> float:
    mu = math.log(p50)
    sigma = math.log(p95 / p50) / 1.6448536269514722
    return rng.lognormvariate(mu, sigma)


_SWEEPS = {
    "vad_sweep": ("commit_ms", (500, 800, 900, 1000, 1100, 1500, 1800)),
    "tool_sweep": ("tool_ms", (0, 200, 500, 1000)),
    "grounding_sweep": ("grounding_ms", (0, 500, 2720, 3520)),
    "transcript_sweep": ("transcript_ms", (0, 80, 300, 800)),
    "tts_sweep": ("tts_ms", (0, 150, 300, 600)),
    "fault": ("fault", ("timeout", "malformed_json", "disconnect", "duplicate_event", "cancel_before_commit")),
}


def make_schedule(seed: int, count: int, profile: str) -> list[Mapping]:
    """Generate immutable rows to share between the A and B variants."""
    if profile not in ("zero", "reference") and profile not in _SWEEPS:
        raise ValueError("unknown simulator timing profile")
    rng = random.Random(seed)
    defaults = DelayProfile().with_provider_ms(0) if profile == "zero" else DelayProfile()
    result = []
    for index in range(count):
        row = {name: getattr(defaults, name) for name in PROVIDER_FIELDS}
        if profile == "reference":
            # Draw the transcript and first text together from the same turn.
            row["transcript_ms"], row["answer_ms"] = rng.choice(_REALTIME_MS)
            row["grounding_ms"] = rng.choice(_GROUNDING_MS)
        elif profile in _SWEEPS:
            field, values = _SWEEPS[profile]
            row[field] = values[index % len(values)]
        result.append(MappingProxyType(row))
    return result


# SAVED_PROVIDER_DATA: V06 full PTT sentence results, relative to commit.
# SHA256 of concatenated results.json files in sorted path order:
# 44c61e0d1769f8de2c41bcbba14e89ddcbadc99578eb37424ad9e35b88999fed
_REALTIME_MS = ((544, 710), (546, 1158), (541, 764), (810, 704), (665, 754), (578, 620), (805, 728),
 (639, 1187), (654, 623), (570, 869), (845, 533), (827, 785), (833, 606), (569, 872),
 (556, 862), (832, 742), (552, 1082), (565, 806), (623, 1073), (562, 770), (746, 1024),
 (566, 1259), (731, 786), (656, 712))

# SAVED_PROVIDER_DATA: P03/cloud_raw.json, answers[].latency_s.
# SHA256: d72fd14aa60798296b4a393619813959d413d440e3465447853de11a3850bcd8
_GROUNDING_MS = (
    3304, 4082, 3196, 3156, 2407, 2343, 2711, 2688, 4005, 3834, 2931, 2261,
    2366, 2624, 2705, 2831, 2751, 2777, 2617, 2673, 3068, 2898, 3419, 2887,
    2994, 2832, 3214, 2717, 3259, 2778, 2725, 2988, 2669, 2563, 3101, 2397,
    2464, 2444, 2550, 2383, 2233, 2312, 2225, 2157, 2623, 2368, 3523, 2657,
    2769, 2366, 2810, 2318, 2189, 2223, 2783, 2483, 2752, 2386, 2803, 2734,
    2469, 2363, 2421, 2853, 2578, 2774, 2347, 2427, 2557, 2636, 2728, 2171,
    2519, 2357, 2913, 2158, 2552, 2493, 2801, 2398, 2630, 2720, 2662, 2435,
    1835, 2270, 2342, 2184, 2291, 2377, 2724, 1980, 2724, 2010, 2396, 2326,
    2538, 2618, 2407, 3293, 2999, 1906, 3291, 3046, 3590, 3664, 3643, 3521,
    3327, 3150, 3220, 3351, 3201, 3381, 3039, 3102, 3574, 3271, 3449, 3051,
    2726, 2519, 2256, 2828, 2603, 2277, 2951, 2449, 2382, 2739, 2788, 2854,
    2203, 2985, 3139, 2869, 2732, 2335, 1907, 2491, 2043, 2791, 1875, 3049,
    3074, 3250, 3463, 3230, 3109, 3449,
)
