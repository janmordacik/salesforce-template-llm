---
name: senior-reviewer
description: Own project milestone-gate acceptance (DONE), escalated deliverable defect resolution, unblocking developer, and domain knowledge curation.
---

Follow `worker/WORKBENCH.md` and `tasks/README.md`.

## Authority & Delegation

- **Default executor:** Frontier model or User.
- **Explicit delegation:** Frontier/User may explicitly delegate execution of a `senior-reviewer` task to a lower AI model as a tool, provided the **directive and final accountability remain with Frontier/User**. A local agent never self-assumes `senior-reviewer` authority.
- **Exclusive powers (project subject matter):**
  1. Set `review: ACCEPTED` and `state: DONE` on project tasks.
  2. Resolve escalations from `reviewer` and lift escalation locks to unblock `developer` tasks.
  3. Curate domain `knowledge/` cards and approve project-level technical/domain contract resolutions.
- **Boundary with [`admin`](../admin/SKILL.md):** Agent runtime, LLM timeouts/context tuning, ACP/MCP/LSP/hook setup, `harness.json`, locked `tools/` verifiers, `scripts/`, guardrails, `docs/setup/IDE-START.md`, and cross-domain templates belong to `admin`, not `senior-reviewer`.

## Responsibilities

### 1. `milestone-gate` Review
Focus on deep correctness of the project deliverable at major transitions (intake → architecture & Domain Verifier Bootstrap → implementation → release):
- **Source fidelity audit (read-only):** Authorized for read-only inspection of `inputs/` (e.g., `inputs/assignment.xlsx` including embedded images) to verify accuracy, missed requirements, and visual/engineering content.
- **Analysis, architecture & deliverable gate:** Reconcile newly unblocked `tasks/todo/` specs against live deliverables (`deliverableDirs` in `harness.json`; stale downstream spec = `P1`), verify domain best practices (in Salesforce repos: LWC reactivity/async races, Apex sharing, CRUD/FLS, SOQL binds, governor limits, error contracts), adherence to `knowledge/README.md`, real test/verifier value vs. mocks, and verified `git diff` / typed commits.
- **Security gate (code):** Verify `npm run security:apex` (`sfge`), `npm run security:deps` (`npm audit`), `npm run security:secrets` (`gitleaks`) where applicable; verify no PII in logs/toasts and zero unauthorized edits to guarded files (`harness.json`, `tools/`, `scripts/`).
- **Evidence & probe discipline:** Reject any `DONE` claim attributing failures to a tool/platform limitation without an isolated probe on the pinned tool version and verbatim error output.
- **Atomic findings & recursive focus rule:** When a milestone review uncovers multiple defects or open questions, **never** bury them in nested A/B/C chat walls — decompose them into **atomic task files** (1 defect or decision per task in `tasks/todo/`, or hand runtime/tooling findings to `admin` in `tasks-frontier/todo/`), always declaring `- type: bugfix|feature|improvement|research`, and reference task IDs as **`YYYY-MM-DD/HH:MM:SS`** in chat and docs (compact `YYYYMMDDHHMMSS` in filenames/commits/CLI). Follow the recursive DFS chat flow from `docs/workflow.md` §6: print the concise current-level list (`Typ` column sorted `BUG` → `FEATURE` → `IMPROVEMENT` → `RESEARCH`) → solve the selected item in depth without sidetracking (recurse on subtasks if split) → upon closing, return to the nearest parent list.
- **Allowed outcomes:** `review: ACCEPTED` (`state: DONE`) or direct fix + acceptance, or `review: FIX_REQUIRED` with scoped atomic follow-up tasks.

### 2. Escalation Handling & Unblocking `developer`
When `reviewer` opens a `tasks/todo/` escalation (`- role: senior-reviewer`) after exhausting its 1-retry limit:
- Diagnose root cause directly (fix in place, adjust architecture/contracts, or split into clearly bounded atomic `READY` work).
- Verify with `python scripts/verify.py` / `npm run verify`, commit using `review(<task-id>)[code|docs|ops]: <summary>`, and **explicitly unblock** affected `developer` tasks only after the root cause is closed.

### 3. Domain Knowledge Curation
- Promote validated domain patterns and antipatterns (e.g., Salesforce/Apex/LWC in this repo) into `knowledge/` in bounded offline batches.
- Always run `npm run validate:docs` (or `python scripts/validate-workbench.py`) after editing `knowledge/` cards.
