---
id: KB-APEX-003
type: pattern
tags: [apex, sobject, relationships, dynamic-soql, null, mapping]
applies_to: [architect, developer, tester, reviewer]
status: accepted
---

# Dynamic SObject Fields and Relationships

Target: API 65.0. Reference check: 2026-11-30. Snippets: NOT_COMPILED.
Use when converting queried SObjects into DTOs.

| Wrong | Correct | Reason |
|---|---|---|
| `row.get('Account.Name')` | `row.getSObject('Account')`, then `parent.get('Name')` | A relationship path is not one scalar field name. |
| Dereference the parent unconditionally | Check whether the parent is null before reading its field | An optional lookup can be absent. |
| Treat an unqueried relationship as an empty lookup | Query the required relationship fields or fix the projection | Missing projection and a null relationship are different states. |
| Cast every numeric field to Integer | Convert according to the documented field type and range | Generic get returns Object; identifier and numeric types differ. |

## Minimal Correct Block

Precondition: row is a non-null Contact selected with Account.Name; this example performs no DML.

```apex
SObject parent = row.getSObject('Account');
String accountName = parent == null
    ? null
    : (String) parent.get('Name');
```

## Checks

- Cover a populated parent and an absent parent.
- Exercise the DTO mapper, not only the generated SELECT string.
- In dynamic queries, allowlist object/field/relationship identifiers and bind values separately.
- Keep schema names in one reviewed mapping; do not guess missing org metadata.
- A missing or inaccessible field must remain a reported query/mapping error; do not swallow it as null.
- Null handling does not grant field access. Apply the required sharing and object/field access policy to the query.

Official references: [SObject get / getSObject](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-methods-system-sobject.html), [dynamic field and relationship access](https://developer.salesforce.com/docs/platform/apex-dev/references/apex-dev/apex-dynamic-dml.html).
Related: [query cache completeness](query-cache-completeness.md).
Search aliases: Invalid field Parent__r.Field__c, row.get dotted path, relationship mapping.
