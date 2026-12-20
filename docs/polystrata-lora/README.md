# PolyStrata Runtime LoRA Support (`PolyStrata#898`) & GLM-5.3-Flash Abliterated Plan

Tracking workspace for bringing **`GLM-5.3-Flash-Ablitered2-LoRA-v2.gguf`** (and generic GGUF LoRA adapters) to **PolyStrata (`strata-poly`)** on AMD RDNA 4 (`Radeon AI PRO R9700 32 GB`, `gfx1201`, Windows HIP) with minimal memory impact and full MTP speed (`~14+ tok/s`).

- **Live progress & execution log:** [`STATUS.md`](STATUS.md)
- **Upstream tracking issue:** [`simplexai-labs/PolyStrata#898`](https://github.com/simplexai-labs/PolyStrata/issues/898) (`lora`)
- **Workstation baseline:** AMD Ryzen 9 5950X (16C/32T), 128 GB DDR4-2933, AMD Radeon AI PRO R9700 32 GB VRAM (`gfx1201`), Windows 10 Pro, PolyStrata `v0.2.20-poly.16` (`strata-poly 0.1.66`, ROCm `10.2.0a20260930`).

---

## 1. Problem Statement & Requirements

Running `GLM-5.3-Flash-GSQ-RCO-3.0bit-q4kattn.gguf` (`113.6 GB`, `105.78 GiB`) with `GCSA-AiLab/GLM-5.3-Flash-Ablitered2-LoRA-v2.gguf` (`277 MB`) currently works on `llama-server` (`build 13012`, `--n-cpu-moe 36`, `~28.0 GiB` VRAM), but only at `~4.3 tok/s` without PolyStrata's speculative MTP (`draft-block.gguf`) and optimized MoE streaming (`~14.6 tok/s`).

### Functional & Operational Requirements

| ID | Requirement | Target / Gate |
|---|---|---|
| `REQ-1` | **Minimal memory impact** | Runtime adapter overhead `<= 256 MB` RAM/VRAM (no second `114–119 GB` GGUF copy on NVMe/RAM) |
| `REQ-2` | **Full decode throughput** | Preserve PolyStrata `strata-poly` `--leviathan` + MTP (`draft-block.gguf`) decode speed (`>= 13 tok/s`, `< 5%` overhead vs. base) |
| `REQ-3` | **Numerical & behavioral parity** | Output/logit parity verified against `llama-server --lora` on deterministic greedy (`temp=0`) probes + verified refusal reduction on Czech & English test prompts |
| `REQ-4` | **Zero-overhead when disabled** | `nullptr` fast path in `Engine::lin()` and MoE paths; `0%` regression when `--lora` is not passed |
| `REQ-5` | **HIP/CUDA Graph capture safety** | Zero host sync or dynamic allocation inside captured decode graphs (`try_eval_full_graph` / `record()`) |
| `REQ-6` | **Architecture & zero-tensor hygiene** | Auto-normalize `glm5next` ↔ `glm5-next` adapter arch tag; auto-skip structural all-zero tensors (`max(|w|) == 0`, skipping 52/135 zero pairs in GCSA LoRA v2) |
| `REQ-7` | **Cross-model generality** | Hooked at `Engine::lin()` and MoE `gate/up/down` in `engine/src/poly/`, automatically supporting all `strata-poly` families (`GLM-5.3`, `Qwen3.6`, `Qwen4`, `DeepSeek V4`, `Gemma 4`, `LFM2.5`, etc.) |
| `REQ-8` | **Clean CLI, JSON & upstream readiness** | Support `--lora PATH[:SCALE]` CLI flag, `"lora"` field in `strata-*.json`, unit tests, and clean branch isolation (ready for optional upstream PR to `PolyStrata#898`) |

---

## 2. Solution Options Analysis

| Option | Approach | Disk / RAM Impact | Decode Speed (R9700) | Engineering Effort | Maintenance Risk | Status |
|---|---|---|---|---|---|---|
| **Option A (Primary Target)** | **Native runtime `--lora` in `strata-poly` (`PolyStrata#898`)** | **`+0.13 GB` RAM/VRAM** (0 duplicate GGUF) | **`~14.0–14.6 tok/s`** (with MTP) | High (`~450–650 LOC` C++/HIP + AMD TheRock `rocm_sdk` local build + tests) | Custom binary until upstream PR merges (isolated via separate branch/binary so `UPDATE.bat` cannot clobber silently) | **Planned (Primary)** |
| **Option B1 (Fallback — Quality)** | **Selective offline GGUF LoRA merge (`Q3_K` for 20 `Q2_K` `ffn_down_exps` layers)** | `+118.5 GB` disk (`+4.6 GiB` over base `113.6 GB` GGUF) | **`~14.4 tok/s`** (stock `strata-poly.exe`) | Low (~30 min scripted pipeline: strip 52 zero pairs → `llama-export-lora` → `llama-quantize` w/o `--allow-requantize` + `--tensor-type-file`) | None (uses stock `strata-poly.exe`) | **Ready Fallback** |
| **Option B2 (Fallback — Min RAM)** | **Selective offline GGUF LoRA merge (`Q2_K` preserved)** | `+113.6 GB` disk (`+0.0 GB` RAM delta) | **`~14.6 tok/s`** (stock `strata-poly.exe`) | Low (same pipeline as B1 with `q2_K`) | Higher quantization noise on rank-1 LoRA deltas in 20 `Q2_K` layers | **Fallback (Secondary)** |
| **Option C (Current Live Baseline)** | **`llama-server` (`build 13012`) runtime `--lora`** | `+0.28 GB` (`--n-cpu-moe 36`, `~28.0 GiB` VRAM) | `~4.3 tok/s` raw (+ `ngram-mod`) | Done (already live on `:8080` as `glm-5.3-x-code` / `glm-5.3-x-creative`) | None | **Live Baseline** |

### Why Option A Is Technically Clean in `strata-poly`

Direct source inspection of `C:\ai\polystrata\engine\src\poly\` confirmed:
1. **GGUF reader already exists:** `engine/src/artifact/gguf_reader.cpp`.
2. **Exact GCSA LoRA v2 tensor footprint:** `135` pairs total (`270` tensors); `52` pairs (`gate_exps`, `up_exps`) are structural all-zeros. Only **`83` non-zero pairs** (`~130 MB` in `F16`/`F32`) remain:
   - `26× blk.{3..28}.ffn_down_exps.weight` (3D routed MoE experts)
   - `27× blk.{18..44}.ffn_down_shexp.weight` (2D dense shared expert)
   - `30× blk.{15..44}.attn_output.weight` (2D dense attention output)
3. **Only two computation choke points in `strata-poly`:**
   - **Dense projections:** `Engine::lin(const Dev& w, const float* x, float* y, int n, ...)` (`engine/src/poly/engine.hpp:1644`). Attaching `const LoraEntry* lora` to `Dev` adds `y += scale * ((x @ A) @ B)` with zero cost when `lora == nullptr`.
   - **Routed MoE experts (3D LoRA):**
     - **CPU expert pool** (`run_cpu_experts_pool` in `engine.hpp` / `cpu_experts.hpp`): direct AVX2/F32 dot + saxpy per active expert (`r=1` → microseconds).
     - **GPU cached / staged experts** (`moe_rows` / `moe_card` in `engine.hpp` + `kernels.cu`): small graph-safe HIP/CUDA kernel (`lora_add_dense`, `lora_add_moe_indexed`) reading `expert_ids[k]` directly on device with a pre-allocated scratch buffer `tmp[max_n * max_r]`.
4. **Local Windows HIP build path confirmed:**
   - Visual Studio 18 BuildTools (`cl.exe`), `cmake.exe`, and `ninja.exe` are already installed.
   - `terminal/setup.py` (`L6499–6560`) installs AMD TheRock `rocm_sdk` (`gfx120X-all`) Python wheels for native Windows HIP compilation targeting `gfx1201`.

---

## 3. Phased Development Plan (Project Blocks)

Each block is bounded to `<= 500` combined LOC, independently verifiable, updates [`STATUS.md`](STATUS.md), and produces a dedicated typed Git commit upon completion.

```mermaid
flowchart LR
    B0["Block 0: Env & Baseline Build"] --> B1["Block 1: GGUF LoRA Loader & CLI"]
    B1 --> B2["Block 2: Dense LoRA (Engine::lin)"]
    B2 --> B3["Block 3: Routed MoE LoRA (CPU + GPU)"]
    B3 --> B4["Block 4: HIP Graph Capture & Parity"]
    B4 --> B5["Block 5: Live GLM-5.3 Integration"]
    B5 --> B6["Block 6: Hardening & Upstream PR Prep"]
```

### Block 0 — Build Environment, Fork/Branch Isolation & Baseline Rebuild (`[ops]`)
- **Goal:** Prove we can build a clean unmodified `strata-poly.exe` for `gfx1201` on this Windows host matching `v0.2.20-poly.16` performance before writing any LoRA code.
- **Work items:**
  1. Create dedicated feature branch `feat/runtime-gguf-lora` in local PolyStrata checkout (keep stock `strata-poly.exe` backed up as `strata-poly.stock.exe`).
  2. Install AMD TheRock `rocm_sdk` (`gfx120X-all`) build wheels in an isolated build venv (per `terminal/setup.py` `L6499–6560`) and configure CMake + Ninja + VS 18 BuildTools with `-DSTRATA_ENABLE_HIP=ON -DCMAKE_HIP_ARCHITECTURES=gfx1201`.
  3. Build `strata-poly.exe` and run baseline smoke test on `GLM-5.3-Flash 3.0BIT` (confirm load, VRAM `~28–29 GiB`, decode `~14.6 tok/s`, `0` regressions).
- **Acceptance & Commit:** Clean unmodified build passes smoke benchmark; record build command, compile time, and baseline tok/s in `STATUS.md`; commit `[ops]`.

### Block 1 — GGUF LoRA Reader, Zero-Tensor Stripping & CLI/JSON Wiring (`[code]`)
- **Goal:** Load any GGUF LoRA file, validate tensor names/shapes against the loaded model, skip zero-delta tensors, and expose `--lora PATH[:SCALE]` in CLI + `strata-*.json`.
- **Work items:**
  1. Add `engine/src/poly/lora.hpp` (+ `lora.cpp`): parse `adapter.type == "lora"`, `adapter.lora.alpha`, pair `.lora_a` / `.lora_b`, normalize `glm5next` ↔ `glm5-next`, compute `scale = user_scale * (alpha / r)`.
  2. Scan tensor payloads at load time; drop structural zero pairs (`max(|val|) == 0`) and log summary (`loaded 83/135 non-zero pairs, skipped 52 zero pairs, VRAM/RAM footprint XX MiB`).
  3. Wire `--lora PATH[:SCALE]` in `engine/src/poly/main.cpp` (repeatable flag for future multi-LoRA, initially supporting 1+ adapters) and `"lora"` option in PolyStrata terminal config launcher.
  4. Add CPU unit test `engine/src/poly/lora_test.cpp` (synthetic GGUF fixture: 2D + 3D shapes, zero-tensor skip, alpha/rank scaling, malformed shape rejection).
- **Acceptance & Commit:** `lora_test` passes; dry-loading `GLM-5.3-Flash-Ablitered2-LoRA-v2.gguf` logs exact `83` active pairs (`26` MoE + `27` shexp + `30` attn_output) and `52` skipped zero pairs; update `STATUS.md`; commit `[code]`.

### Block 2 — Dense Projection LoRA (`Engine::lin()`) (`[code]`)
- **Goal:** Apply 2D LoRA deltas on GPU inside `Engine::lin()` for `attn_output`, `ffn_down_shexp`, and any other dense projection.
- **Work items:**
  1. Attach `const LoraEntry* lora = nullptr;` to `Dev` weight descriptor and bind loaded 2D LoRA pairs during weight loading (`mat(...)`).
  2. Allocate bounded device scratch buffer `lora_tmp_` (`max_batch_rows * max_rank * sizeof(float)`) once at engine init (no per-step malloc).
  3. Implement HIP/CUDA kernel `poly_lora_add_2d` (`tmp = x @ A`, `y += scale * (tmp @ B)`) supporting `F16` and `F32` LoRA weights for both decode (`n = 1..8`) and prompt prefill (`n <= batch_max`).
  4. Add GPU unit test comparing `y_base + lora` against CPU FP64 reference (`max_abs_err < 1e-4`).
- **Acceptance & Commit:** Unit test passes; running `GLM-5.3-Flash` with only dense LoRA tensors enabled produces stable coherent output with `< 1%` decode overhead; update `STATUS.md`; commit `[code]`.

### Block 3 — Routed 3D MoE Expert LoRA (CPU Pool & GPU Cache/Staging) (`[code]`)
- **Goal:** Apply 3D routed-expert LoRA (`ffn_down_exps`, plus optional `ffn_gate_exps`/`ffn_up_exps` for general LoRAs) consistently across **both** CPU-executed experts and GPU-cached/staged experts.
- **Work items:**
  1. Store 3D LoRA slices (`[in_dim, r, n_exp]` and `[r, out_dim, n_exp]`) in host pinned memory (for CPU experts) and device VRAM (for GPU experts; for GCSA LoRA v2, `26` layers × `r=1` is only `~80 MB` total!).
  2. Hook CPU expert path (`run_cpu_experts_pool` / `cpu_experts.hpp`): after computing expert `e`'s `down_proj`, accumulate `scale * ((h_e @ A_e) @ B_e)` (fast scalar/AVX2 path for `r=1`, general loop for `r>1`).
  3. Hook GPU expert paths (`moe_rows` cached/staged & `moe_card`): launch `poly_lora_add_moe_indexed` using device `expert_ids` + `expert_weights` without host-side synchronization.
  4. Add parity unit test asserting **identical** (`< 1e-4`) output whether expert `e` executes on CPU or GPU.
- **Acceptance & Commit:** CPU-vs-GPU MoE LoRA parity test passes; `GLM-5.3-Flash` runs end-to-end with all `83` LoRA pairs active; update `STATUS.md`; commit `[code]`.

### Block 4 — HIP Graph Capture Verification & `llama.cpp` Numerical Parity (`[test]`)
- **Goal:** Ensure full HIP Graph capture (`--leviathan` + MTP) stays active with zero graph invalidations, and prove numerical & behavioral parity against `llama-server --lora`.
- **Work items:**
  1. Verify HIP Graph capture logs (`try_eval_full_graph`) succeed with `--lora` enabled (no fallback to ungraphed decode).
  2. Run deterministic greedy (`temp=0`, `seed=42`) side-by-side comparison: `strata-poly --lora` vs. `llama-server --lora` on 5 standard prompts (Czech creative, coding, reasoning, tool JSON, refusal-probe) and verify output agreement + refusal suppression.
  3. Benchmark throughput & memory: measure cold load time, VRAM Dedicated/Shared (`0` WDDM spillover), Host RAM delta (`<= +256 MB`), prefill tok/s, decode tok/s, and MTP acceptance rate vs. base `strata-poly`.
  4. **Decision gate:** If Block 4 reveals an unresolvable HIP/graph or numerical blocker after isolated root-cause probing, cleanly trigger **Option B1 (Selective Offline `Q3_K` Merge)** as documented fallback without losing work.
- **Acceptance & Commit:** Parity & benchmark tables recorded in `STATUS.md`; `>= 13 tok/s` decode and `<= 256 MB` memory delta confirmed; commit `[test]`.

### Block 5 — Workstation Stack Integration (`PolyStrata`, `Qwen Code`, `Air`, `Hermes`, `start-llm.cmd`) (`[ops]`)
- **Goal:** Wire the verified PolyStrata LoRA runtime into daily workstation profiles without breaking stock `strata-poly` or `Antigravity (1.5.2)`.
- **Work items:**
  1. Add `strata-glm-3.0bit-x.json` (`glm-5.3-x-code`) and `strata-glm-3.0bit-x-creative.json` (`glm-5.3-x-creative`) pointing to the LoRA-enabled `strata-poly` binary (keeping stock binary untouched for safe rollback).
  2. Update `~/.qwen/settings.json`, `~/.jetbrains/acp.json` *(never touching `Antigravity (1.5.2)`)*, `%LOCALAPPDATA%\hermes\config.yaml`, and `D:\ai\start-llm.cmd` (+ GDrive mirror `start-llm-r9700.cmd`) to route `glm-5.3-x-*` to PolyStrata `:8081` (`~14 tok/s`) while keeping `llama-server` `:8080` as fallback.
  3. Update `docs/setup/IDE-START.md` and `docs/setup/INSTALL.md`, then run `npm run validate:docs`, `npm run security:secrets`, and `scripts/backup-dr.py`.
- **Acceptance & Commit:** Live end-to-end chat verified from CLI/Air/Hermes; `STATUS.md` updated; commit `[ops]`.

### Block 6 — Upstream PR Preparation for `simplexai-labs/PolyStrata#898` *(Optional / Post-MVP)* (`[docs]`)
- **Goal:** Package the implementation into a clean upstream-ready PR following PolyStrata's `AGENTS.md` and `.agents/skills/polystrata-pr-qa`.
- **Work items:**
  1. Add explicit clean compile guards / error messages for Metal & SYCL backends if not yet implemented there (zero broken CI builds on Linux/macOS/Intel).
  2. Run PolyStrata's `tools/check` / `cpu-check` preset + regression tests.
  3. Draft PR description linking `Fixes #898`, citing R9700 HIP (`gfx1201`) measurements, parity proof, and memory footprint.
- **Acceptance & Commit:** Clean diff, green tests, PR draft ready in `STATUS.md`; commit `[docs]`.

---

## 4. Fallback Plan Reference (Option B1 — Selective Offline Merge)

If runtime compilation or HIP graph support hits an external blocker, execute this verified 3-step pipeline on `D:` (5.6 TB free):
1. Strip the `52` all-zero `gate_exps`/`up_exps` pairs from `GLM-5.3-Flash-Ablitered2-LoRA-v2-glm5-next.gguf` → `...-nonzero.gguf` (`83` pairs).
2. `llama-export-lora.exe -m GLM-5.3-Flash-GSQ-RCO-3.0bit-q4kattn.gguf --lora ...-nonzero.gguf -o D:\ai\tmp_glm53_lora_merged_partial_f16.gguf` (untouched tensors stay bit-for-bit intact; only `83` tensors become `F16`).
3. `llama-quantize.exe` (**without `--allow-requantize`**) + `--tensor-type-file`: `attn_output`/`ffn_down_shexp` → `q4_K`; `20` `Q2_K` `ffn_down_exps` → `q3_K` (`+4.57 GiB` → `~118.5 GB` total, preserving rank-1 deltas cleanly); delete temp file immediately after verification.
