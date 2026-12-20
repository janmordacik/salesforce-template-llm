---
id: KB-LWC-003
type: antipattern
tags: [lwc, dom, lifecycle, connectedCallback, renderedCallback, async, error-handling]
applies_to: [architect, designer, developer, tester, reviewer]
status: accepted
---

# Antipattern: Pre-Render DOM Lookups & Swallowed Async Rejections in LWC

Prevent silent UI failures (blank forms, missing error banners, unhandled Promise rejections) when parent Lightning Web Components (LWC) call child component methods via `this.template.querySelector(...)` during initialization or asynchronous Apex calls.

## Rule 1 — Verify Template Presence & Child `@api` Contract

Before calling `this.template.querySelector('c-child').someMethod(...)`:
- Confirm `<c-child>` is actually rendered in the parent `.html` template (and not gated behind a false `lwc:if` branch when needed for error reporting).
- Inspect the child component's `.js` for its exact `@api` methods and properties instead of guessing attribute names.

## Rule 2 — Buffer Pre-Render Calls (`connectedCallback` vs `renderedCallback`)

Child shadow Document Object Model (DOM) elements do **not** exist before the component's first render. Accessing `this.template.querySelector(...)` from `connectedCallback()` or a pre-render `@api` call returns `null`.

**Don't** — hide a missing or unrendered child element with optional chaining (`?.`):

```js
// Silently drops errors raised before initial render or when <c-error-handler> is missing!
this.template.querySelector('c-error-handler')?.showError(message);
```

**Do Instead** — buffer pending payloads and flush them inside `renderedCallback()`:

```js
pendingError = null;

renderedCallback() {
    if (this.pendingError !== null) {
        const handler = this.template.querySelector('c-error-handler');
        if (handler) {
            const msg = this.pendingError;
            this.pendingError = null;
            handler.showError(msg);
        }
    }
}

reportError(message) {
    const handler = this.template.querySelector('c-error-handler');
    if (handler) {
        this.pendingError = null;
        handler.showError(message);
    } else {
        this.pendingError = message;
    }
}
```

## Rule 3 — Always `await` Async Helpers Inside `try/catch`

A synchronous `try { this.fetchDataAsync(); } catch (err)` **never** catches a rejected Promise returned by an `async` method. The rejection escapes unhandled, leaving the form blank and skipping error/recovery logic.

**Don't**

```js
loadInitialData() {
    try {
        this.fetchDataAsync(); // Unawaited Promise — catch block never runs!
    } catch (err) {
        this.reportError(err);
    }
}
```

**Do Instead**

```js
async loadInitialData() {
    try {
        await this.fetchDataAsync();
    } catch (err) {
        this.reportError(err);
    }
}
```

## Verification Rules

- Happy-path Jest tests mask all three defects. Always test: (1) calling the error reporter **before** `document.body.appendChild(el)` and asserting the message renders after mount, and (2) rejecting the initial Apex mock and asserting the error banner or recovery path executes.
