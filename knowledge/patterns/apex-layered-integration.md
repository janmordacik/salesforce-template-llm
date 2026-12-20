---
id: KB-APEX-001
type: pattern
tags: [apex, integration, architecture, layering, testing]
applies_to: [architect, developer, reviewer]
status: accepted
---

# Layered Apex Backend Integration

Separate HTTP transport, DTO schemas, business orchestration, and LWC controller entry points into four focused layers so each class stays small, testable, and within cyclomatic complexity limits.

## Layer Responsibilities

1. **`*ApiTypes` (DTOs):** Pure request/response classes mirroring the JSON contract; inner classes may serve internal transport code. No callouts or business logic.
2. **`*Api` (Transport):** Builds `HttpRequest`, applies headers/auth/timeout, sends `Http.send(req)`, deserializes JSON, and catches technical exceptions into the response wrapper.
3. **`*Service` (Orchestration):** Builds domain requests, invokes `*Api`, performs conditional call logging, maps transport DTOs into clean `@AuraEnabled` result models, and resolves codebooks/errors.
4. **`*Controller` (LWC boundary):** Thin `with sharing` `@AuraEnabled` methods delegating directly to `*Service`. No raw HTTP code in controllers.

Keep inner transport DTOs behind the service boundary. An inner class is not a supported direct LWC method parameter/return type; use a supported boundary contract ([official LWC types](https://developer.salesforce.com/docs/platform/lwc/guide/apex-expose-method.html)).

## Testing & Verification

- Mock HTTP callouts via `HttpCalloutMock` in Apex unit tests; skip client-certificate assignment under `Test.isRunningTest()`.
- Keep mapping helpers small (`<= 5` branches per method) and independently unit-testable.
- Add project-specific transport conventions and starter service templates under `knowledge/` when bootstrapping a new engagement.

- For unfamiliar Apex calls read [API corrections](apex-api-reference.md); for per-test fakes use [test isolation](apex-test-isolation.md).
- Report static analysis, compilation and executed test results separately: [validation evidence](validation-evidence.md).
