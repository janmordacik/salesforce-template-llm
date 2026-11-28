---
id: KB-LWC-001
type: pattern
tags: [lwc, async, loading, race-condition, state]
applies_to: [sf-architect, sf-designer, sf-developer, sf-tester, sf-reviewer]
status: accepted
---

# LWC Async Loading & Stale-Response Guard

Prevent stuck spinners and out-of-order UI updates when a user triggers repeated asynchronous Apex calls (search, filter, tab/record switch).

## Pattern

```js
_latestRequestId = 0;
isLoading = false;

async loadData(params) {
    const requestId = ++this._latestRequestId;
    this.isLoading = true;
    try {
        const result = await fetchSampleData(params);
        if (requestId !== this._latestRequestId) {
            return; // Ignore stale response from an earlier call
        }
        this.applyResult(result);
    } catch (error) {
        if (requestId === this._latestRequestId) {
            this.handleError(error);
        }
    } finally {
        if (requestId === this._latestRequestId) {
            this.isLoading = false;
        }
    }
}
```

## Rules

- Always clear loading indicators in `finally`, guarded by `requestId` so an earlier aborted call does not hide a newer call's spinner.
- Never assume responses arrive in the order requests were sent.
- Cover stale-response ordering in Jest tests by resolving the second promise before the first.
