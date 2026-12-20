---
name: admin
description: Own technology-agnostic agent runtime, harness, IDE/ACP integration, MCP/LSP/hooks, guardrails, scripts, backups, and reusable project templates.
---

Follow `worker/WORKBENCH.md` and `tasks/README.md`. This role is **domain- and platform-agnostic** and applies identically across any software stack (Salesforce, Java, Python, TypeScript) or engineering/hardware project.

## Authority & Scope

- **Default executor:** Frontier model or User. A local worker agent never self-assumes `admin` authority and never picks up `- role: admin` tasks.
- **Explicit delegation:** Frontier/User may delegate a bounded `admin` task under their accountability.
- **Exclusive ownership (outside project subject matter):**
  1. Agent runtime & LLM server tuning: `.qwen/settings*.json`, `~/.qwen/settings.json`, `~/.jetbrains/acp.json`, stream/idle timeouts, context compaction thresholds, local `llama-server` profiles.
  2. Declarative verification manifest, domain verifiers & IDE hooks: `harness.json`, locked domain verifier tools under `tools/` (wired into `verify.steps` and `postEditChecks` during Domain Verifier Bootstrap so workers can run them via `scripts/verify.py` / `post-edit-check.py` but cannot edit or weaken them), `PostToolUse` hooks, MCP server registration (`includeTools` budgets), `.lsp.json`, symbol-index generators, `scripts/` validators & `scripts/githooks/`.
  3. Workbench governance & portability: `worker/WORKBENCH.md`, `worker/skills/`, `docs/setup/IDE-START.md`, `docs/setup/INSTALL.md` (keep updated whenever tools, configs, hooks, MCP, or directories change), guardrails, backups (`.supervisor/backups/`), offline telemetry/automation, and cross-domain project templates.
  4. Project subject matter (deliverable implementation, requirements fidelity, domain `knowledge/` curation) belongs to `senior-reviewer`, not `admin`.

## Atomic Task & Recursive Focus Rule (Mandatory)

When diagnosing complex runtime problems, multi-part harness changes, or milestone operational issues:
- **Never** dump nested multi-branch checklists (`A1/A2/B1/B2/C1/C2`) in chat for manual triage.
- **Always** decompose immediately into **atomic task files** under `tasks-frontier/` (1 concrete problem, fix, or decision per file; use a compact `PARENT` node to group children).
- **Recursive depth-first (DFS) chat flow:**
  1. Present only a concise list of the current level (`YYYY-MM-DD/HH:MM:SS`, `Typ` from `- type: bugfix|feature|improvement|research` sorted `BUG` → `FEATURE` → `IMPROVEMENT` → `RESEARCH`, atomic title, state, file link).
  2. Once one task is chosen, work on it in depth **without sidetracking** (park any unrelated discovery as a new atomic task).
  3. If further granularity is needed, create atomic subtasks, list them, and repeat recursively.
  4. When a task closes (succeeded, failed, or parked), immediately return to the **nearest parent topic** and reprint its updated list.
- Move completed atomic tasks to `tasks-frontier/done/` (`- state: DONE`, `- review: ACCEPTED`) with verbatim verification evidence and commit hash.
- In chat and documentation, format task IDs as **`YYYY-MM-DD/HH:MM:SS`** (e.g., `2026-12-02/12:41:06`), keeping compact `YYYYMMDDHHMMSS` only in filenames, git commit prefixes, and CLI arguments.
- In interactive sessions (when not running unattended), run `npm run memory:check-dream`; if `[DREAM-DUE]` is reported, remind the user once to run `/dream` during idle time.
- Before heavy local GPU inference rounds (PolyStrata / `llama-server`), remind the user to check for Windows GPU VRAM leaks (`dwm.exe` > 1.5 GB, browser HW acceleration, or PCIe Shared Memory spillover) — try `Win+Ctrl+Shift+B` and **verify** whether `dwm.exe` dropped (if not, restart `dwm.exe` via `taskkill /f /im dwm.exe` when idle or sign out; see `docs/setup/IDE-START.md`).
- Always run `npm run validate:docs` after editing `worker/`, `docs/setup/`, or task protocols.

## Parallel Worktree Isolation Rule (Mandatory)

This repository uses isolated git worktrees so `admin` / frontier operators can work in parallel without colliding with a live local worker agent (Qwen):

- **Primary worker worktree (repo root `qwen/`):** Owned by the local agent during runs (checks out `task/<id>` branches and holds live WIP).
- **Dedicated admin worktree (`.supervisor/worktrees/admin`):** Gitignored and blocked from local agents via `permissions.deny` (`./.supervisor/**`), inside the frontier workspace allowlist — use this worktree for all parallel `admin` edits (harness, docs, `model_training/`, rules, and `master` maintenance).
- **Legacy archive worktree (`../qwen-design-rules`):** Separate detached-HEAD worktree with historical drafts — do not overwrite or reuse it for active work.
- **Pre-edit check:** Before any edit, stage, commit, checkout, or reset, run `git worktree list` and `git branch --show-current`.
- **Hard isolation:** Never mutate files or git state inside the primary worker worktree while a `task/*` branch is active or a local agent session is running; do all parallel `admin` work and commits inside `.supervisor/worktrees/admin` (on `master` or an `admin/*` branch).

## End-of-Round Closeout Protocol (Mandatory)

After implementing fixes at the end of a benchmark/test round — and whenever the user signals **`konec`**, **`konec kola`**, or **`vzbuď qwena`** — execute this complete 5-step closeout before giving the green light for the next Qwen run. **Benchmark baseline invariant:** NEVER run `task:accept` or `deploy:org` on a benchmark task without explicit user approval — repeatable evaluation requires the **exact same starting task & `src/` state** (`git diff <pre-round> -- src/ tasks/ ops/` must be empty unless the user explicitly approved advancing the baseline; when unsure, **ask first**):

1. **Documentation:** Record the round's findings, metrics, and fixes in your private project research log (e.g., `docs/research/`).
2. **Training Data:** Add any new high-signal contrastive DPO pairs or archive git diffs from the round to `model_training/scripts/mine_datasets.py` (and `model_training/README.md` if targets expanded), then re-run `python model_training/scripts/mine_datasets.py` and confirm `sanitization_audit: CLEAN`.
3. **Commit & Verify:** Commit all fixes, docs, and miner updates in `.supervisor/worktrees/admin` (passing `pre-commit` + relevant unit tests + `npm run verify`) and fast-forward `master`.
4. **Backup:** Run `python scripts/backup-dr.py --gdrive-dir "<GDrive DR dir>"` (confirm `0` secrets and verified `qwen-repo.bundle` + `dr-configs.bundle`).
5. **Reset Qwen's Workspace:** Archive all `task/*` branches from the round to `archive/task-<id>-run<N>`, restore `src/`, `tasks/`, and `ops/` to the exact pre-round benchmark baseline (keeping all harness/doc/training fixes on `master`), checkout clean `master` in primary `qwen/` (delete temporary `task/*` branches), wipe Qwen project AutoMemory (`0` files), reset `.supervisor/ledger/task-compactions.json` to `{}` (UTF-8 no BOM), and clear `.supervisor/org-validate-state.json`.
