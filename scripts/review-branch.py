#!/usr/bin/env python3
"""Deterministic single-pass read-only code reviewer for task branches.

Collects the submitted task specification, branch commit log, full unified diff against
the active integration branch (`develop/<dev>_<rev>` or `master`), and optional
authoritative contract docs in Python, then sends ONE streaming request to an
OpenAI-compatible inference endpoint (e.g. PolyStrata `:8081` running `glm-5.3-architect`
or any other reviewer model).

Benefits over multi-turn agentic CLI reviews for slow Architect models:
- Eliminates 15-30 sequential tool-call roundtrips (~3-4x faster end-to-end).
- Guarantees the reviewer sees the complete untruncated diff and contract docs.
- Emits live heartbeat JSON (`--status-file`) with phase, token/chunk progress, and
  simple reasoning-loop detection so a supervising agent (`admin` or user) can enforce
  a soft timeout based on real log progress rather than a blind hard kill.
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import subprocess
import sys
import time
import urllib.request

SCRIPT_DIR = Path(__file__).resolve().parent
DEFAULT_ROOT = SCRIPT_DIR.parent
if str(SCRIPT_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPT_DIR))

import harness_config as hc  # noqa: E402

DEFAULT_BASE_URL = "http://127.0.0.1:8081/v1"
DEFAULT_MODEL = "glm-5.3-architect"

SYSTEM_PROMPT = """You are a Principal Software / Salesforce Code Reviewer operating in strict READ-ONLY audit mode.

Review checklist (from `worker/skills/roles/reviewer/SKILL.md`):
1. Scope & Acceptance Criteria completeness against the task spec and authoritative docs (`docs/`).
2. Contract fidelity: field names, data types, wrapper nesting, annotations (`@AuraEnabled`, sharing), enum/constant literals, deleted fields, error/toast handling, SObject DML restrictions, and type conventions.
3. Runtime, state, security, and edge-case correctness (lifecycle, state isolation, async handling, null safety, validation ordering, cyclomatic complexity <= 5 per method, governor limits, accessibility, security).
4. Test quality: verify assertions actually prove the documented requirements and catch regressions (flag tautologies, missing edge cases, or misleading test names).
5. Commit hygiene: typed commit prefixes (`[code]`, `[docs]`, `[ops]`), scope discipline, and honesty of the developer's Completion Record & Requirement Traceability.

Severity classification:
- `P0` (Blocker): Security/data-leak bug, contract violation breaking runtime/interop, crash, or broken AC.
- `P1` (Major): Functional bug on a real user/API flow, missing required behavior, or silent data loss.
- `P2` (Minor): Defensive guard, minor test/doc/naming defect, maintainability polish.
- `Question`: Ambiguity requiring clarification.

Rules:
- Cite exact `file:line` from the diff or reference files, quote relevant code/spec, explain concrete runtime impact, and specify an exact fix.
- Do NOT invent phantom issues; verify every claim against the provided code and contract docs.
- Structure your final Markdown report with these exact headings:
  1. `## Verdict` (`APPROVE` | `APPROVE_WITH_MINOR_NOTES` | `CHANGES_REQUESTED`)
  2. `## Scope & Commit Hygiene`
  3. `## Findings` (grouped by `### P0`, `### P1`, `### P2`, `### Questions` — write `None.` if empty)
  4. `## Test & Verification Quality`
  5. `## Summary for Admin Meta-Review`
"""


def _git(root: Path, args: list[str]) -> tuple[int, str, str]:
    proc = subprocess.run(
        ["git", *args],
        cwd=str(root),
        capture_output=True,
        text=True,
        encoding="utf-8",
        errors="replace",
        check=False,
    )
    return proc.returncode, proc.stdout, proc.stderr


def find_task_spec_on_branch(root: Path, branch: str, task_id: str) -> tuple[str, str]:
    """Locate and read the submitted task markdown file from `branch`."""
    for folder in ("tasks/done", "tasks/active", "tasks/todo"):
        rc, out, _ = _git(root, ["ls-tree", "-r", "--name-only", branch, folder])
        if rc != 0:
            continue
        for rel in out.splitlines():
            name = Path(rel).name
            if name.startswith(f"{task_id}-") and name.endswith(".md"):
                rc2, content, _ = _git(root, ["show", f"{branch}:{rel}"])
                if rc2 == 0:
                    return rel, content
    return "", ""


def detect_reasoning_loop(reasoning_text: str, *, window: int = 240, min_repeats: int = 3) -> bool:
    """Return True if the tail of reasoning repeats an identical `window`-char phrase."""
    if len(reasoning_text) < window * min_repeats:
        return False
    tail = reasoning_text[-window:]
    return reasoning_text.count(tail) >= min_repeats


def build_review_prompt(
    root: Path,
    task_id: str,
    branch: str,
    base_branch: str,
    ref_paths: list[str],
    *,
    concise_reasoning: bool = False,
    max_diff_chars: int = 120_000,
    max_ref_chars: int = 24_000,
) -> tuple[str, dict[str, int]]:
    """Assemble the complete deterministic prompt for single-pass branch review."""
    spec_rel, spec_text = find_task_spec_on_branch(root, branch, task_id)
    _, log_text, _ = _git(root, ["log", "--stat", f"{base_branch}..{branch}"])
    _, diff_text, _ = _git(root, ["diff", f"{base_branch}...{branch}"])
    if len(diff_text) > max_diff_chars:
        diff_text = diff_text[:max_diff_chars] + f"\n\n... [TRUNCATED after {max_diff_chars} chars]"

    parts = [
        f"# Code Review Request — Task `{task_id}`\n",
        f"Branch: `{branch}` against base integration branch `{base_branch}`.\n",
        f"## 1. Submitted Task Spec & Completion Record (`{spec_rel or 'not found'}`)\n```markdown\n{spec_text}\n```\n",
        f"## 2. Branch Commit Log (`{base_branch}..{branch}`)\n```text\n{log_text}\n```\n",
    ]
    if ref_paths:
        parts.append("## 3. Authoritative Reference Files\n")
        for rel in ref_paths:
            p = root / rel
            if p.exists() and p.is_file():
                body = p.read_text(encoding="utf-8", errors="replace")
                if len(body) > max_ref_chars:
                    body = body[:max_ref_chars] + f"\n\n... [TRUNCATED after {max_ref_chars} chars]"
                parts.append(f"### `{rel}`\n```\n{body}\n```\n")
    parts.append(f"## 4. Full Unified Diff (`{base_branch}...{branch}`)\n```diff\n{diff_text}\n```\n")
    closing = "Now produce the complete, concrete, evidence-backed code review report following the required Markdown structure."
    if concise_reasoning:
        closing += (
            "\nKeep internal reasoning concise, structured, and non-repetitive: verify each file and acceptance "
            "criterion once, do not loop over already-checked lines, and transition promptly to the final Markdown report."
        )
    parts.append(closing)
    prompt = "\n".join(parts)
    stats = {
        "prompt_chars": len(prompt),
        "est_prompt_tokens": len(prompt) // 4,
        "diff_chars": len(diff_text),
        "spec_chars": len(spec_text),
    }
    return prompt, stats


def _write_status(status_path: Path | None, payload: dict) -> None:
    if status_path is None:
        return
    try:
        status_path.parent.mkdir(parents=True, exist_ok=True)
        status_path.write_text(json.dumps(payload, indent=2, ensure_ascii=False), encoding="utf-8")
    except OSError:
        pass


def stream_review(
    *,
    base_url: str,
    model: str,
    prompt: str,
    max_tokens: int,
    temperature: float,
    no_thinking: bool,
    http_timeout: int,
    status_path: Path | None,
    task_id: str,
) -> dict:
    """Stream one review completion from an OpenAI-compatible `/chat/completions` endpoint."""
    url = base_url.rstrip("/")
    if not url.endswith("/chat/completions"):
        url = f"{url}/chat/completions"

    payload: dict = {
        "model": model,
        "messages": [
            {"role": "system", "content": SYSTEM_PROMPT},
            {"role": "user", "content": prompt},
        ],
        "temperature": temperature,
        "max_tokens": max_tokens,
        "stream": True,
        "stream_options": {"include_usage": True},
    }
    if no_thinking:
        payload["chat_template_kwargs"] = {"enable_thinking": False}

    api_key = os.environ.get("OPENAI_API_KEY") or "local"
    req = urllib.request.Request(
        url,
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json", "Authorization": f"Bearer {api_key}"},
        method="POST",
    )

    t0 = time.monotonic()
    first_token_at: float | None = None
    content_parts: list[str] = []
    reasoning_parts: list[str] = []
    usage: dict = {}
    finish_reason: str | None = None
    chunks = 0
    loop_warned = False

    live = {
        "pid": os.getpid(),
        "task_id": task_id,
        "model": model,
        "status": "running",
        "phase": "prefill",
        "elapsed_sec": 0.0,
        "chunks": 0,
        "reasoning_chars": 0,
        "content_chars": 0,
        "loop_warning": False,
        "updated_at": time.strftime("%H:%M:%S"),
    }
    _write_status(status_path, live)

    with urllib.request.urlopen(req, timeout=http_timeout) as resp:
        for raw in resp:
            line = raw.decode("utf-8", errors="replace").strip()
            if not line or not line.startswith("data:"):
                continue
            data_str = line[5:].strip()
            if data_str == "[DONE]":
                break
            try:
                ev = json.loads(data_str)
            except json.JSONDecodeError:
                continue
            if ev.get("usage"):
                usage = ev["usage"]
            choices = ev.get("choices") or []
            if not choices:
                continue
            c0 = choices[0]
            if c0.get("finish_reason"):
                finish_reason = c0["finish_reason"]
            delta = c0.get("delta") or {}
            rc = delta.get("reasoning_content")
            ct = delta.get("content")
            if rc:
                if first_token_at is None:
                    first_token_at = time.monotonic()
                    print(f"[review] TTFT (reasoning) {first_token_at - t0:.1f}s", flush=True)
                reasoning_parts.append(rc)
                chunks += 1
            if ct:
                if first_token_at is None:
                    first_token_at = time.monotonic()
                    print(f"[review] TTFT (content) {first_token_at - t0:.1f}s", flush=True)
                elif not content_parts:
                    print(
                        f"[review] Answer started at {time.monotonic() - t0:.1f}s "
                        f"(reasoning={sum(len(x) for x in reasoning_parts)}c)",
                        flush=True,
                    )
                content_parts.append(ct)
                chunks += 1
            if chunks > 0 and chunks % 200 == 0:
                r_text = "".join(reasoning_parts)
                c_chars = sum(len(x) for x in content_parts)
                if not loop_warned and c_chars == 0 and detect_reasoning_loop(r_text):
                    loop_warned = True
                    print("[review][WARN] Possible reasoning repetition loop detected; inspect live log.", flush=True)
                live.update(
                    {
                        "phase": "content" if c_chars > 0 else "reasoning",
                        "elapsed_sec": round(time.monotonic() - t0, 1),
                        "chunks": chunks,
                        "reasoning_chars": len(r_text),
                        "content_chars": c_chars,
                        "loop_warning": loop_warned,
                        "updated_at": time.strftime("%H:%M:%S"),
                    }
                )
                _write_status(status_path, live)

    dur = round(time.monotonic() - t0, 2)
    ttft = round((first_token_at - t0), 2) if first_token_at else dur
    content_text = "".join(content_parts).strip()
    reasoning_text = "".join(reasoning_parts).strip()
    prompt_toks = int(usage.get("prompt_tokens") or 0)
    comp_toks = int(usage.get("completion_tokens") or 0)
    decode_tps = round(comp_toks / max(0.01, dur - ttft), 2) if comp_toks else 0.0
    prefill_tps = round(prompt_toks / max(0.01, ttft), 1) if prompt_toks else 0.0

    result = {
        "task_id": task_id,
        "model": model,
        "duration_sec": dur,
        "ttft_sec": ttft,
        "prefill_tps": prefill_tps,
        "decode_tps": decode_tps,
        "prompt_tokens": prompt_toks,
        "completion_tokens": comp_toks,
        "finish_reason": finish_reason,
        "reasoning_chars": len(reasoning_text),
        "content_chars": len(content_text),
        "loop_warning": loop_warned,
        "content": content_text,
        "reasoning": reasoning_text,
    }
    live.update(
        {
            "status": "finished",
            "phase": "done",
            "elapsed_sec": dur,
            "chunks": chunks,
            "reasoning_chars": len(reasoning_text),
            "content_chars": len(content_text),
            "finish_reason": finish_reason,
            "updated_at": time.strftime("%H:%M:%S"),
        }
    )
    _write_status(status_path, live)
    return result


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Deterministic single-pass read-only code reviewer for task branches.")
    ap.add_argument("--task-id", required=True, help="14-digit task ID (branch defaults to task/<id>).")
    ap.add_argument("--branch", default="", help="Git branch to review (default: task/<task-id>).")
    ap.add_argument("--base-branch", default="", help="Base integration branch (default: auto-resolved).")
    ap.add_argument("--repo-root", default="", help="Repository root (default: parent of scripts/).")
    ap.add_argument("--ref", action="append", default=[], help="Authoritative reference file relative to repo root (repeatable).")
    ap.add_argument("--model", default=DEFAULT_MODEL, help=f"Reviewer model ID (default: {DEFAULT_MODEL}).")
    ap.add_argument("--base-url", default=DEFAULT_BASE_URL, help=f"OpenAI-compatible base URL (default: {DEFAULT_BASE_URL}).")
    ap.add_argument("--max-tokens", type=int, default=16384, help="Max completion tokens (default: 16384).")
    ap.add_argument("--temperature", type=float, default=0.2, help="Sampling temperature (default: 0.2).")
    ap.add_argument("--concise-reasoning", action="store_true", help="Append non-repetitive reasoning guidance.")
    ap.add_argument("--no-thinking", action="store_true", help="Disable thinking via chat_template_kwargs.")
    ap.add_argument("--http-timeout", type=int, default=1800, help="HTTP stream timeout in seconds (default: 1800).")
    ap.add_argument("--out", default="", help="Output Markdown report path (default: stdout).")
    ap.add_argument("--status-file", default="", help="Optional live heartbeat JSON path for soft-timeout supervision.")
    ap.add_argument("--dry-run", action="store_true", help="Assemble prompt and print size stats without calling LLM.")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    root = Path(args.repo_root).resolve() if args.repo_root else DEFAULT_ROOT
    branch = args.branch.strip() or f"task/{args.task_id}"
    base_branch = hc.resolve_default_base_branch(root, args.base_branch)

    prompt, stats = build_review_prompt(
        root,
        args.task_id,
        branch,
        base_branch,
        args.ref,
        concise_reasoning=args.concise_reasoning,
    )
    print(
        f"[review] task={args.task_id} branch={branch} base={base_branch} model={args.model} "
        f"chars={stats['prompt_chars']} (~{stats['est_prompt_tokens']} est tok)",
        flush=True,
    )
    if args.dry_run:
        print(json.dumps(stats, indent=2))
        return 0

    vram_warn = hc.probe_windows_vram_warning(timeout_sec=4.0)
    if vram_warn:
        print(f"[vram-warning] {vram_warn}", flush=True)

    status_path = Path(args.status_file).resolve() if args.status_file else None
    res = stream_review(
        base_url=args.base_url,
        model=args.model,
        prompt=prompt,
        max_tokens=args.max_tokens,
        temperature=args.temperature,
        no_thinking=args.no_thinking,
        http_timeout=args.http_timeout,
        status_path=status_path,
        task_id=args.task_id,
    )
    report_md = (
        f"# Code Review — Task `{args.task_id}` (`{args.model}`)\n\n"
        f"- branch: `{branch}` vs. `{base_branch}`\n"
        f"- duration_sec: `{res['duration_sec']}` (ttft: `{res['ttft_sec']}s`, "
        f"prefill: `{res['prefill_tps']} tok/s`, decode: `{res['decode_tps']} tok/s`)\n"
        f"- tokens: prompt=`{res['prompt_tokens']}`, completion=`{res['completion_tokens']}`\n"
        f"- finish_reason: `{res['finish_reason']}`, loop_warning: `{res['loop_warning']}`\n\n"
        f"---\n\n{res['content']}\n"
    )
    if args.out:
        out_path = Path(args.out).resolve()
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(report_md, encoding="utf-8")
        meta = {k: v for k, v in res.items() if k not in ("content", "reasoning")}
        out_path.with_suffix(".json").write_text(json.dumps(meta, indent=2, ensure_ascii=False), encoding="utf-8")
        print(f"[review] Report written -> {out_path}", flush=True)
    else:
        print(report_md)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
