# Frontier Agent — Project Initialization Playbook

Audience: frontier supervising agent / trainer preparing a workspace for a local LLM worker (e.g., Qwen Code + 27B model). Not required context for the local worker.

## 1. Install Deterministic Guardrails First (Hard Feedback Loop)

Local 27B models respond far more reliably to non-zero exit codes from real tools than to extra prose rules. Before handing off to the worker, install and smoke-test:

- **LWC unit tests:** `@salesforce/sfdx-lwc-jest` (`npm test` → `sfdx-lwc-jest -- --passWithNoTests`) with `sfdx-project.json` pointing `packageDirectories` to `src`.
- **JS lint, complexity & JSDoc drift:** `eslint` + `@salesforce/eslint-config-lwc` + `eslint-plugin-jsdoc` (`npm run lint`) with `complexity: ['error', { max: 10 }]` and JSDoc param/property/type drift guards (without forcing JSDoc on trivial private methods).
- **Apex static analysis:** `sf code-analyzer` (`npm run analyze:apex` → `sf code-analyzer run --workspace src --rule-selector pmd:Apex:Recommended --severity-threshold 3 --view detail`) failing non-zero on Critical/High/Moderate violations (`CyclomaticComplexity`, `ApexCRUDViolation`, `ApexSharingViolations`, `ApexSOQLInjection`, etc.).
- **Docs & security hygiene validator:** `scripts/validate-workbench.py` (`npm run validate:docs`) checking relative Markdown links, `SKILL.md` frontmatter, task states/types (`bugfix|feature|improvement|research`)/`sources_used`, required `.gitignore` secret exclusions, and out-of-workspace symlinks.
- **Milestone security scanners:** `npm run security:apex` (`sf code-analyzer` `sfge` data-flow analysis), `npm run security:deps` (`npm audit --audit-level=high`), and `npm run security:secrets` (`gitleaks detect --source . --config .gitleaks.toml --redact`).
- **Per-project `PostToolUse` syntax/compiler hook (`scripts/post-edit-check.py`):** Configure a language-specific post-edit check script for every new project (wired via `hooks.PostToolUse` on `edit|write_file`, scoped to source roots, ≤ 20 lines output, fast/single-file, protected via `Edit(./scripts/**)` in `permissions.deny`) — e.g., Apex/LWC (`renmy validate` / `eslint`), Python (`py_compile` / `ruff` / `pyright`), Java (`mvnd` / `gradlew --daemon` + Checkstyle) — plus a fresh `--filter`-scoped `scripts/generate-symbol-index.py` (see `2026-12-02/02:55:00`).
- **Combined local check:** `npm run validate` (`validate:docs && lint && test`).

## 2. Seed a Curated, RAG-Ready Knowledge Library (`knowledge/`)

One concrete example outperforms ten abstract rules for a 27B model:

- Seed `knowledge/` with **short atomic cards (20–75 lines)** using consistent YAML frontmatter (`id`, `type`, `tags`, `applies_to`, `status`) so cards work immediately via `knowledge/README.md` + `grep` and cleanly as chunks in a future vector-DB/MCP index.
- Separate **customer-level platform conventions** (`knowledge/<customer>/`: backend transport, codebooks, exception handling, logging) from **generic patterns/antipatterns/templates** (`patterns/`, `antipatterns/`, `templates/`).
- **Strict isolation:** Never copy target business logic or expose reference repository paths into `knowledge/`. Use domain-neutral placeholder examples (`SampleOrder`, `SampleSection`) in templates.
- Keep `knowledge/` **read-only** for the local worker; promote recurring `P0`/`P1` review findings into `knowledge/antipatterns/` and first accepted components into `knowledge/exemplars/` during frontier `milestone-gate` reviews.

## 3. Minimize Context Noise & Ambiguity

- Keep `WORKBENCH.md` checklist-first and strip repeated boilerplate from skill leaves.
- Maintain one authoritative state table (`tasks/README.md`) with minimal states (`PARENT`, `READY`, `BLOCKED`, `IN_PROGRESS`, `PENDING_CHANGE`, `DONE`) — new executable tasks start only as `READY` or `BLOCKED`.
- Enforce the **anti-hallucination rule**: on material ambiguity or unreadable visuals, set `state: BLOCKED` with an explicit `blocker:` question rather than guessing.
- Isolate historical trainer notes (warning banner or `.gitignore`) so the local model does not absorb superseded rules.
- **Task ID formatting, atomic tasks & recursive focus (DFS):** Keep compact `YYYYMMDDHHMMSS` strictly in filenames, git commit prefixes, and CLI args; always format task IDs as **`YYYY-MM-DD/HH:MM:SS`** in chat and documentation. Decompose multi-part runtime/process/review issues into atomic task files (`admin` for runtime/process, `senior-reviewer` for Salesforce subject matter) instead of nested A/B/C chat lists, with a mandatory `- type: bugfix|feature|improvement|research` header. In interactive chat, follow a recursive DFS stack: list current level (`Typ` column sorted `BUG` → `FEATURE` → `IMPROVEMENT` → `RESEARCH`) → solve the chosen item in depth without sidetracking (recursing if subdivided) → on closure (pass/fail), return to the nearest parent list. (Autonomous local workers stay continuous without asking the user per task, while still avoiding sidetracking.)

## 4. Runtime & Session Hygiene for 27B Local Models

- **Declare custom Ollama models in Qwen Code `settings.json` (`~/.qwen/settings.json` and/or `QWEN_HOME/settings.json`):** Custom local slugs (e.g. `qwen3.8:27b`) are not in Qwen Code's `model-registry.json`, which causes **two silent failure modes**:
  1. **False vision refusal (`"This model does not support image input"`):** Even when `ollama show <model>` reports `vision` + CLIP projector, unknown OpenAI-compatible models default to `modalities: {}` (`image: false`), so `read_file` rejects images before calling Ollama.
  2. **Context overflow crash (`JsonRpcException: Model stream ended after a tool result without visible progress.`):** Unknown models fall back to `DEFAULT_TOKEN_LIMIT = 200000`. If Ollama serves a smaller window (e.g. `131072` in `ollama ps`), auto-compaction never triggers in time and the model hits `MAX_TOKENS` inside `<think>` with zero visible output.
  - **Fix:** Register each local model under `modelProviders.openai[]` with explicit `generationConfig.contextWindowSize` (matching `ollama ps`), `generationConfig.modalities.image: true` (if vision-capable), and `generationConfig.samplingParams` (`temperature: 0.2`, `max_tokens: 12288`). Keep default `context.autoCompactThreshold` (`0.85`, which already triggers at ~98k on a `131072` window due to Qwen Code's 33k compaction reserve/buffer); lower it only if you actually observe context rot or slowdown at high token counts. Restart into a fresh session after changing `settings.json`.
- **Prevent context rot:** Prefer fresh sessions every 1–3 tasks for cleanest recall, or rely on automatic compaction at default `0.85` for continuous runs; because all state lives on disk (`tasks/`, `STATUS.md`, `docs/`), restarts are lossless.
- **Verify local inference settings:** Confirm `ollama ps` matches `contextWindowSize`, quantization is `Q4_K_M`+, and smoke-test `read_file` on a small PNG before starting visual intake tasks.
- **Hybrid fallback:** Let the frontier agent handle high-ambiguity visual specs, architecture, and `milestone-gate` audits (with read-only access to `inputs/`), while delegating well-scoped `READY` implementation, test, and `P0`/`P1` fix tasks to the local worker.
