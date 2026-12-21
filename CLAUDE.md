# Happy Baby R1 • personal AI track

Read this first. Use `PLAN.md` as an index. Read `AGENTS.md` once per coordinator session, then the relevant section for each task. Follow nested instructions. For a conflict with `docs/safety.md`, stop the affected hardware step and ask. Report in Vietnamese.

## Authority and boundary

- Coordinator runs inside the clone **on train** through SSH. Laptop is a terminal. Never download weights, sync worktrees, run builds or stage data on the laptop. Existing personal work must survive. Verify host, branch, HEAD, status and remote before changes.
- Only publish to `personal/r1-improvements` in Giapinner88/Happy-Baby-R1. Local task branches permitted. No pushes from workers. No force, merge to shared branches, hooks, automatic deploy, deploy blocks or robot system changes. Default to local commits until validated. Inspect the entire outgoing diff and remote drift first.
- Robot unavailable. Do not contact it, scan for it, run field/deploy, connect DDS, open live hardware, or change a robot service. Later obtain explicit approval for each hardware scope, separately for deployment and motion. No bypass of controller safety, leases, consent, gate, cancellation or E-stop. `run_r1` alone writes `rt/lowcmd`. Never treat a spoken stop as a safety system.
- Scope: voice, perception, object search, AI, task orchestration and necessary integration. Preserve existing CLI and protocols. Do not edit controller, policies, teleop vendor, robot calibration or generated `assistant/` by hand. Read `assistant/HB.md` and `assistant/EXPORT.json` before proposing an export. Research stays outside deploy payloads.
- Single approved ElevenLabs identity. In candidate profiles, no automatic change to another speaker during failure or reconnect. No new voice training, persistent recordings, or external uploads without rights and consent. No live child data in tests. No secrets, hardware identifiers, media, models or sensitive logs in Git. Resolve credentials only at runtime.
- No Haiku. Only Sonnet high or Opus low/medium/high. Coordinator Opus medium, hard cases Opus high. Verify effective settings before delegation, including provider overrides and background helpers. If uncertain, do work inline at a verified allowed setting. Do not invoke default Explore. No nested agents. Two workers normally, three only with independent files and resources.
- Only the coordinator edits shared contracts, state and branch refs. Use docs/ai_improvement/DISPATCH_EXAMPLES.md for short handoffs. Send one card, allowed paths, budget, stop condition, acceptance test and return schema to each worker. No global installs, driver edits, stopping others' jobs, paid runs beyond authorized budget or guessing GPU availability.

## Execution loop

1. Read `docs/ai_improvement/PROGRESS.md` and `TASK_BOARD.md`. Claim the first eligible ID. Record base, dependency, owner and paths. If the tree changed, recheck inputs.
2. Open the matching phase and just the necessary references. Reproduce baseline or introduce a failing fixture before edits. Choose the smallest falsifiable change. Keep legacy path recoverable.
3. Run negative and positive tests, compare to the same baseline, record command, source SHA, resolved settings, artifact ID, result and limits. Do not infer hardware readiness from mocks, PC, SSH or simulation.
4. Report PASS / FAIL / BLOCKED / NOT_RUN separately. Resolve independent tasks while blocked. After two attempts without new evidence, save a minimal reproduction and escalate precisely. No silent quality tradeoffs.
5. Commit coherent tested changes locally. Merge by reviewed task SHA. Update one checkpoint per milestone. Follow publication rules in `docs/ai_improvement/GIT_WORKTREE_WORKFLOW.md`. No deployment as part of this loop.
