---
id: KB-APEX-007
type: pattern
tags: [apex, sharing, security, user-mode, system-mode, api-version, owd, crud, fls]
applies_to: [architect, designer, developer, tester, reviewer]
status: accepted
---

# Apex Sharing Context vs. CRUD/FLS & Explicit Security Modes (API `>= 58.0`)

Separate user-facing record security from privileged system operations cleanly without breaking Organization-Wide Defaults (OWD) or falling back to deprecated legacy implicit modes.

## Rule 1 — Class-Level Sharing Boundary (`with sharing` vs `without sharing`)

- Keep user-facing controllers (`*Controller`) declared **`with sharing`** and enforce user permissions (`WITH USER_MODE`, `as user`, or `AccessLevel.USER_MODE`) so standard users never bypass `Private` OWD or object/field permissions.
- When a dedicated privileged service (e.g., sharing/access provisioning, bootstrap lookup) must inspect or create share records hidden from the running standard user, declare **that dedicated service class** `without sharing` — never strip `with sharing` from the calling controller.

## Rule 2 — `without sharing` Does NOT Override `USER_MODE` (API `>= 58.0`)

Switching a class to `without sharing` relaxes **record sharing only**. Any Salesforce Object Query Language (SOQL) query or Data Manipulation Language (DML) statement running in user mode (`WITH USER_MODE`, `as user`, `AccessLevel.USER_MODE`) still enforces Create/Read/Update/Delete (CRUD) and Field-Level Security (FLS) and will fail or return zero rows for standard users.

On modern Salesforce Application Programming Interface (API) versions (`>= 58.0`, e.g. `62.0`):
- Explicitly declare **`WITH SYSTEM_MODE`** on privileged SOQL queries inside a `without sharing` service.
- Explicitly declare **`insert as system` / `update as system` / `upsert as system`** (or `Database.*(..., AccessLevel.SYSTEM_MODE)`) on privileged DML.
- **Never** downgrade `<apiVersion>` in `.cls-meta.xml` (e.g., `62.0 -> 55.0`) and **never** strip explicit security clauses back to implicit bare SOQL/DML as a workaround.

**Don't**

```apex
public with sharing class ClientAccessService {
    public static void grantEdit(Id accountId) {
        // Fails for standard user under Private OWD (inherits user sharing + USER_MODE)
        List<Account> rows = [SELECT Id FROM Account WHERE Id = :accountId WITH USER_MODE LIMIT 1];
        // ...
        insert as user share;
    }
}
```

**Do Instead**

```apex
public without sharing class ClientAccessService {
    public static void grantEdit(Id accountId) {
        List<Account> rows = [
            SELECT Id, OwnerId
            FROM Account
            WHERE Id = :accountId
            WITH SYSTEM_MODE
            LIMIT 1
        ];
        // ...
        insert as system share;
    }
}
```

## Rule 3 — Verify Non-Admin Paths with `System.runAs`

- System Administrator smoke tests pass even when `with sharing`, `Private` OWD, `USER_MODE`, and `AccountShare` provisioning are completely broken.
- Always add an `@IsTest` test creating a real `Standard User` and exercising the failure, provisioning/upgrade (`Read -> Edit`), edit/save, and unprovisioned-record denial paths inside `System.runAs(standardUser)`.

Reference: [Enforce User Mode for Database Operations](https://developer.salesforce.com/docs/atlas.en-us.apexcode.meta/apexcode/apex_classes_enforce_usermode.htm)
