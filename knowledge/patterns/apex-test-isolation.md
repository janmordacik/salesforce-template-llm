---
id: KB-APEX-004
type: pattern
tags: [apex, testing, testsetup, static, dependency-injection, mock]
applies_to: [developer, tester, reviewer]
status: accepted
---

# Apex Test Setup and Static Dependencies

Target: API 65.0. Reference check: 2026-11-30. Snippets: NOT_COMPILED; tests: NOT_RUN.

| Wrong | Correct | Reason |
|---|---|---|
| Set a static fake only in @TestSetup | Install a fresh fake inside each test that needs it | Test setup and test methods have separate static contexts. |
| Cast the production default to a fake and assume it was installed | Construct the fake, inject it, and retain its typed local reference | The test owns the object it asserts against. |
| Use @TestSetup to preserve counters or an in-memory cache | Use it for shared database fixtures; initialize in-memory state per test | Database fixtures survive through test isolation, static assignments do not. |
| Run npm test and report Apex tests PASS | Run the Apex test runner; otherwise report NOT_RUN | LWC Jest does not execute Apex. |

## Per-Test Injection

SampleService.Source, source and load below are placeholder contracts; adapt to an existing reviewed seam.

```apex
@IsTest
private static void returnsSourceValues() {
    FakeSource fake = new FakeSource();
    SampleService.source = fake;
    List<String> actual = SampleService.load();
    System.Assert.areEqual(new List<String>{ 'A' }, actual);
    System.Assert.areEqual(1, fake.calls);
}
```

## Verification

- Each test must work independently of execution order.
- Make test replacement possible through a narrow interface and @TestVisible member; keep production defaults intact.
- Register HttpCalloutMock using Test.setMock before the callout in each relevant test.
- Cover observable results and collaborator calls; defining test methods alone is not execution evidence.
- **Assertion forms:** `System.Assert` has no `contains(...)` method — use `System.Assert.isTrue(actual != null && actual.contains(expected), ...)` (see [Apex API reference (`KB-APEX-002`)](apex-api-reference.md) for all verified `System.Assert` / `String.split` signatures).
- **Synthetic test data only:** Never copy literal customer Personally Identifiable Information (PII — e.g., national ID / `rodneCislo`, real names, account numbers) from `inputs/` or incident logs into committed Apex tests; always use obviously synthetic placeholder values (e.g., `'000000/0000'`).
- Start from the [draft standalone template](../templates/apex-source-seam-test-template.md); compile and run it before treating it as a verified exemplar.

Official references: [test setup and static contexts](https://developer.salesforce.com/docs/atlas.en-us.264.0.apexcode.meta/pages/apex_testing_testsetup_using.htm), [mock HTTP callouts](https://developer.salesforce.com/docs/platform/apex-dev/references/apex-dev/apex-classes-restful-http-testing-httpcalloutmock.html).
The test-setup reference describes a newer release; verify target-version differences when relevant.
Search aliases: @TestSetup static reset, FakeSource cast, Invalid conversion from runtime type, Assert.contains.
