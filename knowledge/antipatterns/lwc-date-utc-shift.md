---
id: KB-LWC-002
type: antipattern
tags: [lwc, date, timezone, lightning-input, validation]
applies_to: [sf-developer, sf-tester, sf-reviewer]
status: accepted
---

# Antipattern: Using `Date.toISOString()` for `lightning-input type="date"`

## Don't

```js
// BUG: In Europe/Prague (UTC+1/+2), local midnight shifts to the previous day in UTC!
const inputValue = localDate.toISOString().substring(0, 10);
```

## Do Instead

Format local date components explicitly as `YYYY-MM-DD` for `lightning-input type="date"` and `D.M.YYYY` for Czech user-facing display:

```js
export function toLightningDateString(date) {
    if (!date) return null;
    const year = date.getFullYear();
    const month = String(date.getMonth() + 1).padStart(2, '0');
    const day = String(date.getDate()).padStart(2, '0');
    return `${year}-${month}-${day}`;
}

export function normalizeDateForComparison(dateString) {
    return dateString ? String(dateString).substring(0, 10) : null;
}

export function formatDateForUser(date) {
    if (!date) return '';
    return `${date.getDate()}.${date.getMonth() + 1}.${date.getFullYear()}`;
}
```

## Watch Out For Month Arithmetic

When adding/subtracting months, set day to `1` first, shift the month, then clamp the original day to the target month's last day to avoid JS overflow (e.g., Jan 31 + 1 month jumping into March).
