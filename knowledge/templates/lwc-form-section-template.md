---
id: KB-TPL-002
type: template
tags: [lwc, template, form, validation, events]
applies_to: [designer, developer]
status: accepted
---

# Template: Modular LWC Form Section

Keep UI components thin by delegating pure validation/formatting to a sibling JS helper module, emitting structured custom events upward, and exposing an `@api validate()` method to parent containers.

## Pure Helper (`sampleSectionUtils.js`)

```js
/**
 * @typedef {Object} SampleModel
 * @property {string} [title]
 */

/**
 * @typedef {Object} ValidationResult
 * @property {boolean} valid
 * @property {Array<{field: string, message: string}>} errors
 */

/**
 * @param {SampleModel} model
 * @returns {ValidationResult}
 */
export function validateSampleSection(model) {
    const errors = [];
    if (!model?.title?.trim()) {
        errors.push({ field: 'title', message: 'Required field' });
    }
    return { valid: errors.length === 0, errors };
}
```

## Component (`sampleSection.js`)

```js
import { LightningElement, api } from 'lwc';
import { validateSampleSection } from './sampleSectionUtils';

export default class SampleSection extends LightningElement {
    /** @type {import('./sampleSectionUtils').SampleModel} */
    @api model = {};
    /** @type {boolean} */
    @api disabled = false;

    handleTitleChange(event) {
        const value = event.detail.value;
        this.dispatchEvent(
            new CustomEvent('valuechange', {
                detail: { field: 'title', value },
                bubbles: false,
                composed: false
            })
        );
    }

    /** @returns {boolean} */
    @api
    validate() {
        const inputs = [...this.template.querySelectorAll('lightning-input')];
        const nativeValid = inputs.reduce((ok, el) => el.reportValidity() && ok, true);
        const domainCheck = validateSampleSection(this.model);
        return nativeValid && domainCheck.valid;
    }
}
```

## Template (`sampleSection.html`)

```html
<template>
    <lightning-input
        name="title"
        label="Title"
        value={model.title}
        disabled={disabled}
        required
        onchange={handleTitleChange}
    ></lightning-input>
</template>
```

## Rules

- **Keep domain DTOs separate from UI option view-models:** When mapping backend rows (e.g., `CstValue` records carrying `dataId` or extra metadata) into `{ value, label }` combobox/lookup `options`, retain the original array (`_rows`) separately and perform selection lookups against `_rows` so domain attributes are never lost.
