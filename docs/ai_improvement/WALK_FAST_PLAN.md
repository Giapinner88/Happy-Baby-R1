# W2/W4 — Final architecture decision

Astra 6.3 (high), 2026-12-22. This file overrides the detailed draft (`benchmarks/FIX/W2/PLAN_DETAIL.md` in the asset folder on the train host); section numbers below refer to that draft. Aliases: `A`=`assistant/app/ai_modules`, `P6`=`assistant/app/experiments/r1_object_grounding/p6_robot_local`, `R`=`assistant/runtime/r1_assistant`, `K`=`assistant/config`, `C`=`controller/src`, `M`=`test/ai_lab/mujoco_loop`, `L`=`test/ai_lab/tests`.

**Superseded in part by D37 (2026-12-22).** `RollingApproach` now corrects range and heading while it walks and is the only walk. The switches of A7 and C2, `strict_loss_stop`, the weak budget, the 2 m leg cap and the 118-trial matrix below are historical. The current matrix is `M/run_w2_matrix.py`.

**Approve a reduced implementation.** One stationary measurement plans the entire leg. The camera supervises motion, T3 corrects heading, and a fresh stationary measurement decides arrival. Keep the existing hardware path unchanged until validation.

## 1. Rulings

The replacement text below is authoritative for implementation.

| ID | Ruling | Replacement text |
|---|---|---|
| A1 | **Yes** | Supersede D31's reversal metric with `yaw_reversals_gt_1deg`. Mean ≤3.2. Retain the original metric for reporting. |
| A2 | **Yes** | The 1.00 s limit ends at cessation of forward commands. Reserve braking distance within the 0.40 m budget. Measure actual travel through stopping in simulation. |
| A3 | **No** | Remove vendor odometry from W2. Use acknowledged command integration for planning and budgeting only. |
| A4 | **Yes** | Command zero directly at the braking trigger. Maintain zero during settling and remeasurement. |
| A5 | **Yes** | Use one bounded local template matcher for both WEAK evidence and stationary reseeding. |
| A6 | **No** | Delete additional cloud grounding inside W2. Failed local identification returns control to existing T5 recovery. |
| A7 | **Yes** | Add `approach_high_speed_enabled=false`. Legacy receiver retains 0.20/0.20 limits. W4 uses 0.40/0.30. |
| A8 | **Yes** | Offline braking reserve `B(v)=0.136*(v/0.40)^2+0.15*v+0.05` metres. At cruise, B=0.246 m. Recalibrate before hardware release. |
| A9 | **No** | Replace the single terminal camera timeout with C7. |
| A10 | **No** | Run 118 integration trials. Retain the larger statistical campaign as a separate release requirement. |
| C1 | **Yes, qualified** | Drop all odometry work. Integrate every accepted forward command, including the ramp. Five tape ratios reaching 1.01 disprove the claimed upper bound. Budget WEAK using `1.05*commanded_since_capture+B(v)`. The 5% allowance is provisional. |
| C2 | **Yes, separate class** | Implement `RollingApproach` with the existing planner output contract. Leave `VisualSegments` untouched. Select through one factory. |
| C3 | **Yes, local** | After settling, reuse a healthy tracker. For a soft-loss latch, match the last verified template against a fresh frame at the same heading. No additional cloud call. |
| C4 | **Yes, positive evidence required** | Require a fresh, unique template match for continued motion after latch. Missing or ambiguous evidence immediately commands zero and remeasurement. Healthy camera and worker alone never authorize continuation after explicit loss. |
| C5 | **Yes** | Replace §16 with 25 parameterized test groups and §19 with the 118-trial matrix below. |
| C6 | **Yes, sender margin** | Retain receiver slew 0.30 m/s². Sender increment ≤`0.30*clamp(now-last_ack_received-0.002,0,0.050)`. At 50 ms ticks and 2 ms ACK latency this gives 0.0138 m/s, effective 0.276 m/s². |
| C7 | **Yes, two-stage** | At camera source age ≥0.300 s command zero and discard the leg. At ≥0.450 s or two consecutive RPC timeouts latch FAULT. Recovery before FAULT requires a fresh stationary look. Explicit sensor error or worker death remains immediately terminal. |

**Stationarity correction.** `VisualSegments` has no physical settling verification. It accepts images captured after zero. W2 must wait **1.50 s continuously at acknowledged zero** before collecting five new frames. Reset on any motion command. Use the same dwell at initial acquisition from a known stopped state. Report `stationary_verified=false` and `physical_arrival_verified=false`. Validate this dwell against independent motion traces before hardware use.

**WEAK implementation.** Keep `FeatureTarget` unchanged. Snapshot the last verified grayscale crop, box and original seed. Search a 50%-expanded ROI at scales 0.9, 1.0, 1.1, 1.2 and 1.3. Require normalized correlation ≥0.65, seed score ≥0.30, texture standard deviation ≥2 and best-minus-distinct-runner-up ≥0.10. Reseeding requires ≥0.75 and two subsequent tracked frames. Never refresh the tracking budget from a probe.

Strict mode stops on first explicit loss. Otherwise hold or reduce speed. Enforce both limits from the last tracked **capture**, including a 0.10 s prospective command guard. Apply the distance reserve before allowing continuation. Hard appearance failure, identity change or leaving the image stops immediately.

**ACK detail.** Timestamp W4 packets after `recvfrom`, since the current receiver samples once before draining the socket. Reset sender timing on acknowledged handoff zero. Never catch up missed ticks. Abort on rejection without retrying forward motion.

## 2. Section-by-section cut

| Section | Disposition |
|---|---|
| 1 | Keep D27–D32, amended by A1–A3. |
| 2 | Keep independent camera, worker-progress and tracked-capture clocks. Delete §2.3. |
| 3 | Replace with commit list below. |
| 4 | Keep only `enabled`, `strict_loss_stop`, `max_v_mps`, `max_accel_mps2`. Other limits are module constants. Preserve existing validation and budgets. |
| 5 | Keep separate planner and output contract. Delete exhaustive API prescription. |
| 6 | Replace entirely with C1 and the settling rule above. |
| 7 | Reduce to `LOOK → ADVANCE → SETTLE → LOOK`, plus terminal states. WEAK is a flag. Reseeding occurs inside LOOK. |
| 8 | Keep reason mapping as a function. Preserve first loss reason in the wrapper. Unknown errors fail closed. |
| 9 | Replace with C4. Delete separate evidence framework. |
| 10 | Keep five-frame median, inclusive band, early braking and no-progress checks. Replace motion history with acknowledged command history. |
| 11 | Keep healthy tracker and local reseeding. Delete cloud fallback and separate reseed service. |
| 12 | Keep independent health, early tracker publication, sticky faults, admission, handoff and final counters. Delete motion channels. |
| 13 | Preserve T5. Add shared leg count and explicit outcome mapping only. |
| 14 | Keep W4, C6 and existing T3. Python always commands `wz=0`. |
| 15 | Keep deterministic legacy replay and existing regressions. |
| 16 | Replace with 25 groups below. |
| 17 | Keep capture-time simulation, fault injection and ground truth. Delete odometry simulation. |
| 18 | Keep §18.1 algorithm. Apply A1. |
| 19 | Replace with matrix below. |
| 20 | Replace with final gates below. |
| 21 | Keep configuration rollback. |
| 22 | Keep supervised checklist and speed ladder. Replace odometry checks with tape, braking and settling validation. |
| 23 | Replace with these rulings. |
| 24 | Keep regression, safety and reporting requirements. Delete mandatory plots and redundant report formats. |

## 3. Final commits and parallel ownership

Paths use the aliases defined in §3.

| Commit | Files |
|---|---|
| W2a — Planner | `A/navigation/rolling_approach.py`, `K/approach.json`, `L/test_w2_planner.py` |
| W2b — Integration | `A/vision/rolling_tracker.py`, `P6/runtime.py`, `R/backends.py`, `L/test_w2_runtime.py`, `L/test_w2_tracker.py` |
| W4 — Receiver | `C/input/ApproachReceiver.hpp`, `C/config/Tuning.{hpp,cpp}`, `C/app/ApplicationPolicy.cpp`, `controller/config/locomotion.yaml`, `controller/CMakeLists.txt`, `controller/tests/approach_speed_test.cpp` |
| W2c — Validation | `M/sim_sensor.py`, `M/trial.py`, `M/run_w2_matrix.py`, `M/README.md` |

Agent A owns W2a then W2b after T7 integration. Agent B owns W4 then W2c. Both start concurrently. Freeze the planner contract before simulator integration. One matrix runner, maximum 14 concurrent trials.

## 4. Final acceptance numbers

**25 test groups**

- **8 planner** — configuration, five fresh samples, settling, arrival boundaries, leg limits, braking, moving observations, cancellation.
- **5 tracker** — reason mapping, evidence thresholds, ambiguity, reseed identity, capture-based WEAK limits.
- **8 runtime** — legacy replay, admission, camera watchdog, worker faults, sticky faults, ACK jitter, takeover, shared budgets and terminal results.
- **4 C++** — profile limits, randomized slew timing, lease/ownership, immediate zero and release.

Run existing T5/T7 regressions unchanged.

**118 MuJoCo trials**

| Group | Trials |
|---|---:|
| Legacy, three distances × two seeds | 6 |
| Nominal, three distances × three biases × six seeds, plus four unbiased 3 m runs | 58 |
| Lower speed ladder | 6 |
| WEAK, four loss positions × two loss types × two strict settings | 16 |
| Hard loss and identity change | 4 |
| Verdict gaps, 0.60/0.95/1.05 s × two settings | 6 |
| Camera gaps and worker death/hang | 8 |
| Compressed depth | 4 |
| Cancel/manual/emergency | 6 |
| Host jitter | 4 |
| **Total** | **118** |

**Pass criteria**

- Nominal distances 2/2.5/3 m, biases 0.90/1.00/1.10. At least **56/58** successful arrivals, zero false arrivals. Report every cell.
- Unbiased 3 m median ≤12 s from first look through confirmation. At least 9/10 single-leg arrivals.
- Every nominal final bearing ≤8° absolute. Mean significant reversals ≤3.2.
- Maximum four legs, 2 m per leg, 3 m total commanded, 95 s motion budget.
- Zero falls, contact, ACK 16, unauthorized motion, reverse, lateral commands or safety-budget violations.
- Worker progress timeout 0.50 s. Fault-to-zero ≤one control tick plus recorded jitter. Nominal post-zero travel ≤0.20 m and settling ≤1.50 s.
- Hardware remains disabled and strict. Require ten consecutive supervised passes at each speed, 0.16 → 0.20 → 0.30 → 0.40 m/s.

**Decision scope:** Approved for offline implementation. No tests were run or files changed. Command integration and timed settling remain engineering estimates requiring physical validation.

## Amendment D35 (before the MuJoCo matrix)


1. **F1 — Retain the uniform depth-bias matrix.** Keep `measured = bias * true`, with `bias ∈ {0.90, 1.00, 1.10}`, at every range, including stationary re-measurements. Preserve all 118 trials.

2. **Tighten the planner’s stationary acceptance band.**
   ```python
   ARRIVAL_MIN_M = 0.88
   ARRIVAL_MAX_M = 1.08
   ```
   Accept inclusively. Keep `STANDOFF_M = 1.00`. The guaranteed true-distance interval is `[0.88/1.10, 1.08/0.90] = [0.80, 1.20]`. Below 0.88, abort `too_close`. Above 1.08, apply existing leg-planning rules.

3. **Cost and scoring.** Both reported ideal-plant examples require at least one additional leg attempt. Preserve all existing leg, minimum-distance, braking and time budgets. Count resulting convergence failures as failures. Require zero false arrivals across all 118 trials, scored against stationary ground truth. Preserve existing success and fault-injection requirements. The hardware gate remains mandatory. The observed 1.50→1.30 measurement fails it.

4. **F2 — Replace C6 with ACK-relative transmission scheduling.** A fixed send-to-send margin cannot prove compliance under unbounded forward-path jitter. Use one outstanding command, its matching acceptance ACK, and the shared monotonic clock. Schedule each positive ADVANCE transmission no earlier than
   ```python
   due = max(last_send + 0.050, ack_recv + 0.025)
   ```
   At actual dispatch, revalidate safety inputs and compute
   ```python
   dt = min(0.050, max(0., now - ack_recv - 0.002))
   vx = min(target_vx, 0.40, ack_vx + 0.30 * dt)
   ```
   Never delay a safety zero. Preserve freshness limits and integrate actual elapsed acknowledged-command time.

5. **Proof.** For consecutive accepted receiver stamps `r0,r1`, causality guarantees `r0 <= ack_recv <= now <= r1`. Therefore `dt <= r1-r0`. With 50 ms ACK latency, nominal transmission spacing becomes 75 ms, increment 0.0069 m/s, reaching 0.40 in 58 increments (~4.35 s).

6. **Regression gate.** Test 0/25/50/100 ms ACK latency with variable forward delay and send jitter. Require zero receiver slew violations, continued ramping while inputs remain fresh, and unchanged fail-safe behavior. Recheck braking and convergence under the slower cadence before hardware use.
## Amendment D36 (after the first 118-trial matrix failed)


1. **Decisions.** Approve proposals (1), (2) and (3), subject to the formulas below. Reject (4). Supersede A4 and the `wz=0` restriction in §14. Preserve D35, existing safety budgets, four legs maximum and hardware lockout. Always command `vy=0`, `vx≥0`.

2. **Normal braking.** Use acceleration `a=min(config.max_accel_mps2,0.30)` and deceleration `a`. Continuous braking distance is `v²/(2a)`, giving 0.2667 m at cruise. Remove the fixed 0.05 m margin from normal planning. Retain A8's original `brake_reserve()` for emergency and WEAK supervision. Keep HeadingHold active through ordinary deceleration. Leave zero-speed correction disabled. `keep_ref_s` only preserves the reference.

3. **ACK scheduling.** Apply C6 to ADVANCE and ALIGN, including deceleration. One outstanding command. At dispatch compute, in seconds,

   ```python
   due = max(last_send+.050, ack_recv+.025)
   q = min(.050, max(0, now-ack_recv-.002))
   latency = ack_recv-last_send
   h = max(.050, latency+.025)
   ```

   Before `due`, hold both acknowledged components without sending. Integrate previous and new ACK values separately across the receipt timestamp, including braking. Validate finite signed yaw ACKs within ±0.50. Update runtime, shadow, wake scheduling and reporting accordingly. Safety zeros bypass scheduling immediately.

4. **Distance profile.** Set `L=min(2,max(.10,d-1),remaining_budget)`. Abort if `L<.10`. At every dispatch calculate

   ```python
   R = L-leg_m-ack_v*latency
   S(x,b) = h*sum(max(x-k*b,0) for k=0,1,...)
   ```

   Stop summation at the first zero. Choose the largest `x` satisfying `S(x,a*h)≤max(0,R)` by 32 bisections over `[0,min(max_v,ack_v+a*q)]`. Send zero below `1e-6`. Forward decreases are receiver-exempt. This produces triangular short legs and trapezoidal long legs with exact commanded area at constant cadence, subject to rounding. Recompute under jitter. Moving median observations may shorten `L` to `max(.10,leg_m+median(near)-1)`. Preserve immediate too-close and safety stops.

5. **Steering.** Use stationary median bearing `e`, radians. Ignore `|e|≤.05`. Otherwise start steering and walking together. Accumulate signed acknowledged yaw `θ`. Apply §4's solver with

   ```python
   R = abs(e)-sign(e)*(theta+ack_w*latency)
   b = q
   cap = min(.20, abs(ack_w)+q)
   floor = max(0, abs(ack_w)-q)
   wz = sign(e)*max(floor, solved_rate)
   ```

   Limit forward speed to 0.20 m/s throughout steering. After pulse completion command zero yaw for the remaining leg. Set W4-only `steer_yaw=0` so HeadingHold passes small pulse tails and relatches afterward.

6. **Fallback.** Simulate both profiles before departure using `q=clamp(h-latency-.002,0,.050)`. Use ALIGN if `|e|>.30` (retain existing moving-bearing guard) or predicted forward time above 0.05 m/s after steering is below 0.10 s. ALIGN uses zero forward speed, identical yaw solver, cap 0.45 rad/s, timeout 5 s. Then SETTLE→LOOK. Abort consecutive ALIGN requirements. Stop immediately on tracking loss during steering.

7. **Arrival and depth.** Require 1.50 s continuously acknowledged zero on both axes, then five fresh frames. Retain D27 and D35. Inclusive `[.88,1.08]` means DONE regardless of bearing. Never turn after arrival. A 12° arrival fails the independent 8° quality gate. Preserve `depth_no_progress` after two consecutive forward legs of ≥0.15 m each gaining <0.03 m each. Exclude ALIGN from progress accounting. Compressed-depth safe aborts are acceptable. Never infer arrival from command integration.

8. **Expected 3 m approach.** For unbiased 2 m travel, estimated motion is 6.35 s at 2 ms ACK and 7.80 s at 50 ms ACK. Including two dwells and two 6 Hz acquisition windows gives approximately 11.0 and 12.5 s respectively. Retain the 12 s nominal gate.

9. **Minimum regression groups.** Test 0.10/0.15/2.00 m profiles (≤0.002 m integration error), signed steering, ALIGN fallback, relatching, dual-axis dwell, moving braking, immediate safety zero, depth stagnation, D27 boundaries and 0/25/50/100 ms ACK jitter. Require zero slew rejections. Lease expiry must fail safely.

10. **Pilot before 118.** Run four unbiased 3 m seeds, six distance×bias combinations (`2/2.5/3 × .90/1.10`) and two compressed-depth cases. GO requires 10/10 nominal arrivals, ≥3/4 unbiased single-leg, unbiased median ≤12 s, every nominal bearing ≤8°, mean significant reversals ≤3.2, zero false arrivals and zero safety violations. Require post-zero travel ≤0.20 m and settling ≤1.50 s. Otherwise stop and diagnose. Retain all original 118-trial gates.

**Scope:** Offline implementation ruling. Timing is calculated, pending MuJoCo validation.