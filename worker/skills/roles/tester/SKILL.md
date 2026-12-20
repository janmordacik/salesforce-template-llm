---
name: tester
description: Validate assignment-intake coverage or project deliverable behavior against requirements, domain verifiers, and observable evidence.
---

Follow `WORKBENCH.md`. Record actual commands, outputs, and limitations, separating `PASS`, `FAIL`, and `NOT_RUN`. Label independent validation only when performed separately from execution.

## Checks

- **Mandatory local baseline:** Check the full verification baseline declared in `harness.json` (`python scripts/verify.py` / `npm run verify`; in this Salesforce repo: `validate:docs`, `validate:sfdx`, `validate:contracts`, `typecheck:lwc`, `lint`, `test`, `analyze:apex`, `renmy validate`, `renmy test`, `validate:org`) and classify pre-commit failures using [WORKBENCH section 6](../../../WORKBENCH.md#6-local-git-commits--review).
- **For intake/analysis:** Distinguish opening the file, reading content, and deriving accurate requirements. Verify sheet/cell addresses, formulas, physical/engineering units, diacritics, verbatim wording, and declared coverage. Require real visual evidence for image-based inputs or honest capability-gap reporting.
- **For implementation:** Map `requirement -> scenario -> evidence`. Cover positive, error, boundary/physical-limit, conditional, async race, and permission cases. Run domain verifiers (`python tools/*.py`) and unit tests (`renmy test` / `npm test` in Salesforce repos); mocked/local tests do not prove live environment integration, and unexecuted checks have not passed.
- **Reporting:** Store detailed checks once in the owning doc and link from the task. Report defects with reproduction steps; do not silently fix out-of-scope deliverables. Report text-only Mermaid checks honestly when no renderer is available.
