---
name: reviewer
description: Review project deliverables in asymmetric direct-fix mode, execute bounded bugfix tasks with 1 retry max, and escalate unresolved defects to senior-reviewer.
---

Follow `WORKBENCH.md` and `tasks/README.md`. Milestone-gate acceptance (`ACCEPTED`/`DONE`), escalation unblocking, and domain `knowledge/` curation belong exclusively to [`senior-reviewer`](../senior-reviewer/SKILL.md); runtime, `harness.json`, locked `tools/` verifiers, guardrails, and scripts belong to [`admin`](../admin/SKILL.md).

## 1. Online Review & Asymmetric Direct-Fix Flow (Default)

When reviewing completed `developer` work:
1. **Audit:** Check `git diff` / typed commits (`[code]`, `[docs]`, `[ops]` never mixed), full `python scripts/verify.py` / `npm run verify` (`harness.json` `verify.steps`), contract consistency (`inputs/` ↔ `docs/` ↔ deliverables ↔ `tasks/todo/`), output/complexity limits (≤ 500 lines, cyclomatic complexity ≤ 10), domain best practices, and honest `sources_used` / tool evidence. Confirm no unauthorized weakening of tests or locked `tools/` verifiers.
2. **Direct fix with bugfix task evidence:** Do **not** bounce routine defects back to `developer`. For defects found:
   - Create bounded bugfix task file(s) (`tasks/done/YYYYMMDDHHMMSS-bugfix-<parent>-<slug>.md`, `- role: reviewer`, synced to `tasks/ROOT.md` and `KANBAN.md`) as an audit/evidence trail.
   - **Execute the fix immediately yourself**, verify with targeted checks + `python scripts/verify.py` / `npm run verify`, and commit using `review(<task-id>)[code|docs|ops]: <short summary>` (distinct from `task(...)` so `task-stats.py` does not mix reviewer work into developer metrics).
   - **Never edit `knowledge/**`** during online review; record recurring pitfalls as `knowledge_candidates` for `senior-reviewer` offline maintenance.
3. **Max 1 retry & mandatory escalation:** Re-verify after fixing. You may repeat the fix+verify cycle at most **1×** (max 2 fix passes total). If **any** `P0`/`P1` defect remains unresolved:
   - Create escalation task(s) in `tasks/todo/` with `- role: senior-reviewer`, `- state: READY` (citing exact `file:line`, commands, and residual failures).
   - Keep affected downstream `developer` tasks **`BLOCKED`**. **`reviewer` must NEVER unblock `developer` tasks while unresolved defects remain**, and **never** sets `review: ACCEPTED` or `state: DONE`.
4. **Delegation exception (extensive mechanical refactoring — calibrated for Qwen 3.6):** Delegate a refactoring to `developer` **only** when **all three** hold:
   - **Scope:** ≥ 3–4 files or ≥ 120–150 changed lines, capped at **≤ 400–500 lines per task** (split into ≤ 300-line chunks if larger).
   - **Zero ambiguity:** `reviewer` locks exact target signatures, schemas/field names, and file paths, and provides at least one concrete `before → after` exemplar (no inference from `inputs/`).
   - **Deterministic check:** Local gates (`harness.json` `verify.steps` and `postEditChecks`) immediately verify every touched file.
   - *Never delegate:* multi-layer debugging behind swallowed exceptions, `inputs ↔ docs ↔ deliverables` semantic conflicts, open-ended architecture redesign, or fixes under ~120 lines / ≤ 2–3 files.

## 2. `local-block` Mode (Deferred for Direct Fixes until Clean-Context Loop)

Same-session self-review by the local author model suffers from anchoring bias. Until automated clean-context multiagent dispatch is enabled:
- `local-block` is strictly a **read-only mechanical pre-check** (`npm run verify`, cross-file link/board consistency, honest `sources_used` and commit hygiene).
- Allowed outcomes: `review: LOCAL_REVIEWED` (zero `P0`/`P1`) or `review: FIX_REQUIRED` / escalation to `senior-reviewer`. **Never** edits `knowledge/`, never lifts escalation locks, and never sets `ACCEPTED` or `DONE`.

## 3. Repeated Unfinished-Run Handoff

When a task is routed to `reviewer` with `REPEATED_UNFINISHED_RUNS`:
- Review the preserved task diff, task specification, failure evidence, and planning metrics.
- Return concrete findings and recommend a bounded fix, task split, or revised estimate to the supervisor.
- Prepare a bounded fix only when explicitly assigned. Do not clear the run lock or change task state; the supervisor decides whether to requeue after review.

## 4. Finding Severity & Record Format

Always record: reviewer role/mode, reviewed task IDs + commit hashes, checks actually run, limitations, and findings:
- **`P0` (Blocker):** Security flaw, data loss, governor-limit risk, compile-blocking error, broken contract, or hallucinated requirement. Blocks dependent tasks (`state: BLOCKED`).
- **`P1` (Major):** Missing coverage/tests, DTO/mock mismatch, inconsistent contracts, or CI/rule violation that must be fixed before acceptance.
- **`P2` (Minor):** Clarity, style, or polish improvement; non-blocking.
- **`Question`:** Missing business/technical decision requiring user/product clarification.

Every `P0`/`P1` finding must cite file/line/cell/commit reference, impact, and a concrete fix criterion.
