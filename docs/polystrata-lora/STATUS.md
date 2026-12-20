# PolyStrata Runtime LoRA (`PolyStrata#898`) — Live Execution Status

- **Plan & Requirements:** [`README.md`](README.md)
- **Overall Status:** `DEFERRED` *(specification & plan locked; coding deferred due to 5% remaining weekly quota)*
- **Last Updated:** `2026-12-20T23:12:00+01:00`
- **Active Option:** **Option A** — Native runtime `--lora` in PolyStrata `strata-poly` (`gfx1201` HIP); Fallback: **Option B1** (Selective offline `Q3_K` merge); Current Live Baseline: **Option C** (`llama-server` `:8080`, `glm-5.3-x-code` / `glm-5.3-x-creative`, `--n-cpu-moe 36`, `~4.3 tok/s`).

---

## Block Progress Tracker

| Block | Scope | State | Target Commit Type | Commit SHA | Notes / Verification Evidence |
|---|---|---|---|---|---|
| **Spec** | Requirements, options analysis, block plan & status tracker | `DONE` | `[docs]` | *(pending initial commit)* | Created `docs/polystrata-lora/{README.md,STATUS.md}` + admin task `2026-12-20/23:10:00` |
| **Block 0** | Build env (`rocm_sdk` TheRock `gfx120X-all` + VS 18 / Ninja) & unmodified `strata-poly.exe` baseline rebuild | `PENDING` | `[ops]` | — | Deferred until quota refresh; VS 18 + CMake + Ninja already verified present |
| **Block 1** | GGUF LoRA loader (`lora.hpp/.cpp`), zero-tensor stripper, `glm5next` alias, `--lora` CLI/JSON + unit tests | `PENDING` | `[code]` | — | Target: `83` active / `52` skipped pairs on GCSA LoRA v2 |
| **Block 2** | Dense projection GPU LoRA in `Engine::lin()` + FP64 reference unit test | `PENDING` | `[code]` | — | Covers `attn_output` (30) + `ffn_down_shexp` (27) + all dense layers |
| **Block 3** | Routed 3D MoE LoRA in CPU expert pool (`run_cpu_experts_pool`) & GPU (`moe_rows`/`moe_card`) + CPU==GPU parity test | `PENDING` | `[code]` | — | Covers `ffn_down_exps` (26) + general `gate/up_exps` |
| **Block 4** | HIP Graph capture check (`--leviathan` + MTP), `llama-server --lora` greedy parity & R9700 benchmark | `PENDING` | `[test]` | — | Gate: `>= 13 tok/s`, `<= 256 MB` delta, `0` WDDM spillover |
| **Block 5** | Workstation integration (`strata-glm-3.0bit-x*.json`, Qwen Code, Air, Hermes, `start-llm.cmd`, DR backup) | `PENDING` | `[ops]` | — | Never alter `Antigravity (1.5.2)` in `acp.json` |
| **Block 6** | Optional upstream PR packaging (`simplexai-labs/PolyStrata#898`, Metal/SYCL guards, `AGENTS.md` QA) | `PENDING` | `[docs]` | — | Optional post-MVP milestone |

---

## Pre-Execution Baseline Measurements (Verified `2026-12-20`)

| Configuration | Engine / Port | VRAM Dedicated | Host RAM Delta | Decode Speed | Notes |
|---|---|---|---|---|---|
| `GLM-5.3-Flash 3.0BIT` (base) | PolyStrata `strata-poly 0.1.66` (`:8081`) | `~28.5 GiB` | Base (`113.6 GB` file) | `~14.6 tok/s` (MTP) | `0` WDDM spillover, `--leviathan --threads 16` |
| `GLM-5.3-Flash 3.0BIT` + `GCSA LoRA v2` | `llama-server b13012` (`:8080`) | `~28.0 GiB` | `+0.28 GB` | `~4.3 tok/s` raw (+ `ngram-mod`) | `--n-cpu-moe 36`, `14.6 s` load, patched `glm5-next` arch |
| `GLM-5.3-Flash 3.0BIT` + `GCSA LoRA v2` *(Target)* | PolyStrata `strata-poly` (`:8081`, `--lora`) | `~28.7 GiB` | **`+0.13 GB`** | **`>= 13.5 tok/s` (MTP)** | Option A target (`83` non-zero pairs loaded) |

---

## Chronological Log

### `2026-12-20` — Specification & Architecture Reconnaissance Completed
- Verified upstream issue [`simplexai-labs/PolyStrata#898`](https://github.com/simplexai-labs/PolyStrata/issues/898) (`lora`, open, no runtime `--lora` implementation yet).
- Audited local PolyStrata `v0.2.20-poly.16` source (`engine/src/poly/engine.hpp`, `glm5next.cpp`, `artifact/gguf_reader.cpp`, `terminal/setup.py`, `engine/CMakePresets.json`, `terminal/engine-poly/BUILD.json`).
- Confirmed host build prerequisites: Visual Studio 18 BuildTools (`cl.exe`), `cmake.exe`, and `ninja.exe` are installed; AMD TheRock `rocm_sdk` (`gfx120X-all`) will be installed in Block 0.
- Confirmed GCSA LoRA v2 tensor map (`270` tensors = `135` pairs: `83` non-zero + `52` all-zero `gate_exps`/`up_exps`).
- Execution paused cleanly at `Spec = DONE` due to `5%` remaining weekly quota. Next session starts directly at **Block 0**.
