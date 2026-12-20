---
id: KB-APEX-006
type: antipattern
tags: [apex, testing, json, mock, errorlist, nullability]
applies_to: [developer, tester, reviewer]
status: accepted
---

# Antipattern: mock emits `[]`, test asserts `isNull`

Target: Apex API 65.0. Verified on renmy 1.67.4 (2026-12-01); identical on a real org — not a local-runner quirk.

A JSON `[]` deserialises a `List<T>` field to an **empty list**, never `null`. A field stays `null` only when the key is **absent** from the body. A mock payload and its assertion must agree which of the two they test.

**Don't** — mock emits the empty array, assertion demands null:

```apex
private static String buildDefaultResponse() {
    return '{ "ProposalsCount": 2,'
        + '"errorList":[]'          // deserialises to ()
        + '}';
}
Assert.isNull(res.errorList);      // fails: () is not null
```

**Don't** — build a response DTO and round-trip it through `JSON.serialize`; every initialised collection is serialised as `[]`:

```apex
IdCardApiTypes.IdCardRes res = new IdCardApiTypes.IdCardRes();
res.errorList = new List<IdCardApiTypes.ApiError>();  // emits "errorList":[]
mock.setResponseBody(JSON.serialize(res));
```

**Do instead (strict REST contract — `ErrorList` `0..1`, `Error` `1..u`)** — omit the key entirely in success mocks and assert `Assert.isNull` with a value-bearing message (when a schema requires ≥1 item whenever the list is present, an empty `[]` is invalid):

```apex
return '{ "ProposalsCount": 2 }';   // errorList stays null
Assert.isNull(res.errorList, 'errorList=' + res.errorList);
```

**Do instead (only when a backend contract explicitly allows `[]` on success)** — assert both `null` and `isEmpty`:

```apex
Assert.isTrue(errors == null || errors.isEmpty(),
    'expected no business errors, got: ' + errors);
```

## Put the value in the failure message

`Assert.isNull(res.errorList)` reports `Nullable object asserted with non null value` and nothing else. Behind a `catch (Exception ex) { addError(ex); }` boundary that silence is what makes a failure look undiagnosable.

```apex
Assert.isNull(res.errorList, 'errorList=' + res.errorList + ' ex=' + response.ex);
```

## Checklist

- Mock body has `"<field>":[]` → assert `isEmpty`, not `isNull`.
- Mock body omits `"<field>"` → `isNull` is correct.
- Response built as an Apex object then `JSON.serialize`d → check which collections were initialised.
- Removing the last key from a hand-written JSON string also removes the previous line's comma.

Search aliases: empty array not null, errorList:[], Nullable object asserted with non null value, JSON.serialize empty list, mock payload assertion mismatch.
