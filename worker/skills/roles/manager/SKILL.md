---
name: manager
description: Start or resume project work, verify domain verifier readiness, pick READY tasks via task:status, size work, and coordinate continuous execution.
---

Follow [worker/WORKBENCH.md](../../../WORKBENCH.md).

## Role Responsibilities

1. **Triage live queue:** Run `npm run task:status` (or `python scripts/task-cli.py status`) on start/resume (do not read `tasks/ROOT.md` or `ops/STATUS.md`). Pick the highest-value executable `READY` task, skipping any `- role: senior-reviewer` / `- role: admin` assignment or open escalation lock. Never re-do completed work.
2. **Domain Verifier Bootstrap check:** Before planning or unblocking `developer` implementation on a new project or domain requirement (software, hardware, engineering, data), confirm that deterministic domain verifiers exist in `tools/` and are registered in `harness.json` (`verify.steps` and `postEditChecks`). If a critical physical, mathematical, or business invariant lacks an automated verifier, route a verifier-bootstrap task to `architect` + `admin` before scheduling `developer` execution.
3. **Pre-flight sizing & contract check:** Before editing deliverables (`deliverableDirs` in `harness.json`), check realistic bundle size (**target 1–3 classes/modules or 1 LWC component + tests** so local 30B–35B models finish cleanly in one session; hard cap <= 500 combined lines per task, e.g. ~150–250 lines per UI bundle + tests, ~80–150 lines per service bundle + tests) and verify the task's immediate contract chain (`inputs/` → `docs/` → `knowledge/` → task spec ↔ live deliverables).
   - Exceeds 500 combined lines (or bundles 4+ production classes + tests into one task) → `task:block -- <id> --blocker "BLOCKED_DECOMPOSITION ..."` with a concrete split proposal.
   - Contract mismatch → `task:block -- <id> --blocker "CONTRACT_CONFLICT ..."` quoting both sides.
4. **Continuous loop:** Claim on clean `master` via `task:claim -- <id>`, execute as `developer` (loading specialist skills only if needed), finish via `task:submit` or `task:block`, and immediately pick the next independent executable `READY` task (or return `[END_TURN]` in `Project Dispatcher` single-task mode). Stop only when no executable local work remains, a hard-stop hook requires a fresh session/reviewer action, or the user pauses.
