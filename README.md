# Salesforce Local-LLM Workbench Template

Top-level navigation hub for operators, supervisors, reviewers, and contributors. Local autonomous workers enter via `QWEN.md` *(local runtime entrypoint)* and [`worker/WORKBENCH.md`](worker/WORKBENCH.md).

## Start Here by Audience

| Audience | Authoritative Entry Point | Purpose |
|---|---|---|
| **Local AI Worker (`qwen`)** | `QWEN.md` → [`worker/WORKBENCH.md`](worker/WORKBENCH.md) | Hard invariants, autonomous execution loop, verification gates |
| **Engineering & Spec Docs** | [`docs/README.md`](docs/README.md) | Master documentation index (specs, setup, workflow, references) |
| **Curated Knowledge Cards** | [`knowledge/README.md`](knowledge/README.md) | Reusable Salesforce Apex/LWC patterns, antipatterns, templates |
| **Operator / Fresh PC / IDE** | [`docs/setup/README.md`](docs/setup/README.md) | Setup & DR (`INSTALL.md`), JetBrains Air (`IDE-START.md`), frontier bootstrap |
| **Project Task Queue (Worker)** | [`tasks/ROOT.md`](tasks/ROOT.md) & [`ops/STATUS.md`](ops/STATUS.md) | Active deliverable backlog, Kanban (`ops/KANBAN.md`), journal |
| **Verification Smoke Kit** | [`examples/hello-world/README.md`](examples/hello-world/README.md) | Self-contained Hello World assignment for end-to-end toolchain testing |

## Repository Map

- **Deliverables & Config:** `src/` (Salesforce Apex/LWC), `stubs/` (optional org test doubles), [`harness.json`](harness.json), [`package.json`](package.json)
- **Workbench Governance:** [`worker/WORKBENCH.md`](worker/WORKBENCH.md), [`worker/skills/README.md`](worker/skills/README.md), [`docs/workflow.md`](docs/workflow.md)
- **Operations Dashboards:** [`ops/STATUS.md`](ops/STATUS.md), [`ops/KANBAN.md`](ops/KANBAN.md), [`ops/JOURNAL.md`](ops/JOURNAL.md)
- **Examples & Libraries:** [`examples/hello-world/README.md`](examples/hello-world/README.md), [`lib/README.md`](lib/README.md)

> **Security & Isolation:** Tracked repository Markdown stays free of machine-local user paths and secrets (`npm run validate:docs` + `npm run security:staged`). Live supervisor state and isolated artifacts reside exclusively under gitignored `.supervisor/`.
