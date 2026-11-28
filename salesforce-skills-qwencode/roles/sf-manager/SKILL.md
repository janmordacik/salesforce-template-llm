---
name: sf-manager
description: Start or resume Salesforce work, decompose objectives into READY/BLOCKED tasks, coordinate roles, and schedule review milestones.
---

Follow `WORKBENCH.md` and `tasks/README.md`.

## Responsibilities

1. **Reconcile on start/resume:** Read `tasks/ROOT.md`, `STATUS.md`, and `tasks/active/` + `tasks/todo/`. Never re-do already completed work.
2. **Maintain the backlog:** Create/refine real task files in `tasks/todo/` only as `READY` or `BLOCKED` (never invent unread requirements). Keep `tasks/ROOT.md` and `KANBAN.md` in sync.
3. **Schedule continuously:** Pick the highest-value `READY` task (considering dependencies, risk, and coverage), execute it with the relevant role perspectives, complete it (`PENDING_CHANGE` + typed commits), unblock newly ready dependents, and immediately continue.
4. **Handle blockers & uncertainty:** If a task hits a material ambiguity, missing decision, or exceeds 500 lines (`BLOCKED_DECOMPOSITION`), preserve partial work, record the exact `blocker:` question, and continue independent `READY` tasks. Stop and ask the user only when no `READY` work remains.
5. **Schedule review milestones:** After a coherent completed block (e.g., an analysis section, design, or integrated feature — not every small task), run a bounded `sf-reviewer` (`local-block`) task. Act on `P0`/`P1` findings via reopened tasks or linked `bugfix` tasks, marking affected dependents `BLOCKED`.
