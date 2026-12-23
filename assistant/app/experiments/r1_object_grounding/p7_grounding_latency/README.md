# P7: grounding latency vs accuracy

Question: can the OpenAI grounding call (about 6 s of every find/point view on 2026-12-18) be made faster
without moving the box the robot points at?

Setup: saved robot views (`capture/frame.jpg`, query, and the box the live run used) are sent again with
the production settings (`baseline`) and with one setting changed per variant (`config.json`). Read-only:
no robot I/O or motion; each call is a paid request. Compared per variant: latency (median, p90), decision
agreement with the live run, and the angle between bbox-centre optical rays (camera calibration).
`baseline` against the live run is the noise floor of the model itself.

Run on the robot (key from the service environment, never printed):

```bash
sudo bash -c 'set -a; . /etc/hb/stack.env; set +a; exec sudo -E -u unitree \
  /home/unitree/HB/object_search/.venv/bin/python \
  /home/unitree/HB/assistant/app/experiments/r1_object_grounding/p7_grounding_latency/run.py \
  --output /home/unitree/hb_assistant/runs/p7_grounding_latency/$(date +%Y%m%dT%H%M%S)'
```

Outputs: `resolved_config.json` (variants, views with frame SHA-256), `calls.jsonl`, `summary.json`,
`command.txt`. A variant is a candidate only if it meets `accept` and stays within the baseline noise;
the production config is not changed by this experiment.

Limitation: the reference box is itself one model sample, not ground truth; views come from one room.

## Result 2026-12-18 (exploratory: 10 views from 5 voice searches in one room, 1 repeat)

Runs on the robot: `~/hb_assistant/runs/p7_grounding_latency/20261218T193947` (4 variants) and
`20261218T194236_none` (effort_none + baseline).

| Variant | Median / p90 ms | Input tokens | Decision agreement | Centre error median / p90 |
|---|---|---|---|---|
| baseline (run 1) | 3480 / 5166 | 1545 | 0.8 | 0.02 / 0.04 deg |
| baseline (run 2) | 3791 / 5178 | 1545 | 1.0 | 0.08 / 0.20 deg |
| detail_low | 3649 / 7295 | 613 | 0.8 | 0.15 / 0.30 deg |
| edge_768 | 3224 / 5523 | 843 | 0.9 | 0.13 / **46 deg** (other object chosen once) |
| effort_minimal, effort_none | HTTP 400 (not supported by gpt-6.1-sol) | | | |

Observation: latency follows output length, not image size: 32-58 output tokens took 2.7-3.9 s,
130-248 tokens (ask/candidates) 5-10.7 s; cutting input tokens 60% (detail_low) did not shorten the
median. 87 live calls on 2026-12-08..18: median 3987 ms, all prompt-cache misses.

Conclusion: no tested setting is faster beyond the run-to-run spread; edge_768 once chose a different
object. Production config unchanged. Untested levers: a different (faster) model, shorter structured
output. The ambiguous views (ask vs selected) differ between repeats of the same setting too.
