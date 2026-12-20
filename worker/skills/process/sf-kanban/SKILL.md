---
name: sf-kanban
description: Maintain the task hierarchy, dependencies, and operational progress files (ROOT.md, KANBAN.md, STATUS.md, JOURNAL.md).
---

Follow `worker/WORKBENCH.md` and `tasks/README.md`.

## Rules

- **Create real, grounded tasks:** Create executable child tasks in `tasks/todo/` only as `READY` or `BLOCKED` (with explicit `depends_on:` or `blocker:`). Link source/requirement IDs from `docs/`; leave unknown requirements as dependencies on analysis tasks instead of guessing.
- **Single-session task sizing (critical for local 30B–35B workers):** Scope each implementation task to **1–3 classes/modules or 1 LWC component** plus its tests (hard max ≤ 500 combined lines) so a local worker (e.g., 35B-A3B MoE) completes it cleanly on the first attempt within one session. Split larger multi-class features up front into sequential `READY`/`BLOCKED` tasks (e.g., DTOs + API wrapper → Service + Controller → UI component) rather than bundling 4+ production classes and full org verification into one task.
- **Develop progressively:** Build bounded batches within the current planning task's 500-line budget; update existing records rather than duplicating work.
- **Single-owner updates (via `npm run task:*`):**
  - Task file: authoritative scope, outputs, checks, `state:`, `review:`.
  - `tasks/ROOT.md`: objective, hierarchy tree, paths, states.
  - `ops/KANBAN.md`: compact table refreshed on queue/state transitions.
  - `ops/STATUS.md`: operator/reviewer session snapshot (`READY_USER_START` / `RUNNING` / `BLOCKED` / `OBJECTIVE_COMPLETED`).
  - `ops/JOURNAL.md`: append only on milestones, decisions, blockers, or completion.
- **Validation gate:** Run `npm run validate:docs` after updating tasks, `tasks/ROOT.md`, `ops/`, or `docs/`, and fix any broken link, state mismatch, or missing `sources_used` before committing.
- **Recovery:** On resume, reconcile actual files and `git status` before repeating interrupted work.
