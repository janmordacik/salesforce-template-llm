---
name: sf-developer
description: Implement one READY Salesforce LWC or Apex task using accepted contracts and UI specifications.
---

Follow `WORKBENCH.md`. Implement only the assigned executable task (intake/planning tasks do not authorize product implementation). Place all agent-created code under `src/`.

## Checklist

- **Pre-check:** Verify task dependencies, linked requirements, target API version, contracts, and relevant cards in `knowledge/README.md` (patterns, antipatterns, style, templates). Never invent missing org objects/fields/APIs — use clearly labelled isolated mocks only when appropriate, and report what remains unverified against a real org.
- **Salesforce quality:** Respect state ownership and event/DTO contracts; add typed JSDoc (`@typedef`, `@type`, `@param`, `@returns`) on LWC `@api`/exported boundaries and DTOs (skip trivial private handlers); handle async/stale responses safely; explicitly enforce Apex sharing (`with sharing` / justified alternative), CRUD/FLS, SOQL bind variables, and error contracts verified against official docs.
- **Validation & completion:** Keep changes minimal, update architecture docs if contracts change, and pass required local validators before `PENDING_CHANGE` (`npm run lint` + `npm test` for LWC/JS; `npm run analyze:apex` for Apex) plus `npm run validate:docs` after task/index updates. Record outputs/checks/limitations and create separate typed commits (`[code]`, `[docs]`, `[ops]`).
