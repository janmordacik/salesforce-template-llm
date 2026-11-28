# Knowledge Library

Curated, reusable engineering knowledge (generic patterns, antipatterns, and starter templates). Separate from project-specific analysis in [docs/README.md](../docs/README.md).

## Usage & Curation Rules

- **Read before designing, coding, or reviewing:** Scan the index below (or grep `tags:` / `applies_to:`) and open only cards relevant to the current task. Report actually used `KB-*` IDs in the task's `sources_used` completion record (`tasks/README.md`).
- **Curated promotion only:** Local agent treats `knowledge/` as **read-only**. Propose reusable patterns or antipatterns (especially from `P0`/`P1` review findings or repeated external lookups) via `knowledge_candidates` in task/review notes; frontier reviewer, senior, or user promotes accepted cards here.
- **Structure:**
  - `patterns/` — generic reusable Salesforce LWC/Apex patterns
  - `antipatterns/` — concrete pitfalls (`Don't` / `Do instead`)
  - `templates/` — clean, domain-neutral starter code scaffolds
  - `style/` & `exemplars/` — created on demand when first accepted cards are added

## Card Format (20–75 lines, RAG-ready)

Each card is one focused Markdown file with YAML frontmatter (`id`, `type`, `tags`, `applies_to`, `status`) compatible with both `grep` and future vector-DB/MCP search.

## Index

| ID | Type | Tags | Applies To | Summary | Card |
|---|---|---|---|---|---|
| `KB-APEX-001` | pattern | `apex, integration, layering` | architect, developer, reviewer | Generic 4-layer Apex integration (`ApiTypes`/`Api`/`Service`/`Controller`) | [patterns/apex-layered-integration.md](patterns/apex-layered-integration.md) |
| `KB-LWC-001` | pattern | `lwc, async, loading, race` | architect, designer, developer, tester, reviewer | LWC async `try/finally` spinner & stale-response sequence guard | [patterns/lwc-async-loading-guard.md](patterns/lwc-async-loading-guard.md) |
| `KB-LWC-002` | antipattern | `lwc, date, timezone` | developer, tester, reviewer | Avoid `Date.toISOString()` UTC day shift on `lightning-input type="date"` | [antipatterns/lwc-date-utc-shift.md](antipatterns/lwc-date-utc-shift.md) |
| `KB-TPL-002` | template | `lwc, template, form, validation` | designer, developer | Starter modular LWC form section + pure validation helper | [templates/lwc-form-section-template.md](templates/lwc-form-section-template.md) |
| `KB-TPL-003` | template | `lwc, jest, testing, mock` | developer, tester, reviewer | Starter isolated LWC Jest test template with cleanup & mocks | [templates/lwc-jest-test-template.md](templates/lwc-jest-test-template.md) |
