# Task Protocol & State Machine

General rules: [WORKBENCH.md](../WORKBENCH.md). Objective & tree: [ROOT.md](ROOT.md).

## 1. Naming & Structure

Task filenames use creation time in `Europe/Prague` and never change across moves:
- `YYYYMMDDHHMMSS-feature-<parentID-or-ROOT>-<short-english-name>.md`
- `YYYYMMDDHHMMSS-bugfix-<parentID-or-ROOT>-<short-english-name>.md`

Every task has one `parent`, optional `children`, separate `depends_on` IDs (acyclic), `role`, `state`, `review`, objective/scope, acceptance criteria, and output estimates. Do not invent unread requirements to pre-create speculative tasks.

## 2. Task States (`state:` in task files, `ROOT.md`, `KANBAN.md`)

New executable tasks are created **only** as `READY` or `BLOCKED`.

| `state:` | Folder | Set by | Meaning & transition |
|---|---|---|---|
| `PARENT` | `tasks/todo/` | Manager / Trainer | Non-executable grouping objective (`executable: false`). Becomes `DONE` when all children are `DONE`. |
| `READY` | `tasks/todo/` | Manager / Trainer | Executable task with clear scope and all `depends_on` satisfied. Ready to pick up. |
| `BLOCKED` | `todo/` or `active/` | Manager / Worker | Waiting on unsatisfied `depends_on`, missing decision/input, or a `P0` review defect. Always record `blocker:` or `depends_on:`. Use `BLOCKED_DECOMPOSITION` when exceeding the 500-line limit. |
| `IN_PROGRESS` | `tasks/active/` | Manager / Worker | Currently executing (move file from `todo/` to `active/`). |
| `PENDING_CHANGE` | `tasks/done/` | Worker / Manager | **Completed, verified, and committed by local agent; awaiting review acceptance.** (Not a request for changes.) Satisfies ordinary dependencies unless blocked by an explicit review gate or known defect. |
| `DONE` | `tasks/done/` | Frontier reviewer / User | Finally accepted after review. **Local agent never sets `DONE`.** |

## 3. Review States (`review:` in task files)

| `review:` | Set by | Meaning |
|---|---|---|
| `NOT_REQUESTED` | Manager / Trainer | Default before completion (and for `PARENT` nodes). |
| `PENDING_USER_REQUEST` | Worker | Set automatically when transitioning `state:` to `PENDING_CHANGE`. |
| `LOCAL_REVIEWED` | Local `sf-reviewer` | Passed `local-block` review with no `P0`/`P1` findings; still awaits frontier/user acceptance. |
| `FIX_REQUIRED` | Local / Frontier reviewer | `P0`/`P1` findings found. Return task to `tasks/todo/` as `READY` with review notes, or open a parent-linked `bugfix` task and set affected dependents to `BLOCKED`. |
| `ACCEPTED` | Frontier reviewer / User | Approved in `milestone-gate` review (also sets `state: DONE`). |

## 4. Session States (`state:` in `STATUS.md`)

- `READY_USER_START` — waiting for user to start the session.
- `RUNNING` — agent actively executing a task in `tasks/active/`.
- `BLOCKED` — stopped because no `READY` work remains without external input.
- `OBJECTIVE_COMPLETED` — `ROOT.md` objective completed.

## 5. Transitions & Completion Record

1. Pick `READY` task → move to `tasks/active/` (`state: IN_PROGRESS`).
2. Finish & validate → write a `## Completion Record` (outputs, checks, limitations, `sources_used`, optional `knowledge_candidates`), set `state: PENDING_CHANGE` and `review: PENDING_USER_REQUEST`, move to `tasks/done/`, update `ROOT.md`/`KANBAN.md`/`STATUS.md`, unblock newly ready dependents (`BLOCKED` → `READY`), and create typed commits (`[code]`, `[docs]`, `[ops]`).
3. If blocked mid-task → keep in `tasks/active/` with `state: BLOCKED` (or `BLOCKED_DECOMPOSITION`) and exact `blocker:`, preserve partial work, and continue any independent `READY` task.

Standard source-tracking fields in every `PENDING_CHANGE` completion record (list **only** sources actually opened and used for this task; use `none` when none applied):

```markdown
- sources_used:
  - knowledge: [KB-APEX-001, KB-TPL-003] # or none
  - external: [https://... (API v65, YYYY-MM-DD)] # or none
  - workspace: [inputs/assignment.xlsx, docs/...]
- knowledge_candidates: none # optional: repeated lookup or pitfall worth promoting to knowledge/
```
