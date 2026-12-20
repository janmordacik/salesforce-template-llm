#!/usr/bin/env python3
"""Generate a compact Apex/LWC/Label symbol & contract index (LLM autocomplete cheat-sheet).

Scans non-test Apex classes in src/, lib/, and stubs/, LWC components in src/, and Custom Labels
to emit a dense signature map without method bodies. Helps local models avoid hallucinating
class names, method signatures, DTO field names, and label names.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import re
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent.parent

CLASS_DECL_RE = re.compile(
    r"^\s*(?:@\w+(?:\([^)]*\))?\s+)*"
    r"(?:(public|global|private)\s+)?"
    r"(?:(?:with|without|inherited)\s+sharing\s+)?"
    r"(?:(?:virtual|abstract)\s+)?"
    r"(class|interface|enum)\s+(\w+)(?:\s+(?:extends|implements)\s+([^{]+))?",
    re.MULTILINE,
)

MEMBER_RE = re.compile(
    r"^\s*(?P<ann>(?:@\w+(?:\([^)]*\))?\s+)*)"
    r"(?P<vis>public|global)\s+"
    r"(?P<rest>[^{};]+?)(?P<end>[{;])\s*$"
)

EXPORT_RE = re.compile(
    r"^\s*export\s+(?:async\s+)?(?:function\s+(\w+)\s*\(([^)]*)\)|const\s+(\w+)\s*=|default\s+class\s+(\w+))"
)
API_PROP_RE = re.compile(r"^\s*@api\s+(?:get\s+)?(\w+)")


def strip_comments(source: str) -> str:
    source = re.sub(r"/\*.*?\*/", "", source, flags=re.DOTALL)
    source = re.sub(r"//[^\n]*", "", source)
    return source


def is_test_class(path: Path, cleaned: str) -> bool:
    if path.stem.lower().endswith("test"):
        return True
    return bool(re.search(r"@IsTest\b", cleaned, flags=re.IGNORECASE))


def extract_apex_symbols(path: Path) -> list[str]:
    cleaned = strip_comments(path.read_text(encoding="utf-8", errors="replace"))
    if is_test_class(path, cleaned):
        return []

    lines: list[str] = []
    brace_depth = 0
    pending_ann: list[str] = []
    current_scopes: list[tuple[int, str]] = []

    for raw_line in cleaned.splitlines():
        stripped = raw_line.strip()
        if not stripped:
            continue

        # Capture standalone annotations such as @AuraEnabled on the line above a member
        if stripped.startswith("@") and " " not in stripped.split("(")[0] and "{" not in stripped and ";" not in stripped:
            pending_ann.append(stripped)
            continue

        # Track outer (depth 0) and inner (depth 1) class/interface/enum declarations
        if brace_depth <= 1:
            m_cls = CLASS_DECL_RE.match(raw_line)
            if m_cls and "{" in raw_line:
                kind = m_cls.group(2)
                name = m_cls.group(3)
                parents = m_cls.group(4).strip() if m_cls.group(4) else ""
                indent = "  " * brace_depth
                suffix = f" ({parents})" if parents else ""
                lines.append(f"{indent}- `{kind} {name}`{suffix}")
                current_scopes.append((brace_depth + 1, name))
                pending_ann.clear()
                brace_depth += raw_line.count("{") - raw_line.count("}")
                continue

        # Capture public/global fields, properties, constructors, and methods at class scope (depth 1 or 2)
        if brace_depth in (1, 2):
            candidate = (" ".join(pending_ann) + " " + stripped).strip() if pending_ann else stripped
            m_mem = MEMBER_RE.match(candidate)
            if m_mem:
                ann = m_mem.group("ann").strip()
                rest = " ".join(m_mem.group("rest").split())
                end = m_mem.group("end")
                # Skip class/enum/interface headers already captured
                if not re.match(r"^(?:(?:with|without|inherited)\s+sharing\s+)?(?:(?:virtual|abstract)\s+)?(?:class|interface|enum)\b", rest):
                    if end == "{" and "(" not in rest and "get" not in rest and "set" not in rest:
                        pass
                    else:
                        tag = f"{ann} " if ann else ""
                        # Trim property accessor body `{ get; set; }` cleanly
                        if end == "{" and "(" not in rest:
                            rest = rest.strip()
                        indent = "  " * brace_depth
                        lines.append(f"{indent}- `{tag}{rest}`")
            pending_ann.clear()
        else:
            pending_ann.clear()

        brace_depth += raw_line.count("{") - raw_line.count("}")
        if brace_depth < 0:
            brace_depth = 0
        while current_scopes and brace_depth < current_scopes[-1][0]:
            current_scopes.pop()

    return lines


def extract_lwc_symbols(lwc_root: Path) -> list[str]:
    if not lwc_root.exists():
        return []
    out: list[str] = []
    for comp_dir in sorted(p for p in lwc_root.iterdir() if p.is_dir() and not p.name.startswith("__")):
        js_files = sorted(
            p for p in comp_dir.glob("*.js")
            if not p.name.endswith(".test.js")
        )
        comp_items: list[str] = []
        for js in js_files:
            text = js.read_text(encoding="utf-8", errors="replace")
            exports: list[str] = []
            for line in text.splitlines():
                m_exp = EXPORT_RE.match(line)
                if m_exp:
                    if m_exp.group(1):
                        exports.append(f"fn `{m_exp.group(1)}({m_exp.group(2).strip()})`")
                    elif m_exp.group(3):
                        exports.append(f"const `{m_exp.group(3)}`")
                    elif m_exp.group(4):
                        exports.append(f"class `{m_exp.group(4)}`")
                m_api = API_PROP_RE.match(line)
                if m_api:
                    exports.append(f"@api `{m_api.group(1)}`")
            if exports:
                comp_items.append(f"  - `{js.name}`: " + ", ".join(exports))
        if comp_items:
            out.append(f"- `c/{comp_dir.name}`")
            out.extend(comp_items)
    return out


def extract_custom_labels(src_root: Path) -> list[str]:
    labels: list[str] = []
    for xml_file in sorted(src_root.rglob("*.labels-meta.xml")):
        try:
            tree = ET.parse(xml_file)
            root = tree.getroot()
        except ET.ParseError:
            continue
        for elem in root.iter():
            if elem.tag.endswith("fullName") and elem.text:
                labels.append(elem.text.strip())
    return sorted(set(labels))


def matches_filters(text: str, filters: list[str]) -> bool:
    if not filters:
        return True
    low = text.lower()
    return any(f in low for f in filters)


def build_index(filters: list[str] | None = None, max_lines: int = 0) -> str:
    norm_filters = [f.lower().strip() for f in (filters or []) if f.strip()]
    filter_note = f" (filters: {', '.join(norm_filters)})" if norm_filters else " (unfiltered — pass `--filter <domain>` for task-scoped context)"
    sections: list[str] = [
        "# Workspace Symbol & Contract Index (Auto-Generated)",
        "",
        f"Generated fresh by `python scripts/generate-symbol-index.py`{filter_note}. Do not rely on stale copies; regenerate after interface edits.",
        "",
    ]

    for label, base_dir in (("Apex (`src/`)", ROOT / "src"), ("Apex Stubs (`stubs/`)", ROOT / "stubs"), ("Apex Lib (`lib/`)", ROOT / "lib")):
        if not base_dir.exists():
            continue
        cls_files = sorted(base_dir.rglob("*.cls"))
        block: list[str] = []
        for cls_path in cls_files:
            rel = cls_path.relative_to(ROOT).as_posix()
            if not matches_filters(rel, norm_filters):
                continue
            symbols = extract_apex_symbols(cls_path)
            if symbols:
                block.append(f"### `{cls_path.stem}` (`{rel}`)")
                block.extend(symbols)
        if block:
            sections.append(f"## {label}")
            sections.append("")
            sections.extend(block)
            sections.append("")

    lwc_lines = extract_lwc_symbols(ROOT / "src" / "main" / "default" / "lwc")
    if norm_filters:
        lwc_lines = [ln for ln in lwc_lines if matches_filters(ln, norm_filters)]
    if lwc_lines:
        sections.append("## LWC (`src/main/default/lwc/`)")
        sections.append("")
        sections.extend(lwc_lines)
        sections.append("")

    labels = extract_custom_labels(ROOT / "src")
    if norm_filters:
        labels = [lb for lb in labels if matches_filters(lb, norm_filters)]
    if labels:
        sections.append("## Custom Labels (`@salesforce/label/c.<Name>`)")
        sections.append("")
        sections.append(", ".join(f"`{lb}`" for lb in labels))
        sections.append("")

    rendered = "\n".join(sections).rstrip().splitlines()
    if max_lines > 0 and len(rendered) > max_lines:
        omitted = len(rendered) - max_lines
        rendered = rendered[:max_lines] + [
            "",
            f"... ({omitted} more lines truncated by --max-lines {max_lines}; narrow scope with --filter <domain>)",
        ]
    return "\n".join(rendered) + "\n"


def main() -> int:
    parser = argparse.ArgumentParser(description="Generate compact Apex/LWC/Label symbol index.")
    parser.add_argument(
        "--filter",
        action="append",
        default=[],
        help="Case-insensitive path/name filter (repeatable for multiple domains).",
    )
    parser.add_argument(
        "--max-lines",
        type=int,
        default=0,
        help="Optional hard line cap (e.g. 200) to protect task context budget.",
    )
    parser.add_argument("--out", default="", help="Optional output file path (defaults to stdout).")
    args = parser.parse_args()

    content = build_index(args.filter, args.max_lines)
    if args.out:
        out_path = Path(args.out)
        if not out_path.is_absolute():
            out_path = ROOT / out_path
        out_path.parent.mkdir(parents=True, exist_ok=True)
        out_path.write_text(content, encoding="utf-8")
    else:
        print(content, end="")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
