---
id: KB-TPL-004
type: template
tags: [apex, testing, dependency-injection, static, fake]
applies_to: [developer, tester, reviewer]
status: draft
---

# Draft: Apex Source Seam and Per-Test Injection

Target: API 65.0. Reference check: 2026-11-30.
Verification: NOT_COMPILED; tests NOT_RUN. Reference-only starter, not a verified exemplar.
Create the two classes in separate files when using the template in an authorized task.
The empty default source is an illustration, not an implementation for a real data source.

## SampleLookup.cls

```apex
public with sharing class SampleLookup {
    public interface Source {
        List<String> fetch();
    }

    private class DefaultSource implements Source {
        public List<String> fetch() {
            return new List<String>();
        }
    }

    @TestVisible
    private static Source source = new DefaultSource();

    public static List<String> load() {
        return source.fetch();
    }
}
```

## SampleLookupTest.cls

```apex
@IsTest
private class SampleLookupTest {
    private class FakeSource implements SampleLookup.Source {
        public Integer calls = 0;

        public List<String> fetch() {
            calls++;
            return new List<String>{ 'A' };
        }
    }

    @IsTest
    private static void loadsFromInjectedSource() {
        FakeSource fake = new FakeSource();
        SampleLookup.source = fake;

        List<String> actual = SampleLookup.load();

        System.Assert.areEqual(new List<String>{ 'A' }, actual);
        System.Assert.areEqual(1, fake.calls);
    }
}
```

Wrong: assign the fake only in @TestSetup, or call `Assert.contains(...)` (non-existent in Apex). Correct: create and install the fake inside every test, and use `System.Assert.isTrue(actual != null && actual.contains(expected), ...)` for substring checks.
Before promotion, compile both classes at the target API and execute the test in an authorized suitable org; record the result.
Keep this neutral example out of src/ unless a separate implementation task calls for it.
Official references: [test setup/static state](https://developer.salesforce.com/docs/atlas.en-us.264.0.apexcode.meta/pages/apex_testing_testsetup_using.htm), [Assert](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-class-system-assert.html).
Related: [Apex API reference (`KB-APEX-002`)](../patterns/apex-api-reference.md), [test isolation](../patterns/apex-test-isolation.md), [validation evidence](../patterns/validation-evidence.md).
