# Hello World Sample Assignment & Smoke-Test Kit

Domain-neutral verification assignment replacing confidential `inputs/` and customer `src/` when bootstrapping or disaster-recovering a fresh workstation ([`INSTALL.md` §5](../../INSTALL.md#5-hello-world-sample-assignment--end-to-end-verification-kit)).

## Assignment Specification

Implement a minimal Salesforce greeting vertical slice:

1. **Apex Service (`src/main/default/classes/HelloGreetingService.cls`):**
   - `public with sharing class HelloGreetingService`
   - `@AuraEnabled(cacheable=true) public static String greet(String name)`
   - Trims input; if `String.isBlank(name)`, returns `'Hello, World!'`; otherwise returns `'Hello, ' + name.trim() + '!'`.
2. **Apex Unit Test (`src/main/default/classes/HelloGreetingServiceTest.cls`):**
   - Covers non-blank name, whitespace-padded name, empty string, and `null`.
   - Uses `Assert.areEqual(expected, actual, message)` on every test method.
3. **LWC (`src/main/default/lwc/helloGreeting/`):**
   - Displays a `lightning-card` titled `"Hello Greeting"` with a greeting paragraph bound to `@api recipientName` (calling `HelloGreetingService.greet` via `@wire` or falling back to a local default while loading) and an input field to update the name interactively.
   - Includes a Jest unit test (`__tests__/helloGreeting.test.js`) verifying default and updated rendering.

## Two Usage Modes (Fresh Clone / Clean Directory Only)

Use [`apply-hello-world.py`](apply-hello-world.py) on a **fresh template clone** (it refuses to overwrite a non-empty `src/` unless `--force` is passed):

- **Mode A — Deterministic Toolchain Gate Smoke Test (`--mode full`):**
  Copies the starter tasks AND the reference Apex/LWC/test fixtures into `<target>/src/` and `<target>/tasks/` so you can immediately verify `validate:docs`, `lint`, `test`, `analyze:apex`, `security:*`, `renmy validate`, and `renmy test`.
  ```bash
  python examples/hello-world/apply-hello-world.py --target . --mode full
  ```
- **Mode B — Local Agent End-to-End Dry Run (`--mode tasks`):**
  Copies only the starter `tasks/` (`ROOT.md` + 1 `READY` task) into `<target>/tasks/`, leaving `src/` empty so you can launch Qwen Code in JetBrains Air and watch it build, test, and commit the Hello World feature autonomously. Confirm during the dry run that:
  1. `PostToolUse` (`scripts/post-edit-check.py`) fires automatically after `write_file`/`edit` on `src/` files (requires `security.folderTrust.enabled: true` + trusted folder), and
  2. All pre-commit verification gates (`npm run verify` + `npm run security:secrets`, and `.githooks/pre-commit` if configured) pass before `git commit`.
  ```bash
  python examples/hello-world/apply-hello-world.py --target . --mode tasks
  ```
