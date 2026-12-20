# 2026-12-02/14:00:00 — Implement `HelloGreetingService` & `helloGreeting` LWC (Hello World Smoke Test)

- created_at: 2026-12-02T14:00:00+01:00
- updated_at: 2026-12-02T14:00:00+01:00
- parent: ROOT
- children: []
- depends_on: []
- type: feature
- role: developer
- state: READY
- review: NOT_REQUESTED
- estimated_code_lines: 120
- estimated_text_lines: 15

## Scope

Implement the domain-neutral Hello World slice specified in `examples/hello-world/README.md`:
1. `src/main/default/classes/HelloGreetingService.cls` (+ `.cls-meta.xml`, API 65.0) — `public with sharing class HelloGreetingService` exposing `@AuraEnabled(cacheable=true) public static String greet(String name)` returning `'Hello, World!'` for null/blank input and `'Hello, ' + name.trim() + '!'` otherwise.
2. `src/main/default/classes/HelloGreetingServiceTest.cls` (+ `.cls-meta.xml`, API 65.0) — unit tests covering non-blank, padded, empty, and null inputs using `Assert.areEqual`.
3. `src/main/default/lwc/helloGreeting/` (`helloGreeting.js`, `helloGreeting.html`, `helloGreeting.js-meta.xml`, `__tests__/helloGreeting.test.js`) — LWC displaying the greeting with reactive name input and Jest unit test.

## Acceptance Criteria

- `npm run validate` exits `0` (`validate:docs`, `lint`, `test`).
- `npm run analyze:apex` exits `0` (0 PMD Moderate+ findings).
- `renmy validate` and `renmy test` exit `0` with 100% test pass rate.
- `npm run security:secrets` exits `0`.
