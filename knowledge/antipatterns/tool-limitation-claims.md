---
id: KB-QA-002
type: antipattern
tags: [renmy, triage, evidence, capability-probe, json]
applies_to: [developer, tester, reviewer, manager]
status: accepted
---

# Antipattern: blaming the tool tier instead of probing it

Target: renmy 1.67.4 Free, verified 2026-12-01. Generalises to any local runner.

Never write "the tool/tier/platform does not support X" into a task, doc, or memory without an **isolated probe**: a minimal test exercising only X on the pinned version, plus the verbatim exception. Without one, the claim is `hypothesis (unverified)`.

**Don't** — infer a capability gap from a wrapped symptom and lower the acceptance bar:

> 16 failures: unfixable in renmy Free tier (JSON limitation). Realistic ceiling 47/63. Task DONE.

Both premises of that sentence were false. The failures were a mock/assertion contradiction.

**Do instead** — probe, then claim:

```apex
@IsTest private static void p_deserializeUntyped() {
    try {
        Map<String,Object> m = (Map<String,Object>) JSON.deserializeUntyped('{"a":1}');
        Assert.areEqual(1, m.get('a'));
    } catch (Exception ex) {
        Assert.fail('THREW ' + ex.getTypeName() + ' :: ' + ex.getMessage());
    }
}
```

Delete probe classes before committing; record their results in the task file.

## Measured renmy 1.67.4 JSON matrix

| Call | Result |
|---|---|
| `JSON.serialize` / `serializePretty` | works |
| `JSON.deserialize(json, Type.forName('Outer.Inner'))` | works, fields populated |
| `JSON.deserializeUntyped(json)` | works |
| `JSON.createParser(json)` | works |
| `JSON.deserialize(json, Map<String,Object>.class)` | `System.JSONException :: Apex Type unsupported in JSON: Object` |
| `JSON.deserializeStrict(json, Map<String,Object>.class)` | same |
| `Type.forName('Map<String,Object>')` | resolves to `Map<String,ANY>`, then fails as above |

Rule: pass a **concrete DTO** `Type` to `JSON.deserialize`. `Map<String,Object>` is a renmy trap.

## Other confirmed renmy behaviours (real, unlike the two above)

- `Test.setMock(HttpCalloutMock.class, ...)` works end to end. A callout failure is a defect signal.
- `stubs/` is loaded before `src/` (`renmy stub list`); stub classes are live test artifacts though `renmy validate` counts only `src/`.
- Static writes made in `@TestSetup` do **not** propagate into test methods — wire doubles inside each test.
- `Unknown Map method: contains` — use `containsKey`.
- `Xxx.Outer.Inner.Type` is not a valid `Type` expression — use `Type.forName('Outer.Inner')`.
- `HttpRequest.setTimeout(30000)` is accepted, but `HttpRequest.getTimeout()` is not implemented in renmy 1.67.4 (`Method does not exist or incorrect signature`).

## When a boundary swallows the cause

`catch (Exception ex) { addError(ex); }` turns every cause into one generic non-null error field. Before hypothesising, surface it: `Assert.isNull(x.ex, 'ex=' + x.ex.getMessage())`. Two false limitation claims in this repo were both downstream of that pattern.

Search aliases: Apex Type unsupported in JSON, Unknown String method, tier limitation, unfixable, platform limitation, swallowed exception.
