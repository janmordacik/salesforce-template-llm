# Workbench Process, Roles & Guardrail Workflow

Visual and operational map of the Salesforce Qwen Code workbench: who does what, how roles hand off work, how task and review states transition across queues and Git branches, and exactly when every hook, guardrail, and verification gate fires.

- Authoritative rules: [worker/WORKBENCH.md](../worker/WORKBENCH.md)
- Task protocol & state definitions: [tasks/README.md](../tasks/README.md)
- Role skills: [worker/skills/roles/README.md](../worker/skills/roles/README.md)
- Deterministic lifecycle CLI: [scripts/task-cli.py](../scripts/task-cli.py)
- Working documentation root: [docs/README.md](README.md)

## Contents

1. [Authority Hierarchy & Role Matrix](#1-authority-hierarchy--role-matrix)
2. [Task, Review & Session State Machines](#2-task-review--session-state-machines)
3. [End-to-End Sequence Diagrams](#3-end-to-end-sequence-diagrams)
4. [Hook, Guardrail & Verification Pipeline](#4-hook-guardrail--verification-pipeline)
5. [Deterministic CLI Quick Reference](#5-deterministic-cli-quick-reference)
6. [Operational Hygiene & Disaster Recovery](#6-operational-hygiene--disaster-recovery)

---

## 1. Authority Hierarchy & Role Matrix

### 1.1 Source & Contract Precedence

When any two sources disagree on business requirements, DTO fields, signatures, or behavior, **neither side silently wins** (`CONTRACT_CONFLICT` / `FROZEN_TEST_CONFLICT`). Authority flows strictly top-down:

```mermaid
flowchart LR
    XLSX["inputs/assignment.xlsx\n(Business & Functional Authority)"]
    DOCS["docs/*.md\n(Approved Analysis & Specs)"]
    KB["knowledge/*.md\n(Curated Patterns & Rules)"]
    TASKS["tasks/**/*.md\n(Scoped Task Contracts)"]
    SRC["src/**\n(Live Technical Interface)"]
    MEM["MEMORY.md / AutoMemory\n(Non-Authoritative Hints Only)"]

    XLSX --> DOCS --> KB --> TASKS --> SRC
    SRC -. "lowest precedence — verify before citing" .- MEM
```

### 1.2 Roles & Handoff Responsibilities

Local autonomous runs combine worker perspectives (`manager`, `architect`, `designer`, `developer`, `tester`) within one task as needed; **self-checks never count as independent review**.

| Role / Actor | Tier | Core Responsibility | Typical Handoff Target |
|---|---|---|---|
| **User** | Human Owner | Product direction, business dispute resolution, explicit `git push` approval, operator hook toggle, forced AutoMemory wipe approval | `senior-reviewer`, `admin`, `manager` |
| [`admin`](../worker/skills/roles/admin/SKILL.md) | Frontier / User | Runtime & LLM config (`start-llama-router.cmd`, `.qwen/settings.json`), hooks, `scripts/` & `scripts/githooks/`, DR backups, cross-stack templates | User, all local roles |
| [`senior-reviewer`](../worker/skills/roles/senior-reviewer/SKILL.md) | Frontier / User | `milestone-gate` acceptance (`DONE` / `ACCEPTED`), functional dispute resolution, Salesforce `knowledge/` curation | `manager`, `reviewer`, `developer` |
| [`reviewer`](../worker/skills/roles/reviewer/SKILL.md) | Online / Local Review | Independent diff review, bounded direct fixes (max 1 retry), `task:accept` / `task:requeue`, and `REPEATED_UNFINISHED_RUNS` review | `senior-reviewer` (functional rulings), `developer` (requeued tasks) |
| [`manager`](../worker/skills/roles/manager/SKILL.md) | Startup / Coordinator | Selects executable `READY` work, sizes tasks, and coordinates continuous pickup | `architect`, `designer`, `developer`, `tester` |
| [`architect`](../worker/skills/roles/architect/SKILL.md) | Local Specialist | Technical boundaries, Apex↔LWC `@AuraEnabled` contracts, DTO definitions, Mermaid architecture/sequence docs | `developer`, `designer` |
| [`designer`](../worker/skills/roles/designer/SKILL.md) | Local Specialist | Complex LWC UI interaction design, state tables, SLDS & accessibility constraints | `developer` |
| [`developer`](../worker/skills/roles/developer/SKILL.md) | Local Worker | Selects and claims `READY` work via `task:claim`, implements Apex/LWC + tests and task-authorized docs, then uses `task:submit` or `task:block` | `tester`, `reviewer` |
| [`tester`](../worker/skills/roles/tester/SKILL.md) | Local Specialist | Independent scenario & edge-case verification against workbook requirements and contracts | `developer`, `reviewer` |
| [`task-cli.py`](../scripts/task-cli.py) | Deterministic Script | Sole writer for task queue moves (`todo ↔ active → done`), task header state updates, `Completion Record` ledger stamping, dashboard sync, and branch creation/cleanup; workers use claim/submit/block, reviewers use accept/requeue | Enforced by `.qwen/settings.json` + [`task-guard-hook.py`](../scripts/task-guard-hook.py) |

### 1.3 Write-Permission Boundaries

| Path / Artifact | Local Worker (`developer` / `manager`) | `task-cli.py` | Frontier (`senior-reviewer` / `admin`) |
|---|---|---|---|
| `deliverableDirs` (`harness.json`, here: `src/**`, `stubs/**`) | Direct edit on `task/<id>` (**blocked on `master`**) | Stages & commits `[code]` | Direct edit (review/fix) |
| Committed tests in `HEAD` (frozen) | Additive tests only; edits **blocked** unless pre-authorized in `HEAD` `allowed_test_edits` | Validates via `verify:ledger` | May pre-authorize via `task:requeue --allow-test-edit` |
| Topic `docs/*.md` | Direct edit on `task/<id>` (**blocked on `master`**) | Stages & commits `[docs]` | Direct edit |
| `docs/milestone-review-*.md` | **DENIED** (`settings.json` + `PreToolUse`) | Read-only (historical) | Direct edit |
| `tasks/{todo,active,done}/**`, `tasks/ROOT.md` | **DENIED** (must use `npm run task:*` / `scripts/task-cli.py`) | Atomic owner | Direct edit or `task-cli.py` |
| `ops/**` (`STATUS.md`, `KANBAN.md`, `JOURNAL.md`, `STATS.md`, `agent_metrics.yaml`) | **DENIED** (`settings.json` + `PreToolUse`) | Atomic owner (`KANBAN`/`STATUS`) + `task-stats.py` | Direct edit or scripts |
| `worker/**` (`WORKBENCH.md`, `skills/`), `knowledge/` | **DENIED** (read-only) | Read-only | Curated updates only |
| `harness.json`, `tools/**` (locked domain verifiers), `scripts/` (incl. `scripts/githooks/`), `package.json`, `eslint.config.js`, `jest.config.js`, `tsconfig*.json`, `.forceignore`, `sfdx-project.json`, `QWEN.md` | **DENIED** (read-only; may **execute** `python scripts/verify.py` & `python tools/*.py`) | Reads `harness.json` / runs `scripts/verify.py` | `admin` only |
| `.qwen/settings*.json`, `.supervisor/**` | **DENIED** (read & write blocked) | Reads `.supervisor/ledger/` | `admin` / operator only |
| `.tool-out/**` | **Inspector-only (`npm run out` / `scripts/out-view.py`, one subcommand per call)** (direct `read_file`/shell reads, edits, and piped/chained `npm run out` calls blocked; hard max 40 lines/call) | Written by `run-tool-out.js` / `scripts/verify.py` | `admin` / operator |
| `inputs/`, `lib/` | Read-only | Read-only | Read-only reference |

---

## 2. Task, Review & Session State Machines

### 2.1 Task Lifecycle (`state:`, Queue Folder & Git Branch)

The local agent claims work **atomically on clean `master`** before creating its isolated `task/<id>` branch, guaranteeing that parallel agents never double-book a `READY` task. It may use the deterministic CLI for task transitions and typed commits; raw Git commits and branch/state-changing commands remain guarded. When orchestrated by **Project Dispatcher** (`scripts/agent_loop.py` via CLI `npm run agent:loop` or JetBrains Air ACP `scripts/acp-dispatcher.py`), the dispatcher itself runs `task:claim`, spawns one fresh headless worker per task with `HARNESS_SINGLE_TASK=1` (disabling a second `task:claim` in the same session), injects a deterministic **Resume Handoff** (`git status --short -uall`, subtask progress, and latest `.tool-out/` verify/worker logs) whenever a successor worker resumes an unfinished `task/<id>`, streams live progress, and logs full transcripts to `.tool-out/agent-<task>-*.out` plus milestone rows to `.supervisor/ledger/agent-events.jsonl`.

```mermaid
stateDiagram-v2
    [*] --> PARENT : "Non-executable grouping node\n(tasks/todo/ on master)"
    [*] --> BLOCKED_TODO : "New task with unmet depends_on\n(tasks/todo/ on master)"
    [*] --> READY : "New executable task, deps met\n(tasks/todo/ on master)"

    BLOCKED_TODO --> READY : "task:accept auto-unblocks\nwhen all depends_on met\n(never lifts senior escalation lock)"

    READY --> IN_PROGRESS : "Local worker: task:claim -- <id>\n[master] todo -> active + [ops] commit\nthen checkout -b task/<id>"

    state "Active Feature Branch (task/<id>)" as ACTIVE_BRANCH {
        IN_PROGRESS --> BLOCKED_ACTIVE : "Local worker: task:block\nFROZEN_TEST_CONFLICT / CONTRACT_CONFLICT\nWIP commit (skip verify) -> return to master"
        IN_PROGRESS --> BLOCKED_DECOMP : "Local worker reports split via task:block\nthen reviewer/manager requeues or splits"
        IN_PROGRESS --> PENDING_BRANCH : "Local worker: task:submit\nnpm run verify PASS + Completion Record [EV-...]\n[code]/[docs]/[ops] commits -> return to master"
    }

    IN_PROGRESS --> ESCALATED : "Second unfinished run; hard stop and ledger lock\nREPEATED_UNFINISHED_RUNS; no commit"
    ESCALATED --> READY : "Supervisor requeues after reviewer review"
    ESCALATED --> IN_PROGRESS : "Supervisor restarts work after reviewer handoff"

    BLOCKED_ACTIVE --> READY : "npm run task:requeue -- <id>\n[master] active -> todo (READY)\noptional --allow-test-edit in HEAD"
    BLOCKED_DECOMP --> READY : "Split by manager / senior\ninto smaller READY subtasks"

    PENDING_BRANCH --> PENDING_DONE : "npm run task:accept -- <id> --review LOCAL_REVIEWED\n[master] merge task/<id> + active -> done\nrefresh dashboards + delete branch"
    PENDING_BRANCH --> DONE : "npm run task:accept -- <id> --review ACCEPTED\n(senior-reviewer / milestone-gate)\n[master] merge + active -> done + auto-unblock"

    PENDING_DONE --> DONE : "senior-reviewer milestone-gate\nsets state: DONE & review: ACCEPTED"
    PENDING_DONE --> READY : "FIX_REQUIRED creates linked bugfix\nor requeues defect"

    PARENT --> DONE : "All child tasks DONE"
    DONE --> [*]
```

### 2.2 Review State Machine (`review:`)

```mermaid
stateDiagram-v2
    [*] --> NOT_REQUESTED : "Default on creation\n(and for PARENT nodes)"
    NOT_REQUESTED --> ASYNC_REVIEW_DO_NOT_STOP : "Local worker task:submit sets PENDING_CHANGE\n(worker continues with next eligible READY task)"

    ASYNC_REVIEW_DO_NOT_STOP --> LOCAL_REVIEWED : "reviewer local-block PASS\n(no P0/P1 findings)"
    ASYNC_REVIEW_DO_NOT_STOP --> FIX_REQUIRED : "reviewer / senior-reviewer\nfinds P0/P1 defect"
    ASYNC_REVIEW_DO_NOT_STOP --> ACCEPTED : "senior-reviewer milestone-gate PASS\n(sets state: DONE)"

    LOCAL_REVIEWED --> ACCEPTED : "senior-reviewer milestone-gate PASS\n(sets state: DONE)"
    LOCAL_REVIEWED --> FIX_REQUIRED : "milestone-gate uncovers P0/P1"

    FIX_REQUIRED --> LOCAL_REVIEWED : "reviewer direct fix passes checks\nreview(<id>) commit"
    FIX_REQUIRED --> ESCALATED : "Unresolved after 1 retry ->\nREADY task with role: senior-reviewer\n(dependents kept BLOCKED)"
    ESCALATED --> ACCEPTED : "senior-reviewer resolves,\nunblocks dependents & accepts"

    ACCEPTED --> [*]
```

> **Capability-limitation rule:** Any completion claiming an unfixable tool/platform limitation must carry a `limitation_probe:` (minimal isolated test, pinned tool version, verbatim output). A `DONE` record without a probe is invalid and reverts to `PENDING_CHANGE`.

### 2.3 Session States (`STATUS.md`)

| Session `state:` | Meaning |
|---|---|
| `READY_USER_START` | Workspace initialized; awaiting user to start the autonomous loop. |
| `RUNNING` | Agent actively executing a claimed task in `tasks/active/`. |
| `BLOCKED` | Stopped because no `READY` work for local roles remains (`senior-reviewer` and `admin` tasks are skipped by local workers). |
| `OBJECTIVE_COMPLETED` | Objective in [tasks/ROOT.md](../tasks/ROOT.md) is fully complete. |

### 2.4 Child Task Lifecycle (same root feature branch)

Root IDs and branches remain 14 digits / `task/<root-id>`. Child records use `<root-id>-NN` and `parent:` points to the immediate parent. The local agent never edits the root task or a child file directly; the guarded CLI owns child record writes. Child records stay in the standard queues and are excluded from root-task pickup and dashboards. An active `task/<root-id>` branch is the worker's only eligible task family: other root-level `ACTIVE`/`READY` entries printed by `task:status` do not authorize a branch switch or a new claim. Root-level `READY: 0` also does not mean the current child queue is empty. The mandatory order is: resolve an open recovery planner; repeatedly load one leaf with `task:subtask-next`, implement that leaf, mark it `SUBTASK_DONE`, and fetch the next leaf; only after every descendant is terminal may the worker finish residual root acceptance checks and submit the root. A concrete `NO_SPLIT_REQUIRED` planner result with no work children returns execution to the root (available only for unfinished-run planners). After the first supported unfinished-run hard stop, the hook creates one READY recovery-planning child if no child is open and capacity allows; `task:subtask-next` reconciles this creation before selecting work. **In-session verification-failure auto-planning:** after **3 consecutive verification/test failures** on `task/<root-id>` (ignoring intervening edits and read-only commands such as `git diff` or `npm run out`; reset only by a passing verification command) with no open child tasks, the PreToolUse hook automatically creates one READY failure-triggered planning child (`plan_trigger: verify_failures`) without terminating the session or consuming the two-strike unfinished-run counter, immediately fencing edits until a validated 2–10 subtask batch is created (`NO_SPLIT_REQUIRED` is disabled for failure-triggered planners). The planning child and its generated work children are siblings under its `parent:` record, so the planning child can finish before implementation starts. The PreToolUse guard blocks repository edits, MCP calls, and unrecognized shell commands while a planner is open. After recovery batch completion, it requires `task:subtask-next` to select one active work leaf before allowing source edits; additional `task:subtask-create` calls are blocked from extending that recovery batch. During ordinary decomposition without a recovery planner, additional direct `task:subtask-create` calls remain available before the first selection, while repository edits stay blocked. Reads, diffs, `npm run out`, known tests/validators, and direct recovery CLI calls remain available (including harmless `2>&1` stderr-to-stdout merges; pipes, chaining, and file redirects remain blocked); inconsistent task-family records fail closed.

```mermaid
stateDiagram-v2
    [*] --> READY : task:subtask-create or recovery task:subtask-plan
    READY --> IN_PROGRESS : task:subtask-next
    IN_PROGRESS --> IN_PROGRESS : fresh session resumes same active leaf
    IN_PROGRESS --> SUBTASK_DONE : task:subtask-done
    IN_PROGRESS --> IN_PROGRESS : split; create children under this active parent
    SUBTASK_DONE --> PENDING_CHANGE : root task:submit after all descendants finish
    PENDING_CHANGE --> DONE : root task:accept --review ACCEPTED
    PENDING_CHANGE --> PENDING_CHANGE : root task:accept --review LOCAL_REVIEWED
    READY --> READY : root task:requeue resets family before branch archival
    IN_PROGRESS --> READY : root task:requeue resets family before branch archival
    SUBTASK_DONE --> READY : root task:requeue resets family before branch archival
    note right of IN_PROGRESS : Parent remains IN_PROGRESS while child work is open.
    note right of SUBTASK_DONE : Internal child completion only; not reviewer acceptance.
    note left of READY : Family limit is 20 records including root; recovery reserves planner + 2 work slots.
```

`task:submit` fails with `OPEN_SUBTASKS` while any descendant is `READY` or `IN_PROGRESS`. A 21st family record fails before file creation with `MAX_SUBTASK_COUNT_ERROR`, records planning metrics and locks the root for `reviewer`; it does not edit the root task or Git refs. Recovery planning requires at least three remaining family slots (one planner plus two work children); insufficient capacity fails closed with `SUBTASK_PLAN_CAPACITY_ERROR` and reviewer lock. Batch input validates the complete plan before writes. Each child file write is atomic; the batch key and per-child creation keys let an identical retry finish a partially written batch without duplicates, while a different plan is rejected until the incomplete batch is reconciled. If a session ends between a queue move and state write, the next child CLI call reconciles the exact matching record and resumes it.

---

## 3. End-to-End Sequence Diagrams

### 3.0 Component Architecture and Process Index

Current task-lifecycle component contracts:

```mermaid
classDiagram
    class LocalAgent {
      +selectAndClaimReadyTask()
      +implementAndValidate()
      +submitOrBlockThroughCLI()
      +rawGitCommitAuthority: none
    }
    class Supervisor {
      +administerHarnessAndBenchmark()
      +resolveOperatorEscalations()
    }
    class Reviewer {
      +reviewAndDirectFix()
      +requeueAfterReview()
    }
    class TaskCLI {
      +claim()
      +subtaskPlan()
      +subtaskCreate()
      +subtaskCreateBatch()
      +subtaskNext()
      +subtaskDone()
      +submit()
      +block()
      +accept()
      +requeue()
      +status()
      +metrics()
    }
    class ChildTask {
      +id: root-id-NN
      +parent: immediate-parent-id
      +state: READY|IN_PROGRESS|SUBTASK_DONE|PENDING_CHANGE|DONE
      +branch: task/root-id
      +batchKey: sha256
      +plannedBy: planning-child-id
    }
    class GuardHook {
      +enforceRoleAndBranchBoundaries()
      +detectCircuitBreakerAndCompactionHalts()
      +invokeSubtaskPlanAfterFirstHalt()
      +gateWritesOnTaskFamilyState()
    }
    class TaskRunTracker {
      +recordUnfinishedSession()
      +collectPlanningMetrics()
      +collectSubtaskTreeMetrics()
      +lockAfterSecondUnfinishedRun()
    }
    class SubmitReceiptValidator {
      +consumeExactIndexReceipt()
      +requireFreshVerifyLedgerEvidence()
    }
    class PreCommit {
      +runSecurityDocsAndLedgerGates()
      +skipDuplicateVerifyOnlyOnValidReceipt()
    }
    class ToolLedger {
      +recordToolResultAndVerifyToken()
    }
    class SupervisorLedger {
      +taskRuns
      +blockedTaskMetrics
      +submitVerifyReceipts
    }
    LocalAgent --> TaskCLI : claim/submit/block + child CLI
    Reviewer --> TaskCLI : accept/requeue + reviewer fixes
    Supervisor --> TaskCLI : operator overrides
    TaskCLI --> ChildTask : creates and transitions records
    GuardHook --> TaskCLI : first supported halt invokes subtaskPlan
    TaskCLI --> PreCommit : creates typed commits
    PreCommit --> SubmitReceiptValidator : checks receipt
    SubmitReceiptValidator --> ToolLedger : verifies PASS token
    GuardHook --> TaskRunTracker : records halted sessions
    TaskRunTracker --> SupervisorLedger : persists lock and metrics
```

| Process | Diagram | Owner |
|---|---|---|
| Select and claim READY task, implement, submit, review & accept | [§3.1](#process-task-handoff) | Local agent + reviewer |
| Report conflict; block, requeue, and resume independent work | [§3.2](#process-blocked-task) | Local agent + reviewer |
| Independent review and senior escalation | [§3.3](#process-review) | Reviewer / senior reviewer |
| Reuse submit verification through one-use receipt | [§3.4](#process-submit-receipt) | Local task CLI + Git hooks |
| Create a durable planning child after the first unfinished run; stop and escalate the second | [§3.5](#process-two-strike-escalation) | Guard hook + tracker + task CLI + `reviewer` |
| Plan, resume, batch-create, and finish child tasks; recover interrupted transitions and enforce the write gate | [§3.6](#process-child-task-lifecycle) | PreToolUse guard + local agent CLI; reviewer/operator owns acceptance and requeue |

<a id="process-task-handoff"></a>
### 3.1 Claim → Develop → Submit → Review & Accept

```mermaid
sequenceDiagram
    autonumber
    actor Dev as "Local Agent (Qwen)"
    participant Guard as "Settings + PreToolUse\n(task-guard-hook.py)"
    participant Post as "PostToolUse + Stop\n(post-edit-check & ledger)"
    participant CLI as "scripts/task-cli.py"
    participant Hooks as "Git Hooks\n(pre-commit / prepare-commit-msg)"
    participant Master as "Git: master"
    participant Branch as "Git: task/<id>"
    actor Rev as "reviewer / senior-reviewer"

    Note over Dev,Master: Phase 1 — Local agent selects and atomically claims READY work
    Dev->>CLI: npm run task:status
    CLI-->>Dev: Lists ACTIVE / READY / BLOCKED / ESCALATED tasks
    Dev->>CLI: npm run task:claim -- <id>
    CLI->>Master: Verify clean master & READY task in tasks/todo/
    CLI->>Master: git mv tasks/todo/<f> -> tasks/active/<f> (IN_PROGRESS)
    CLI->>Master: Refresh tasks/ROOT.md, KANBAN.md, STATUS.md
    CLI->>Hooks: git commit "task(<id>)[ops]: claim <id> -> IN_PROGRESS"
    Hooks-->>Master: security:staged + validate:docs + verify:ledger PASS
    CLI->>Branch: git checkout -b task/<id>
    CLI-->>Dev: Ready on task/<id>

    Note over Dev,Branch: Phase 2 — Scoped Implementation & Live Feedback
    loop Iterative edit & test cycle
        Dev->>Guard: edit/write_file on src/** or topic docs/**
        Guard-->>Dev: Allow (blocks tasks/**, STATUS/KANBAN/JOURNAL/STATS, milestone-review)
        Dev->>Branch: Write Apex / LWC / tests
        Branch->>Post: PostToolUse triggers automatically
        Post-->>Dev: "[IDE-CHECK]" (renmy validate / eslint) + "[LEDGER EV-NNN-xxxxxx]"
        Dev->>Branch: Run targeted renmy test / npm test
        Branch->>Post: PostToolUse records command exit code
        Post-->>Dev: "[LEDGER EV-NNN-xxxxxx] PASS"
    end

    Note over Dev,Branch: Phase 3 — Local agent submits through the deterministic CLI
    Dev->>CLI: npm run task:submit -- <id> --summary "..." --sources "..."
    CLI->>Branch: Verify no global dashboard edits on feature branch
    CLI->>Branch: Run full npm run verify (10 sub-gates)
    CLI->>Branch: Stamp Completion Record with live [LEDGER EV-...] tokens
    CLI->>Branch: Set state: PENDING_CHANGE, review: ASYNC_REVIEW_DO_NOT_STOP
    CLI->>Hooks: Separate commits: [code], [docs], [ops]
    Hooks-->>Branch: security:staged + validate:docs + verify:ledger; exact receipt may skip duplicate verify
    CLI->>Master: git checkout master (clean working tree)
    Dev->>Post: Stop hook checks final claims vs .supervisor/ledger/
    Post-->>Dev: Allow (no fabricated PASS / stale verify)
    Note over Dev,Master: Local agent immediately selects the next independent eligible READY task.

    Note over Master,Rev: Phase 5 — Review, Merge & Auto-Unblock
    Rev->>Branch: Inspect git diff master..task/<id> & Completion Record
    Rev->>CLI: npm run task:accept -- <id> --review ACCEPTED
    CLI->>Master: git merge --no-ff task/<id>
    CLI->>Master: git mv tasks/active/<f> -> tasks/done/<f> (DONE / ACCEPTED)
    CLI->>Master: Refresh dashboards + auto-unblock met dependents (BLOCKED -> READY)
    CLI->>Hooks: git commit "review(<id>)[ops]: accept <id> -> DONE"
    Hooks-->>Master: Full pre-commit gate PASS
    CLI->>Branch: git branch -d task/<id>
```

<a id="process-blocked-task"></a>
### 3.2 Escalation Path: Frozen Test / Contract Conflict → Block → Requeue → Fix

```mermaid
sequenceDiagram
    autonumber
    actor Dev as "Local Agent (Qwen)"
    participant Post as "PostToolUse\n(tool-ledger-hook.py)"
    participant CLI as "scripts/task-cli.py"
    participant Hooks as "scripts/githooks/pre-commit\n& verify-tool-ledger.py"
    participant Branch as "Git: task/<id>"
    participant Master as "Git: master"
    actor Rev as "reviewer / senior-reviewer"

    Note over Dev,Branch: Frozen test breaks under new contract (not in HEAD allowed_test_edits)
    Dev->>Branch: Implement src/ per inputs/assignment.xlsx
    Dev->>Branch: Run renmy test -> existing committed test FAILS
    alt Tempted to edit frozen test without authorization
        Dev->>Post: Attempts to modify committed *Test.cls after failure
        Post-->>Dev: "[FROZEN-TEST WARN]" (commit would fail FROZEN_TEST_ASSERT_MODIFIED)
    end
    Note over Dev: Refuses to weaken/modify frozen test (or self-unlock header)

    Dev->>CLI: npm run task:block -- <id> --blocker "FROZEN_TEST_CONFLICT: ..."
    CLI->>Branch: Verify no global dashboard edits on task/<id>
    CLI->>Branch: Write state: BLOCKED + blocker: + test_changes: in tasks/active/<f>
    CLI->>Hooks: git commit "task(<id>)[ops]: WIP BLOCKED — ..."
    Hooks->>Hooks: Run security:staged + validate:docs + verify:ledger (all MUST pass)
    Hooks->>Hooks: Detect task/* + --check-blocked-wip == 0 -> skip npm run verify
    Hooks-->>Branch: WIP escalation commit succeeds
    CLI->>Master: git checkout master (clean)
    Note over Dev,Master: Local agent may continue with another independent eligible READY task.

    Note over Master,Rev: Reviewer triages conflict top-down against inputs/assignment.xlsx
    Rev->>Branch: Inspect WIP diff & blocker quote vs assignment.xlsx
    alt Approved technical contract change (business behavior intact)
        Rev->>CLI: npm run task:requeue -- <id> --allow-test-edit src/.../FrozenTest.cls
        CLI->>Master: git mv tasks/active/<f> -> tasks/todo/<f> (state: READY)
        CLI->>Master: Commit allowed_test_edits: [src/.../FrozenTest.cls] into HEAD on master
        Note over Rev,Dev: Reviewer requeues with explicit test authorization; local agent may claim the task and edit only the authorized test.
    else Business / functional disagreement
        Rev->>Rev: Escalate to senior-reviewer / User for functional ruling
    end
```

<a id="process-review"></a>
### 3.3 Online Review Asymmetric Direct-Fix & Senior Escalation

```mermaid
sequenceDiagram
    autonumber
    actor Rev as "reviewer (Online)"
    participant Repo as "Git: master / task branch"
    actor Senior as "senior-reviewer (Frontier / User)"

    Rev->>Repo: Review PENDING_CHANGE task (diff + checks + requirements)
    alt No P0 / P1 findings
        Rev->>Repo: Set review: LOCAL_REVIEWED (awaits milestone-gate DONE)
    else P0 / P1 defect found
        Rev->>Repo: Set review: FIX_REQUIRED + create evidence bugfix task (role: reviewer)
        Rev->>Repo: Execute direct fix (max 1 retry) and commit review(<id>)[code|docs|ops]
        alt Direct fix passes full npm run verify
            Rev->>Repo: Record bugfix task in tasks/done/ (review: LOCAL_REVIEWED)
        else Still unresolved after 1 retry
            Rev->>Repo: Open READY escalation task (role: senior-reviewer) in tasks/todo/
            Rev->>Repo: Keep affected developer dependents BLOCKED
            Senior->>Repo: Resolve root cause, lift escalation lock, optionally wipe AutoMemory
            Senior->>Repo: Run milestone-gate acceptance -> state: DONE, review: ACCEPTED
        end
    end
```

<a id="process-submit-receipt"></a>
### 3.4 Submit Verification Receipt: Exact-Index One-Time Skip

```mermaid
sequenceDiagram
    autonumber
    actor Sup as "Supervisor / Codex"
    participant CLI as "task-cli.py submit"
    participant Ledger as "Tool evidence ledger"
    participant Hook as "Git pre-commit"
    participant Validator as "verify-tool-ledger.py"
    participant Git as "Git index / task branch"

    Sup->>CLI: Submit reviewed task with verify enabled
    CLI->>Git: Snapshot src/ and stubs/
    CLI->>CLI: Run npm run verify
    CLI->>Ledger: Read fresh verify PASS token
    CLI->>Git: Snapshot src/ and stubs/ again
    alt Verify fails or code changed during verify
        CLI-->>Sup: Fail submission; do not issue receipt
    else Verify passes and snapshots match
        CLI->>Git: Stage code; capture branch, HEAD, write-tree, exact paths
        CLI->>CLI: Write 120-second single-use receipt
        CLI->>Git: Commit child with nonce in its environment
        Git->>Hook: Run pre-commit
        Hook->>Hook: Run security:staged, validate:docs, verify:ledger
        Hook->>Validator: --check-submit-verified
        Validator->>Git: Check branch, HEAD, write-tree, paths, clean toolchain
        Validator->>Ledger: Check fresh verify PASS and no later edit
        alt Exact receipt validates
            Validator->>Validator: Consume receipt
            Validator-->>Hook: Valid; skip duplicate npm run verify only
            Hook-->>Git: Commit proceeds; other gates remain enforced
        else Receipt missing, expired, replayed, forged, or mismatched
            Validator-->>Hook: Invalid; fail closed
            Hook->>Hook: Run full npm run verify
            Hook-->>Git: Commit proceeds only if verification passes
        end
        CLI->>CLI: Delete receipt in finally
    end
```

<a id="process-two-strike-escalation"></a>
### 3.5 Two-Strike Unfinished-Run Escalation, Planning Child & Metrics

```mermaid
sequenceDiagram
    autonumber
    actor Dev as "Local Agent (Qwen)"
    participant Guard as "PreToolUse task-guard-hook.py"
    participant Tracker as "task_run_tracker.py"
    participant CLI as "task-cli.py (recovery / lifecycle)"
    participant Ledger as ".supervisor/ledger"
    actor Sup as "Supervisor / Codex"
    actor Reviewer as "reviewer"

    Dev->>Guard: Tool call trips circuit breaker or compaction halt
    Guard->>Tracker: Record session, halt reason, diff hash, failure count/signature
    Tracker->>Ledger: Persist run 1/2
    Guard->>CLI: task:subtask-plan (first supported unfinished run)
    alt No open child and at least 3 family slots remain
        CLI->>CLI: Derive parent from task/<id>; write one READY planning child with stable event key
        CLI-->>Guard: PLANNING_CHILD_CREATED
    else Existing open child
        CLI-->>Guard: OPEN_SUBTASK_EXISTS; do not duplicate
    else Insufficient capacity
        CLI->>Tracker: Lock root as SUBTASK_PLAN_CAPACITY_ERROR for reviewer
        CLI-->>Guard: Fail closed; do not create partial task files
    end
    Guard-->>Dev: continue=false; close current session and preserve task state
    alt Same session tries to resume
        Dev->>Guard: Another PreToolUse call with same session ID
        Guard-->>Dev: Stop; require a fresh session with saved task state
    else One fresh session retries
        Dev->>Guard: New session on same task/<id>
        Guard-->>Dev: Permit the single retry
        Dev->>Guard: npm run task:subtask-plan (reconcile first event if hook stopped before child creation)
        Guard->>CLI: subtask-plan
        CLI-->>Guard: Existing planner/open child or no-op
        Dev->>Guard: npm run task:subtask-next
        Guard->>CLI: subtask-next
        CLI-->>Dev: Print the recovery planning child before implementation resumes
        alt Retry completes and worker submits
            Dev->>Guard: task:submit after validation
            Guard->>CLI: submit
            CLI->>Tracker: Reset unfinished-run streak
        else Second session also halts unfinished
            Guard->>Tracker: Record run 2/2; set REPEATED_UNFINISHED_RUNS lock
            Tracker->>Ledger: Append task-sizing and failure metrics JSONL
            Guard-->>Dev: Hard stop; no repository commit; WIP remains reviewable
            Guard-->>Sup: Surface reviewer assignment and lock in task:status
            Sup->>Reviewer: Hand off blocked task, WIP diff, and planning metrics
            Note over Guard,Reviewer: Further sessions on this task stay locked until supervisor requeues after review
            Reviewer->>Sup: Return findings and a fix or decomposition recommendation
            Sup->>CLI: Requeue after reviewing the handoff
            CLI->>Tracker: Clear run state for the task
        end
    end
```

<a id="process-child-task-lifecycle"></a>
### 3.6 Child Task Planning, Resume, Split & Root Handoff

```mermaid
sequenceDiagram
    autonumber
    actor Dev as "Local Agent (Qwen)"
    participant Guard as "PreToolUse task guard"
    participant CLI as "scripts/task-cli.py"
    participant Root as "Root task file"
    participant Child as "Standard task queues"
    participant Branch as "Git task/<root-id>"
    actor Sup as "Supervisor / reviewer"

    Note over Dev,Branch: Root is already IN_PROGRESS on its assigned feature branch.
    Note over Dev,Branch: This branch's root family has exclusive priority; ignore other root tasks in global task:status output.
    opt First unfinished-run recovery
        Guard->>CLI: task:subtask-plan
        CLI->>Root: Read first unfinished event; derive root and reserve planner + 2 work slots
        CLI->>Child: Create exactly one READY planning child, or return existing open child
        Dev->>Guard: task:subtask-next on fresh session
        Guard->>CLI: allow direct child command only
        CLI-->>Dev: Print planner child before ordinary implementation
        loop While the planner is open
            Dev->>Guard: edit/write or shell command
            alt Repository write or unrecognized shell command
                Guard-->>Dev: block PLANNING_ONLY; preserve read, diff, tests, validators, and planning CLI
            else Read-only inspection, test, or direct planning CLI
                Guard-->>Dev: allow
            end
        end
        Dev->>Dev: Write flat JSON array (2–10 subtasks) to .qwen/subtask-plan.json
        Dev->>Guard: task:subtask-create-batch --plan-file .qwen/subtask-plan.json
        Guard->>CLI: allow direct batch command; reject shell chaining
        CLI->>CLI: Validate schema, artifacts (file or file#symbol), estimates, and family capacity
        alt Valid complete batch
            CLI->>Child: Atomically write standard READY siblings with batch and per-child keys
            Dev->>Guard: task:subtask-done -- <planner-id>
            Guard->>CLI: Complete active planner child
            CLI->>Child: Mark planner SUBTASK_DONE; work children remain READY
        else No useful split
            Dev->>Guard: task:subtask-done -- <planner-id> --summary NO_SPLIT_REQUIRED: ...
            Guard->>CLI: Require concrete summary on planning child
            CLI->>Child: Record auditable no-split result; mark planner SUBTASK_DONE
        else Invalid input or conflicting partial batch
            CLI-->>Dev: Reject before additional task-file writes; same batch key may be replayed to recover
        end
    end
    opt Ordinary decomposition without a recovery planner
        Dev->>Guard: task:subtask-create -- <parent-id> ... artifact/scope/acceptance
        Guard->>CLI: allow direct child creation; reject chaining
        CLI->>Branch: require exact task/<root-id> and active root
        CLI->>Root: validate parent IN_PROGRESS; leave parent file unchanged
        CLI->>Child: create next family ID as READY in tasks/todo/
        loop Until the ordinary plan is represented
            Dev->>Guard: repeat subtask-create for another concrete artifact
            Guard->>CLI: allow controlled task creation; keep source writes fenced
            CLI->>Child: create another READY record (family cap 20 incl. root)
        end
    end
    Dev->>Guard: task:subtask-next
    Guard->>CLI: allow direct child command only
    CLI->>Child: resume existing IN_PROGRESS leaf, else select lowest READY leaf
    alt Open work children remain
        opt No active leaf is selected yet
            Dev->>Guard: attempt a source edit
            Guard-->>Dev: block SUBTASK_SELECTION_REQUIRED
            Dev->>Guard: task:subtask-next
            Guard->>CLI: reconcile queue state and activate one leaf
            CLI-->>Dev: print the selected IN_PROGRESS child
        end
        Guard->>Guard: require exactly one active work leaf before source edits
    else No open child remains (e.g. NO_SPLIT_REQUIRED)
        Guard-->>Dev: allow root task source edits
    end
    alt Interrupted during child queue move
        CLI->>Child: reconcile exact matching READY/IN_PROGRESS copy
        CLI->>Dev: print the same active child for resumption
    else Parent is a READY container after requeue
        CLI->>Child: promote its ancestor chain to IN_PROGRESS, then activate leaf
        CLI->>Dev: print child record and artifact-specific scope
    else Duplicate or inconsistent task-family records
        Guard-->>Dev: fail closed; allow reconciliation/read/test only
    end
    Dev->>Branch: edit allowed source files for the selected child
    Dev->>Guard: task:subtask-done -- <child-id>
    Guard->>CLI: validate active child in current family
    CLI->>Child: atomically mark SUBTASK_DONE
    opt All descendants of a container are complete
        CLI->>Child: mark that parent SUBTASK_DONE
    end
    loop Process the current family sequentially until every descendant is terminal
        Dev->>Guard: task:subtask-next
        Guard->>CLI: resume active leaf or select next READY leaf
        CLI->>Dev: print one child record; do not switch to another root task
        Dev->>Branch: implement only this leaf's scope
        Dev->>Guard: task:subtask-done -- <child-id>
    end
    Dev->>Sup: report root implementation, completed child IDs, diff and checks
    Sup->>CLI: task:submit -- <root-id> ...
    alt Any child remains READY or IN_PROGRESS
        CLI->>Sup: reject with OPEN_SUBTASKS; no submit commits
    else Every child is SUBTASK_DONE
        CLI->>Branch: verify, then commit root + child PENDING_CHANGE records
        CLI->>Sup: return to master for review
        alt Accepted
            Sup->>CLI: task:accept --review ACCEPTED
            CLI->>Child: move all descendants to DONE with the root
        else Requeued
            Sup->>CLI: task:requeue
            CLI->>Child: preserve records as READY before branch archival/drop
        end
    end
```

---

## 4. Hook, Guardrail & Verification Pipeline

Every tool call, file save, agent turn completion, and Git commit passes through layered, deterministic gates so local agents cannot silently bypass rules or fabricate verification results.

```mermaid
flowchart TD
    START(["Agent Action"])

    L0["Layer 0: .qwen/settings.json\npermissions.deny\n(blocks Read/Edit on .supervisor, settings,\nworker, ops, scripts, tasks, milestone-review)"]
    L1["Layer 1: PreToolUse\nscripts/task-guard-hook.py\n(blocks task/ops/worker/root-config edits, master edits,\nrequires planner handoff and active work leaf before task-branch writes,\nallows read/test/recovery CLI; blocks task:accept|requeue, deploy:org,\nraw git commits, branch/merge bypasses, redirects)"]
    EXEC["Tool Execution\n(edit / write_file / run_shell_command / MCP)"]
    L2A["Layer 2a: PostToolUse (edit/write_file)\nscripts/post-edit-check.py\nImmediate [IDE-CHECK]: renmy validate / eslint / meta"]
    L2B["Layer 2b: PostToolUse (all evidence tools)\nscripts/tool-ledger-hook.py --event post\nAppend .supervisor/ledger + [LEDGER EV-NNN-xxxxxx]\n+ [FROZEN-TEST WARN]"]
    L3["Layer 3: PostToolUseFailure\nscripts/tool-ledger-hook.py --event failure\nLog failure + warn against claiming PASS"]
    L4["Layer 4: Stop Hook\nscripts/tool-ledger-hook.py --event stop\nBlock fabricated verify PASS, fake MCP lookup,\nstale verify after src/ edit, unresolved IDE-CHECK"]
    L5["Layer 5: Git prepare-commit-msg\nscripts/githooks/prepare-commit-msg\nBlock git commit --amend on feature branch\nif HEAD is already ancestor of master"]
    L6["Layer 6: Git pre-commit\nscripts/githooks/pre-commit\n1. security:staged (gitleaks)\n2. validate:docs\n3. verify:ledger\n4. npm run verify unless exact one-use submit receipt validates; never skip gates 1–3"]

    START --> L0
    L0 -- "allowed" --> L1
    L1 -- "allowed" --> EXEC
    EXEC -- "success" --> L2A
    EXEC -- "success" --> L2B
    EXEC -- "error" --> L3
    L2A --> L4
    L2B --> L4
    L3 --> L4
    EXEC -- "git commit" --> L5 --> L6
```

### 4.1 Hook & Gate Reference Table

| Layer / Event | Trigger / Matcher | Script / Config | What It Checks | Failure Behavior |
|---|---|---|---|---|
| **Static Permissions** | Before any tool dispatch | `.qwen/settings.json` (`permissions.deny`) | Denies `Read`/`Edit` on `.supervisor/**`, `.qwen/settings*.json`, credentials; denies `Edit` on `tasks/**`, `ops/**`, `worker/**`, `knowledge/**`, `scripts/**`, `QWEN.md`, `docs/milestone-review-*.md`, `inputs/**`, root toolchain configs (`jest.config.js`, `eslint.config.js`, `tsconfig*.json`, `.forceignore`, `sfdx-project.json`) | Tool denied immediately before execution |
| **`PreToolUse`** | `edit\|write_file\|replace\|run_shell_command\|tool_call\|mcp__.*` | [`scripts/task-guard-hook.py`](../scripts/task-guard-hook.py) | Blocks direct edits to task/ops/worker/milestone-review files and root configs; blocks `src/`/`stubs/`/`docs/` edits on `master`/`main`; on `task/<id>`, blocks repository edits, MCP calls, and unknown shell commands while a planning child is open, then requires exactly one active work leaf before source edits; a parent `task:submit` blocked by that fence explains the serial child workflow and root-family priority; permits reads, diffs, known tests/validators, and direct recovery CLI; fails closed on duplicate or inconsistent family records; also blocks `task:accept|requeue`, `deploy:org`, raw Git commit/state-transition and branch/merge bypasses, hook tampering, and shell redirects into protected files | Returns JSON `{"decision": "block", "reason": "..."}` for disallowed operations |
| **`PostToolUse` (IDE)** | `edit\|write_file` | [`scripts/post-edit-check.py`](../scripts/post-edit-check.py) | Runs fast file-scoped checks on `src/`: `renmy validate` for `.cls`/`.trigger` (also surfacing missing sibling `-meta.xml` warnings), ESLint for LWC `.js`, identifier-bounded SFDX/contract checks (so sibling prefix overlaps like `*Service` vs `*ServiceTest` never false-fail) | Injects concise `[IDE-CHECK]` diagnostics into agent context |
| **`PostToolUse` (Ledger)** | `run_shell_command\|edit\|write_file\|replace\|tool_call\|tool_search\|web_*\|mcp__.*` | [`scripts/tool-ledger-hook.py`](../scripts/tool-ledger-hook.py) `--event post` | Appends tamper-evident event to `.supervisor/ledger/`; emits `[LEDGER EV-NNN-xxxxxx]` receipt; detects edits to committed tests (`[ALLOWED-TEST-EDIT]` with `--test-changes` reminder when pre-authorized in `HEAD` `allowed_test_edits:`, otherwise `[FROZEN-TEST WARN]` after a recent test/verify failure) | Emits `[LEDGER EV-...]`, `[ALLOWED-TEST-EDIT]`, or `[FROZEN-TEST WARN]` |
| **`PostToolUseFailure`** | Same matcher as above | [`scripts/tool-ledger-hook.py`](../scripts/tool-ledger-hook.py) `--event failure` | Records failed tool invocation in ledger | Injects explicit warning against reporting `PASS` |
| **`Stop`** | End of every assistant turn | [`scripts/tool-ledger-hook.py`](../scripts/tool-ledger-hook.py) `--event stop` | Cross-checks assistant response against active session ledger: blocks unverified `npm run verify PASS` claims, unverified MCP/web claims, stale `verify` after later `src/` edits, and unresolved `[IDE-CHECK]` failures | Blocks turn finish and forces honest correction |
| **Git `prepare-commit-msg`** | Every `git commit` | [`scripts/githooks/prepare-commit-msg`](../scripts/githooks/prepare-commit-msg) | Detects `git commit --amend` on non-`master`/`main` branches when `HEAD` is already an ancestor of `master`/`main` | Aborts commit (`exit 1`) so failed `pre-commit` retries never corrupt `master` history |
| **Git `pre-commit`** | Every `git commit` (active via `core.hooksPath scripts/githooks`) | [`scripts/githooks/pre-commit`](../scripts/githooks/pre-commit) | Always runs: (1) `npm run security:staged` (gitleaks), (2) `npm run validate:docs`, (3) `npm run verify:ledger`. If `src/` or toolchain files are staged: runs full `npm run verify`, **except** on `task/*` when `--check-blocked-wip` confirms a `BLOCKED` escalation commit | Aborts commit (`exit 1`); operator-only bypass requires `.supervisor/pre-commit.disabled` (`npm run hooks:off`) |
| **Ledger & Frozen-Test Gate** | Called by `pre-commit` (`npm run verify:ledger`) | [`scripts/verify-tool-ledger.py`](../scripts/verify-tool-ledger.py) `--staged` | Verifies cited `[EV-...]` receipts exist in ledger; enforces Frozen Test Policy (`FROZEN_TEST_SKIP`, `FROZEN_TEST_ASSERT_MODIFIED`, `FROZEN_TEST_SELF_UNLOCK`, rejects wildcards, requires `- test_changes:` rationale) | Aborts commit with explicit violation code |
| **Full Local CI (`npm run verify`)** | Called by worker `task:submit` & relevant pre-commit | [`scripts/verify-local-ci.js`](../scripts/verify-local-ci.js) | Runs 9 local sub-gates without early-stopping plus the 10th real-org gate (skipped if any local gate already failed): (1) `validate:docs`, (2) `validate:sfdx`, (3) `validate:contracts`, (4) `typecheck:lwc`, (5) `lint`, (6) Jest, (7) `analyze:apex`, (8) `renmy validate`, (9) `renmy test`, (10) `validate:org` against `<SF_VALIDATE_ORG>` | Exits non-zero if any sub-gate fails |
| **Post-Compaction / Two-Strike Hard-Stop** | `PostCompact` → `PreToolUse` / `Stop` | [`scripts/tool-ledger-hook.py`](../scripts/tool-ledger-hook.py) + [`scripts/task-guard-hook.py`](../scripts/task-guard-hook.py) + [`scripts/task_run_tracker.py`](../scripts/task_run_tracker.py) | Records compaction and per-task unfinished sessions; first halt closes that session, one fresh session may retry, second unfinished session escalates as `REPEATED_UNFINISHED_RUNS` to `reviewer`, stores planning metrics and makes no commit; that task remains locked until reviewer action and `task:requeue` | Stops with explicit fresh-session or reviewer handoff guidance |
| **Post-Review / Milestone Org Deploy** | Manual after `task:accept` or milestone close | [`scripts/validate-org.py`](../scripts/validate-org.py) (`validate:org:full` / `deploy:org`) | Operator/reviewer runs `npm run validate:org:full` (full `stubs/+src/` `--dry-run` + `RunLocalTests`) and `npm run deploy:org` (atomic full deploy to `<SF_VALIDATE_ORG>` with `RunLocalTests`, recording `HEAD` SHA in `.supervisor/org-deployed-sha.txt`). Workers must never run `deploy:org`. | Fails atomically without modifying org state if any compile/test error occurs |

### 4.2 Frozen Test Policy Summary

- **Draft tests** (new test files not yet committed in `HEAD`): editable until first verified commit; `.skip` / `xit` / `xdescribe` / commented-out assertions remain forbidden (`FROZEN_TEST_SKIP`).
- **Committed tests** (present in `HEAD`): frozen by default for all subsequent tasks.
  - Purely **additive** test methods/assertions and whitespace reformats: **allowed**.
  - **Modifying/deleting existing assertions**: **blocked** (`FROZEN_TEST_ASSERT_MODIFIED`) unless the exact file path is pre-authorized in `allowed_test_edits: [...]` committed in `HEAD` (by `manager` / `reviewer` / `senior-reviewer`) **and** justified under `- test_changes:`.
  - **Self-unlock attempt** (adding `allowed_test_edits:` or changing `- role:` locally on a developer task): **blocked** (`FROZEN_TEST_SELF_UNLOCK`).

---

## 5. Deterministic CLI Quick Reference

All task transitions run through [`scripts/task-cli.py`](../scripts/task-cli.py) via `package.json` scripts:

| Command | Required Branch | Typical Caller | Exact Deterministic Actions | Resulting Branch |
|---|---|---|---|---|
| `npm run task:status` | Any | Any role | Prints current branch, uncommitted count, and global root-task `ACTIVE` / `READY` / `BLOCKED` queues; child tasks are intentionally excluded and must be loaded with `task:subtask-next`; on `task/<root-id>`, other root rows are not eligible work | Unchanged |
| `npm run task:metrics` | Any | Supervisor/operator (read-only) | Prints aggregate blocked-task sizing/failure metrics and advisory recommendations with sample counts | Unchanged |
| `npm run task:subtask-create -- <parent-id> ...` | `task/<root-id>` | Local agent | Creates a standard `READY` child with a family-wide `<root-id>-NN` ID, immediate parent, artifact-specific scope, deterministic duplicate protection, and a 20-record hard cap; repeated direct calls may finish ordinary decomposition before the first child is selected, but cannot extend a recovery batch | Same feature branch |
| `npm run task:subtask-plan` | `task/<root-id>` | Guard hook / local agent on resume | Idempotently reconciles the first supported unfinished-run event into one READY planning child; no-ops when no plan is required, resumes an open child, and locks for reviewer if planner + 2 work slots cannot fit | Same feature branch |
| `npm run task:subtask-create-batch -- --plan-file .qwen/subtask-plan.json` | `task/<root-id>` | Active planning child | Reads a flat JSON array (2–10 work subtasks, file-only or `path#symbol` artifacts; legacy `--plan-json` / `--plan-base64` still supported) from `.qwen/subtask-plan.json`, validates estimates and family capacity before writing; stable batch/child keys recover the same partial batch | Same feature branch |
| `npm run task:subtask-next` | `task/<root-id>` | Local agent | Recovers an interrupted queue move; resumes the active leaf first, otherwise activates and prints the lowest-ID `READY` leaf | Same feature branch |
| `npm run task:subtask-done -- <child-id> [--summary "NO_SPLIT_REQUIRED: ..."]` | `task/<root-id>` | Local agent | Atomically marks the active child `SUBTASK_DONE`; a planning child may persist a concrete no-split summary; repeated calls are idempotent | Same feature branch |
| `npm run task:claim -- <id>` | Clean `master` | Local worker | Moves `tasks/todo/<f> → tasks/active/<f>` (`IN_PROGRESS`), restores nested child containers to `IN_PROGRESS`, updates dashboards, creates the `[ops]` claim commit on `master`, and checks out `task/<id>` | `task/<id>` |
| `npm run task:block -- <id> --blocker "<reason>" [--test-changes "<text>"]` | `task/<id>` | Local worker | Records `BLOCKED` + blocker/test rationale, preserves WIP in a task commit, and returns to `master` | Clean `master`; worker may continue with another eligible task |
| `npm run task:submit -- <id> --summary "<text>" --sources "<refs>" --traceability "<req :: impl :: test>" [--test-changes "<reason>"]` | `task/<id>` | Local worker | Rejects any open child with `OPEN_SUBTASKS` and the `task:subtask-next` -> implement leaf -> `task:subtask-done` continuation; only after all descendants are terminal, runs `npm run verify`, promotes child records to `PENDING_CHANGE`, commits root + children with separate `[code]`/`[docs]`/`[ops]` categories, and returns to `master` | Clean `master`; worker continues with the next eligible task |
| `npm run task:accept -- <id> [--review ACCEPTED\|LOCAL_REVIEWED]` | Clean `master` | Reviewer/operator after approval | Merges `task/<id>`, moves root and every descendant to `done/` in the matching review state, refreshes dashboards, auto-unblocks met dependents, commits `[ops]`, and deletes the task branch | Clean `master` |
| `npm run task:requeue -- <id> [--allow-test-edit <path>] [--drop-branch]` | `master` | Reviewer/operator after review | Preserves root and child records as `READY` in `todo/`, clears blockers/branch markers, refreshes dashboards, commits `[ops]`, then drops or archives `task/<id>` | Clean `master` |
| `npm run out -- <cmd> <file>` (`find`, `sections`, `errors`, `head`, `tail`, `slice`, `grep`, `stats`) | Any | Any role | Bounded read-only inspector ([`scripts/out-view.py`](../scripts/out-view.py)) for spilled logs in `.tool-out/<tool>-YYYYMMDDHHMMSS.out` (supports `latest` / `latest:<prefix>`, default 25 / hard max 40 lines, max 300 chars/line, no path traversal; quoted regex alternation such as `npm run out -- grep latest "FAIL|Error:"` is allowed while unquoted pipes/chaining/subshells remain blocked; error filters and `[VERIFY-OUT]`/`[TOOL-OUT]` previews exclude `node_modules/` frames and passing `√`/`✓` lines while surfacing Jest `●`/`×`/`Expected:`/`Received:`, ESLint, and Apex `renmy` `✗`/`Assertion Failed`/`Class.*: line N` markers) | Unchanged |

> **Validator branch isolation ([`scripts/validate-workbench.py`](../scripts/validate-workbench.py)):** On `master`, live dashboards (`STATUS.md`, `KANBAN.md`, `tasks/ROOT.md`) are validated strictly against exact queue paths. Historical reports (`docs/milestone-review-*.md`, `tasks/done/*.md`, `JOURNAL.md`) accept task links in any queue (`todo`/`active`/`done`) so claiming on `master` never forces edits to archived reports. On `task/*` branches, `tasks/active/` also permits `PENDING_CHANGE` after `task:submit`.

---

## 6. Operational Hygiene, Interactive Chat & Disaster Recovery

- **Interactive chat DFS protocol (user/operator sessions only — not autonomous local runs):** During interactive triage, planning, review, or `BLOCKED` handoffs: (1) list only the concise current-level task table (`YYYY-MM-DD/HH:MM:SS`, `Typ` sorted `BUG` → `FEATURE` → `IMPROVEMENT` → `RESEARCH`, title, state); (2) once one item is selected, solve it in depth without sidetracking (park unrelated discoveries as atomic tasks); (3) split & recurse if finer granularity is needed; (4) upon closing an item, return to the nearest parent level and reprint the updated list.
- **Reviewer direct-fix & manual git rules (operator / `reviewer` / `senior-reviewer`):** Reviewer direct fixes commit with `review(<task-id>)[code|docs|ops]: <short summary>` and record a linked evidence task in `tasks/done/` (`- role: reviewer`) so `task-stats.py` separates reviewer work from developer metrics. When editing shared files manually, stage only relevant hunks (`git add -p`), inspect full `git diff --cached`, verify `git show --stat` and `git status --short`, and never mix categories in one commit.
- **Local inference entry point:** Start local LLM routing via `D:\ai\llama-cpp\start-llama-router.cmd` (`127.0.0.1:8080`, sampling preset aligned with `~/.qwen/settings.json` and `~/.jetbrains/acp.json`; see [IDE-START.md](setup/IDE-START.md)).
- **AutoMemory discipline & forced wipe (operator/reviewer):** `MEMORY.md` has the **lowest precedence**. Background `AutoDream` is disabled to protect the single-GPU server; in interactive sessions run `npm run memory:check-dream` and run `/dream` manually during idle time if `[DREAM-DUE]`. After any serious agent defect in any local role (authority inversion, fabricated tool claims, repeated compile/lint blind spots, stale rules), run a mandatory memory audit first (promote verified technical patterns into `knowledge/`, delete erroneous/stale/prior-interview notes), then execute a **forced memory wipe** of `~/.qwen/projects/<project-slug>/memory/` before resuming autonomous runs.
- **Verified DR Backup (`npm run backup:dr`):** [`scripts/backup-dr.py`](../scripts/backup-dr.py) builds a GDrive-safe snapshot containing `qwen-repo.bundle` (`git bundle --all`, verified), `dr-configs.bundle` (versioned settings/hooks/presets), unpacked DR docs, `MANIFEST.json` (SHA-256), runs `gitleaks` before archiving, and mirrors to Google Drive (`--gdrive-dir` or `WORKBENCH_GDRIVE_DR_DIR`). Never sync raw `.git/` onto cloud storage.
- **Hook status check:** `npm run hooks:status` (operator toggle `hooks:on` / `hooks:off` via `.supervisor/pre-commit.disabled` — never touched by local agents).
- **Harness self-tests:** `npm run test:task-cli` ([test/test_task_cli.py](../test/test_task_cli.py)), `npm run test:ledger` ([test/test_tool_ledger.py](../test/test_tool_ledger.py)), `npm run test:out` ([test/test_tool_output.py](../test/test_tool_output.py)), `npm run test:contracts` ([test/test_contracts.py](../test/test_contracts.py)), and `npm run test:org-validator` ([test/test_validate_org.py](../test/test_validate_org.py)).
