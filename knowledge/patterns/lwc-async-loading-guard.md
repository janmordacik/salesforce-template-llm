---
id: KB-LWC-001
type: pattern
tags: [lwc, async, loading, race-condition, state]
applies_to: [architect, designer, developer, tester, reviewer]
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

## Lifecycle-Gated `@api` Setters

When an `@api` property setter triggers an async fetch or other side effect, gate it with `_connected` so assigning props during component construction (before `connectedCallback`) does not fire duplicate calls:

```js
_connected = false;
_listCode;

@api
get listCode() {
    return this._listCode;
}
set listCode(value) {
    const prev = this._listCode;
    this._listCode = value;
    if (this._connected && prev !== value) {
        this.loadData({ listCode: value });
    }
}

connectedCallback() {
    this._connected = true;
    if (this._listCode) {
        this.loadData({ listCode: this._listCode });
    }
}

disconnectedCallback() {
    this._connected = false;
}
```

## Rules

- Always clear loading indicators in `finally`, guarded by `requestId` so an earlier aborted call does not hide a newer call's spinner.
- Never assume responses arrive in the order requests were sent.
- Gate side-effecting `@api` setters with `_connected` so initialization and `connectedCallback()` do not trigger duplicate fetches.
- Cover stale-response ordering in Jest tests by resolving the second promise before the first.
