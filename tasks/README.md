# Task Protocol & State Machine

General rules: [WORKBENCH.md](../worker/WORKBENCH.md). Objective & tree: [ROOT.md](ROOT.md).

## 1. Naming & Structure

Task filenames use compact creation time in `Europe/Prague` (`YYYYMMDDHHMMSS`, e.g. `20261202124106`) and never change across moves:
- `YYYYMMDDHHMMSS-feature-<parentID-or-ROOT>-<short-english-name>.md`
- `YYYYMMDDHHMMSS-bugfix-<parentID-or-ROOT>-<short-english-name>.md`

Root IDs keep the existing 14-digit form. A child task uses `<root-id>-NN` in its filename, where `NN` is a family-wide sequence from `01` to `99`; its `parent:` field names the immediate root or child parent. Child records stay in the standard `tasks/todo/`, `tasks/active/`, and `tasks/done/` queues. Root-task pickup and dashboards filter them out.

**Display format in chat & documentation:** Write root task IDs in human-readable **`YYYY-MM-DD/HH:MM:SS`** form (e.g., `2026-12-02/12:41:06`) and child IDs as `YYYY-MM-DD/HH:MM:SS-NN`. Keep compact root IDs (optionally followed by `-NN` for child IDs) in filenames, Git command arguments, and CLI commands.

**Mandatory `- type:` header (all tasks in `tasks/` and `tasks-frontier/`):** Every task header MUST include exactly one `- type:` value from the closed enum:
- `bugfix` (displayed as `BUG` in chat tables) — defect, blocker, or regression fix
- `feature` (`FEATURE`) — new product functionality
- `improvement` (`IMPROVEMENT`) — process, template, refactoring, or ergonomic enhancement
- `research` (`RESEARCH`) — investigation, benchmark, or design study

In chat tables, always include a `Typ` column sorted in priority order (`BUG` → `FEATURE` → `IMPROVEMENT` → `RESEARCH`). Every task has one `parent`, optional `children`, separate `depends_on` IDs (acyclic), `role`, `state`, `review`, objective/scope, acceptance criteria, and output estimates. Do not invent unread requirements to pre-create speculative tasks.

## 2. Task States (`state:` in task files, `tasks/ROOT.md`, `ops/KANBAN.md`)

New executable tasks are created **only** as `READY` or `BLOCKED`.

| `state:` | Folder | Set by | Meaning & transition |
|---|---|---|---|
| `PARENT` | `tasks/todo/` | Manager / Trainer | Non-executable grouping objective (`executable: false`). Becomes `DONE` when all children are `DONE`. |
| `READY` | `tasks/todo/` | Manager / Trainer | Executable task with clear scope and all `depends_on` satisfied. Ready to pick up. |
| `BLOCKED` | `todo/` or `active/` | Manager / Worker | Waiting on unsatisfied `depends_on`, missing decision/input, or a `P0` review defect. Always record `blocker:` or `depends_on:`. Use `BLOCKED_DECOMPOSITION` when exceeding the 500-line limit. |
| `IN_PROGRESS` | `tasks/active/` | `task:claim` | Currently executing on branch `task/<id>` (claimed atomically on `master`). |
| `SUBTASK_DONE` | `tasks/active/` | Local agent (`task:subtask-done`) | Work on this child is complete within the root task. It is an internal completion marker, not reviewer acceptance. At root submit it becomes `PENDING_CHANGE`; at requeue it returns to `READY`. A parent with children stays `IN_PROGRESS` until all descendants are complete, then the CLI marks it `SUBTASK_DONE`. |
| `PENDING_CHANGE` | `active/` (on `task/<id>`) → `done/` (after `task:accept`) | Worker (`task:submit`) / Reviewer (`task:accept`) | **Completed, verified, and committed; awaiting `senior-reviewer` acceptance.** (Not a request for changes.) Satisfies ordinary dependencies once merged into `tasks/done/` unless blocked by an explicit review gate or defect. |
| `DONE` | `tasks/done/` | `senior-reviewer` (`task:accept --review ACCEPTED`) | Finally accepted after review. **Local `developer` and `reviewer` never set `DONE`.** |

## 3. Review States (`review:` in task files)

| `review:` | Set by | Meaning |
|---|---|---|
| `NOT_REQUESTED` | Manager / Trainer | Default before completion (and for `PARENT` nodes). |
| `ASYNC_REVIEW_DO_NOT_STOP` | `task:submit` | Set automatically with `state: PENDING_CHANGE`. Non-blocking queue marker — **never stop or wait**; immediately claim the next `READY` task. |
| `LOCAL_REVIEWED` | Local `reviewer` (`task:accept --review LOCAL_REVIEWED`) | Passed read-only pre-check with no `P0`/`P1` findings; still awaits `senior-reviewer` acceptance. |
| `FIX_REQUIRED` | `reviewer` / `senior-reviewer` | `P0`/`P1` findings found. Reviewer executes direct fix (max 1 retry, commit `review(<id>)[code|docs|ops]: ...`) or escalates to `senior-reviewer` (see [docs/workflow.md](../docs/workflow.md)). |
| `ACCEPTED` | `senior-reviewer` (`task:accept --review ACCEPTED`) | Approved in milestone-gate review (sets `state: DONE`). |

A completion claiming an unfixable environment/tool limitation must carry a `limitation_probe:` field (command, pinned version, verbatim output); otherwise `DONE` is invalid.

## 4. Session States (`state:` in `ops/STATUS.md`)

- `READY_USER_START` — waiting for user to start the session.
- `RUNNING` — agent actively executing a task in `tasks/active/`.
- `BLOCKED` — stopped because no `READY` work remains without external input (`senior-reviewer` / `admin` tasks excluded from local pickup).
- `OBJECTIVE_COMPLETED` — `tasks/ROOT.md` objective completed.

## 5. Transitions & Completion Record (`scripts/task-cli.py`)

All queue moves, dashboard refreshes (`tasks/ROOT.md`, `ops/KANBAN.md`, `ops/STATUS.md`), and typed commits are automated via [`scripts/task-cli.py`](../scripts/task-cli.py) (see [WORKBENCH section 6](../worker/WORKBENCH.md#6-local-git-commits--review)):

1. **Claim:** On clean `master`, run `npm run task:claim -- <task-id>` (moves `todo → active`, commits `[ops]` on `master`, checks out `task/<task-id>`; nested child containers are restored to `IN_PROGRESS`).
2. **Plan and work children (local agent on `task/<root-id>`):** Keep the root task record unchanged. When useful, create up to 10 initial children (hard family limit 20 including the root) with `npm run task:subtask-create -- <parent-id> --type <type> --title "<title>" --objective "<objective>" --artifact "<path>#<symbol-or-block>" --scope "<change>" --acceptance "<check>" --estimated-total-lines <n>`. Repeat `--artifact`, `--scope`, and `--acceptance` as needed. Parent must be `IN_PROGRESS`; create additional children under an active child when splitting work. Then use `npm run task:subtask-next` to load/resume one child and `npm run task:subtask-done -- <child-id>` to record its internal completion. A resumed `IN_PROGRESS` child is selected before `READY` work. `MAX_SUBTASK_COUNT_ERROR` is a hard stop for the agent and locks the root for `reviewer`.
3. **Submit:** On `task/<task-id>`, run `npm run task:submit -- <task-id> --summary "<text>" --sources "<refs>" [--test-changes "<text>"] [--limitations "<text>"]`. It rejects open children, runs `npm run verify`, writes the root `## Completion Record`, promotes completed child records to `PENDING_CHANGE`, creates separate `[code]`/`[docs]`/`[ops]` commits, returns to clean `master`, and execution **continues immediately** to the next `READY` root task.
4. **Block / escalate:** On `task/<task-id>`, run `npm run task:block -- <task-id> --blocker "<exact reason>" [--test-changes "<text>"]` (for `CONTRACT_CONFLICT`, `FROZEN_TEST_CONFLICT`, `BLOCKED_DECOMPOSITION`, or missing decision). Commits the root and all child records with reviewed WIP on `task/<task-id>` and returns to clean `master`.
5. **Accept or requeue (reviewer on `master`):** `npm run task:accept -- <task-id> [--review ACCEPTED|LOCAL_REVIEWED]` merges `task/<task-id>`, moves the root and all descendants to `done/` consistently, refreshes dashboards, auto-unblocks met dependents, and deletes the branch. `npm run task:requeue -- <task-id> [--allow-test-edit <path>] [--drop-branch]` preserves child task files in `todo/` as `READY` before archiving/dropping the branch.

Optional task header field for pre-authorized frozen-test edits (committed in `HEAD` on `master` by reviewer/manager via `task:requeue --allow-test-edit` — local `developer` can never self-add it):

```markdown
- allowed_test_edits: [src/main/default/classes/ExampleServiceTest.cls] # or none (default: all committed tests frozen)
```

Standard fields stamped into `## Completion Record` by `task:submit`:

```markdown
- completed_at: <ISO-8601>
- summary: <short English summary>
- sources_used: <KB IDs, files, or URLs actually applied, or none>
- limitations: none
- test_changes: none # required rationale whenever pre-authorized allowed_test_edits modified/removed existing assertions
- tool_evidence:
  - [EV-NNN-xxxxxx] | run_shell_command | npm run verify | PASS
```
