# Role Skills

Parent: [skill root](../README.md). Load only roles needed for the current task.

- [manager](manager/SKILL.md) — startup/coordinating role: queue triage, Domain Verifier Bootstrap check, decomposition, scheduling, milestones.
- [architect](architect/SKILL.md) — system boundaries, public contracts, deterministic domain verifier specs (`tools/` + `harness.json`), Mermaid structure/sequence flows.
- [designer](designer/SKILL.md) — complex UI/interaction design, state tables, accessibility.
- [developer](developer/SKILL.md) — deliverable implementation (`deliverableDirs` in `harness.json`) and self-checks.
- [tester](tester/SKILL.md) — independent requirement/scenario validation against domain verifiers and acceptance criteria.
- [reviewer](reviewer/SKILL.md) — online review with asymmetric direct-fix bugfixes (max 1 retry) and escalation to `senior-reviewer`.
- [senior-reviewer](senior-reviewer/SKILL.md) — frontier/user authority (explicitly delegable) for project `milestone-gate` acceptance (`DONE`), escalation resolution, unblocking `developer`, and domain `knowledge/` curation.
- [admin](admin/SKILL.md) — frontier/user domain-agnostic authority for agent runtime, LLM/ACP timeouts & context tuning, `harness.json`, locked `tools/` verifiers, MCP/LSP/hooks, `scripts/`, guardrails, backups, and reusable project templates.

Roles are perspectives combined within a task as needed; self-review is never independent review.
