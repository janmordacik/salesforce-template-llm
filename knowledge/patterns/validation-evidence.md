---
id: KB-QA-001
type: pattern
tags: [validation, evidence, apex, pmd, jest, compilation, review]
applies_to: [manager, architect, developer, tester, reviewer]
status: accepted
---

# Validation Claims and Their Evidence

Target: Apex API 65.0 where applicable. Reference check: 2026-11-30.
This card defines reporting and acceptance guidance; it authorizes no commands or org access.

| Wrong claim | Correct claim / required evidence |
|---|---|
| PMD passed, therefore Apex compiles | Static rules passed; compilation is a separate check. |
| npm test passed, therefore Apex tests passed | Report the runner and discovered/executed test count; LWC Jest does not run Apex. |
| Tests exist, therefore behavior is verified | Tests written; NOT_RUN until the relevant runner actually executes them. |
| Mocked tests prove the org schema/integration | They prove the exercised logic with those mocks; record untested boundaries. |
| Generic NOT_VERIFIED for an actual compiler rejection | Compilation FAIL; include diagnostics and affected scope. |
| Reuse a green result after changing relevant code | Run affected checks again; attach evidence to the version actually checked. |
| "The runner/tool does not support X, therefore these N failures are unfixable" | Probe X in isolation on the pinned version and attach the verbatim exception. Without a probe this is a hypothesis, not a limitation, and lowers no acceptance threshold. |

## Minimal Completion Record

- Source revision/diff and scope checked.
- For each applicable check: command or method, runner, PASS / FAIL / NOT_RUN / NOT_APPLICABLE, actual test counts when available.
- NOT_RUN includes the concrete missing prerequisite; NOT_APPLICABLE explains why the check cannot apply.
- Separate reference-checked, statically reviewed, compiled and behavior-tested evidence.
- Manual reasoning is review evidence, never a claimed executed test.
- Record known defects separately from unavailable environment checks. An absent org does not excuse a known invalid API.
- Do not claim a testable complete implementation while required behavior is known broken.

## Apex Boundaries

- Compilation needs a suitable Salesforce validation environment with the real required dependencies/metadata; mock business behavior without inventing platform method signatures.
- In an authorized sandbox, a deployment dry run can validate the submitted code with tests; choose the target and test scope explicitly.
- Do not run org commands or change project gates merely because this card mentions them.
- Without an authorized environment, record compilation/tests as NOT_RUN and leave runtime verification open. A local parser/PMD result does not replace that evidence.
- An accepted guidance card is not a compiled exemplar. Draft templates remain unverified until separately compiled and tested.

Official references: [sandbox dry-run validation](https://developer.salesforce.com/docs/platform/salesforce-cli-reference/guide/cli_reference_project_deploy_start.html), [Apex testing/deployment requirements](https://developer.salesforce.com/docs/platform/apex-dev/references/apex-dev/apex-qs-test.html).
Related: [Apex API corrections](apex-api-reference.md), [test isolation](apex-test-isolation.md).
Search aliases: passWithNoTests, PMD not compiler, tests written NOT_RUN, false PASS.
