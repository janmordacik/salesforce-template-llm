# Knowledge Library

Curated, reusable Salesforce Apex & LWC engineering cards (read-only for local workers; project analysis lives in [docs/README.md](../docs/README.md)). Scan this index before a task, open **only** matching cards, reuse already-read unchanged cards, and cite only actually applied `KB-*` IDs in `--sources`.

## Quick Routing

| Task / symptom | Read |
|---|---|
| Apex 4-layer stack (`ApiTypes`/`Api`/`Service`/`Controller`) | [KB-APEX-001](patterns/apex-layered-integration.md) |
| Apex signatures, regex/split, collections, annotations, dynamic SOQL/SObject | [KB-APEX-002](patterns/apex-api-reference.md), [KB-APEX-003](patterns/apex-dynamic-sobject-access.md) |
| Apex compile errors (nested inner class, static in inner, `@AuraEnabled`, reserved words, raw `List`/`Map`, Java `StringBuilder`) | [KB-APEX-005](antipatterns/apex-compile-constraints.md) |
| Apex sharing (`with`/`without sharing`), `Private` OWD, `USER_MODE` vs `SYSTEM_MODE` on API `>= 58.0`, `System.runAs` | [KB-APEX-007](patterns/apex-sharing-and-system-mode.md) |
| Apex tests, static fakes, `@TestSetup`, or callout mock empty-array vs null | [KB-APEX-004](patterns/apex-test-isolation.md), [KB-APEX-006](antipatterns/mock-json-empty-array-vs-null.md), [KB-TPL-004 (draft)](templates/apex-source-seam-test-template.md) |
| Complete list/slice cache keys and ID lookup | [KB-DATA-001](patterns/query-cache-completeness.md) |
| LWC async loading/races, pre-render DOM (`connectedCallback`/`renderedCallback`), unawaited `try/catch`, `type="date"` shift, form/Jest templates | [KB-LWC-001](patterns/lwc-async-loading-guard.md), [KB-LWC-002](antipatterns/lwc-date-utc-shift.md), [KB-LWC-003](antipatterns/lwc-dom-lifecycle-and-async-catch.md), [KB-TPL-002](templates/lwc-form-section-template.md), [KB-TPL-003](templates/lwc-jest-test-template.md) |
| Source contract traceability, completion evidence, suspected renmy/tool limitation | [KB-SPEC-001](patterns/source-contract-traceability.md), [KB-QA-001](patterns/validation-evidence.md), [KB-QA-002](antipatterns/tool-limitation-claims.md) |

## Full Card Index

| ID | Summary | Card |
|---|---|---|
| `KB-APEX-001` | Generic 4-layer Apex integration (`ApiTypes`/`Api`/`Service`/`Controller`) | [patterns/apex-layered-integration.md](patterns/apex-layered-integration.md) |
| `KB-APEX-002` | Wrong/correct Apex API calls, Java-bleed traps & regex escaping with official references | [patterns/apex-api-reference.md](patterns/apex-api-reference.md) |
| `KB-APEX-003` | Scalar fields vs. relationship traversal and null handling | [patterns/apex-dynamic-sobject-access.md](patterns/apex-dynamic-sobject-access.md) |
| `KB-APEX-004` | Per-test fake injection, static-state isolation, and synthetic test data | [patterns/apex-test-isolation.md](patterns/apex-test-isolation.md) |
| `KB-APEX-005` | Six Apex compile rules (nesting, static in inner, `@AuraEnabled`, `final`/reserved words, raw generics, Java stdlib bleed) | [antipatterns/apex-compile-constraints.md](antipatterns/apex-compile-constraints.md) |
| `KB-APEX-006` | `[]` deserialises to an empty list, never null; mock payload must match assertion | [antipatterns/mock-json-empty-array-vs-null.md](antipatterns/mock-json-empty-array-vs-null.md) |
| `KB-APEX-007` | Apex `with`/`without sharing` boundary, API `>= 58.0` explicit `WITH SYSTEM_MODE` / `as system`, and `System.runAs` verification | [patterns/apex-sharing-and-system-mode.md](patterns/apex-sharing-and-system-mode.md) |
| `KB-DATA-001` | Complete lists, slices, cache keys and ID lookup | [patterns/query-cache-completeness.md](patterns/query-cache-completeness.md) |
| `KB-LWC-001` | LWC async `try/finally` spinner & stale-response sequence guard | [patterns/lwc-async-loading-guard.md](patterns/lwc-async-loading-guard.md) |
| `KB-LWC-002` | Avoid `Date.toISOString()` UTC day shift on `lightning-input type="date"` | [antipatterns/lwc-date-utc-shift.md](antipatterns/lwc-date-utc-shift.md) |
| `KB-LWC-003` | Avoid pre-render `querySelector` (`?.` trap) and unawaited async calls inside sync `try/catch` | [antipatterns/lwc-dom-lifecycle-and-async-catch.md](antipatterns/lwc-dom-lifecycle-and-async-catch.md) |
| `KB-SPEC-001` | Preserve source contracts, rules, message keys and visual evidence | [patterns/source-contract-traceability.md](patterns/source-contract-traceability.md) |
| `KB-QA-001` | Separate static review, compilation and executed tests | [patterns/validation-evidence.md](patterns/validation-evidence.md) |
| `KB-QA-002` | Never claim a tool/tier limitation without an isolated probe; renmy JSON matrix | [antipatterns/tool-limitation-claims.md](antipatterns/tool-limitation-claims.md) |
| `KB-TPL-002` | Starter modular LWC form section + pure validation helper | [templates/lwc-form-section-template.md](templates/lwc-form-section-template.md) |
| `KB-TPL-003` | Starter isolated LWC Jest test template with cleanup & mocks | [templates/lwc-jest-test-template.md](templates/lwc-jest-test-template.md) |
| `KB-TPL-004` | Draft standalone source seam/test (reference-only; NOT_COMPILED) | [templates/apex-source-seam-test-template.md](templates/apex-source-seam-test-template.md) |
