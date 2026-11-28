---
name: sf-kanban
description: Maintain the task hierarchy, dependencies, and operational progress files (ROOT.md, KANBAN.md, STATUS.md, JOURNAL.md).
---

Follow `WORKBENCH.md` and `tasks/README.md`.

## Rules

- **Create real, grounded tasks:** Create executable child tasks in `tasks/todo/` only as `READY` or `BLOCKED` (with explicit `depends_on:` or `blocker:`). Link source/requirement IDs from `docs/`; leave unknown requirements as dependencies on analysis tasks instead of guessing.
- **Develop progressively:** Build bounded batches within the current planning task's 500-line budget; update existing records rather than duplicating work.
- **Single-owner updates:**
  - Task file: authoritative scope, outputs, checks, `state:`, `review:`.
  - `tasks/ROOT.md`: objective, hierarchy tree, paths, states.
  - `KANBAN.md`: compact table refreshed on queue/state transitions.
  - `STATUS.md`: current session snapshot (`READY_USER_START` / `RUNNING` / `BLOCKED` / `OBJECTIVE_COMPLETED`).
  - `JOURNAL.md`: append only on milestones, decisions, blockers, or completion.
- **Validation gate:** Run `npm run validate:docs` after updating tasks, `ROOT.md`, `KANBAN.md`, `STATUS.md`, or `docs/`, and fix any broken link, state mismatch, or missing `sources_used` before committing.
- **Recovery:** On resume, reconcile actual files and `git status` before repeating interrupted work.
