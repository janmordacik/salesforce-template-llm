---
name: sf-tester
description: Validate assignment-intake coverage or Salesforce component behavior against requirements and observable evidence.
---

Follow `WORKBENCH.md`. Record actual commands, outputs, and limitations, separating `PASS`, `FAIL`, and `NOT_RUN`. Label independent validation only when performed separately from execution.

## Checks

- **Mandatory local baseline:** Require passing `npm run validate:docs` on every task transition, `npm run lint` + `npm test` for JS/LWC changes, and `npm run analyze:apex` for Apex changes.
- **For intake/analysis:** Distinguish opening the file, reading content, and deriving accurate requirements. Verify sheet/cell addresses, formulas, diacritics, verbatim GUI wording, and declared coverage. Require real visual evidence for image-based screens or honest capability-gap reporting.
- **For implementation:** Map `requirement -> scenario -> evidence`. Cover positive, error, conditional, async race, and permission cases. Mocked LWC tests do not prove Apex/org integration; unexecuted org tests have not passed.
- **Reporting:** Store detailed checks once in the owning doc and link from the task. Report defects with reproduction steps; do not silently fix out-of-scope code. Report text-only Mermaid checks honestly when no renderer is available.
