# Operator guide — JetBrains Air

Audience: user and trainer; this file is not required agent context. Air is the preferred host. The user controls the session and its permissions; no launcher script is required.

1. Start the local inference router via the **primary universal entry point** `D:\ai\llama-cpp\start-llama-router.cmd` (runs `start-llama-router.ps1` with `models-preset.ini`, `--models-max 1 --models-autoload` on `http://127.0.0.1:8080/v1`, superseding older per-model `start-*.cmd` scripts). The router automatically loads the requested model with its preset parameters and unloads the previous model.
2. Open this repository root directory as the workspace in JetBrains Air.
3. Select **Qwen Code (llama-server)** and explicitly choose the model for the run. The ACP launcher defaults to `qwen3.8-177b`. Use `qwen3.6-35b` or `qwen3.8-27b` for the practical comparison. IDE MCP, project skills and local memory are available according to the active profile.
4. Start with:

    Read WORKBENCH.md, tasks/ROOT.md and STATUS.md, then start working autonomously as manager.

The session starts in `manager`. The agent owns decomposition, task creation (`READY`/`BLOCKED`), and dependency-based scheduling for `tasks/ROOT.md`, continuing between completions without waiting for review. Each task records `PENDING_CHANGE`, moves to `tasks/done/`, and creates typed local commits (`[code]`, `[docs]`, `[ops]`). Local `reviewer` (`local-block`) passes run at coherent milestones; frontier/user `milestone-gate` review runs on request against `tasks/done/` (with read-only XLSX audit access). There is no task deadline; the ~5-minute `STATUS.md` refresh is a recommendation, not a timeout. Stop conditions: `OBJECTIVE_COMPLETED`, user pause, or `BLOCKED` (including material ambiguity requiring clarification).

## Prepared configuration

.supervisor/air-training-profile.json is an optional prepared profile, not a globally installed agent. .qwen-home/settings.json is its local preset. File permissions cover working directories rather than a particular task ID; there is no trainer tool allowlist or prescribed shell-command spelling. Ordinary host permission handling still applies.

The current ACP launcher in `~/.jetbrains/acp.json` has no `QWEN_HOME` override. It uses `~/.qwen/settings.json` for user settings and the workspace `.qwen/settings.json` for project settings. Select the alternate home explicitly to use `.qwen-home`. Check the model and profile when starting a session.

Air integration for this prepared profile has not been validated end to end. OS-level isolation remains deferred. The workbench rules require project-file access to stay within qwen; those rules are not an OS sandbox.

The old .supervisor/start-qwen-in-ide.ps1 is retained as a fallback artifact. It is not part of the interactive training workflow.

## Qwen Code Model Configuration

Register each model alias in `modelProviders.openai` in the user profile. The following is the current official 3.6 entry for Qwen Code 0.28.7 and the local router at `127.0.0.1:8080`. Use the actual server context and the vision capability of the selected model.

```json
{
  "id": "qwen3.6-35b",
  "baseUrl": "http://127.0.0.1:8080/v1",
  "envKey": "OPENAI_API_KEY",
  "capabilities": {
    "reasoning": { "profile": "qwen-chat-template" }
  },
  "generationConfig": {
    "contextWindowSize": 131072,
    "modalities": { "image": true },
    "samplingParams": { "temperature": 0.6, "top_p": 0.95, "max_tokens": 24576 },
    "extra_body": {
      "chat_template_kwargs": { "enable_thinking": true, "preserve_thinking": true }
    },
    "timeout": 2700000,
    "streamIdleTimeoutMs": 1200000
  }
}
```

For custom Qwen4 aliases, declare both the credential binding and the tiered reasoning profile. Qwen Code 0.28.7's prefix fallback can infer the Qwen3.8 tier set for a custom `qwen4-35b-*` alias; the explicit profile below exposes Qwen4's actual tiers. See the [Qwen Code capability override](https://github.com/QwenLM/qwen-code/blob/main/docs/users/configuration/model-providers.md) and [Qwen4 model card](https://huggingface.co/Qwen/Qwen4-35B-A3B):

```json
{
  "id": "qwen4-35b-a3b",
  "baseUrl": "http://127.0.0.1:8080/v1",
  "envKey": "OPENAI_API_KEY",
  "capabilities": {
    "reasoning": {
      "profile": "openai-effort",
      "efforts": ["low", "high", "xhigh"],
      "defaultEffort": "high"
    }
  },
  "generationConfig": {
    "extra_body": {
      "chat_template_kwargs": { "preserve_thinking": true }
    }
  }
}
```

Use the same fields for the uncensored alias. Do not pin `enable_thinking: true` in either Qwen4 entry; the selected `reasoning_effort` should control the Qwen4 template. `medium` is not a Qwen4 tier; `xhigh` is **Extra High**. Qwen Code exposes only the tiers declared for the selected alias.

For **PolyStrata HIP (`127.0.0.1:8081/v1`)** (`Qwen3.8-Flash-Next` 177B official + uncensored with `"switch_on_request": true` and `--prefill auto:32768`), register both aliases in `~/.qwen/settings.json`:

```json
{
  "id": "qwen3.8-177b-polystrata",
  "name": "Qwen 3.8 Flash-Next (177B PolyStrata HIP :8081)",
  "baseUrl": "http://127.0.0.1:8081/v1",
  "envKey": "OPENAI_API_KEY",
  "capabilities": {
    "reasoning": { "profile": "openai-effort", "efforts": ["low", "medium", "xhigh"], "defaultEffort": "medium" }
  },
  "generationConfig": {
    "contextWindowSize": 131072,
    "modalities": { "image": false },
    "samplingParams": { "temperature": 1.0, "max_tokens": 24576 },
    "timeout": 2700000,
    "streamIdleTimeoutMs": 1200000
  }
}
```

Use an identical entry with `"id": "qwen3.8-177b-x-polystrata"` for `Qwen3.8-Flash-Next-Uncensored` (`strata-uncensored-i1-iq4_xs.json`). All `Qwen3.8` profiles use `temperature: 1.0`, `--coupled-draft`, and `"reasoning_loop_recovery": "wrap"` in PolyStrata JSON configs.

### `-code` / `-creative` Split, `GLM-5.3-Flash + GCSA LoRA v2` & Unified Launcher (`start-llm.cmd`)

- **Unified launcher:** `D:\ai\start-llm.cmd` (GDrive mirror: `start-llm-r9700.cmd`, menu `[1–17]`) switches cleanly across `llama-server` (`:8080`), PolyStrata (`:8081`), `-code`/`-creative` profiles, `glm-5.3-x-*` (`15`/`16`), and `0-VRAM` (`17`).
- **`GLM-5.3-Flash 3.0BIT` on PolyStrata (`:8081`, `--leviathan`, `~14.6 tok/s`):**
  - `strata-glm-3.0bit.json` → `glm-5.3-architect` / `glm-5.3-code` (coding & review, `"reasoning_loop_recovery": "wrap"`).
  - `strata-glm-3.0bit-creative.json` → `glm-5.3-creative` (general/creative chat, `presence_penalty: 0.35`, `reasoning_budget_tokens: 4096`, `"reasoning_loop_recovery": "wrap"`).
- **`Qwen3.6-35B` split (`:8080`):** Official `qwen3.6-35b` split into `-code` (`temp=0.6`, `presence_penalty=0.0`) and `-creative` (`temp=1.0`, `presence_penalty=1.5`); uncensored `qwen3.6-35b-x` uses creative sampling directly.
- **`GLM-5.3-Flash + GCSA LoRA v2` (`:8080`, `glm-5.3-x-code` & `glm-5.3-x-creative`):**
  - Uses `C:\ai\models\glm-5.3-flash\GLM-5.3-Flash-Ablitered2-LoRA-v2-glm5-next.gguf` (`277 MB`, patched `general.architecture: glm5next → glm5-next` for `llama-server b13012`), `--n-cpu-moe 36` (`~28.0 GiB` VRAM, zero WDDM spillover), `spec-type = ngram-mod`.
  - Exposed in `~/.qwen/settings.json`, `~/.jetbrains/acp.json` (`"Qwen Code (GLM 5.3-X Uncensored)"`), and `%LOCALAPPDATA%\hermes\config.yaml` (`stale_timeout_seconds: 900`).
  - Planned native PolyStrata `--lora` support (`~14+ tok/s`, `+0.13 GB` RAM): tracked in [`docs/polystrata-lora/README.md`](../polystrata-lora/README.md) and [`STATUS.md`](../polystrata-lora/STATUS.md).
- **Local CPU ASR Stack (`C:\ai\asr\`):** Standalone `Python 3.12` venv with `Parakeet TDT 0.6B v3` (`fp32` — never `int8`) + `Whisper Large v3 Turbo` (`int8`), invoked via `D:\ai\transcribe.cmd` (GDrive guide: `AUDIO_VIDEO_PARSING.md`).
- **JetBrains Air discovery:** Adding entries to `~/.qwen/settings.json` (`modelProviders.openai[]`) automatically exposes them in **both** `Qwen Code (llama-server)` and `Project Dispatcher` model pickers inside JetBrains Air (start a **new** Air session to refresh the picker; the `--openai-base-url` on the ACP CLI is overridden per-model by `baseUrl: "http://127.0.0.1:8081/v1"`). Never modify `Antigravity (1.5.2)` (`agy_acp_server.exe`) in `~/.jetbrains/acp.json`.
- **Hermes Desktop:** Add a matching `polystrata:` entry under `providers:` in `%LOCALAPPDATA%\hermes\config.yaml` (`api: http://127.0.0.1:8081/v1`, `transport: chat_completions`, `discover_models: false`, listing `qwen3.8-177b-polystrata`, `qwen3.8-177b-x-polystrata`, `glm-5.3-architect`, `glm-5.3-code`, `glm-5.3-creative` with `context_length: 131072`) and restart Hermes Desktop.
- **RAM Safety Rule:** Never start PolyStrata (`:8081`, ~86–114 GiB RAM + 27–29 GiB VRAM) while any model is loaded in `llama-server` (`:8080`). Unload `:8080` first (`POST /models/unload`) and confirm `>= 95 GiB` free RAM.

### Windows GPU VRAM Leak & Spillover Checklist

On single-GPU 32 GB Windows hosts (e.g. AMD Radeon AI PRO R9700 under WDDM), desktop processes can silently consume gigabytes of Dedicated VRAM — especially `dwm.exe` (observed leaking `~4.4 GB` over long uptime) and hardware-accelerated browsers (`firefox.exe ~1.0 GB`). When a ~29 GB PolyStrata model starts on top of that, active GPU tensors spill into PCIe Shared System Memory (`2.5+ GB`), noticeably slowing inference.

- **Inspect per-process VRAM & spillover (PowerShell):**
  ```powershell
  Get-Counter '\GPU Process Memory(*)\Dedicated Usage','\GPU Process Memory(*)\Shared Usage' |
    Select-Object -ExpandProperty CounterSamples |
    Where-Object { $_.CookedValue -gt 100MB } |
    ForEach-Object {
      $m = [regex]::Match($_.InstanceName, 'pid_(\d+)_')
      $p = if ($m.Success) { [int]$m.Groups[1].Value } else { 0 }
      $n = if ($p -gt 0) { (Get-Process -Id $p -ErrorAction SilentlyContinue).ProcessName } else { '?' }
      "{0,-15} PID={1,-6} {2,-16} {3,6:N2} GB" -f $n, $p, ($_.Path.Split('\')[-1]), ($_.CookedValue / 1GB)
    } | Sort-Object
  ```
- **Recovery ladder (run when inference is idle):**
  1. Press **`Win+Ctrl+Shift+B`** (Windows display driver / TDR reset — fast and non-destructive) and **re-run the check above** to verify whether VRAM actually dropped.
  2. **Important:** `Win+Ctrl+Shift+B` resets the GPU driver but does **not** restart the `dwm.exe` process itself; persistent WDDM surface leaks in `dwm.exe` often keep the exact same PID and `> 4 GB` allocation.
  3. **Verify against total adapter VRAM (`\GPU Adapter Memory(*)\Dedicated Usage`) first:** `dwm.exe` per-process counters often double-count shared WDDM surfaces from other apps (on R9700 32 GB, a `4.40 GB` per-process `dwm.exe` reading corresponded to only `~0.53 GB` real unexplained adapter VRAM). Run `scripts/cleanup-vram.ps1 -StatusOnly` to compare total Adapter Dedicated VRAM against `strata`/`llama-server` + browsers. Only if real unexplained non-LLM VRAM still exceeds `1.5 GB`, run manual **`scripts/cleanup-vram.cmd`** (prompts standard UAC confirmation when idle; pass `-Force` to measure true before/after adapter delta). No background elevated Scheduled Task is used.
  4. Disable browser hardware acceleration (e.g. Firefox → Settings → General → Performance → uncheck *Use hardware acceleration when available*) or close browsers during heavy local runs.

Set `QWEN_STREAM_MAX_LIFETIME_MS=2700000` (45 min) and `QWEN_STREAM_IDLE_TIMEOUT_MS=1200000` (20 min) in `~/.jetbrains/acp.json` under `agent_servers["Qwen Code (llama-server)"].env` as well. In Qwen Code 0.28.7, `DEFAULT_STREAM_MAX_LIFETIME_MS` defaults to `900000` ms (15 min) and `DEFAULT_STREAM_IDLE_TIMEOUT_MS` defaults to `240000` ms (4 min) independently of `generationConfig.timeout`. On local `llama-server` at 13–15 tok/s, long generations or cold compressions producing 11k–15k output tokens legitimately take 14–19 minutes and hit the 15-minute wall-clock cap (`StreamLifetimeExceededError`), causing `COMPRESSION_FAILED_API_ERROR`.

Both local 3.6 templates use a thinking toggle and ignore graded `reasoning_effort` values such as `xhigh`. The prompt can retain prior reasoning when the client supplies it and `preserve_thinking` is enabled. The installed client was checked to send both flags and `temperature: 0.6` for the two user-profile aliases and the 3.6 entry in the alternate profile. This was a request construction check. The HauhauCS entry uses `image: false`; its alternate-profile output budget is `12288`.

Both 3.6 router sections in `D:\ai\llama-cpp\models-preset.ini` use the [Qwen precise coding preset](https://huggingface.co/Qwen/Qwen3.6-35B-A3B#best-practices): `temperature=0.6`, `top_p=0.95`, `top_k=20`, `min_p=0.0`, `presence_penalty=0.0`, `repetition_penalty=1.0` (server default). Keep that baseline for comparisons. The llama.cpp [reasoning budget](https://github.com/ggml-org/llama.cpp/blob/master/tools/server/README.md) limits thinking above a configured maximum. The default `-1` leaves that separate budget unrestricted. Increase `max_tokens` only if evidence shows the response is hitting its output limit.

### Known Issues & Fixes

| Symptom | Root Cause | Fix |
|---|---|---|
| Selecting either custom Qwen4 alias in Air falls back to the previously selected model; effort remains `Default` | Both `modelProviders.openai` entries lacked per-model `envKey`, so ACP rejected the selection. The custom aliases also need explicit tier capabilities. | Set `envKey: OPENAI_API_KEY` and the `openai-effort` capability block shown above on both Qwen4 aliases in `~/.qwen/settings.json`. Start a fresh Air session and confirm the active model before evaluating effort options. |
| `read_file` refuses PNG/JPG for a route with server vision support | Qwen Code may lack a registered image modality for the alias | Set `generationConfig.modalities.image: true` for that exact alias after checking that the route supports vision. |
| Model stream ends after a tool result without visible progress | An output limit or a mismatch between the registered and actual context window can contribute | Check router and client logs, then match `contextWindowSize` to the server and check the response token budget. |
| `Stream exceeded its 900000ms upstream-wait cap` or `COMPRESSION_FAILED_API_ERROR` near 108k tokens | Default `QWEN_STREAM_MAX_LIFETIME_MS` (15 min) or `streamIdleTimeoutMs` (4–10 min) aborts active 13–15 tok/s generation/compression (11k–15k output tokens) or 1-GPU slot-wait queueing | Set `QWEN_STREAM_MAX_LIFETIME_MS=2700000` and `QWEN_STREAM_IDLE_TIMEOUT_MS=1200000` in `~/.jetbrains/acp.json` `env`, set `timeout: 2700000` + `streamIdleTimeoutMs: 1200000` on all local `llama` aliases in `~/.qwen/settings.json`, disable background `enableManagedAutoDream: false`, and keep default `context.autoCompactThreshold: 0.85` (`auto = 98 072` effective ceiling). Recover crashed sessions in a **new** session from `STATUS.md` and `tasks/active/`. |
| 10-minute stalls after a user reply or queued chat message on 1-GPU `llama-server` | `AutoMemory` (`extractor`) and `AutoDream` (`dreamer`) fire automatically at the end of a `userQuery` turn; if a queued user message fires simultaneously, all three collide on 1 GPU (`flash-next` cold prefill is ~135 tok/s) | Keep `enableManagedAutoMemory: true` and leave `agentMaxTurns` / `agentTimeoutMinutes` unset (so Qwen keeps per-agent defaults: `extractor` 5 turns / 2 min, manual `/dream` 8 turns / 5 min). Disable automatic background `enableManagedAutoDream: false` in `.qwen/settings.json` & `~/.qwen/settings.json`, and run `/dream` manually during idle time (`npm run memory:check-dream` warns in interactive mode at Qwen's 24h & 5-session thresholds). |
| PolyStrata / `llama-server` spills `> 1 GB` into Shared System Memory or slows down on 32 GB GPU | Windows `dwm.exe` WDDM surface leak (`~4.4 GB` Dedicated VRAM) and/or browser HW acceleration (`firefox.exe ~1.0 GB`) leave insufficient Dedicated VRAM | Follow the [Windows GPU VRAM Leak & Spillover Checklist](#windows-gpu-vram-leak--spillover-checklist): try `Win+Ctrl+Shift+B` and verify; if `dwm.exe` stays `> 1.5 GB`, restart `dwm.exe` (`taskkill /f /im dwm.exe` while inference is idle) or sign out, and disable browser HW acceleration. |
| `GLM-5.3-Flash` loops indefinitely inside `<think>` on creative/poetry prompts and emits 0 answer tokens | Coding sampling profile lacks creative repetition suppression / thinking budget | Use dedicated `-creative` profile (`presence_penalty: 0.35`, `reasoning_budget_tokens: 4096`, `reasoning_loop_recovery: "wrap"`, `clear_thinking: true`, plus DRY `0.8 / 1.75 / 2 / 1024` on `llama-server`). |
| `llama_adapter_lora_init_from_file_ptr: model arch and LoRA arch mismatch` or VRAM spillover/hang on `GLM-5.3 + LoRA v2` | GCSA LoRA GGUF sets `general.architecture = glm5next` while `llama.cpp b13012` expects `glm5-next`; `--n-cpu-moe 34` uses `33.2 GiB` VRAM and `--moe-cache-mib` overcommits host RAM | Use patched `GLM-5.3-Flash-Ablitered2-LoRA-v2-glm5-next.gguf` (`glm5next → glm5-next` preserving 32-byte alignment) with `--n-cpu-moe 36` (`~28.0 GiB` VRAM, mmap, `14.6 s` load). |
| Hermes `web_search` fails on DuckDuckGo / Firecrawl / Keenable with `[WinError 10013]` (`PermissionError`) while system Python connects cleanly | Host firewall (**Bitdefender Firewall**) blocks outbound TCP 443 for Hermes's embedded Python binary | Whitelist `%LOCALAPPDATA%\hermes\tools\python-3.14.9+20261021-win32-x64\python.exe` (and `hermes.exe`) in Bitdefender Firewall Application Access rules, then re-test HTTPS 443 socket connect. |

## Unattended Task Queue

Keep one Air session for the `READY` queue. Between tasks, use the saved status and task records as the handoff. Load the next task's current spec and relevant skills before editing. A new ACP `session/new` creates an independent conversation and can support an external dispatcher. The current workflow continues in Air using the [workbench task loop](../../worker/WORKBENCH.md#1-core-execution-loop). `ASYNC_REVIEW_DO_NOT_STOP` permits immediate continuation.

The ACP launcher uses approval mode `default`. Project permissions already cover ordinary in-scope edits. For an unattended run, prepare narrow approval rules for the specific validation commands it needs. Treat any further permission or missing-input requirement as a blocker for that task and continue independent `READY` work where possible. This is a proposed pilot setup. It requires a run to verify the transition between tasks and whether any approval dialog still interrupts it.

Workspace `.qwen/settings.json` keeps Qwen Code's default `context.autoCompactThreshold: 0.85` (capped at `98 072` tokens on a `131 072` window by Qwen Code's built-in reserve under `hard = 108 072`) and sets `context.clearContextOnIdle.toolResultsTotalCharsThreshold` to `200000` characters (`toolResultsNumToKeep` stays at default `5`) so large diffs/outputs are trimmed earlier. Lowering the threshold to `0.60` (`78 643`) was tested and reverted on `2026-12-02`: once `AutoDream` background collisions were disabled, `0.60` triggered unnecessary compaction thrash (`6×` in `3.55h`, `42.6%` GPU time in re-prefills). Start a fresh session between task batches instead of resuming over-limit histories.

Track local model comparison findings in your project research notes.

## Mid-Task Steering & Graceful Pause (User Inbox Hook)

In JetBrains Air ACP, user chat messages wait until the current agent turn finishes, and clicking Stop cancels in-flight reasoning. To steer or cleanly pause Qwen Code **mid-task** without losing work, a `PostToolUse` + `PostToolUseFailure` hook checks `.supervisor/INBOX.md` after every tool call (~20 ms overhead, **0 extra tokens** when empty).

### Usage

1. Open `.supervisor/INBOX.md` in the IDE (untracked via `.gitignore`; quick reference in `.supervisor/INBOX-README.md`).
2. Write your message below the top HTML comment and save (`Ctrl+S`).
3. After the agent finishes its current tool call, the hook delivers the message automatically, clears `.supervisor/INBOX.md` (delivered once), and appends a timestamped entry to `.supervisor/inbox-history.log`.

| Line 1 in `.supervisor/INBOX.md` | Behavior |
|---|---|
| *(any normal text)* | **Mid-task steering:** injects text into the next LLM step via `hookSpecificOutput.additionalContext` without interrupting the run. |
| `PAUSE` *(or `PAUSE: <reason>`)* | **Graceful pause:** instructs the agent to finish only the open atomic file edit, record exact resume state in `STATUS.md`, skip new tasks, and stop cleanly. |
| `STOP` *(or `STOP: <reason>`)* | **Immediate clean stop:** returns `{"continue": false}` so Qwen Code ends the turn immediately after the completed tool call (files on disk stay intact). |

### Hook Registration (`settings.json`)

The hook script lives at `~/.qwen/hooks/inbox-hook.mjs` and is registered in `~/.qwen/settings.json` (and `.qwen-home/settings.json`) so user-level hooks load automatically in Air ACP without extra folder-trust prompts:

```json
"hooks": {
  "PostToolUse": [
    {
      "hooks": [
        {
          "type": "command",
          "name": "supervisor-inbox",
          "command": "node \"<USERPROFILE>/.qwen/hooks/inbox-hook.mjs\"",
          "timeout": 5
        }
      ]
    }
  ],
  "PostToolUseFailure": [
    {
      "hooks": [
        {
          "type": "command",
          "name": "supervisor-inbox",
          "command": "node \"<USERPROFILE>/.qwen/hooks/inbox-hook.mjs\"",
          "timeout": 5
        }
      ]
    }
  ]
}
```

- **Activation:** applies automatically to every **new** Qwen Code session (not retroactively to an already-running session).
- **Scope:** no-op in other repositories where `.supervisor/INBOX.md` does not exist.

## Project Dispatcher (ACP — 1 Clean Worker Per Task)

For autonomous multi-task execution without cross-task context bleed or interactive "which task next?" pauses, register the technology-neutral **Project Dispatcher** (`scripts/acp-dispatcher.py`) as an ACP agent server in JetBrains Air (`~/.jetbrains/acp.json`).

**One-command installation (safe merge + timestamped backup of `~/.jetbrains/acp.json`):**

```bash
npm run agent:install-air
# Preview without writing:
npm run agent:install-air -- --dry-run
# Optional uninstall:
npm run agent:install-air -- --uninstall
```

This registers the following block in `~/.jetbrains/acp.json` (also saved locally as a template in `.supervisor/air-dispatcher-profile.json`):

```json
{
  "agent_servers": {
    "Project Dispatcher": {
      "command": "C:\\Python314\\python.exe",
      "args": [
        "<repo-root>\\scripts\\acp-dispatcher.py"
      ],
      "env": {
        "PYTHONUTF8": "1",
        "OPENAI_API_KEY": "llama-local"
      }
    }
  }
}
```

- **Multi-repo by default (1 global registration):** `scripts/acp-dispatcher.py` reads the active workspace `cwd` sent by JetBrains Air on every `session/new`, so a single entry in `~/.jetbrains/acp.json` works across any repository that uses this task harness (pass `--pin-repo-root` only if you want to lock it to one repo).
- **How it works:** Zero LLM tokens and zero GPU/RAM overhead for queue orchestration. Open a chat with **Project Dispatcher** in Air, pick the worker model in Air's model picker (populated from `~/.qwen/settings.json`), and type `status`, `run`, `run 3`, `/run-one`, or a 14-digit task ID.
- **Clean context per task:** For each eligible `READY` task, `scripts/agent_loop.py` runs `task:claim`, normalizes the task's `- role:` (accepting both prefix-free roles like `developer` and legacy `sf-developer`), and spawns a fresh headless `qwen --output-format stream-json --approval-mode yolo --advisor off` worker with `HARNESS_SINGLE_TASK=1` (preventing a second `task:claim` in the same session). Live tool calls, queue plans, and outcomes stream into Air; the Air **Stop** button (`session/cancel`) cleanly terminates the active worker process tree.
- **Deterministic Resume Handoff:** When an unfinished worker leaves WIP on `task/<id>`, the next fresh worker launched in `resume` mode receives an automatic **Resume Handoff** block containing the previous run's outcome/turns, bounded `git status --short -uall`, subtask progress (`done`/`active`/`todo`), and exact `.tool-out/` log references (latest `verify-*.out` and previous `agent-<id>-*.out`, readable via `npm run out`).
- **CLI / unattended mode (0 external config):** Run the exact same engine directly from any clone via `npm run agent:loop -- status` or `npm run agent:loop -- run --max-tasks 3`. Optional Phase-2 RAM commentator support is wired via `--commentator-url`.
- **Default reasoning & Cascaded Escalation:** Start `qwen4-35b-a3b` and `qwen3.8-177b-polystrata` at `low` (never `off` on 177B for multi-file tasks; `qwen3.6-35b` works reliably at `off` on Salesforce). Keep full `low`–`xhigh` efforts available in `~/.qwen/settings.json` and escalate by failure type: **compile/API error → `knowledge/` card** (`KB-APEX-005`/`KB-APEX-002`); **logic/debugging miss → higher thinking (`medium`/`xhigh`)**; **thinking spiral/timeout → decompose task or switch to 177B**.

References: https://qwenlm.github.io/qwen-code-docs/en/users/configuration/settings/ and https://www.jetbrains.com/help/air/air-in-ides-manage-agents.html .
