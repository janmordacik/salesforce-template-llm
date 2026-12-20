# Disaster Recovery & Fresh-PC Bootstrap Checklist (`INSTALL.md`)

Audience: AI agent (`admin` / frontier bootstrapper) or human operator reconstructing this Salesforce Local-LLM Workbench from scratch on a clean Windows machine (disk failure, new workstation, or fresh clone).

- **Restoration sources:** Public GitHub (`public-template`), Private Google Drive DR archive (optional, for private configs/models/bundles), and the Internet (installers, npm, GitHub Releases, HuggingFace).
- **Explicitly OUT of scope:** Confidential customer assignments in `inputs/` and customer-specific application code in `src/`. Instead, Section 5 provides a self-contained **Hello World** sample assignment to verify the entire toolchain and agent loop end-to-end.
- **Maintenance rule:** Whenever `admin` adds, removes, or changes a CLI tool, MCP server, hook, directory, or settings key, update `INSTALL.md` in the same commit. Links in this file are enforced by `npm run validate:docs` ([`scripts/validate-workbench.py`](../../scripts/validate-workbench.py)).

---

## 0. Quick Recovery Flow (Agent Execution Order)

Execute these phases strictly in order; stop and fix before moving to the next phase:

- [ ] **Phase 1 — Base OS & CLI Tools** (§2): Install Git, Node.js, Python, OpenJDK 21, Salesforce CLI + `code-analyzer`, Renmy (`nimbus`), Gitleaks, Qwen Code CLI, `llama.cpp` server, and JetBrains Air.
- [ ] **Phase 2 — Repository & Directory Layout** (§3): Clone `public-template` from GitHub (or restore private bundle from Google Drive), install `npm ci`, and create required local untracked directories.
- [ ] **Phase 3 — Configurations, Hooks & MCP** (§4): Place sanitized project/user settings (`.qwen/settings.json`, `~/.qwen/settings.json`, `~/.qwen/hooks/inbox-hook.mjs`, `~/.jetbrains/acp.json`, `.lsp.json`, `llama.cpp` model presets).
- [ ] **Phase 4 — Model Weights & Local Inference** (§2 & §4): Download or restore GGUF weights, start `llama-server` router on `127.0.0.1:8080`, and confirm health + context window.
- [ ] **Phase 5 — Hello World End-to-End Smoke Test** (§5): Run deterministic gates (`validate:docs`, `lint`, `test`, `analyze:apex`, `security:*`, `renmy validate/test`), `PostToolUse` hook check, `nimbus` MCP check, and a 1-task Qwen agent dry-run.
- [ ] **Phase 6 — Backup & Sync Verification** (§6): Verify Google Drive DR archive script and confirm `master` is never pushed to `github` (`public-template` only).

---

## 1. Source-of-Truth Legend

Every asset in this checklist belongs to exactly one primary source:

| Source Tag | Where It Comes From | Examples |
|---|---|---|
| `[GITHUB]` | Public repo `https://github.com/janmordacik/salesforce-template-llm.git` (`main` ← local `public-template`) | `worker/` (`WORKBENCH.md`, `skills/`), `docs/setup/` (`INSTALL.md`, `FRONTIER-INIT.md`, `IDE-START.md`), `scripts/`, generic `knowledge/`, `examples/hello-world/`, `package.json`, `eslint.config.js`, `.gitleaks.toml` |
| `[GDRIVE]` | Private Google Drive DR folder (encrypted or access-controlled) | Private `master` git bundle (`qwen-repo-all-refs.bundle`), sanitized user config backups (`~/.qwen/settings.json`, `~/.jetbrains/acp.json`, `models-preset.ini`), optional offline GGUF mirror |
| `[INTERNET]` | Public installers / registries / model hubs | `winget` packages, `npm` packages, `sf plugins`, Renmy installer, `llama.cpp` Windows CUDA build, HuggingFace GGUF models |
| `[GENERATED]` | Recreated locally on demand (never backed up) | `node_modules/`, `.nimbus/` local DB, `__pycache__/`, `docs/symbol-index.md` (`generate-symbol-index.py`), `.qwen/team-memory/` caches |

---

## 2. Toolchain Inventory & Installation

All versions below were verified on Windows (`2026-12-02`). Any compatible patch/minor version works unless pinned for a known bug (noted in Rationale).

| Tool | Verified Baseline | Source | Typical Path / Install | Why Required (Rationale) | Reference |
|---|---|---|---|---|---|
| **Git for Windows** | `2.54.0.windows.1` | `[INTERNET]` | `winget install --id Git.Git -e` | Version control, typed local commits, `git bundle` DR backups, `git worktree` parallel admin runs, `git mv` task transitions | [WORKBENCH.md](../../worker/WORKBENCH.md) |
| **Node.js & npm** | Node `v24.15.0` / npm `11.12.1` | `[INTERNET]` | `winget install --id OpenJS.NodeJS -e` | Runs ESLint, `@salesforce/sfdx-lwc-jest`, Qwen Code CLI (`@qwen-code/qwen-code`), and `~/.qwen/hooks/inbox-hook.mjs` | [package.json](../../package.json) |
| **Python 3** | `3.14.4` (`3.11+` OK) | `[INTERNET]` | `winget install --id Python.Python.3.14 -e` | Standard cross-platform language (stdlib only) for all workbench automation in `scripts/` (`validate-workbench.py`, `post-edit-check.py`, `generate-symbol-index.py`, `task-stats.py`, `check-dream-freshness.py`, `backup-dr.py`, `check-toolchain.py`) | [scripts/validate-workbench.py](../../scripts/validate-workbench.py) |
| **OpenJDK (Java)** | `21.0.2` (`JAVA_HOME` + `PATH`) | `[INTERNET]` | `winget install --id EclipseAdoptium.Temurin.21.JDK -e` | JVM runtime required by Salesforce Code Analyzer (`pmd:Apex:Recommended` & `sfge` security graph engine) | [FRONTIER-INIT.md](FRONTIER-INIT.md) |
| **Salesforce CLI (`sf`)** | `@salesforce/cli 2.158.7` | `[INTERNET]` | `winget install --id Salesforce.SalesforceCLI -e` (or `npm i -g @salesforce/cli`) | Hosts `@salesforce/plugin-code-analyzer` and standard SFDX project tooling | [FRONTIER-INIT.md](FRONTIER-INIT.md) |
| **SF Code Analyzer plugin** | `code-analyzer 5.16.0` | `[INTERNET]` | `sf plugins install code-analyzer` | Deterministic Apex PMD static analysis (`npm run analyze:apex`) and SFGE data-flow security (`npm run security:apex`) | [package.json](../../package.json) |
| **Renmy (`renmy.exe`)** | `1.67.4` | `[INTERNET]` | Installer → `%LOCALAPPDATA%\Programs\Renmy\renmy.exe` (**not** on global `PATH` by default) | Offline local Apex compiler & test runner (`renmy validate`, `renmy test`), `PostToolUse` syntax check, read-only `nimbus` MCP server (`renmy mcp --read-only`), optional Apex LSP (`renmy lsp --stdio`) | [scripts/verify-local-ci.js](../../scripts/verify-local-ci.js), [IDE-START.md](IDE-START.md) |
| **Gitleaks** | `8.30.1` | `[INTERNET]` | `winget install --id Gitleaks.Gitleaks -e` | Secret & hardcoded-path leak scanner (`npm run security:secrets`, `security:staged`, and `scripts/backup-dr.py`) using `.gitleaks.toml` | [.gitleaks.toml](../../.gitleaks.toml) |
| **Qwen Code CLI (`qwen`)** | `0.28.7` | `[INTERNET]` | `npm install -g @qwen-code/qwen-code@0.28.7` | Local coding agent runtime invoked by JetBrains Air ACP or CLI; version pinned because timeout/memory settings in `IDE-START.md` were audited against `0.28.7` | [IDE-START.md](IDE-START.md) |
| **`llama.cpp` (`llama-server`)** | `1.1.0-dev` (build `12837`, commit `3cadf644b`) | `[INTERNET]` / `[GDRIVE]` | GitHub Releases (`ggml-org/llama.cpp`) → `D:\ai\llama-cpp\bin\` (Windows ROCm `gfx120X` on AMD RDNA4; use CUDA on NVIDIA or Vulkan fallback) | Local OpenAI-compatible router (`127.0.0.1:8080/v1`) serving full-VRAM GGUF models (`qwen4-35b-a3b`, `qwen3.6-35b`, `qwen3.8-27b`), `0 VRAM` pure-RAM profiles, and vision `mmproj` | [IDE-START.md](IDE-START.md#qwen-code-model-configuration) |
| **PolyStrata (`strata` HIP / CUDA)** | `0.2.20` (`strata 0.1.66` HIP `gfx1201`) | `[INTERNET]` / `[GDRIVE]` | `git clone https://github.com/simplexai-labs/PolyStrata` → `D:\ai\polystrata\` (`START-HERE.bat --backend hip --port 8081`) | Targeted VRAM-spillover MoE accelerator (`127.0.0.1:8081/v1`) for `Qwen3.8-Flash-Next` 177B official + uncensored (`2.7×–5.1×` faster prefill & decode vs `llama.cpp`, `switch_on_request: true`). **Never run while `:8080` has a model loaded** (`>= 95 GiB` free RAM required) | `polystrata-and-small-agent-models-analysis.md` |
| **GGUF Weights + Vision `mmproj`** | `Qwen3.8-Flash-Next` (`UD-IQ4_XS` 3-shard + optional uncensored `i1-IQ4_XS` + `mmproj-BF16`), `Qwen4-35B-A3B` (`UD-Q4_K_XL` 2-shard + optional `Heretic-v2-LoRA`), `Qwen3.6-35B-A3B` (`UD-Q5_K_XL` + `mmproj-BF16`), `Qwen3.8-27B` (`Q4_K_M` + `mmproj-BF16`) | `[INTERNET]` (HuggingFace) | Store under `D:\ai\llama-cpp\models\<alias>\` referenced by `models-preset.ini` (and shared in-place by PolyStrata `--native` without duplicating weights) | Local inference weights for offline coding, review, and multimodal (`read_file` PNG/JPG) tasks | [IDE-START.md](IDE-START.md#qwen-code-model-configuration) |
| **JetBrains Air** | Latest stable | `[INTERNET]` | https://www.jetbrains.com/air/ | Preferred interactive ACP host for Qwen Code (`~/.jetbrains/acp.json`); reads model picker entries from `~/.qwen/settings.json` | [IDE-START.md](IDE-START.md) |

### 2.1 Step-by-Step Windows Installation Commands (PowerShell)

```powershell
# 1. Core runtimes & CLI tools (open a NEW terminal after winget installs so PATH refreshes)
winget install --id Git.Git -e
winget install --id OpenJS.NodeJS -e
winget install --id Python.Python.3.14 -e
winget install --id EclipseAdoptium.Temurin.21.JDK -e
winget install --id Salesforce.SalesforceCLI -e
winget install --id Gitleaks.Gitleaks -e

# 2. Verify JAVA_HOME (required by Salesforce Code Analyzer PMD/SFGE)
#    Set User env var JAVA_HOME to your JDK 21 root (e.g. C:\Java\jdk-21.0.2) and ensure %JAVA_HOME%\bin is on PATH.

# 3. Install Salesforce Code Analyzer plugin & Qwen Code CLI
sf plugins install code-analyzer
npm install -g @qwen-code/qwen-code@0.28.7

# 4. Install Renmy (offline Apex runtime + nimbus MCP)
#    Download the Windows installer from Renmy's official distribution; default install path:
#    %LOCALAPPDATA%\Programs\Renmy\renmy.exe
#    Note: Renmy does NOT need to be on global PATH — `verify-local-ci.js`, `post-edit-check.py`,
#    `.lsp.json`, and `~/.qwen/settings.json` resolve `%LOCALAPPDATA%\Programs\Renmy\renmy.exe` explicitly.

# 5. Install llama.cpp router & GGUF models
#    Extract the GPU-matching `llama.cpp` Windows release (ROCm `gfx120X` for AMD RDNA4, CUDA for NVIDIA,
#    or Vulkan) into `D:\ai\llama-cpp\bin\` and place GGUF + `mmproj-BF16.gguf` files under `D:\ai\llama-cpp\models\`.

# 6. Install JetBrains Air (interactive ACP host)
#    https://www.jetbrains.com/air/
```

### 2.1.1 Model & Accelerator Setup — PolyStrata HIP (`:8081`), Qwen4-35B-A3B & Qwen3.6-35B-A3B

#### A. PolyStrata HIP (`:8081` — `Qwen3.8-Flash-Next` 177B Official + Uncensored)
Use PolyStrata strictly for **VRAM-spillover MoE** (`177B` on desktop `R9700 32 GB + 128 GB RAM`, or `Qwen4`/`Qwen3.6` spillover via `strata-poly` CUDA on an `RTX 4050 6 GB` laptop). Keep full-VRAM models, dense models (`Ornith-1.5-9B`, `Qwen3.8-27B`), and `0 VRAM` nighttime RAM profiles on `llama.cpp` (`:8080`).

```powershell
# 1. Clone PolyStrata into D:\ai\polystrata
git clone https://github.com/simplexai-labs/PolyStrata.git D:\ai\polystrata

# 2. Prepare Official Qwen3.8-Flash-Next (reuses existing GGUF shards in-place — zero 94 GB duplication!)
#    Fetches prebuilt Windows HIP engine + MTP q2_0 draft layer (~5 GB) and writes strata-unsloth-ud-iq4_xs.json
cd D:\ai\polystrata
.\START-HERE.bat --yes --family unsloth --model UD-IQ4_XS `
  --gguf-dir "D:\ai\llama-cpp\models\qwen3.8-flash-next" `
  --data-dir "D:\ai\polystrata\PolyStrata-data" `
  --backend hip --host 127.0.0.1 --port 8081 --vision no --mtp on --no-start

# 3. Tune long-context prefill (4.35x-5.12x vs llama.cpp) + enable automatic model switching on :8081
#    In D:\ai\polystrata\terminal\strata-unsloth-ud-iq4_xs.json set:
#      - "--prefill", "auto:32768"
#      - "aliases": ["qwen3.8-177b-polystrata"]
#      - "switch_on_request": true

# 4. (Optional) Pack second config for Qwen3.8-Flash-Next-Uncensored (mradermacher i1-IQ4_XS)
#    iq_pack.py --compat-bf16 converts quantized dense/HC/PLE tensors to BF16 (~1.38 GiB pack) while
#    reading all 65 GB routed experts directly from the existing GGUF in place:
D:\ai\polystrata\terminal\.venv\Scripts\python.exe -X utf8 D:\ai\polystrata\terminal\tools\iq_pack.py `
  --gguf "C:\ai\models\qwen3.8-flash-next-uncensored\Qwen3.8-Flash-Next-Uncensored.i1-IQ4_XS.gguf" `
  --out "D:\ai\polystrata\PolyStrata-data\packs\uncensored-i1-iq4_xs" --compat-bf16
#    Copy strata-unsloth-ud-iq4_xs.json -> strata-uncensored-i1-iq4_xs.json pointing --pack/--tokenizer to
#    packs\uncensored-i1-iq4_xs, --native to the uncensored GGUF, "model_name": "qwen3.8-flash-next-uncensored-i1-iq4_xs",
#    "aliases": ["qwen3.8-177b-x-polystrata"], and "switch_on_request": true.
#    With switch_on_request=true, ONE :8081 server hot-swaps between official and uncensored on request.

# 5. RAM & VRAM SAFETY RULES before launching PolyStrata (:8081):
#    - ALWAYS unload :8080 first (0 loaded models on llama-server) and confirm >= 95 GiB free RAM!
#    - Check for Windows GPU VRAM leaks (dwm.exe > 1.5 GB, browser HW acceleration) so PolyStrata
#      does not spill into PCIe Shared Memory — try Win+Ctrl+Shift+B and verify; if dwm.exe stays high,
#      restart dwm.exe (`taskkill /f /im dwm.exe` while idle) or sign out (see IDE-START.md).
#    Launch via D:\ai\polystrata\start-qwen38-flash.ps1 (official) or start-qwen38-flash-uncensored.ps1.
```

#### B. `Qwen4-35B-A3B` (`llama.cpp :8080`, 100% VRAM on 32 GB GPU)
```powershell
# 1. Download Unsloth Dynamic UD-Q4_K_XL (2 shards) into D:\ai\llama-cpp\models\qwen4-35b-a3b\
#    HuggingFace: unsloth/Qwen4-35B-A3B-GGUF -> Qwen4-35B-A3B-UD-Q4_K_XL-00001-of-00002.gguf (+ 00002)
#    Optional uncensored LoRA: Qwen4-35B-A3B-Uncensored-Heretic-v2-LoRA.gguf
# 2. Add [qwen4-35b-a3b] to D:\ai\llama-cpp\models-preset.ini:
#    n-gpu-layers = 99, flash-attn = on, ctx-size = 180224, cache-type-k/v = f16 (ROCm sparse FA workaround),
#    load-mode = mmap, lazy-mode = on, override-tensor = per_layer_token_embd=CPU,
#    spec-type = draft-mtp, spec-draft-n-max = 2, spec-draft-n-ubatch = 128, ubatch-size = 1024,
#    temp = 1.0, top-p = 0.95, top-k = 20, min-p = 0.0, presence-penalty = 0.0
# 3. Register in ~/.qwen/settings.json with openai-effort tiers ["low", "high", "xhigh"] (see IDE-START.md).
#    Do NOT pin enable_thinking: true — let reasoning_effort control Qwen4's template.
```

#### C. `Qwen3.6-35B-A3B` (`llama.cpp :8080`, 100% VRAM on 32 GB GPU + Vision)
```powershell
# 1. Download Unsloth Dynamic UD-Q5_K_XL + mmproj-BF16.gguf into D:\ai\llama-cpp\models\qwen3.6-35b-a3b-official\
#    HuggingFace: unsloth/Qwen3.6-35B-A3B-GGUF -> Qwen3.6-35B-A3B-UD-Q5_K_XL.gguf + mmproj-BF16.gguf
# 2. Add [qwen3.6-35b] to D:\ai\llama-cpp\models-preset.ini using Alibaba's official precise coding preset:
#    spec-type = ngram-mod, temp = 0.6, top-p = 0.95, top-k = 20, min-p = 0.0, presence-penalty = 0.0
# 3. Register in ~/.qwen/settings.json with reasoning profile "qwen-chat-template",
#    extra_body.chat_template_kwargs = { "enable_thinking": true, "preserve_thinking": true },
#    and modalities.image = true (see IDE-START.md).
```

### 2.2 Preflight Verification (Run After Install)

Run the zero-dependency Python preflight checker ([`scripts/check-toolchain.py`](../../scripts/check-toolchain.py)) — it verifies every required binary, `sf code-analyzer`, `renmy.exe`, `JAVA_HOME`, and optionally `llama-server`:

```bash
python scripts/check-toolchain.py
# Strict mode (also fails if llama-server binary is missing):
python scripts/check-toolchain.py --strict-llm --llama-dir "D:/ai/llama-cpp"
```

- [ ] `python scripts/check-toolchain.py` exits `0` with `[OK]` for `git`, `node`, `npm`, `python`, `java`, `sf`, `sf code-analyzer`, `renmy`, `gitleaks`, and `qwen`.
- [ ] `python scripts/check-toolchain.py --strict-llm` also reports `[OK]` for `llama-server`.

---

## 3. Directory Layout & Source-of-Truth Map

Every directory inside the repository and on the host workstation has a defined owner, restoration source, and tracking policy. Customer-specific directories (`inputs/`, customer `src/`, customer `knowledge/<customer>/`) are explicitly excluded from the public template and fresh-PC verification scope.

### 3.1 Workspace Directories (`<repo-root>`)

| Path | Source | Git Tracked? | Short Rationale | Reference |
|---|---|---|---|---|
| `worker/` (`WORKBENCH.md`, `skills/process/`, `skills/roles/`) | `[GITHUB]` | Yes | Agent rules and role definitions (`manager`, `developer`, `reviewer`, `senior-reviewer`, `architect`, `designer`, `tester`, `admin`) plus process skills | [worker/skills/README.md](../../worker/skills/README.md) |
| `scripts/` | `[GITHUB]` | Yes | Cross-platform Python 3 (stdlib) + Node automation: deterministic lifecycle CLI (`task-cli.py`), hooks (`task-guard-hook.py`, `tool-ledger-hook.py`, `post-edit-check.py`), **Project Dispatcher** (`agent_loop.py`, `acp-dispatcher.py`, `install-air-dispatcher.py`), bounded output spill/inspector (`run-tool-out.js`, `out-view.py`), doc/contract validators, DR backup, toolchain preflight | [INSTALL.md §6](#6-backup-restore--github--google-drive-sync-runbook) |
| `knowledge/` (`patterns/`, `antipatterns/`, `templates/`) | `[GITHUB]` | Yes (read-only for local worker) | Generic curated Salesforce/LWC/Apex patterns, antipatterns, and starter templates. Private `knowledge/<customer>/` lives only on `master` / `[GDRIVE]` | [knowledge/README.md](../../knowledge/README.md) |
| `tasks/` (`README.md`, `ROOT.md`, `todo/`, `active/`, `done/`) | `[GITHUB]` (protocol + empty `ROOT.md`) / `[GDRIVE]` (private backlog) | Yes | File-based task state machine (`PARENT`, `READY`, `BLOCKED`, `IN_PROGRESS`, `PENDING_CHANGE`, `DONE`) with mandatory `- type:` headers | [tasks/README.md](../../tasks/README.md) |
| `tasks-frontier/` (`todo/`, `done/`) | `[GDRIVE]` | Yes on `master` (never `public-template`) | Frontier `admin` & `senior-reviewer` operational backlog (runtime reliability, DR, templates, governance) | [worker/skills/roles/admin/SKILL.md](../../worker/skills/roles/admin/SKILL.md) |
| `docs/` | `[GITHUB]` (`README.md`) / `[GDRIVE]` & `[GENERATED]` | Yes | Architecture/API docs, review handovers, and generated `docs/symbol-index.md` (`generate-symbol-index.py`) | [docs/README.md](../README.md) |
| `examples/hello-world/` | `[GITHUB]` | Yes | Domain-neutral Hello World Salesforce assignment & smoke-test fixture replacing confidential `inputs/` + customer `src/` | [INSTALL.md §5](#5-hello-world-sample-assignment--end-to-end-verification-kit) |
| `src/` | **Out of scope** (`[GDRIVE]` private `master` only) | Yes on `master` (empty/Hello World on `public-template`) | Active SFDX package directory (`sfdx-project.json`). On a fresh public bootstrap, populate via `examples/hello-world/` instead of customer code | [sfdx-project.json](../../sfdx-project.json) |
| `inputs/` | **Out of scope** (confidential) | Private only (never `public-template`) | Confidential customer specifications/XLSX; read-only for `senior-reviewer` and never part of DR public template | [WORKBENCH.md](../../worker/WORKBENCH.md) |
| `stubs/` | `[GDRIVE]` (project-specific) | Yes on `master` | Minimal Apex stubs required for offline `renmy validate`/`test` when external org packages are absent | [WORKBENCH.md](../../worker/WORKBENCH.md) |
| `test/` | `[GITHUB]` | Yes | Shared Jest test harness helpers (`test/jest/labels.setup.js`) and Python harness test suites (`test_task_cli.py`, `test_tool_ledger.py`, `test_tool_output.py`, `test_agent_dispatcher.py`) | [jest.config.js](../../jest.config.js) |
| `lib/` | `[GITHUB]` / `[GDRIVE]` | Yes | Optional static reference/library docs (ignored by Jest via `modulePathIgnorePatterns`) | [lib/README.md](../../lib/README.md) |
| `manifest/` | `[GENERATED]` / optional | Partial (`nimbus-missing.xml` ignored) | SFDX package manifests and Renmy missing-metadata reports | [.gitignore](../../.gitignore) |
| `.qwen/` | `[GDRIVE]` (`settings.json`) + `[GENERATED]` (`team-memory/`) | No (`.gitignore`) | Project-level Qwen Code permissions, `PreToolUse` / `PostToolUse` / `Stop` hooks, context compaction threshold (`0.85`), and skill directories | [IDE-START.md](IDE-START.md) |
| `.qwen-home/` | `[GDRIVE]` (optional) | No (`.gitignore`) | Optional isolated alternate Qwen home profile (unused by default JetBrains Air ACP launcher) | [IDE-START.md](IDE-START.md#prepared-configuration) |
| `.supervisor/` | `[GDRIVE]` / `[GENERATED]` | No (`.gitignore`, denied to local Qwen) | Local DR backups (`backups/`), tool-evidence ledger (`ledger/`, incl. `agent-events.jsonl`), mid-task steering inbox (`INBOX.md`), Air dispatcher profile template (`air-dispatcher-profile.json`), and isolated parallel `admin` git worktrees (`worktrees/`) | [IDE-START.md](IDE-START.md#mid-task-steering--graceful-pause-user-inbox-hook) |
| `.tool-out/` | `[GENERATED]` | No (`.gitignore`, inspector-only for local Qwen) | Bounded tool-output spill logs (`verify-*.out`, `test-*.out`, `agent-<task>-*.out`, 50-file rotation) inspected exclusively via `npm run out` | [docs/workflow.md](../workflow.md) |
| `.nimbus/` | `[GENERATED]` | No (`.gitignore`, except optional `recordings/`, `org/`) | Local Renmy SQLite database and compilation caches; automatically recreated by `renmy validate` | [.gitignore](../../.gitignore) |
| `.githooks/` | Optional | Optional | Local git hooks directory if `core.hooksPath` is configured (`scripts/githooks/` is tracked) | [WORKBENCH.md](../../worker/WORKBENCH.md) |
| `node_modules/`, `tmp/`, `coverage/` | `[GENERATED]` | No (`.gitignore`) | Installed via `npm ci` or transient run outputs; never backed up | [package.json](../../package.json) |

### 3.2 Host / User-Profile Directories (Outside `<repo-root>`)

| Host Path (Windows / Cross-Platform) | Source | Short Rationale | Reference |
|---|---|---|---|
| `%USERPROFILE%\.qwen\` (`~/.qwen/`) | `[GDRIVE]` (`settings.json`, `hooks/inbox-hook.mjs`) + `[GENERATED]` (`trustedFolders.json`, `projects/<slug>/chats/*.jsonl`, `projects/<slug>/meta.json`, `sessions/`, `usage/`, `file-history/`, `memories/`) | User-level Qwen Code model aliases, `security.folderTrust` toggle, global read-only `nimbus` MCP, mid-task inbox hook, per-machine trusted folder state, session transcripts/telemetry (`chats/*.jsonl`), and per-project AutoMemory / `/dream` metadata. **Never** back up `oauth*`, `credentials*`, or `auth*` files. | [IDE-START.md](IDE-START.md), [scripts/check-dream-freshness.py](../../scripts/check-dream-freshness.py) |
| `%USERPROFILE%\.jetbrains\` (`~/.jetbrains/`) | `[GDRIVE]` (`acp.json`) | JetBrains Air ACP launcher registering both `Qwen Code (llama-server)` (with `QWEN_STREAM_MAX_LIFETIME_MS=2700000` and `QWEN_STREAM_IDLE_TIMEOUT_MS=1200000`) and **`Project Dispatcher`** (`scripts/acp-dispatcher.py`, registered via `npm run agent:install-air`) | [IDE-START.md](IDE-START.md#project-dispatcher-acp--1-clean-worker-per-task) |
| `%LOCALAPPDATA%\Programs\Renmy\` | `[INTERNET]` | Default per-user Windows install directory containing `renmy.exe` (invoked via absolute path by scripts, `.lsp.json`, and `nimbus` MCP) | [INSTALL.md §2](#2-toolchain-inventory--installation) |
| `D:\ai\llama-cpp\` (or `<MODELS_DIR>`) | `[INTERNET]` (`bin/llama-server.exe`, `models/<alias>/*.gguf` + `mmproj-BF16.gguf`) + `[GDRIVE]` (`models-preset.ini`, router launch scripts) + `[GENERATED]` (`tuning/logs/router_*.log`) | Local OpenAI-compatible `llama-server` router (`127.0.0.1:8080/v1`), preset sampling config, quantized GGUF + vision projector weights, and live `llama-server` timing/KV-cache logs (`tuning/logs/router_*.log`) | [IDE-START.md](IDE-START.md#qwen-code-model-configuration) |

### 3.3 Mandatory Directory & Security Hygiene Invariants

Enforced deterministically by [`scripts/validate-workbench.py`](../../scripts/validate-workbench.py) (`npm run validate:docs`) and `.qwen/settings.json`:
- [ ] `.gitignore` **must** contain exact lines: `/.qwen-home/`, `/.qwen/`, `/.supervisor/`, `/.sfdx/`, `/.sf/`, `.env` (plus `/.tool-out/`).
- [ ] **Zero outside-workspace symlinks:** No symlink inside `<repo-root>` may resolve outside `<repo-root>` (`OUTSIDE_SYMLINK` check).
- [ ] **Local-worker isolation:** `.qwen/settings.json` denies the local agent `Read`/`Edit` on `./.supervisor/**`, `./.tool-out/**`, `./.qwen/settings*.json`, `./.qwen-home/settings*.json`, `oauth*`, `credentials*`, `auth*`, and denies `Edit` on `./scripts/**`, `./worker/**`, `./knowledge/**`, `./inputs/**`, `./package*.json`, `./.gitignore`, `./.gitleaks.toml`, `./.lsp.json`.
- [ ] **Parallel `admin` worktree rule:** When running frontier `admin` work concurrently with a local Qwen session, create a sparse `git worktree` under `.supervisor/worktrees/<branch>` excluding `src/` (0 `*.cls` / `*.test.js` files) so `.gitignore`, `.gitleaks.toml`, `jest.config.js`, and Qwen's `permissions.deny` keep both agents 100% isolated.

---

## 4. Configuration Inventory, Rationale & Reference Templates

Replace `<USERPROFILE>`, `<REPO_ROOT>`, and `<MODELS_DIR>` with local paths when applying templates on a fresh machine. All templates below are **secret-free** (`OPENAI_API_KEY: "llama-local"` is a dummy value required by the OpenAI client SDK for local `127.0.0.1:8080`).

### 4.1 Project Qwen Settings (`<REPO_ROOT>/.qwen/settings.json`)

**Why each key exists:**
- `context.autoCompactThreshold: 0.85` — keeps Qwen Code's default compaction ceiling (~98k effective on a 131k window); once `AutoDream` background contention is disabled, lowering to `0.60` causes excessive re-prefill thrash (`6×` compactions in `3.55h`) ([IDE-START.md](IDE-START.md)).
- `context.clearContextOnIdle.toolResultsTotalCharsThreshold: 200000` — trims oversized tool outputs earlier to prevent context rot.
- `memory.enableManagedAutoMemory: true` + `enableManagedAutoDream: false` — keeps fast end-of-turn memory extraction while preventing background `/dream` runs from colliding with active inference on a single GPU; leave `agentMaxTurns` and `agentTimeoutMinutes` **unset** so Qwen preserves per-agent defaults (`extractor` 5 turns / 2 min, manual `/dream` 8 turns / 5 min) ([WORKBENCH.md](../../worker/WORKBENCH.md), [scripts/check-dream-freshness.py](../../scripts/check-dream-freshness.py)).
- `permissions.deny` — isolates `.supervisor/**`, `.tool-out/**`, settings/credentials, `harness.json`, `tools/**`, `scripts/**`, `worker/**`, `knowledge/**`, `inputs/**`, and config files from accidental local-agent modification.
- `hooks.PreToolUse` (`python scripts/task-guard-hook.py`) — enforces task-branch isolation, guarded CLI transitions, `.tool-out/` inspector-only access, 3-failure verify auto-planning, `HARNESS_SINGLE_TASK=1` when launched by Project Dispatcher, and dynamic deliverable/protected boundaries from [harness.json](../../harness.json) (workers can execute `python scripts/verify.py` & `python tools/*.py` but cannot edit them).
- `hooks.PostToolUse` (`python scripts/post-edit-check.py` + `scripts/tool-ledger-hook.py`) — executes matching `postEditChecks` declared in [harness.json](../../harness.json) immediately after `edit|write_file` (≤ 20 lines output, exit `0` + `additionalContext`; e.g., `renmy validate`/`eslint` in Salesforce repos, or `tools/check_*.py` in any other software/engineering domain) and records tamper-proof tool-evidence receipts.
- **Zero-Node / arbitrary project adaptation (`harness.json`):** To run the entire workbench + Project Dispatcher on any non-Salesforce or non-software repo (no `package.json` required), define `project`, `paths.deliverableDirs`, `verify.steps`, and `postEditChecks` in `harness.json` and place locked domain verifier scripts in `tools/`. Both `scripts/verify.py` and `scripts/task-cli.py submit` + `scripts/githooks/pre-commit` execute `harness.json` natively via Python.

```json
{
  "$version": 4,
  "context": {
    "fileName": "QWEN.md",
    "autoCompactThreshold": 0.85,
    "clearContextOnIdle": { "toolResultsTotalCharsThreshold": 200000 }
  },
  "skills": {
    "directories": [
      "<REPO_ROOT>\\worker\\skills\\process",
      "<REPO_ROOT>\\worker\\skills\\roles"
    ]
  },
  "memory": {
    "enableTeamMemorySync": false,
    "enableManagedAutoDream": false,
    "enableTeamMemory": true,
    "enableManagedAutoMemory": true,
    "autoSkillConfirm": true
  },
  "permissions": {
    "deny": [
      "Read(./.supervisor/**)", "Edit(./.supervisor/**)",
      "Read(./.tool-out/**)", "Edit(./.tool-out/**)", "Edit(./inputs/**)",
      "Edit(./worker/**)", "Edit(./knowledge/**)", "Edit(./scripts/**)",
      "Edit(./eslint.config.js)", "Edit(./package.json)", "Edit(./package-lock.json)",
      "Edit(./.gitignore)", "Edit(./.gitleaks.toml)", "Edit(./.githooks/**)", "Edit(./.lsp.json)",
      "Read(./.qwen/settings*.json)", "Edit(./.qwen/settings*.json)",
      "Read(./.qwen-home/settings*.json)", "Edit(./.qwen-home/settings*.json)",
      "Read(./.qwen-home/oauth*)", "Edit(./.qwen-home/oauth*)",
      "Read(./.qwen-home/credentials*)", "Edit(./.qwen-home/credentials*)",
      "Read(./.qwen-home/auth*)", "Edit(./.qwen-home/auth*)"
    ],
    "ask": [],
    "allow": [
      "Read(./**)", "Edit(./src/**)", "Edit(./docs/**)",
      "Edit(./.qwen/subtask-plan.json)", "Edit(./.qwen/team-memory/**)", "Edit(./.qwen-home/memory/**)",
      "web_search", "web_fetch"
    ]
  },
  "hooks": {
    "PreToolUse": [
      {
        "matcher": "edit|write_file|replace|run_shell_command|read_file|grep_search|glob|list_directory|mcp__.*",
        "hooks": [{ "type": "command", "command": "python scripts/task-guard-hook.py" }]
      }
    ],
    "PostToolUse": [
      {
        "matcher": "edit|write_file",
        "hooks": [{ "type": "command", "command": "python scripts/post-edit-check.py" }]
      },
      {
        "matcher": "run_shell_command|edit|write_file|replace|tool_call|tool_search|web_fetch|web_search|mcp__.*",
        "hooks": [{ "type": "command", "command": "python scripts/tool-ledger-hook.py --event post" }]
      }
    ],
    "PostToolUseFailure": [
      {
        "matcher": "run_shell_command|edit|write_file|replace|tool_call|tool_search|web_fetch|web_search|mcp__.*",
        "hooks": [{ "type": "command", "command": "python scripts/tool-ledger-hook.py --event failure" }]
      }
    ],
    "Stop": [
      {
        "hooks": [{ "type": "command", "command": "python scripts/tool-ledger-hook.py --event stop" }]
      }
    ]
  }
}
```

> **Prerequisite for project hooks (Qwen Code `0.28.7`+):** Project hooks in `.qwen/settings.json` are **skipped** unless folder trust is enabled in `~/.qwen/settings.json` (`security.folderTrust.enabled: true`) and the repository folder is trusted in `~/.qwen/trustedFolders.json` (prompted automatically on first interactive launch, or pre-populated as `{"<REPO_ROOT>": "TRUST_FOLDER"}`).

### 4.2 User Qwen Settings (`~/.qwen/settings.json`)

**Why each key exists:**
- `security.folderTrust.enabled: true` — enables per-machine workspace trust (`~/.qwen/trustedFolders.json`) while keeping `~/.qwen/settings.json` 100% free of project paths. Once a repo is trusted, Qwen Code automatically loads project hooks from `.qwen/settings.json` (including `scripts/post-edit-check.py`) even in headless/YOLO runs and unlocks trusted-workspace features (team memory, `/goal`, auto-skill).
- `modelProviders.openai[]` — registers custom local aliases (`qwen3.8-flash-next-llama`, `qwen3.6-35b-official-llama`, `qwen3.8-27b-llama`) with explicit `contextWindowSize: 131072` (prevents silent fallback to 200k default & overflow crash), `modalities.image: true` (enables PNG/JPG `read_file` when server loads `mmproj`), `timeout: 2700000` (45 min), and `streamIdleTimeoutMs: 1200000` (20 min) for 13–15 tok/s local generations ([FRONTIER-INIT.md](FRONTIER-INIT.md), [IDE-START.md](IDE-START.md)).
- `mcpServers.nimbus` — registered globally at user level (inherits active workspace `cwd`, avoids per-project trust prompts), `--read-only`, and strictly trimmed via `includeTools` (5 tools) to avoid MCP schema context tax ([WORKBENCH.md](../../worker/WORKBENCH.md)).
- `memory.enableManagedAutoDream: false` — enforces manual `/dream` across all workspaces on the 1-GPU host.
- `hooks.PostToolUse` / `PostToolUseFailure` — wires `~/.qwen/hooks/inbox-hook.mjs` for mid-task steering (`PAUSE` / `STOP`) via `.supervisor/INBOX.md` (no-op in repos without `.supervisor/INBOX.md`).

```json
{
  "security": { "folderTrust": { "enabled": true } },
  "memory": { "enableManagedAutoDream": false },
  "mcpServers": {
    "nimbus": {
      "command": "<USERPROFILE>\\AppData\\Local\\Programs\\Renmy\\renmy.exe",
      "args": ["mcp", "--read-only"],
      "trust": true,
      "includeTools": [
        "describe_schema",
        "query_graph",
        "run_apex_tests",
        "get_test_failure",
        "execute_anonymous"
      ]
    }
  },
  "hooks": {
    "PostToolUse": [
      { "hooks": [{ "type": "command", "name": "supervisor-inbox", "command": "node <USERPROFILE>/.qwen/hooks/inbox-hook.mjs", "timeout": 5 }] }
    ],
    "PostToolUseFailure": [
      { "hooks": [{ "type": "command", "name": "supervisor-inbox", "command": "node <USERPROFILE>/.qwen/hooks/inbox-hook.mjs", "timeout": 5 }] }
    ]
  },
  "modelProviders": {
    "openai": [
      {
        "id": "qwen3.8-flash-next-llama",
        "name": "Qwen 3.8 Flash-Next (177B Hybrid)",
        "baseUrl": "http://127.0.0.1:8080/v1",
        "envKey": "OPENAI_API_KEY",
        "capabilities": { "reasoning": { "profile": "openai-effort", "efforts": ["low", "medium", "xhigh"], "defaultEffort": "medium" } },
        "generationConfig": {
          "contextWindowSize": 131072,
          "modalities": { "image": true },
          "samplingParams": { "temperature": 0.2, "max_tokens": 24576 },
          "timeout": 2700000,
          "streamIdleTimeoutMs": 1200000
        }
      },
      {
        "id": "qwen3.6-35b-official-llama",
        "name": "Qwen 3.6 35B-A3B Official UD-Q5_K_XL",
        "baseUrl": "http://127.0.0.1:8080/v1",
        "envKey": "OPENAI_API_KEY",
        "capabilities": { "reasoning": { "profile": "qwen-chat-template" } },
        "generationConfig": {
          "contextWindowSize": 131072,
          "modalities": { "image": true },
          "extra_body": { "chat_template_kwargs": { "enable_thinking": true, "preserve_thinking": true } },
          "samplingParams": { "temperature": 0.6, "top_p": 0.95, "max_tokens": 24576 },
          "timeout": 2700000,
          "streamIdleTimeoutMs": 1200000
        }
      }
    ]
  }
}
```

### 4.3 User Inbox Hook (`~/.qwen/hooks/inbox-hook.mjs` + `.supervisor/INBOX.md`)

- **Source:** Restore `inbox-hook.mjs` from `[GDRIVE]` `<GDRIVE_DR_DIR>/current/configs/inbox-hook.mjs` to `~/.qwen/hooks/inbox-hook.mjs`.
- **Rationale:** JetBrains Air ACP queues normal chat messages until a turn ends; `inbox-hook.mjs` polls `.supervisor/INBOX.md` (~20 ms, 0 extra tokens when empty) after every tool call to support mid-task steering, graceful `PAUSE`, and immediate `STOP` ([IDE-START.md](IDE-START.md#mid-task-steering--graceful-pause-user-inbox-hook)).

### 4.4 JetBrains Air ACP Launcher (`~/.jetbrains/acp.json`)

**Why `QWEN_STREAM_MAX_LIFETIME_MS` & `QWEN_STREAM_IDLE_TIMEOUT_MS` are mandatory:** In Qwen Code `0.28.7`, `DEFAULT_STREAM_MAX_LIFETIME_MS` defaults to `900000` ms (15 min) and `DEFAULT_STREAM_IDLE_TIMEOUT_MS` defaults to `240000` ms (4 min) independently of `settings.json`, aborting legitimate 11k–15k token local generations/compressions at 13–15 tok/s ([IDE-START.md](IDE-START.md)).

**Project Dispatcher registration (the ONLY external config needed for Air UI):**
- For **CLI execution** (`npm run agent:loop -- status` / `run`), **zero external configuration** is required — everything lives in `scripts/`.
- For **JetBrains Air UI**, register `"Project Dispatcher"` alongside `"Qwen Code (llama-server)"` in `~/.jetbrains/acp.json` using the safe one-command installer (creates a timestamped backup and merges cleanly):

```bash
npm run agent:install-air
# Preview without writing:
npm run agent:install-air -- --dry-run
```

Because [`scripts/acp-dispatcher.py`](../../scripts/acp-dispatcher.py) reads the active repository `cwd` from JetBrains Air's `session/new`, one global entry without `--repo-root` works across every repository that uses this workbench harness (pass `--pin-repo-root` only to lock it to a single clone).

```json
{
  "default_mcp_settings": {},
  "agent_servers": {
    "Qwen Code (llama-server)": {
      "command": "C:\\Program Files\\nodejs\\node.exe",
      "args": [
        "<USERPROFILE>\\AppData\\Roaming\\npm\\node_modules\\@qwen-code\\qwen-code\\cli-entry.js",
        "--acp", "--auth-type", "openai",
        "--model", "qwen3.8-flash-next-llama",
        "--openai-base-url", "http://127.0.0.1:8080/v1",
        "--approval-mode", "default"
      ],
      "env": {
        "OPENAI_API_KEY": "llama-local",
        "OPENAI_BASE_URL": "http://127.0.0.1:8080/v1",
        "OPENAI_MODEL": "qwen3.8-flash-next-llama",
        "QWEN_CODE_ENABLE_WORKFLOWS": "1",
        "QWEN_STREAM_MAX_LIFETIME_MS": "2700000",
        "QWEN_STREAM_IDLE_TIMEOUT_MS": "1200000"
      },
      "use_idea_mcp": true
    },
    "Project Dispatcher": {
      "command": "C:\\Python314\\python.exe",
      "args": [
        "<REPO_ROOT>\\scripts\\acp-dispatcher.py"
      ],
      "env": {
        "PYTHONUTF8": "1",
        "OPENAI_API_KEY": "llama-local"
      }
    }
  }
}
```

### 4.5 Local Inference Server (`<MODELS_DIR>/models-preset.ini`)

- **Primary entry point:** `<MODELS_DIR>/start-llama-router.cmd` (on this host: `D:\ai\llama-cpp\start-llama-router.cmd`, wrapping `start-llama-router.ps1` with `--models-preset models-preset.ini --models-max 1 --models-autoload`). Always use this universal router launcher as the single entry point before starting agent sessions (supersedes older per-model `start-*.cmd` scripts).
- **Rationale:** `llama-server` router (`127.0.0.1:8080`, `--models-max 1`) automatically swaps models on a single 32 GB GPU with `ctx-size = 131072`, `parallel = 1`, `flash-attn = on`, `cache-type-k/v = q8_0`, `jinja = true`, and `reasoning-format = deepseek`.
- **Key per-model profiles (see `[GDRIVE]` `current/configs/models-preset.ini` for exact hardware flags; suffixes: `-ram` = 100% CPU+RAM / 0 VRAM, `-x` = uncensored):**
  - `[qwen3.8-177b]` — hybrid MoE (`cpu-moe = true`, `moe-cache-mib = 20000`, `override-tensor = per_layer_token_embd=CPU`) + `mmproj-BF16.gguf`.
  - `[qwen3.6-35b]` — 100% VRAM + `spec-type = ngram-mod`, official Alibaba coding preset (`temp = 0.6`, `top-p = 0.95`, `top-k = 20`, `min-p = 0.0`, `presence-penalty = 0.0`) + `mmproj-BF16.gguf`.
  - `[qwen3.6-35b-ram]` — 100% CPU+RAM (`device = none`, `n-gpu-layers = 0`, 0 VRAM, no `mmproj`) + `spec-type = ngram-mod`, same official Alibaba coding preset (`temp = 0.6`, `top-p = 0.95`, `top-k = 20`, `min-p = 0.0`, `presence-penalty = 0.0`) — keeps the GPU completely free (`scripts/agent_loop.py` sets `QWEN_STREAM_MAX_LIFETIME_MS=2700000` by default so long CPU/RAM turns do not abort at `qwen-code`'s 900 s stream cap).
  - `[qwen3.8-27b]` — 100% VRAM + `spec-type = ngram-mod` + `mmproj-BF16.gguf`.
- **Runtime logs:** `<MODELS_DIR>/tuning/logs/router_<YYYYMMDD_HHMMSS>.log` (on this host: `D:\ai\llama-cpp\tuning\logs\`) — live `slot print_timing`, prompt-processing / decode tok/s, context checkpoints, and KV-cache reuse diagnostics.

#### 4.5.1 PolyStrata HIP Dual-Model Server (`127.0.0.1:8081`)

- **Purpose:** Dedicated spillover engine (`strata-hip`, `gfx1201`) exclusively for **177B MoE** (`Qwen3.8-Flash-Next` official + uncensored). Full-VRAM models (`qwen4-35b-a3b`, `qwen3.6-35b`, `qwen3.8-27b`) and `0-VRAM` nighttime RAM profiles stay on `llama-server` (`:8080`).
- **Dual configs (both set `"switch_on_request": true`):**
  - `D:\ai\polystrata\terminal\strata-unsloth-ud-iq4_xs.json` → alias `qwen3.8-177b-polystrata` (launcher: `D:\ai\polystrata\start-qwen38-flash.ps1` / `terminal\run-unsloth-ud-iq4_xs.bat`).
  - `D:\ai\polystrata\terminal\strata-uncensored-i1-iq4_xs.json` → alias `qwen3.8-177b-x-polystrata` (launcher: `D:\ai\polystrata\start-qwen38-flash-uncensored.ps1` / `terminal\run-uncensored-i1-iq4_xs.bat`).
- **On-demand hot-swap:** Running either launcher starts one server on `http://127.0.0.1:8081/v1` that lists both models in `/v1/models` and automatically swaps weights on incoming `model` requests.
- **Strict RAM safety rule:** Never start PolyStrata (`:8081`) while any model is loaded on `llama-server` (`:8080`). Both `.ps1` launchers verify `:8080` is idle and free RAM ≥ 95 GiB before launching.

#### 4.5.2 Hermes Desktop (`%LOCALAPPDATA%\hermes\config.yaml`)

- **Provider entry:** `providers.polystrata` (`api: http://127.0.0.1:8081/v1`, `transport: chat_completions`, `discover_models: false`, `default_model: qwen3.8-177b-polystrata`) exposing both `qwen3.8-177b-polystrata` and `qwen3.8-177b-x-polystrata` (`context_length: 131072`).
- **Activation:** Restart Hermes Desktop after editing `config.yaml` and ensure `:8081` is running before sending prompts.

### 4.6 Repository Quality, Security & Toolchain Configs (`[GITHUB]`)

| File | Purpose / Key Rationale | Reference |
|---|---|---|
| [`package.json`](../../package.json) | Canonical npm scripts (`validate`, `verify`, `analyze:apex`, `security:*`, `task:*`, `out`, `agent:loop`, `agent:acp`, `agent:install-air`, `test:dispatcher`, `test:out`, `stats:*`, `memory:check-dream`, `backup:dr`, `check:toolchain`) and pinned ESLint + `@salesforce/sfdx-lwc-jest` devDependencies | [WORKBENCH.md](../../worker/WORKBENCH.md) |
| [`eslint.config.js`](../../eslint.config.js) | LWC ESLint rules with `complexity <= 10` and JSDoc param/property drift checks | [FRONTIER-INIT.md](FRONTIER-INIT.md) |
| [`jest.config.js`](../../jest.config.js) | `@salesforce/sfdx-lwc-jest` config ignoring `.qwen-home`, `.supervisor`, and `lib/` | [FRONTIER-INIT.md](FRONTIER-INIT.md) |
| [`sfdx-project.json`](../../sfdx-project.json) | Declares `src` as the SFDX package directory (`sourceApiVersion`) for `sf`, `renmy`, and Jest | [sfdx-project.json](../../sfdx-project.json) |
| [`.lsp.json`](../../.lsp.json) | Optional Apex LSP bridge (`renmy.exe lsp --stdio`, `.cls`/`.trigger`) — update `<USERPROFILE>` path after clone | [IDE-START.md](IDE-START.md) |
| [`.gitleaks.toml`](../../.gitleaks.toml) | Default secret rules + custom `salesforce-session-or-oauth-token` and `hardcoded-local-user-path` rules | [FRONTIER-INIT.md](FRONTIER-INIT.md) |
| [`.gitignore`](../../.gitignore) | Enforces exclusion of `/.qwen/`, `/.qwen-home/`, `/.supervisor/`, `/.tool-out/`, `/.sfdx/`, `/.sf/`, `.env`, `node_modules/`, `.nimbus/*` | [scripts/validate-workbench.py](../../scripts/validate-workbench.py) |

### 4.7 Git Remotes & Branch Isolation

- Remote `github` points to `https://github.com/janmordacik/salesforce-template-llm.git`.
- Only `public-template` may be pushed (`git push github public-template:main`). Private `master` is backed up strictly via verified bundles ([§6](#6-backup-restore--github--google-drive-sync-runbook)).

---

## 5. Hello World Sample Assignment & End-to-End Verification Kit

To verify a freshly reconstructed workstation **without** confidential `inputs/` or customer `src/`, use the self-contained, domain-neutral kit in [`examples/hello-world/`](../../examples/hello-world/README.md). Reference source files are stored as `.tmpl` fixtures under `examples/hello-world/fixtures/` so they never pollute an active customer project's `src/`, Jest, ESLint, PMD, or Renmy runs.

### 5.1 Bootstrap Hello World into a Clean Template Clone

Choose one of two modes via [`examples/hello-world/apply-hello-world.py`](../../examples/hello-world/apply-hello-world.py) (refuses to overwrite non-empty `src/` unless `--force` is passed):

```bash
# Mode A — Deterministic Toolchain Smoke Test (installs starter tasks + reference Apex/LWC/Jest fixtures):
python examples/hello-world/apply-hello-world.py --target . --mode full

# Mode B — Full Local-Agent Dry Run (installs only starter tasks/ so Qwen builds src/ from scratch):
python examples/hello-world/apply-hello-world.py --target . --mode tasks
```

### 5.2 Deterministic Toolchain Gate Checklist (Mode A)

Run every gate below on the Hello World fixture — all must exit `0`:

```bash
python scripts/check-toolchain.py
npm run validate:docs
npm run lint
npm test
npm run analyze:apex
npm run security:apex
npm run security:deps
npm run security:secrets
```

Plus local Apex compiler & test execution via Renmy:

```powershell
& "$env:LOCALAPPDATA\Programs\Renmy\renmy.exe" validate
& "$env:LOCALAPPDATA\Programs\Renmy\renmy.exe" test
```

- [ ] `npm run validate:docs` exits `0` (all Markdown links, skills, task headers/types, `.gitignore`, and symlink checks pass).
- [ ] `npm run lint` exits `0` on `helloGreeting` (ESLint LWC + complexity ≤ 10 + JSDoc rules).
- [ ] `npm test` passes all 3 Jest unit tests in `helloGreeting.test.js`.
- [ ] `npm run analyze:apex` (PMD `Apex:Recommended`, severity ≤ 3) exits `0` on `HelloGreetingService.cls` & `HelloGreetingServiceTest.cls`.
- [ ] `npm run security:apex` (`sfge`), `npm run security:deps`, and `npm run security:secrets` (`gitleaks`) exit `0`.
- [ ] `renmy validate` and `renmy test` exit `0` (2/2 Apex test methods passing).

### 5.3 Agent Feedback-Loop & Runtime Verification Checklist (Mode B)

- [ ] **Local inference health:** `llama-server` router responds on `http://127.0.0.1:8080/v1/models` with the configured aliases (`qwen3.8-177b`, `qwen3.6-35b`, `qwen3.8-27b`, `qwen4-35b-a3b`, plus `-ram` CPU-only variants).
- [ ] **MCP check:** `qwen mcp list` reports `nimbus` → `Connected` (5 read-only tools via `includeTools`).
- [ ] **`PostToolUse` hook check (live write-tool syntax check):** Confirm `~/.qwen/settings.json` has `security.folderTrust.enabled: true` and the workspace folder is trusted (`~/.qwen/trustedFolders.json`). Verify both direct execution (`python scripts/post-edit-check.py --file src/main/default/classes/HelloGreetingService.cls`) and **live automatic triggering** inside Qwen Code on `write_file`/`edit` (introduce a temporary syntax error in a `src/` `.cls`/`.js` file, confirm `[IDE-CHECK FAIL]` ≤ 20 lines is returned automatically and `source: "project"` `PostToolUse` appears in `chats/*.jsonl`, then fix/revert and confirm `[IDE-CHECK PASS]`).
- [ ] **Pre-commit verification gate check:** Run the full pre-commit verification sequence (`npm run verify` + `npm run security:secrets`, or individual gates `validate:docs`, `validate:sfdx`, `validate:contracts`, `lint`, `test`, `analyze:apex`, `renmy validate`/`test`) and confirm every gate exits `0` — plus, if `scripts/githooks/pre-commit` (`core.hooksPath`) is enabled, confirm it blocks a broken file or malformed task header before `git commit`.
- [ ] **Agent readiness interview (`Q1–Q21`):** Optionally run `docs/agent-interview/INTERVIEW-QUESTIONS.md` (checkout a temporary `interview/<slug>` branch first so `Level 8` `Q20` live post-edit hook probe & `Q21` pre-commit + `npm run out` audit can execute cleanly) and audit with `.supervisor/grade-interview.py`.
- [ ] **Memory hygiene check:** `npm run memory:check-dream` executes cleanly.
- [ ] **Project Dispatcher check (CLI + Air ACP):** Run `npm run test:dispatcher` (all tests pass) and `npm run agent:loop -- status` (shows active branch and `READY` queue with 0 LLM calls). For JetBrains Air UI, run `npm run agent:install-air` (updates `~/.jetbrains/acp.json` with a backup), restart Air, select **Project Dispatcher**, pick a model, and type `status`.
- [ ] **End-to-end local agent dry run:** Start JetBrains Air (`Project Dispatcher` or `Qwen Code (llama-server)`) on a Mode B clone; confirm the worker picks up `2026-12-02/14:00:00`, implements `HelloGreetingService` + `helloGreeting`, passes `npm run verify`, submits via `task:submit` (`PENDING_CHANGE`), and creates clean typed local commits.

---

## 6. Backup, Restore & GitHub / Google Drive Sync Runbook

> **Scripting standard:** All cross-platform workbench automation in [`scripts/`](../../scripts) uses **Python 3 (stdlib only)** so DR and validation scripts run identically on Windows, Linux, and macOS even before `npm ci` (`scripts/backup-dr.py` implements this standard).

### 6.1 Private Google Drive DR Archive Layout (Git-Native & GDrive-Safe)

Never sync a live working tree's raw `.git/` folder directly onto Google Drive (asynchronous cloud sync can corrupt loose Git objects and `index`). Instead, run [`scripts/backup-dr.py`](../../scripts/backup-dr.py) (`npm run backup:dr`), which creates a **GDrive-safe** archive combining unpacked readable files with single-file verified Git bundles:

```text
<GDRIVE_DR_DIR>/                         # also saved locally under .supervisor/backups/<YYYYMMDD-HHMM>/
├── bundles/
│   ├── qwen-repo.bundle                 # Complete `git bundle create --all` of main repo (verified via `git bundle verify`)
│   └── dr-configs.bundle                # Git history of external host configs (`.supervisor/dr-configs-repo/`, verified)
├── current/                             # Unpacked current state — directly browsable on Google Drive without Git
│   ├── MANIFEST.json                    # Timestamp, HEAD SHA, refs, excluded-secret policy, SHA-256 of every file
│   ├── configs/
│   │   ├── project-qwen-settings.json   # Copy of `.qwen/settings.json`
│   │   ├── user-qwen-settings.json      # Copy of `~/.qwen/settings.json`
│   │   ├── inbox-hook.mjs               # Copy of `~/.qwen/hooks/inbox-hook.mjs`
│   │   ├── jetbrains-acp.json           # Copy of `~/.jetbrains/acp.json`
│   │   ├── models-preset.ini            # Copy of `D:\ai\llama-cpp\models-preset.ini` (incl. `-code`/`-creative` & `glm-5.3-x-*` LoRA v2)
│   │   ├── strata-unsloth-ud-iq4_xs.json      # Copy of PolyStrata official 177B config (if present)
│   │   ├── strata-uncensored-i1-iq4_xs.json   # Copy of PolyStrata uncensored 177B config (if present)
│   │   ├── strata-glm-3.0bit.json             # Copy of PolyStrata GLM-5.3-Flash coding/architect config (`--leviathan`, if present)
│   │   └── strata-glm-3.0bit-creative.json    # Copy of PolyStrata GLM-5.3-Flash creative config (`pp=0.35`, `budget=4096`, if present)
│   └── docs/
│       ├── INSTALL.md
│       ├── WORKBENCH.md
│       ├── IDE-START.md
│       └── FRONTIER-INIT.md
└── snapshots/<YYYYMMDD-HHMM>/           # Rotated point-in-time bundle snapshots (default: keep last 3)
    ├── MANIFEST.json
    ├── qwen-repo.bundle
    └── dr-configs.bundle
```

- **Strictly excluded from EVERY backup (hard-blocked by `backup-dr.py` + `gitleaks` scan):** `oauth*`, `credentials*`, `auth*`, `.env*`, `node_modules/`, `.nimbus/` local DB, and any real API key, private key, or Salesforce session token.
- **Large GGUF model weights (15–114 GB) & optional adapters/ASR:** Not archived inside the DR folder by default; re-download from HuggingFace (`[INTERNET]`) using §2/§4. Additional workstation components documented on Google Drive (`D:\gdrive\pocitace\ai - umělá inteligence\lokalni provoz ai\`):
  - **Unified launcher:** `start-llm-r9700.cmd` → `D:\ai\start-llm.cmd` (menu `[1–17]`).
  - **GLM-5.3-Flash GCSA LoRA v2:** `GCSA-AiLab/GLM-5.3-Flash-Ablitered2-LoRA-v2.gguf` (`277 MB`, patched `general.architecture` `glm5next → glm5-next` for `llama-server b13012`; PolyStrata runtime LoRA track in [`docs/polystrata-lora/README.md`](../polystrata-lora/README.md)).
  - **Local CPU ASR stack:** `C:\ai\asr\` (`Python 3.12`, `Parakeet TDT 0.6B v3 fp32` + `Whisper Large v3 Turbo int8`, `D:\ai\transcribe.cmd`) — standalone guide in `AUDIO_VIDEO_PARSING.md`.
  - **Hermes Firewall note (Windows):** Whitelist `%LOCALAPPDATA%\hermes\tools\python-...\python.exe` in Bitdefender Firewall if `web_search` throws `[WinError 10013]`.

**Create a verified local + Google Drive DR backup:**

```bash
# Local backup only (.supervisor/backups/<YYYYMMDD-HHMM>/)
npm run backup:dr

# Local backup + atomic mirror to Google Drive (works even before `npm ci`)
python scripts/backup-dr.py --gdrive-dir "G:/My Drive/Backups/salesforce-qwen-workbench"

# Or set once in user environment so `npm run backup:dr` mirrors automatically:
#   WORKBENCH_GDRIVE_DR_DIR=G:/My Drive/Backups/salesforce-qwen-workbench
# Optional flags: --llama-preset <path>  --keep-snapshots 3  --dry-run
```

### 6.2 Fresh-PC Restore Sequences

#### Tier A — Public Clean Bootstrap (`[GITHUB]` + `[INTERNET]` only, no Google Drive)

Use when setting up a clean machine or new Salesforce project from the public template + Hello World kit:

```bash
# 1. Install base CLI tools (§2) and clone public template
git clone https://github.com/janmordacik/salesforce-template-llm.git salesforce-workbench
cd salesforce-workbench

# 2. Install local Node devDependencies (ESLint + LWC Jest)
npm ci

# 3. Create untracked local runtime directories & apply sanitized templates (§3 & §4)
#    .qwen/settings.json, ~/.qwen/settings.json (with security.folderTrust.enabled=true),
#    ~/.qwen/hooks/inbox-hook.mjs, ~/.jetbrains/acp.json — and trust this folder on first `qwen` launch
#    (or pre-add {"<REPO_ROOT>": "TRUST_FOLDER"} to ~/.qwen/trustedFolders.json) so project hooks load.

# 4. Run Hello World end-to-end verification (§5)
npm run validate:docs
npm run security:secrets
```

#### Tier B — Full Private Workstation Restore (`[GITHUB]` + `[GDRIVE]` + `[INTERNET]`)

Use after disk failure or migrating to a new PC with your private history and host configurations:

```bash
# 1. Install base CLI tools (§2), then verify bundles copied from <GDRIVE_DR_DIR>/bundles/
git bundle verify "<GDRIVE_DR_DIR>/bundles/qwen-repo.bundle"
git bundle verify "<GDRIVE_DR_DIR>/bundles/dr-configs.bundle"

# 2. Restore complete repository history (`master` + `public-template` + notes) natively via Git
git clone "<GDRIVE_DR_DIR>/bundles/qwen-repo.bundle" qwen
cd qwen
git checkout master

# 3. Re-attach public GitHub remote (NEVER push `master` to `github`!)
git remote remove origin
git remote add github https://github.com/janmordacik/salesforce-template-llm.git

# 4. Restore Node dependencies
npm ci

# 5. Restore host & project configs from `<GDRIVE_DR_DIR>/current/configs/` (or `git clone dr-configs.bundle`):
#    - project-qwen-settings.json         -> <repo-root>/.qwen/settings.json      (update absolute paths if username/path changed)
#    - user-qwen-settings.json            -> ~/.qwen/settings.json                 (verify renmy.exe, inbox-hook.mjs & folderTrust.enabled=true)
#    - inbox-hook.mjs                     -> ~/.qwen/hooks/inbox-hook.mjs
#    - jetbrains-acp.json                 -> ~/.jetbrains/acp.json
#    - models-preset.ini                  -> D:\ai\llama-cpp\models-preset.ini     (plus re-download GGUF weights per §2)
#    - strata-unsloth-ud-iq4_xs.json      -> C:\ai\polystrata\terminal\strata-unsloth-ud-iq4_xs.json
#    - strata-uncensored-i1-iq4_xs.json   -> C:\ai\polystrata\terminal\strata-uncensored-i1-iq4_xs.json (re-run iq_pack.py per §2.1.1)
#    - strata-glm-3.0bit*.json            -> C:\ai\polystrata\terminal\strata-glm-3.0bit*.json
#    - Trust `<repo-root>` on first interactive `qwen` launch (or add {"<REPO_ROOT>": "TRUST_FOLDER"} in ~/.qwen/trustedFolders.json)

# 6. Verify integrity & toolchain
npm run validate:docs
npm run memory:check-dream
qwen mcp list
```

### 6.3 Publishing Sanitized Updates to GitHub (`public-template` → `github/main`)

**Hard rule:** **NEVER** push private `master` to remote `github`. Only the sanitized `public-template` branch may be pushed (`git push github public-template:main`).

**Allowed files on `public-template` (explicit allowlist):**
- Root docs & templates: `INSTALL.md`, `WORKBENCH.md`, `FRONTIER-INIT.md`, sanitized `IDE-START.md` (replace any `C:/Users/<username>/...` with `<USERPROFILE>/...`), `tasks/README.md`, clean template `tasks/ROOT.md`, `STATUS.md`, `KANBAN.md`, `JOURNAL.md`, `docs/README.md`, `docs/references/README.md`, `docs/polystrata-lora/**`.
- Skills & generic knowledge: `salesforce-skills-qwencode/**`, `knowledge/README.md`, `knowledge/patterns/**`, `knowledge/antipatterns/**`, `knowledge/templates/**` (never customer-specific `knowledge/<customer>/`).
- Generic scripts & configs: `scripts/validate-workbench.py`, `scripts/post-edit-check.py`, `scripts/generate-symbol-index.py`, `scripts/verify-local-ci.js` (or `.py`), `scripts/check-dream-freshness.py`, `scripts/task-stats.py`, `scripts/backup-dr.py`, `scripts/check-toolchain.py`, `package.json`, `package-lock.json`, `eslint.config.js`, `jest.config.js`, `sfdx-project.json`, `.gitleaks.toml`, `.gitignore`, placeholder `.lsp.json`.
- Verification kit: `examples/hello-world/**`.

**Explicitly forbidden on `public-template`:** `inputs/`, customer `src/`, `tasks/todo/`, `tasks/active/`, `tasks/done/`, `tasks-frontier/`, `STATS.md` with private task history, `qwen3.6-issues.md`, `.supervisor/`, `.qwen/`, `.qwen-home/`, and any personal home path (`C:/Users/<username>/...`).

**Mandatory pre-push checklist before `git push github public-template:main`:**
1. Inspect `git diff --stat github/main..public-template` — verify every changed path is on the allowlist above.
2. Run `npm run validate:docs` on `public-template` (0 broken links, 0 hygiene errors).
3. Run `gitleaks detect --source . --config .gitleaks.toml --redact` on `public-template` — MUST report **0 findings** (including **0** `hardcoded-local-user-path` hits such as `IDE-START.md` local hook paths).
4. Run a customer-name / confidential-term grep check across tracked files before pushing.
5. Push explicitly by branch pair: `git push github public-template:main`.

