# Working Information Root

Rules: [worker/WORKBENCH.md](../worker/WORKBENCH.md). Setup & operations: [docs/setup/README.md](setup/README.md). Process map: [docs/workflow.md](workflow.md). PolyStrata runtime LoRA track: [docs/polystrata-lora/README.md](polystrata-lora/README.md) ([STATUS.md](polystrata-lora/STATUS.md)). Objective & tasks: [tasks/ROOT.md](../tasks/ROOT.md).

- Organize `docs/` into focused, navigable English Markdown fragments matching the actual assignment (screens, behaviors, data, shared rules).
- Keep each rule or requirement in **one** authoritative document with a stable ID and source references; link fragments from a topic index and link indexes here.
- Maintain a source-coverage index separating confirmed facts, interpretations/assumptions, open questions, and unread/unreadable material.
- Do not pre-create empty placeholder files or present planned outputs as existing evidence.

## Documentation Style (Fast Orientation)

- **Format:** Concise, structured English Markdown optimized for rapid scanning — avoid walls of prose.
- **Structure:** Start each doc with a brief purpose/scope line or index links, use clear headings, short bullet points, and **compact tables** (for requirements, fields, contracts, DTOs, states, and decisions).
- **Diagrams:** Use **Mermaid UML** (`classDiagram` for structure/contracts, `sequenceDiagram` for interactions/workflows, `stateDiagram-v2` when UI/domain states are non-trivial). Keep each diagram focused and readable (split large flows by use case; quote labels containing special characters).

## Public References

- [Public reference catalog](references/README.md) — official Salesforce starting points. Record exact URL, access date, and API version in the owning analysis/design doc for material claims.
