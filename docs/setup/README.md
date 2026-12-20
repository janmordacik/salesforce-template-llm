# Setup, Operations & Harness Index (`docs/setup/`)

Level 1 index for workstation setup, local inference (`llama.cpp`), JetBrains Air ACP, workbench governance, and operational dashboards. Parent index: [`docs/README.md`](../README.md).

## Authoritative Guides

| Document | Audience | Scope |
|---|---|---|
| [`INSTALL.md`](INSTALL.md) | Admin / Operator | Full disaster recovery & fresh-PC bootstrap checklist (toolchain, configs, GGUF models, DR backup/sync) |
| [`IDE-START.md`](IDE-START.md) | Operator / Trainer | JetBrains Air ACP setup, `llama-server` router startup, canonical model configurations & reasoning profiles |
| [`FRONTIER-INIT.md`](FRONTIER-INIT.md) | Frontier Supervisor | Project initialization playbook (deterministic guardrails, `knowledge/` seeding, context hygiene) |
| [`../workflow.md`](../workflow.md) | All Roles | Visual end-to-end process map: role handoffs, state machines, sequence diagrams, hook pipeline, `task-cli.py` |
| [`../../worker/WORKBENCH.md`](../../worker/WORKBENCH.md) | Local Worker & Reviewer | Authoritative autonomous execution rules, verification suite, frozen-test policy, size/complexity limits |
| [`../../worker/skills/README.md`](../../worker/skills/README.md) | All Roles | Role (`admin`, `manager`, `developer`, `reviewer`, `senior-reviewer`, `architect`, `designer`, `tester`) and process skills |
| [`../../harness.json`](../../harness.json) | Harness / Scripts | Declarative project manifest (deliverables, protected dirs, `verify.steps`, `postEditChecks`) |
| [`../../examples/hello-world/README.md`](../../examples/hello-world/README.md) | Operator / Smoke Test | Self-contained Hello World assignment for end-to-end toolchain & agent loop verification |
| [`../polystrata-lora/README.md`](../polystrata-lora/README.md) | Admin / Engine Dev | PolyStrata runtime GGUF `--lora` (`PolyStrata#898`) engineering plan & live [`STATUS.md`](../polystrata-lora/STATUS.md) |

## Live Operational Dashboards (`ops/`)

| Dashboard | Content |
|---|---|
| [`ops/STATUS.md`](../../ops/STATUS.md) | Current queue summary (`ACTIVE`, `READY`, `BLOCKED`, `DONE`) |
| [`ops/KANBAN.md`](../../ops/KANBAN.md) | Visual board of project deliverable tasks |
| [`ops/JOURNAL.md`](../../ops/JOURNAL.md) | Chronological operational log *(Historical / Append-only)* |

## Local & External Operator Runbooks

- `.supervisor/README.md` — Master index for gitignored supervisor state, handoffs, and archives.
- `.supervisor/session-handoff.md` — Authoritative live supervisor session handoff.
- `.supervisor/overnight/RUNBOOK.md` — Plan 2 repeatable overnight autonomous harness testing protocol (`0 VRAM`).
- `.supervisor/interview-lab/README.md` — Plan 1 isolated multi-model interview & speed-tuning lab.
- `D:\gdrive\pocitace\ai - umělá inteligence\lokalni provoz ai\LLM-TUNING-GUIDE.md` — External general handbook on local LLM tuning (`llama.cpp`, PolyStrata, MTP/speculative decoding, CPU threads, VRAM/RAM/SSD layout).
- `D:\gdrive\pocitace\ai - umělá inteligence\lokalni provoz ai\AUDIO_VIDEO_PARSING.md` — Standalone CPU ASR guide (`Parakeet TDT 0.6B v3 fp32` + `Whisper Large v3 Turbo int8`, `C:\ai\asr\`, `D:\ai\transcribe.cmd`, video frame + VLM workflow).
- `D:\gdrive\pocitace\ai - umělá inteligence\lokalni provoz ai\start-llm-r9700.cmd` — Unified R9700 workstation launcher (`D:\ai\start-llm.cmd` menu `[1–17]` covering `llama-server`, PolyStrata, `-code`/`-creative`, and `glm-5.3-x-*` profiles).
