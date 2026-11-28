# Frontier Agent — Project Initialization Playbook

Audience: frontier supervising agent / trainer preparing a workspace for a local LLM worker (e.g., Qwen Code + 27B model). Not required context for the local worker.

## 1. Install Deterministic Guardrails First (Hard Feedback Loop)

Local 27B models respond far more reliably to non-zero exit codes from real tools than to extra prose rules. Before handing off to the worker, install and smoke-test:

- **LWC unit tests:** `@salesforce/sfdx-lwc-jest` (`npm test` → `sfdx-lwc-jest -- --passWithNoTests`) with `sfdx-project.json` pointing `packageDirectories` to `src`.
- **JS lint, complexity & JSDoc drift:** `eslint` + `@salesforce/eslint-config-lwc` + `eslint-plugin-jsdoc` (`npm run lint`) with `complexity: ['error', { max: 10 }]` and JSDoc param/property/type drift guards (without forcing JSDoc on trivial private methods).
- **Apex static analysis:** `sf code-analyzer` (`npm run analyze:apex` → `sf code-analyzer run --workspace src --rule-selector pmd:Apex:Recommended --severity-threshold 3 --view detail`) failing non-zero on Critical/High/Moderate violations (`CyclomaticComplexity`, `ApexCRUDViolation`, `ApexSharingViolations`, `ApexSOQLInjection`, etc.).
- **Docs & security hygiene validator:** `scripts/validate-workbench.py` (`npm run validate:docs`) checking relative Markdown links, `SKILL.md` frontmatter, task states/`sources_used`, required `.gitignore` secret exclusions, and out-of-workspace symlinks.
- **Milestone security scanners:** `npm run security:apex` (`sf code-analyzer` `sfge` data-flow analysis), `npm run security:deps` (`npm audit --audit-level=high`), and `npm run security:secrets` (`gitleaks detect --source . --config .gitleaks.toml --redact`).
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

## 4. Runtime & Session Hygiene for 27B Local Models

- **Prevent context rot:** Restart the local worker into a **fresh session every 1–3 tasks** (especially after heavy XLSX/tool outputs). Because all state lives on disk (`tasks/`, `STATUS.md`, `docs/`), restarts are lossless and keep accuracy high.
- **Verify local inference settings:** Confirm Ollama actually runs with sufficient `num_ctx` (e.g., 32k–64k, not default 4k/8k), low temperature (`0.1–0.3`), and `Q4_K_M`+ quantization. Prefer official Instruct/Coder checkpoints over uncensored derivatives when strict JSON tool-calling matters.
- **Hybrid fallback:** Let the frontier agent handle high-ambiguity visual specs, architecture, and `milestone-gate` audits (with read-only access to `inputs/`), while delegating well-scoped `READY` implementation, test, and `P0`/`P1` fix tasks to the local worker.
