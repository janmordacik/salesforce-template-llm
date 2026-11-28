---
id: KB-TPL-003
type: template
tags: [lwc, jest, testing, template, mock]
applies_to: [sf-developer, sf-tester, sf-reviewer]
status: accepted
---

# Template: LWC Jest Unit Test

Standard isolated LWC Jest test executed via `npm test` (`@salesforce/sfdx-lwc-jest`).

```js
import { createElement } from 'lwc';
import SampleSection from 'c/sampleSection';
import getOrder from '@salesforce/apex/SampleOrderController.getOrder';

jest.mock(
    '@salesforce/apex/SampleOrderController.getOrder',
    () => ({ default: jest.fn() }),
    { virtual: true }
);

const flushPromises = () => Promise.resolve().then(() => Promise.resolve());

describe('c-sample-section', () => {
    afterEach(() => {
        while (document.body.firstChild) {
            document.body.removeChild(document.body.firstChild);
        }
        jest.clearAllMocks();
    });

    it('emits valuechange when title input changes', async () => {
        const el = createElement('c-sample-section', { is: SampleSection });
        el.model = { title: '' };
        const onValueChange = jest.fn();
        el.addEventListener('valuechange', onValueChange);
        document.body.appendChild(el);

        const input = el.shadowRoot.querySelector('lightning-input[name="title"]');
        input.dispatchEvent(new CustomEvent('change', { detail: { value: 'Alpha' } }));
        await flushPromises();

        expect(onValueChange).toHaveBeenCalledTimes(1);
        expect(onValueChange.mock.calls[0][0].detail).toEqual({
            field: 'title',
            value: 'Alpha'
        });
    });

    it('handles Apex rejection cleanly without unhandled error', async () => {
        getOrder.mockRejectedValueOnce(new Error('Network error'));
        // Trigger component action and assert error presentation / loading reset
        await flushPromises();
        expect(getOrder).toHaveBeenCalledTimes(0); // Replace with real call assertion
    });
});
```

## Checklist

- Always clean up `document.body` and reset mocks in `afterEach`.
- Mock Apex imports and heavy child components explicitly (`{ virtual: true }` when not in `src/`).
- Remember: mocked Jest tests verify UI logic only — never claim org/Apex integration is proven by mocked tests.
