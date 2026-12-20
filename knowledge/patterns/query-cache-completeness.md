---
id: KB-DATA-001
type: pattern
tags: [cache, query, limit, pagination, lookup, completeness]
applies_to: [architect, developer, tester, reviewer]
status: accepted
---

# Query Cache Identity and Completeness

Generic design rule, applicable to Apex and other query services.
Verification: supervisor design review, 2026-11-30; this is not an executed implementation.

| Wrong | Correct | Reason |
|---|---|---|
| Cache a limited query under the whole-list key | Keep it out of that cache, or cache it as an explicit slice | A limit changes the result contract. |
| Ignore filter, ordering, limit or page in the key | Include every result-affecting parameter in a slice key | Requests sharing a key must return equivalent results. |
| Call the first 200 rows the full list | Return explicit page/completeness metadata or retrieve the complete bounded list | A limit is not proof of completeness. |
| Find an ID only in a cached first page | Query by the ID, or search a cache known to be complete | Missing from a slice does not mean missing from the source. |
| Assume an empty result is invalid | Cache a successfully loaded empty complete list | Empty and not loaded are different states. |

## Choose the Contract First

- **Complete-list cache:** only for bounded lists whose completeness is established; reject/exclude limited or paged reads. Include list identity and any other varying result context.
- **Slice cache:** key includes effective filter, search, order/direction, limit and page/cursor, plus other varying result context.
- A transaction-local cache may use transaction-stable context implicitly. Shared caches must represent user/access/language context and freshness where they affect results.
- Define invalidation or lifetime explicitly; keep cached results from being silently mutated by callers.
- Do not implement an unbounded fetch loop to satisfy completeness. Use an explicit large-list lookup/page contract within platform limits.
- Do not map an invalid query, access failure or unavailable source to a cached empty success.

## Focused Acceptance Scenarios

1. Request limit 1, then request the complete list: the second result must not be the first slice.
2. Repeat a limited read with different ordering/direction: no incompatible cache hit.
3. Resolve an existing ID beyond the first page: it must be found.
4. Read a confirmed empty complete list twice: cache behavior remains correct.
5. If paginated, a full-size last page alone must not falsely prove there is no next page.

For Apex query parameters and execution, see [Database queryWithBinds](https://developer.salesforce.com/docs/platform/apex-ref/references/apex-ref/apex-methods-system-database.html); cache-key policy above is a design recommendation, not Salesforce API behavior.
Related: [validation evidence](validation-evidence.md).
Search aliases: partial cache, queryLimit ignored, LIMIT 200 whole list, getById missing.
