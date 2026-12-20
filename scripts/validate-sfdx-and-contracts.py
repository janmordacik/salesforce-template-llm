#!/usr/bin/env python3
"""Deterministic Salesforce SFDX structure, Apex<->LWC contract validator, and TS typings emitter.

Modes:
  --sfdx          Verify LWC bundle layout, .cls-meta.xml companions, and `sf project convert source`
                  completeness (zero silently dropped files).
  --contracts     Verify @salesforce/apex imports/calls match live @AuraEnabled Apex signatures & DTO
                  fields, enforce @AuraEnabled on all reachable DTO fields (including Outer.Inner),
                  enforce @AuraEnabled methods only in *Controller.cls, enforce cacheable=true for
                  @wire, block JSON.stringify on typed Apex DTO params, and catch Apex stdlib/regex
                  pitfalls (Assert.contains, unescaped String.split('|') / String.split('.')).
  --emit-typings  Generate `.sfdx/typings/lwc/apex.d.ts` (Apex controllers, reachable DTO interfaces,
                  custom labels, standard Lightning modules, and `c/*` LWC module bridges) for
                  `tsc -p tsconfig.lwc-check.json`.
  --strict        Fail even on pre-existing legacy baseline hits (default reports them as NOTE
                  while blocking 100% of new occurrences).
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass, field
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
import tempfile

ROOT = Path(__file__).resolve().parent.parent
SRC_DEFAULT = ROOT / "src" / "main" / "default"
CLASSES_DIR = SRC_DEFAULT / "classes"
LWC_DIR = SRC_DEFAULT / "lwc"
LABELS_DIR = SRC_DEFAULT / "labels"
DEFAULT_TYPINGS_OUT = ROOT / ".sfdx" / "typings" / "lwc" / "apex.d.ts"

# Pre-existing Apex static guardrail baseline (empty on current master).
LEGACY_APEX_BASELINE: dict[tuple[str, str], int] = {}

# Optional legacy DTO outer classes exempted from @AuraEnabled checks (empty by default).
LEGACY_DTO_AURA_BASELINE: set[str] = set()

APEX_PRIMITIVES = {
    "string",
    "id",
    "date",
    "datetime",
    "time",
    "blob",
    "integer",
    "long",
    "decimal",
    "double",
    "boolean",
    "void",
    "object",
    "sobject",
    "any",
}

APEX_MODIFIERS = {
    "public",
    "global",
    "private",
    "protected",
    "static",
    "final",
    "transient",
    "virtual",
    "abstract",
    "override",
    "webservice",
    "testmethod",
    "with",
    "without",
    "inherited",
    "sharing",
}


@dataclass
class ApexFieldInfo:
    name: str
    type_str: str
    aura_enabled: bool
    is_public: bool
    is_static: bool
    is_final: bool
    line: int


@dataclass
class ApexClassInfo:
    full_name: str
    outer_name: str
    inner_name: str | None
    file_rel: str
    line: int
    parent_class: str | None = None
    fields: dict[str, ApexFieldInfo] = field(default_factory=dict)


@dataclass
class AuraMethodInfo:
    class_name: str
    method_name: str
    return_type: str
    params: list[tuple[str, str]]
    cacheable: bool
    file_rel: str
    line: int


@dataclass
class ApexModel:
    classes: dict[str, ApexClassInfo] = field(default_factory=dict)
    aura_methods: dict[tuple[str, str], AuraMethodInfo] = field(default_factory=dict)
    enums: set[str] = field(default_factory=set)

    def aura_dto_fields(self) -> dict[str, dict[str, str]]:
        """Map DTO class name (Outer and Outer.Inner) -> {field_name: type_str} for @AuraEnabled fields."""
        result: dict[str, dict[str, str]] = {}
        for full_name, info in self.classes.items():
            afields = {
                fname: finfo.type_str
                for fname, finfo in info.fields.items()
                if finfo.aura_enabled and not finfo.is_static
            }
            if afields:
                result[full_name] = afields
        return result


def strip_comments(text: str) -> str:
    """Remove // and /* */ comments while preserving string literals and newlines."""
    pattern = re.compile(
        r"'(?:\\.|[^'\\])*'|\"(?:\\.|[^\"\\])*\"|`(?:\\.|[^`\\])*`|//[^\n]*|/\*[\s\S]*?\*/"
    )

    def repl(match: re.Match[str]) -> str:
        token = match.group(0)
        if token.startswith(("//", "/*")):
            return "\n" * token.count("\n")
        return token

    return pattern.sub(repl, text)


def validate_sfdx() -> list[str]:
    errors: list[str] = []

    if not SRC_DEFAULT.exists():
        return [f"MISSING_SOURCE_DIR {SRC_DEFAULT.relative_to(ROOT).as_posix()}"]

    # 1. Apex .cls <-> .cls-meta.xml pairing
    if CLASSES_DIR.exists():
        cls_files = sorted(CLASSES_DIR.glob("*.cls"))
        meta_files = sorted(CLASSES_DIR.glob("*.cls-meta.xml"))
        for cls in cls_files:
            meta = cls.with_name(cls.name + "-meta.xml")
            if not meta.exists():
                errors.append(
                    f"MISSING_APEX_META {cls.relative_to(ROOT).as_posix()} "
                    f"(expected {meta.name})"
                )
        for meta in meta_files:
            cls = meta.with_name(meta.name.removesuffix("-meta.xml"))
            if not cls.exists():
                errors.append(
                    f"ORPHAN_APEX_META {meta.relative_to(ROOT).as_posix()} "
                    f"(missing {cls.name})"
                )

    # 2. LWC bundle layout (no loose JS or loose __tests__ directly under lwc/)
    allowed_lwc_root_files = {
        "tsconfig.json",
        "tsconfig.overrides.json",
        "jsconfig.json",
        ".eslintrc.json",
    }
    expected_lwc_files: list[Path] = []
    if LWC_DIR.exists():
        for child in sorted(LWC_DIR.iterdir()):
            if child.name.startswith(".") and child.name not in allowed_lwc_root_files:
                continue
            rel = child.relative_to(ROOT).as_posix()
            if child.is_file():
                if child.name in allowed_lwc_root_files:
                    continue
                errors.append(
                    f"LOOSE_LWC_FILE {rel} "
                    f"(SFDX requires a bundle directory lwc/<name>/<name>.js + <name>.js-meta.xml)"
                )
                continue
            if child.name == "__tests__":
                errors.append(
                    f"LOOSE_LWC_TESTS_DIR {rel} "
                    f"(Jest tests must live inside lwc/<bundle>/__tests__/)"
                )
                continue
            bundle_name = child.name
            meta_file = child / f"{bundle_name}.js-meta.xml"
            entry_js = child / f"{bundle_name}.js"
            if not meta_file.exists():
                errors.append(
                    f"MISSING_LWC_META {rel} (expected {bundle_name}.js-meta.xml)"
                )
            else:
                meta_text = meta_file.read_text(encoding="utf-8")
                if "<LightningComponentBundle" not in meta_text:
                    errors.append(
                        f"INVALID_LWC_META {meta_file.relative_to(ROOT).as_posix()} "
                        f"(missing <LightningComponentBundle>)"
                    )
            if not entry_js.exists():
                errors.append(
                    f"MISSING_LWC_ENTRY_JS {rel} (expected {bundle_name}.js)"
                )
            for item in sorted(child.rglob("*")):
                if not item.is_file():
                    continue
                if "__tests__" in item.relative_to(child).parts:
                    continue
                if item.suffix in {".js", ".html", ".css", ".svg"} or item.name.endswith("-meta.xml"):
                    expected_lwc_files.append(item)

    # 3. `sf project convert source` round-trip verification
    sf_bin = shutil.which("sf") or shutil.which("sf.cmd")
    if not sf_bin:
        errors.append("MISSING_SF_CLI: `sf` CLI not found on PATH for source conversion check")
        return errors

    with tempfile.TemporaryDirectory(prefix="sfdx_validate_") as tmp:
        cmd = [
            sf_bin,
            "project",
            "convert",
            "source",
            "--source-dir",
            str(SRC_DEFAULT),
            "--output-dir",
            tmp,
        ]
        proc = subprocess.run(cmd, cwd=str(ROOT), capture_output=True, text=True, check=False)
        if proc.returncode != 0:
            detail = (proc.stderr or proc.stdout).strip().splitlines()[:6]
            errors.append("SFDX_CONVERT_FAILED: " + " | ".join(detail))
            return errors

        tmp_root = Path(tmp)
        converted = {
            p.relative_to(tmp_root).as_posix()
            for p in tmp_root.rglob("*")
            if p.is_file()
        }

        if CLASSES_DIR.exists():
            for cls in sorted(CLASSES_DIR.glob("*.cls")):
                expected = f"classes/{cls.name}"
                if expected not in converted:
                    errors.append(
                        f"SFDX_DROPPED_CLASS {cls.relative_to(ROOT).as_posix()} "
                        f"(missing {expected} in converted output)"
                    )

        for lwc_file in expected_lwc_files:
            rel_lwc = lwc_file.relative_to(SRC_DEFAULT).as_posix()
            if rel_lwc not in converted:
                errors.append(
                    f"SFDX_DROPPED_LWC {lwc_file.relative_to(ROOT).as_posix()} "
                    f"(missing {rel_lwc} in converted output)"
                )

        if LABELS_DIR.exists() and list(LABELS_DIR.glob("*.labels-meta.xml")):
            if not any(name.startswith("labels/") and name.endswith(".labels") for name in converted):
                errors.append("SFDX_DROPPED_LABELS: custom labels were not converted to labels/*.labels")

    return errors


def split_top_level(text: str, sep: str = ",") -> list[str]:
    """Split text on `sep` only at bracket depth 0 (outside (), {}, [], <> and strings)."""
    parts: list[str] = []
    depth = 0
    in_quote: str | None = None
    escaped = False
    start = 0
    for idx, ch in enumerate(text):
        if in_quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
        elif ch in "([{<":
            depth += 1
        elif ch in ")]}>":
            depth = max(0, depth - 1)
        elif ch == sep and depth == 0:
            parts.append(text[start:idx])
            start = idx + 1
    parts.append(text[start:])
    return parts


def find_matching_delim(text: str, open_idx: int, open_ch: str, close_ch: str) -> int:
    """Return index of matching close_ch for open_ch at open_idx, or -1 if unmatched."""
    if open_idx < 0 or open_idx >= len(text) or text[open_idx] != open_ch:
        return -1
    depth = 0
    in_quote: str | None = None
    escaped = False
    for idx in range(open_idx, len(text)):
        ch = text[idx]
        if in_quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
            continue
        if ch in ("'", '"', "`"):
            in_quote = ch
        elif ch == open_ch:
            depth += 1
        elif ch == close_ch:
            depth -= 1
            if depth == 0:
                return idx
    return -1


def extract_balanced(text: str, open_idx: int, open_ch: str, close_ch: str) -> str | None:
    """Return substring inside balanced open_ch..close_ch starting at open_idx."""
    end_idx = find_matching_delim(text, open_idx, open_ch, close_ch)
    if end_idx == -1:
        return None
    return text[open_idx + 1 : end_idx]


def skip_initializer_to_semicolon(text: str, start_idx: int, limit: int) -> int:
    """Skip from '=' to the statement-terminating ';' at (), {}, [] depth 0."""
    depth = 0
    in_quote: str | None = None
    escaped = False
    idx = start_idx
    while idx < limit:
        ch = text[idx]
        if in_quote:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == in_quote:
                in_quote = None
        else:
            if ch in ("'", '"', "`"):
                in_quote = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth = max(0, depth - 1)
            elif ch == ";" and depth == 0:
                return idx + 1
        idx += 1
    return limit


def strip_leading_apex_modifiers(head: str) -> tuple[set[str], str]:
    """Consume leading Apex modifiers and return (modifiers_lower, remainder)."""
    mods: set[str] = set()
    rest = head.strip()
    while rest:
        m = re.match(r"^([A-Za-z_]\w*)\b\s*", rest)
        if not m:
            break
        word = m.group(1).lower()
        if word in APEX_MODIFIERS:
            mods.add(word)
            rest = rest[m.end() :]
        else:
            break
    return mods, rest.strip()


def parse_apex_params(params_raw: str) -> list[tuple[str, str]]:
    """Parse Apex method parameter list into [(type_str, param_name), ...]."""
    params: list[tuple[str, str]] = []
    if not params_raw.strip():
        return params
    for chunk in split_top_level(params_raw, ","):
        cleaned = re.sub(r"^\s*final\s+", "", chunk.strip(), flags=re.IGNORECASE)
        if not cleaned:
            continue
        parts = cleaned.rsplit(None, 1)
        if len(parts) == 2:
            ptype = re.sub(r"\s+", " ", parts[0]).strip()
            pname = parts[1].strip()
            params.append((ptype, pname))
    return params


TOP_CLASS_DECL_RE = re.compile(
    r"\b(?:public|global|private)\s+(?:(?:with|without|inherited)\s+sharing\s+)?"
    r"(?:virtual\s+|abstract\s+)?class\s+(\w+)(?:\s+extends\s+([\w.]+))?[^{;]*\{",
    re.IGNORECASE,
)
NESTED_CLASS_RE = re.compile(
    r"\bclass\s+(\w+)(?:\s+extends\s+([\w.]+))?\b",
    re.IGNORECASE,
)
NESTED_ENUM_OR_IFACE_RE = re.compile(
    r"\b(enum|interface)\s+(\w+)\b",
    re.IGNORECASE,
)
AURA_ANN_RE = re.compile(r"^@AuraEnabled(?:\s*\(([^)]*)\))?$", re.IGNORECASE)


def _parse_class_body(
    raw: str,
    body_start: int,
    body_end: int,
    cls_info: ApexClassInfo,
    model: ApexModel,
) -> None:
    """Brace-balanced member parser for a single Apex class body."""
    i = body_start
    annotations: list[str] = []

    while i < body_end:
        # Skip whitespace and stray semicolons
        while i < body_end and raw[i] in " \t\r\n;":
            i += 1
        if i >= body_end:
            break

        # Collect @Annotations attached to the next declaration
        if raw[i] == "@":
            m_ann = re.match(r"@[A-Za-z_]\w*", raw[i:body_end])
            if m_ann:
                ann_end = i + m_ann.end()
                j = ann_end
                while j < body_end and raw[j] in " \t\r\n":
                    j += 1
                if j < body_end and raw[j] == "(":
                    close_p = find_matching_delim(raw, j, "(", ")")
                    if close_p != -1 and close_p < body_end:
                        annotations.append(raw[i : close_p + 1])
                        i = close_p + 1
                        continue
                annotations.append(raw[i:ann_end])
                i = ann_end
                continue

        decl_start = i
        angle_depth = 0
        in_quote: str | None = None
        escaped = False
        pos = i
        delim = ""
        while pos < body_end:
            ch = raw[pos]
            if in_quote:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = None
            else:
                if ch in ("'", '"', "`"):
                    in_quote = ch
                elif ch == "<":
                    angle_depth += 1
                elif ch == ">":
                    angle_depth = max(0, angle_depth - 1)
                elif angle_depth == 0 and ch in ";={(":
                    delim = ch
                    break
            pos += 1

        if not delim:
            break

        head = re.sub(r"\s+", " ", raw[decl_start:pos]).strip()
        decl_line = raw[:decl_start].count("\n") + 1

        # 1. Nested class declaration
        if delim == "{":
            m_nested = NESTED_CLASS_RE.search(head)
            if m_nested:
                close_brace = find_matching_delim(raw, pos, "{", "}")
                if close_brace == -1:
                    break
                inner_name = m_nested.group(1)
                parent_cls = m_nested.group(2)
                inner_full = f"{cls_info.outer_name}.{inner_name}"
                inner_info = ApexClassInfo(
                    full_name=inner_full,
                    outer_name=cls_info.outer_name,
                    inner_name=inner_name,
                    file_rel=cls_info.file_rel,
                    line=decl_line,
                    parent_class=parent_cls,
                )
                model.classes[inner_full] = inner_info
                _parse_class_body(raw, pos + 1, close_brace, inner_info, model)
                i = close_brace + 1
                annotations = []
                continue

            m_ei = NESTED_ENUM_OR_IFACE_RE.search(head)
            if m_ei:
                close_brace = find_matching_delim(raw, pos, "{", "}")
                if close_brace == -1:
                    break
                kind, ename = m_ei.group(1).lower(), m_ei.group(2)
                if kind == "enum":
                    model.enums.add(f"{cls_info.outer_name}.{ename}")
                i = close_brace + 1
                annotations = []
                continue

            # Static or instance initializer block
            if not head or head.lower() == "static":
                close_brace = find_matching_delim(raw, pos, "{", "}")
                if close_brace == -1:
                    break
                i = close_brace + 1
                annotations = []
                continue

        # 2. Method or constructor declaration
        if delim == "(":
            close_paren = find_matching_delim(raw, pos, "(", ")")
            if close_paren == -1:
                break
            params_raw = raw[pos + 1 : close_paren]
            j = close_paren + 1
            while j < body_end and raw[j] in " \t\r\n":
                j += 1
            if j < body_end and raw[j] == "{":
                close_body = find_matching_delim(raw, j, "{", "}")
                next_i = close_body + 1 if close_body != -1 else body_end
            elif j < body_end and raw[j] == ";":
                next_i = j + 1
            else:
                next_i = j

            aura_ann = next((a for a in annotations if AURA_ANN_RE.match(a.strip())), None)
            if aura_ann is not None:
                m_aura = AURA_ANN_RE.match(aura_ann.strip())
                ann_args = (m_aura.group(1) or "") if m_aura else ""
                cacheable = bool(re.search(r"cacheable\s*=\s*true", ann_args, re.IGNORECASE))
                _mods, sig_rest = strip_leading_apex_modifiers(head)
                sig_parts = sig_rest.rsplit(None, 1)
                if len(sig_parts) == 2:
                    ret_type = re.sub(r"\s+", " ", sig_parts[0]).strip()
                    method_name = sig_parts[1].strip()
                    model.aura_methods[(cls_info.full_name, method_name)] = AuraMethodInfo(
                        class_name=cls_info.full_name,
                        method_name=method_name,
                        return_type=ret_type,
                        params=parse_apex_params(params_raw),
                        cacheable=cacheable,
                        file_rel=cls_info.file_rel,
                        line=decl_line,
                    )

            i = next_i
            annotations = []
            continue

        # 3. Field or property declaration (`;`, `= ...;`, or `{ get; set; }`)
        if delim == "=":
            next_i = skip_initializer_to_semicolon(raw, pos + 1, body_end)
        elif delim == "{":
            close_brace = find_matching_delim(raw, pos, "{", "}")
            next_i = close_brace + 1 if close_brace != -1 else body_end
        else:
            next_i = pos + 1

        mods, field_rest = strip_leading_apex_modifiers(head)
        is_aura = any(AURA_ANN_RE.match(a.strip()) for a in annotations)
        is_public = ("public" in mods) or ("global" in mods)
        is_static = "static" in mods
        is_final = "final" in mods

        if field_rest:
            chunks = split_top_level(field_rest, ",")
            first_parts = chunks[0].strip().rsplit(None, 1)
            if len(first_parts) == 2:
                ftype = re.sub(r"\s+", " ", first_parts[0]).strip()
                fnames = [first_parts[1].strip()]
                for extra in chunks[1:]:
                    ename = extra.strip()
                    if re.fullmatch(r"[A-Za-z_]\w*", ename):
                        fnames.append(ename)
                for fname in fnames:
                    if re.fullmatch(r"[A-Za-z_]\w*", fname):
                        cls_info.fields[fname] = ApexFieldInfo(
                            name=fname,
                            type_str=ftype,
                            aura_enabled=is_aura,
                            is_public=is_public,
                            is_static=is_static,
                            is_final=is_final,
                            line=decl_line,
                        )

        i = next_i
        annotations = []


def parse_apex_model(
    classes_dir: Path | None = None,
    root: Path | None = None,
) -> ApexModel:
    """Parse all Apex classes (top-level + nested DTOs) and @AuraEnabled methods."""
    cdir = classes_dir if classes_dir is not None else CLASSES_DIR
    repo_root = root if root is not None else ROOT
    model = ApexModel()

    if not cdir.exists():
        return model

    for cls_path in sorted(cdir.glob("*.cls")):
        raw = strip_comments(cls_path.read_text(encoding="utf-8"))
        try:
            file_rel = cls_path.relative_to(repo_root).as_posix()
        except ValueError:
            file_rel = cls_path.as_posix()

        # Check top-level enum first
        m_top_enum = re.search(
            r"\b(?:public|global)\s+enum\s+(\w+)\s*\{",
            raw,
            re.IGNORECASE,
        )
        m_class = TOP_CLASS_DECL_RE.search(raw)
        if m_top_enum and (not m_class or m_top_enum.start() < m_class.start()):
            model.enums.add(m_top_enum.group(1))
            continue
        if not m_class:
            continue

        outer_name = m_class.group(1)
        parent_cls = m_class.group(2)
        open_brace = m_class.end() - 1
        close_brace = find_matching_delim(raw, open_brace, "{", "}")
        if close_brace == -1:
            continue

        outer_line = raw[: m_class.start()].count("\n") + 1
        outer_info = ApexClassInfo(
            full_name=outer_name,
            outer_name=outer_name,
            inner_name=None,
            file_rel=file_rel,
            line=outer_line,
            parent_class=parent_cls,
        )
        model.classes[outer_name] = outer_info
        _parse_class_body(raw, open_brace + 1, close_brace, outer_info, model)

    return model


def unwrap_apex_type_atoms(type_str: str) -> list[str]:
    """Extract all leaf type tokens from an Apex type expression (unwrapping List/Set/Map/[])."""
    cleaned = re.sub(r"\s+", "", type_str.strip())
    if not cleaned:
        return []
    while cleaned.endswith("[]"):
        cleaned = cleaned[:-2]
    m_gen = re.match(r"^([A-Za-z_][\w.]*)<(.+)>$", cleaned)
    if m_gen:
        outer = m_gen.group(1)
        inner = m_gen.group(2)
        atoms: list[str] = []
        if outer.lower() not in {"list", "set", "map"}:
            atoms.append(outer)
        for arg in split_top_level(inner, ","):
            atoms.extend(unwrap_apex_type_atoms(arg))
        return atoms
    return [cleaned]


def resolve_dto_class_name(
    type_atom: str,
    outer_class: str,
    classes: dict[str, ApexClassInfo],
) -> str | None:
    """Resolve a single Apex type identifier (qualified or unqualified) to a known ApexClassInfo key."""
    cleaned = type_atom.strip()
    if not cleaned or cleaned.lower() in APEX_PRIMITIVES:
        return None
    # Prefer qualified Outer.Inner when inside `outer_class`
    if "." not in cleaned and outer_class:
        qualified = f"{outer_class}.{cleaned}"
        if qualified in classes:
            return qualified
    if cleaned in classes:
        return cleaned
    # Case-insensitive fallback (Apex is case-insensitive)
    lower_map = {k.lower(): k for k in classes}
    if "." not in cleaned and outer_class:
        q_low = f"{outer_class}.{cleaned}".lower()
        if q_low in lower_map:
            return lower_map[q_low]
    return lower_map.get(cleaned.lower())


def unwrap_collection_element_type(type_str: str) -> tuple[bool, str]:
    """Return (is_list_or_set, element_type_str) for List<T>/Set<T>/T[] else (False, type_str)."""
    cleaned = re.sub(r"\s+", "", type_str.strip())
    if cleaned.endswith("[]"):
        return True, cleaned[:-2]
    m = re.match(r"^(?:list|set)<(.+)>$", cleaned, re.IGNORECASE)
    if m:
        return True, m.group(1).strip()
    return False, cleaned


def validate_apex_aura_graph(
    model: ApexModel,
    *,
    strict: bool = False,
) -> tuple[list[str], list[str], set[str]]:
    """Validate @AuraEnabled controller placement and recursive DTO field @AuraEnabled coverage.

    Returns (errors, notes, reachable_dto_names).
    """
    errors: list[str] = []
    notes: list[str] = []

    # 1. @AuraEnabled methods must live only in *Controller classes
    queue: list[tuple[str, str]] = []  # (dto_full_name, entry_source)
    for (cls_name, method_name), minfo in sorted(model.aura_methods.items()):
        if not cls_name.endswith("Controller"):
            errors.append(
                f"AURA_METHOD_OUTSIDE_CONTROLLER {minfo.file_rel}:{minfo.line}: "
                f"{cls_name}.{method_name} has @AuraEnabled outside a *Controller class"
            )
        source_label = f"{cls_name}.{method_name}"
        type_exprs = [minfo.return_type] + [ptype for ptype, _pname in minfo.params]
        for expr in type_exprs:
            for atom in unwrap_apex_type_atoms(expr):
                resolved = resolve_dto_class_name(atom, cls_name, model.classes)
                if resolved:
                    queue.append((resolved, source_label))

    # 2. BFS across reachable DTO classes (including inheritance and nested DTO fields)
    reachable: set[str] = set()
    baseline_hits_by_outer: dict[str, int] = {}

    while queue:
        dto_name, source_label = queue.pop(0)
        if dto_name in reachable:
            continue
        reachable.add(dto_name)
        cls_info = model.classes[dto_name]

        if cls_info.parent_class:
            parent_resolved = resolve_dto_class_name(
                cls_info.parent_class, cls_info.outer_name, model.classes
            )
            if parent_resolved and parent_resolved not in reachable:
                queue.append((parent_resolved, source_label))

        for finfo in cls_info.fields.values():
            if not finfo.is_public or finfo.is_static or finfo.is_final:
                continue
            if not finfo.aura_enabled:
                if not strict and cls_info.outer_name in LEGACY_DTO_AURA_BASELINE:
                    baseline_hits_by_outer[cls_info.outer_name] = (
                        baseline_hits_by_outer.get(cls_info.outer_name, 0) + 1
                    )
                else:
                    errors.append(
                        f"MISSING_AURA_ENABLED_ON_DTO_FIELD {cls_info.file_rel}:{finfo.line}: "
                        f"{cls_info.full_name}.{finfo.name} ({finfo.type_str}) is reachable from "
                        f"@AuraEnabled {source_label} but lacks @AuraEnabled "
                        f"(Aura JSON serialization silently drops this field)"
                    )
            for atom in unwrap_apex_type_atoms(finfo.type_str):
                child = resolve_dto_class_name(atom, cls_info.outer_name, model.classes)
                if child and child not in reachable:
                    queue.append((child, source_label))

    for outer_name, count in sorted(baseline_hits_by_outer.items()):
        notes.append(
            f"LEGACY_BASELINE MISSING_AURA_ENABLED_ON_DTO_FIELD {outer_name} "
            f"({count} pre-existing field(s) tracked by pending task 20261202234000)"
        )

    return errors, notes, reachable


def parse_js_object_entries(obj_body: str) -> list[tuple[str, str]]:
    """Parse top-level key: value (or shorthand key) pairs from a JS object literal body."""
    entries: list[tuple[str, str]] = []
    for raw_item in split_top_level(obj_body, ","):
        item = raw_item.strip()
        if not item or item.startswith("..."):
            continue
        colon_idx = -1
        depth = 0
        in_quote: str | None = None
        escaped = False
        for i, ch in enumerate(item):
            if in_quote:
                if escaped:
                    escaped = False
                elif ch == "\\":
                    escaped = True
                elif ch == in_quote:
                    in_quote = None
                continue
            if ch in ("'", '"', "`"):
                in_quote = ch
            elif ch in "([{":
                depth += 1
            elif ch in ")]}":
                depth = max(0, depth - 1)
            elif ch == ":" and depth == 0:
                colon_idx = i
                break
        if colon_idx == -1:
            if re.fullmatch(r"[A-Za-z_$][\w$]*", item):
                entries.append((item, item))
        else:
            key = item[:colon_idx].strip().strip("'\"")
            val = item[colon_idx + 1 :].strip()
            if key and not key.startswith("["):
                entries.append((key, val))
    return entries


APEX_IMPORT_RE = re.compile(
    r"import\s+([A-Za-z_$][\w$]*)\s+from\s+['\"]@salesforce/apex/([A-Za-z_]\w*)\.([A-Za-z_]\w*)['\"]"
)
CONST_OBJ_RE = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*\{")
CONST_ARR_RE = re.compile(r"\b(?:const|let|var)\s+([A-Za-z_$][\w$]*)\s*=\s*\[")


def collect_local_object_literals(js_code: str) -> dict[str, list[tuple[str, str]]]:
    """Collect simple `const foo = { ... }` object literals declared in the file."""
    result: dict[str, list[tuple[str, str]]] = {}
    for m in CONST_OBJ_RE.finditer(js_code):
        var_name = m.group(1)
        body = extract_balanced(js_code, m.end() - 1, "{", "}")
        if body is not None:
            result[var_name] = parse_js_object_entries(body)
    return result


def collect_local_array_literals(js_code: str) -> dict[str, list[str]]:
    """Collect simple `const items = [ ... ]` array literal element expressions."""
    result: dict[str, list[str]] = {}
    for m in CONST_ARR_RE.finditer(js_code):
        var_name = m.group(1)
        body = extract_balanced(js_code, m.end() - 1, "[", "]")
        if body is not None:
            result[var_name] = [item.strip() for item in split_top_level(body, ",") if item.strip()]
    return result


def _validate_dto_object_entries(
    rel: str,
    dto_name: str,
    entries: list[tuple[str, str]],
    model: ApexModel,
    dto_fields: dict[str, dict[str, str]],
    local_objs: dict[str, list[tuple[str, str]]],
    local_arrs: dict[str, list[str]],
    errors: list[str],
) -> None:
    allowed = dto_fields.get(dto_name)
    if not allowed:
        return
    cls_info = model.classes.get(dto_name)
    outer_ctx = cls_info.outer_name if cls_info else ""
    for dkey, dval in entries:
        if dkey not in allowed:
            errors.append(
                f"UNKNOWN_DTO_FIELD {rel}: '{dkey}' is not an @AuraEnabled "
                f"field on Apex DTO {dto_name} (allowed: {sorted(allowed)})"
            )
            continue
        field_type = allowed[dkey]
        if field_type.lower() == "boolean" and re.fullmatch(r"['\"][^'\"]*['\"]", dval):
            errors.append(
                f"DTO_BOOLEAN_STRING_LITERAL {rel}: {dto_name}.{dkey} is "
                f"Apex Boolean, got string literal {dval}"
            )
            continue
        _validate_dto_value(
            rel, field_type, outer_ctx, dval, model, dto_fields, local_objs, local_arrs, errors
        )


def _validate_dto_value(
    rel: str,
    apex_type: str,
    outer_ctx: str,
    val: str,
    model: ApexModel,
    dto_fields: dict[str, dict[str, str]],
    local_objs: dict[str, list[tuple[str, str]]],
    local_arrs: dict[str, list[str]],
    errors: list[str],
) -> None:
    is_list, elem_type = unwrap_collection_element_type(apex_type)
    resolved_dto = resolve_dto_class_name(elem_type, outer_ctx, model.classes)
    if not resolved_dto or resolved_dto not in dto_fields:
        return

    if is_list:
        elems: list[str] | None = None
        if val.startswith("["):
            inner_arr = extract_balanced(val, 0, "[", "]")
            if inner_arr is not None:
                elems = [item.strip() for item in split_top_level(inner_arr, ",") if item.strip()]
        elif re.fullmatch(r"[A-Za-z_$][\w$]*", val) and val in local_arrs:
            elems = local_arrs[val]

        if elems is not None:
            for elem in elems:
                nested_entries: list[tuple[str, str]] | None = None
                if elem.startswith("{"):
                    inner = extract_balanced(elem, 0, "{", "}")
                    if inner is not None:
                        nested_entries = parse_js_object_entries(inner)
                elif re.fullmatch(r"[A-Za-z_$][\w$]*", elem) and elem in local_objs:
                    nested_entries = local_objs[elem]
                if nested_entries is not None:
                    _validate_dto_object_entries(
                        rel, resolved_dto, nested_entries, model, dto_fields, local_objs, local_arrs, errors
                    )
        return

    nested_entries = None
    if val.startswith("{"):
        inner = extract_balanced(val, 0, "{", "}")
        if inner is not None:
            nested_entries = parse_js_object_entries(inner)
    elif re.fullmatch(r"[A-Za-z_$][\w$]*", val) and val in local_objs:
        nested_entries = local_objs[val]

    if nested_entries is not None:
        _validate_dto_object_entries(
            rel, resolved_dto, nested_entries, model, dto_fields, local_objs, local_arrs, errors
        )


def validate_lwc_apex_contracts(
    model: ApexModel,
    *,
    lwc_dir: Path | None = None,
    root: Path | None = None,
) -> list[str]:
    errors: list[str] = []
    ldir = lwc_dir if lwc_dir is not None else LWC_DIR
    repo_root = root if root is not None else ROOT
    if not ldir.exists():
        return errors

    dto_fields = model.aura_dto_fields()

    for js_path in sorted(ldir.rglob("*.js")):
        if "__tests__" in js_path.parts:
            continue
        try:
            rel = js_path.relative_to(repo_root).as_posix()
        except ValueError:
            rel = js_path.as_posix()
        code = strip_comments(js_path.read_text(encoding="utf-8"))
        local_objs = collect_local_object_literals(code)
        local_arrs = collect_local_array_literals(code)

        imports: dict[str, tuple[str, str]] = {}
        for m in APEX_IMPORT_RE.finditer(code):
            ident, cls_name, method_name = m.group(1), m.group(2), m.group(3)
            imports[ident] = (cls_name, method_name)
            if (cls_name, method_name) not in model.aura_methods:
                errors.append(
                    f"UNKNOWN_APEX_IMPORT {rel}: @salesforce/apex/{cls_name}.{method_name} "
                    f"not found as @AuraEnabled method in src/main/default/classes/"
                )

        for ident, (cls_name, method_name) in imports.items():
            minfo = model.aura_methods.get((cls_name, method_name))
            if minfo is None:
                continue
            param_map = {pname: ptype for ptype, pname in minfo.params}

            # Check @wire(ident, ...) requires @AuraEnabled(cacheable=true)
            wire_any_pat = re.compile(rf"@wire\s*\(\s*{re.escape(ident)}\b", re.MULTILINE)
            if wire_any_pat.search(code) and not minfo.cacheable:
                errors.append(
                    f"WIRE_REQUIRES_CACHEABLE {rel}: @wire({cls_name}.{method_name}) requires "
                    f"@AuraEnabled(cacheable=true) on {cls_name}.{method_name}"
                )

            # Match imperative calls `ident({ ... })` and `@wire(ident, { ... })`
            call_patterns = [
                re.compile(rf"(?<!\.)\b{re.escape(ident)}\s*\(\s*\{{", re.MULTILINE),
                re.compile(rf"@wire\s*\(\s*{re.escape(ident)}\s*,\s*\{{", re.MULTILINE),
            ]
            for pat in call_patterns:
                for cm in pat.finditer(code):
                    brace_idx = cm.end() - 1
                    arg_body = extract_balanced(code, brace_idx, "{", "}")
                    if arg_body is None:
                        continue
                    for key, val in parse_js_object_entries(arg_body):
                        if key not in param_map:
                            errors.append(
                                f"UNKNOWN_APEX_PARAM {rel}: {cls_name}.{method_name} has no param "
                                f"'{key}' (expected: {sorted(param_map)})"
                            )
                            continue
                        ptype = param_map[key]
                        if ptype.lower() != "string" and "JSON.stringify(" in val:
                            errors.append(
                                f"JSON_STRINGIFY_FOR_TYPED_PARAM {rel}: {cls_name}.{method_name} "
                                f"param '{key}' is Apex '{ptype}', not String — pass a plain JS object"
                            )
                        _validate_dto_value(
                            rel, ptype, cls_name, val, model, dto_fields, local_objs, local_arrs, errors
                        )

    return errors


ASSERT_CONTAINS_RE = re.compile(r"\bAssert\.contains\s*\(")
UNESCAPED_SPLIT_RE = re.compile(r"(?:\.split|Pattern\.compile)\(\s*'(?:[|.$^*+?])'\s*\)")
INVALID_ACCESS_MODE_RE = re.compile(r"\bAccessMode\.")
FORBIDDEN_PMD_SUPPRESSION_RE = re.compile(
    r"@SuppressWarnings\s*\([^)]*\b(?:PMD\.)?"
    r"(?:CyclomaticComplexity|CognitiveComplexity|NcssCount|"
    r"ExcessiveParameterList|AvoidBooleanMethodParameters|ExcessiveMethodLength)\b",
    re.IGNORECASE,
)
APEX_LABEL_RE = re.compile(r"\b(?:System\.)?Label\.([A-Za-z_]\w*)\b")
LWC_LABEL_IMPORT_RE = re.compile(r"['\"]@salesforce/label/c\.([A-Za-z_]\w*)['\"]")
XML_LABEL_FULLNAME_RE = re.compile(r"<fullName>\s*([^<\s]+)\s*</fullName>")


def validate_apex_static_guardrails(
    strict: bool,
    *,
    classes_dir: Path | None = None,
    root: Path | None = None,
) -> tuple[list[str], list[str]]:
    """Check Apex files for non-existent stdlib calls, invalid enums, unescaped regex splits, and forbidden PMD suppressions."""
    errors: list[str] = []
    notes: list[str] = []
    cdir = classes_dir if classes_dir is not None else CLASSES_DIR
    repo_root = root if root is not None else ROOT
    if not cdir.exists():
        return errors, notes

    hints = {
        "APEX_ASSERT_CONTAINS": "use Assert.isTrue(str.contains(...))",
        "APEX_UNESCAPED_SPLIT": "Apex String.split/Pattern.compile takes a regex — escape metacharacters e.g. '\\\\|'",
        "APEX_INVALID_ACCESS_MODE": "AccessMode does not exist in Apex — use AccessLevel.USER_MODE or AccessLevel.SYSTEM_MODE",
        "APEX_FORBIDDEN_PMD_SUPPRESSION": "refactor complex/long methods instead of suppressing PMD complexity or parameter rules",
    }

    for cls_path in sorted(cdir.glob("*.cls")):
        raw_lines = strip_comments(cls_path.read_text(encoding="utf-8")).splitlines()
        try:
            rel = cls_path.relative_to(repo_root).as_posix()
        except ValueError:
            rel = cls_path.as_posix()

        hits_by_rule: dict[str, list[tuple[int, str]]] = {
            "APEX_ASSERT_CONTAINS": [],
            "APEX_UNESCAPED_SPLIT": [],
            "APEX_INVALID_ACCESS_MODE": [],
            "APEX_FORBIDDEN_PMD_SUPPRESSION": [],
        }
        for lineno, line in enumerate(raw_lines, 1):
            if ASSERT_CONTAINS_RE.search(line):
                hits_by_rule["APEX_ASSERT_CONTAINS"].append((lineno, line.strip()))
            if UNESCAPED_SPLIT_RE.search(line):
                hits_by_rule["APEX_UNESCAPED_SPLIT"].append((lineno, line.strip()))
            if INVALID_ACCESS_MODE_RE.search(line):
                hits_by_rule["APEX_INVALID_ACCESS_MODE"].append((lineno, line.strip()))
            if FORBIDDEN_PMD_SUPPRESSION_RE.search(line):
                hits_by_rule["APEX_FORBIDDEN_PMD_SUPPRESSION"].append((lineno, line.strip()))

        for rule, hits in hits_by_rule.items():
            if not hits:
                continue
            baseline_allowed = 0 if strict else LEGACY_APEX_BASELINE.get((cls_path.name, rule), 0)
            if len(hits) <= baseline_allowed:
                notes.append(
                    f"LEGACY_BASELINE {rule} {rel} ({len(hits)} pre-existing hit(s))"
                )
            else:
                hint = hints[rule]
                for lineno, snippet in hits:
                    errors.append(f"{rule} {rel}:{lineno}: {snippet} ({hint})")

    return errors, notes


def collect_defined_custom_labels(labels_dir: Path | None = None) -> set[str]:
    """Return sorted set of Custom Label fullNames from labels/*.labels-meta.xml."""
    ldir = labels_dir if labels_dir is not None else LABELS_DIR
    defined: set[str] = set()
    if ldir.exists():
        for xml_path in sorted(ldir.glob("*.labels-meta.xml")):
            xml_text = xml_path.read_text(encoding="utf-8")
            defined.update(XML_LABEL_FULLNAME_RE.findall(xml_text))
    return defined


def validate_custom_labels_cross_check(
    *,
    classes_dir: Path | None = None,
    lwc_dir: Path | None = None,
    labels_dir: Path | None = None,
    root: Path | None = None,
) -> list[str]:
    """Verify every Apex Label.<name> and LWC @salesforce/label/c.<name> exists in labels XML."""
    errors: list[str] = []
    cdir = classes_dir if classes_dir is not None else CLASSES_DIR
    lwdir = lwc_dir if lwc_dir is not None else LWC_DIR
    repo_root = root if root is not None else ROOT
    defined = collect_defined_custom_labels(labels_dir)

    if cdir.exists():
        for cls_path in sorted(cdir.glob("*.cls")):
            try:
                rel = cls_path.relative_to(repo_root).as_posix()
            except ValueError:
                rel = cls_path.as_posix()
            code = strip_comments(cls_path.read_text(encoding="utf-8"))
            for lineno, line in enumerate(code.splitlines(), 1):
                for m in APEX_LABEL_RE.finditer(line):
                    key = m.group(1)
                    if key not in defined:
                        errors.append(
                            f"UNKNOWN_APEX_LABEL {rel}:{lineno}: Label.{key} not found in src/main/default/labels/*.labels-meta.xml"
                        )

    if lwdir.exists():
        for js_path in sorted(lwdir.rglob("*.js")):
            if "__tests__" in js_path.parts:
                continue
            try:
                rel = js_path.relative_to(repo_root).as_posix()
            except ValueError:
                rel = js_path.as_posix()
            code = strip_comments(js_path.read_text(encoding="utf-8"))
            for lineno, line in enumerate(code.splitlines(), 1):
                for m in LWC_LABEL_IMPORT_RE.finditer(line):
                    key = m.group(1)
                    if key not in defined:
                        errors.append(
                            f"UNKNOWN_LWC_LABEL {rel}:{lineno}: @salesforce/label/c.{key} not found in src/main/default/labels/*.labels-meta.xml"
                        )

    return errors


BACKTICK_MEMBER_RE = re.compile(r"`([A-Z][A-Za-z0-9_]*)\.([a-z][A-Za-z0-9_]*)`")
TASK_STATE_RE = re.compile(r"^- state:\s*(\S+)", re.MULTILINE)


def validate_spec_contract_drift(model: ApexModel) -> list[str]:
    """Catch stale READY/IN_PROGRESS task specs drifting from live src/ contracts."""
    errors: list[str] = []
    dto_fields = model.aura_dto_fields()
    aura_classes = {cls for cls, _ in model.aura_methods}

    targets: list[Path] = []
    for folder in (ROOT / "tasks" / "todo", ROOT / "tasks" / "active"):
        if folder.exists():
            for md in sorted(folder.glob("*.md")):
                text = md.read_text(encoding="utf-8")
                m = TASK_STATE_RE.search(text)
                if m and m.group(1) in {"READY", "IN_PROGRESS"}:
                    targets.append(md)

    for path in targets:
        rel = path.relative_to(ROOT).as_posix()
        text = path.read_text(encoding="utf-8")
        lines = text.splitlines()
        for lineno, line in enumerate(lines, 1):
            for m in BACKTICK_MEMBER_RE.finditer(line):
                cls_name, member = m.group(1), m.group(2)
                if member in {"cls", "js", "html", "xml"}:
                    continue
                if cls_name in aura_classes and (cls_name, member) not in model.aura_methods:
                    allowed = sorted(meth for c, meth in model.aura_methods if c == cls_name)
                    errors.append(
                        f"SPEC_CONTRACT_DRIFT {rel}:{lineno}: `{cls_name}.{member}` not found "
                        f"as @AuraEnabled on live {cls_name}.cls (live: {allowed})"
                    )
                elif cls_name in dto_fields and member not in dto_fields[cls_name]:
                    errors.append(
                        f"SPEC_CONTRACT_DRIFT {rel}:{lineno}: `{cls_name}.{member}` not found "
                        f"as @AuraEnabled field on live {cls_name}.cls (live: {sorted(dto_fields[cls_name])})"
                    )

    return errors


def apex_type_to_ts(
    type_str: str,
    outer_class: str,
    model: ApexModel,
    emitted_dtos: set[str],
) -> str:
    """Convert an Apex type expression to a TypeScript type expression."""
    cleaned = re.sub(r"\s+", "", type_str.strip())
    if not cleaned:
        return "any"
    if cleaned.endswith("[]"):
        inner_ts = apex_type_to_ts(cleaned[:-2], outer_class, model, emitted_dtos)
        return f"({inner_ts})[]" if " " in inner_ts or "|" in inner_ts else f"{inner_ts}[]"

    m_gen = re.match(r"^([A-Za-z_][\w.]*)<(.+)>$", cleaned)
    if m_gen:
        outer = m_gen.group(1).lower()
        args = split_top_level(m_gen.group(2), ",")
        if outer in {"list", "set"} and len(args) == 1:
            inner_ts = apex_type_to_ts(args[0], outer_class, model, emitted_dtos)
            return f"({inner_ts})[]" if " " in inner_ts or "|" in inner_ts else f"{inner_ts}[]"
        if outer == "map" and len(args) == 2:
            k_ts = apex_type_to_ts(args[0], outer_class, model, emitted_dtos)
            v_ts = apex_type_to_ts(args[1], outer_class, model, emitted_dtos)
            if k_ts not in {"string", "number"}:
                k_ts = "string"
            return f"Record<{k_ts}, {v_ts}>"

    low = cleaned.lower()
    if low in {"string", "id", "date", "datetime", "time", "blob"}:
        return "string"
    if low in {"integer", "long", "decimal", "double"}:
        return "number"
    if low == "boolean":
        return "boolean"
    if low == "void":
        return "void"
    if low in {"object", "any"}:
        return "any"

    resolved = resolve_dto_class_name(cleaned, outer_class, model.classes)
    if resolved and resolved in emitted_dtos:
        return resolved

    if cleaned in model.enums or (outer_class and f"{outer_class}.{cleaned}" in model.enums):
        return "string"

    return "Record<string, any>"


def _format_interface_fields(
    cls_info: ApexClassInfo,
    model: ApexModel,
    emitted_dtos: set[str],
    indent: str,
) -> list[str]:
    lines: list[str] = []
    include_legacy = cls_info.outer_name in LEGACY_DTO_AURA_BASELINE
    for fname, finfo in sorted(cls_info.fields.items()):
        if not finfo.is_public or finfo.is_static or finfo.is_final:
            continue
        if not finfo.aura_enabled and not include_legacy:
            continue
        ts_type = apex_type_to_ts(finfo.type_str, cls_info.outer_name, model, emitted_dtos)
        lines.append(f"{indent}{fname}?: {ts_type} | null;")
    return lines


def emit_lwc_apex_typings(
    model: ApexModel,
    reachable_dtos: set[str],
    *,
    out_path: Path | None = None,
    labels_dir: Path | None = None,
    lwc_dir: Path | None = None,
) -> Path:
    """Deterministically generate TypeScript ambient declarations for Apex, labels, and LWC modules."""
    target = out_path if out_path is not None else DEFAULT_TYPINGS_OUT
    lwdir = lwc_dir if lwc_dir is not None else LWC_DIR
    defined_labels = sorted(collect_defined_custom_labels(labels_dir))

    # Emit all reachable DTOs plus any standalone classes carrying @AuraEnabled fields
    emitted_dtos = set(reachable_dtos)
    for full_name, cinfo in model.classes.items():
        if any(f.aura_enabled and not f.is_static for f in cinfo.fields.values()):
            emitted_dtos.add(full_name)

    top_level_dtos = sorted(name for name in emitted_dtos if "." not in name)
    nested_by_outer: dict[str, list[str]] = {}
    for name in sorted(emitted_dtos):
        if "." in name:
            outer, _inner = name.split(".", 1)
            nested_by_outer.setdefault(outer, []).append(name)

    out: list[str] = [
        "// AUTO-GENERATED by scripts/validate-sfdx-and-contracts.py --emit-typings",
        "// Do not edit by hand — regenerate via `npm run typecheck:lwc`.",
        "",
        "// ---------------------------------------------------------------------------",
        "// 1. Standard Salesforce / Lightning ambient modules",
        "// ---------------------------------------------------------------------------",
        "declare module '@salesforce/apex' {",
        "  export function refreshApex(valueProvisionedByWire: any): Promise<void>;",
        "  export function getSObjectValue(sobject: Record<string, any>, fieldApiName: any): any;",
        "}",
        "declare module 'lightning/platformShowToastEvent' {",
        "  export interface ShowToastEventDetail {",
        "    title?: string;",
        "    message?: string;",
        "    messageData?: any[];",
        "    variant?: 'info' | 'success' | 'warning' | 'error';",
        "    mode?: 'dismissable' | 'pester' | 'sticky';",
        "  }",
        "  export class ShowToastEvent extends CustomEvent<ShowToastEventDetail> {",
        "    constructor(config: ShowToastEventDetail);",
        "  }",
        "}",
        "declare module 'lightning/navigation' {",
        "  export interface PageReference {",
        "    type: string;",
        "    attributes: Record<string, any>;",
        "    state?: Record<string, any>;",
        "  }",
        "  export function NavigationMixin<T extends new (...args: any[]) => any>(Base: T): T & {",
        "    Navigate: unique symbol;",
        "    GenerateUrl: unique symbol;",
        "  };",
        "  export namespace NavigationMixin {",
        "    export const Navigate: unique symbol;",
        "    export const GenerateUrl: unique symbol;",
        "  }",
        "}",
        "declare module 'lightning/refresh' {",
        "  export class RefreshEvent extends CustomEvent<any> {",
        "    constructor();",
        "  }",
        "}",
        "declare module 'lightning/uiRecordApi' {",
        "  export const getRecord: any;",
        "  export const getFieldValue: (record: any, field: any) => any;",
        "  export const getFieldDisplayValue: (record: any, field: any) => any;",
        "  export const updateRecord: (recordInput: any) => Promise<any>;",
        "  export const createRecord: (recordInput: any) => Promise<any>;",
        "  export const deleteRecord: (recordId: string) => Promise<void>;",
        "}",
        "",
        "// ---------------------------------------------------------------------------",
        "// 2. Custom Labels (@salesforce/label/c.<Name>)",
        "// ---------------------------------------------------------------------------",
    ]

    for label in defined_labels:
        out.append(f"declare module '@salesforce/label/c.{label}' {{")
        out.append("  const labelValue: string;")
        out.append("  export default labelValue;")
        out.append("}")

    out.extend([
        "",
        "// ---------------------------------------------------------------------------",
        "// 3. Apex DTO interfaces (top-level and Outer.Inner namespaces)",
        "// ---------------------------------------------------------------------------",
    ])

    for dto_name in top_level_dtos:
        cinfo = model.classes[dto_name]
        extends_clause = ""
        if cinfo.parent_class:
            parent_res = resolve_dto_class_name(cinfo.parent_class, cinfo.outer_name, model.classes)
            if parent_res and parent_res in emitted_dtos:
                extends_clause = f" extends {parent_res}"
        out.append(f"interface {dto_name}{extends_clause} {{")
        out.extend(_format_interface_fields(cinfo, model, emitted_dtos, "  "))
        out.append("}")

    for outer_name, inner_full_names in sorted(nested_by_outer.items()):
        out.append(f"declare namespace {outer_name} {{")
        for full_name in sorted(inner_full_names):
            cinfo = model.classes[full_name]
            assert cinfo.inner_name is not None
            extends_clause = ""
            if cinfo.parent_class:
                parent_res = resolve_dto_class_name(
                    cinfo.parent_class, cinfo.outer_name, model.classes
                )
                if parent_res and parent_res in emitted_dtos:
                    extends_clause = f" extends {parent_res}"
            out.append(f"  export interface {cinfo.inner_name}{extends_clause} {{")
            out.extend(_format_interface_fields(cinfo, model, emitted_dtos, "    "))
            out.append("  }")
        out.append("}")

    out.extend([
        "",
        "// ---------------------------------------------------------------------------",
        "// 4. @AuraEnabled Apex controller method modules",
        "// ---------------------------------------------------------------------------",
    ])

    for (cls_name, method_name), minfo in sorted(model.aura_methods.items()):
        ret_ts = apex_type_to_ts(minfo.return_type, cls_name, model, emitted_dtos)
        out.append(f"declare module '@salesforce/apex/{cls_name}.{method_name}' {{")
        if minfo.params:
            param_fields = "; ".join(
                f"{pname}?: {apex_type_to_ts(ptype, cls_name, model, emitted_dtos)} | null"
                for ptype, pname in minfo.params
            )
            out.append(
                f"  export default function {method_name}(params: {{ {param_fields} }}): Promise<{ret_ts}>;"
            )
        else:
            out.append(f"  export default function {method_name}(): Promise<{ret_ts}>;")
        out.append("}")

    # 5. `c/<bundle>` local LWC module paths (emitted into sibling lwc-paths.tsconfig.json;
    #    relative `export * from './...'` inside ambient `declare module` is invalid TS2439)
    out.extend([
        "",
        "// ---------------------------------------------------------------------------",
        "// 5. Local LWC modules (c/<bundle>) are mapped in sibling lwc-paths.tsconfig.json",
        "// ---------------------------------------------------------------------------",
        "",
    ])
    lwc_paths: dict[str, list[str]] = {}
    if lwdir.exists():
        for bundle_dir in sorted(p for p in lwdir.iterdir() if p.is_dir() and p.name != "__tests__"):
            entry_js = bundle_dir / f"{bundle_dir.name}.js"
            if not entry_js.exists():
                continue
            rel_import = Path(os.path.relpath(entry_js, target.parent)).as_posix()
            if not rel_import.startswith("."):
                rel_import = "./" + rel_import
            lwc_paths[f"c/{bundle_dir.name}"] = [rel_import]

    target.parent.mkdir(parents=True, exist_ok=True)
    target.write_text("\n".join(out), encoding="utf-8")
    paths_tsconfig = target.parent / "lwc-paths.tsconfig.json"
    paths_tsconfig.write_text(
        json.dumps({"compilerOptions": {"paths": lwc_paths}}, indent=2) + "\n",
        encoding="utf-8",
    )
    return target


def main() -> int:
    parser = argparse.ArgumentParser(description="Validate SFDX layout, Apex<->LWC contracts, and emit TS typings.")
    parser.add_argument("--sfdx", action="store_true", help="Run SFDX layout & convert checks")
    parser.add_argument("--contracts", action="store_true", help="Run Apex<->LWC & Apex static checks")
    parser.add_argument(
        "--emit-typings",
        action="store_true",
        help="Generate .sfdx/typings/lwc/apex.d.ts from live Apex/labels/LWC",
    )
    parser.add_argument(
        "--typings-out",
        type=Path,
        default=DEFAULT_TYPINGS_OUT,
        help=argparse.SUPPRESS,
    )
    parser.add_argument(
        "--strict",
        action="store_true",
        help="Fail even on pre-existing baseline hits",
    )
    args = parser.parse_args()

    explicit_mode = args.sfdx or args.contracts or args.emit_typings
    run_sfdx = args.sfdx or not explicit_mode
    run_contracts = args.contracts or not explicit_mode
    run_emit = args.emit_typings

    errors: list[str] = []
    notes: list[str] = []

    if run_sfdx:
        errors.extend(validate_sfdx())

    model: ApexModel | None = None
    reachable_dtos: set[str] = set()

    if run_contracts or run_emit:
        model = parse_apex_model()
        graph_errors, graph_notes, reachable_dtos = validate_apex_aura_graph(model, strict=args.strict)
        if run_contracts:
            errors.extend(graph_errors)
            notes.extend(graph_notes)
            errors.extend(validate_lwc_apex_contracts(model))
            errors.extend(validate_spec_contract_drift(model))
            errors.extend(validate_custom_labels_cross_check())
            apex_errors, apex_notes = validate_apex_static_guardrails(strict=args.strict)
            errors.extend(apex_errors)
            notes.extend(apex_notes)

    if run_emit and model is not None:
        out_file = emit_lwc_apex_typings(model, reachable_dtos, out_path=args.typings_out)
        try:
            rel_out = out_file.relative_to(ROOT).as_posix()
        except ValueError:
            rel_out = out_file.as_posix()
        notes.append(f"EMITTED_TYPINGS {rel_out} ({len(model.aura_methods)} Apex methods, {len(reachable_dtos)} reachable DTOs)")

    for note in notes:
        print(f"NOTE: {note}")

    if errors:
        for err in errors:
            print(err)
        return 1

    scope = "+".join(
        part
        for part, enabled in (
            ("sfdx", run_sfdx),
            ("contracts", run_contracts),
            ("typings", run_emit),
        )
        if enabled
    )
    print(f"OK: validated {scope}.")
    return 0


if __name__ == "__main__":
    sys.exit(main())

