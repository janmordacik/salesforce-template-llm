#!/usr/bin/env python3
"""Install the Hello World sample assignment into a clean template workspace (Python 3 stdlib).

Modes:
  --mode tasks : Copies starter tasks (`ROOT.md` + 1 `READY` task) so a local agent builds `src/`.
  --mode full  : Copies starter tasks AND reference Apex/LWC/Jest fixtures into `src/main/default/`.

Refuses to overwrite an existing non-empty `src/` unless `--force` is passed.
"""

from __future__ import annotations

import argparse
from pathlib import Path
import shutil
import sys

KIT_DIR = Path(__file__).resolve().parent


def copy_strip_tmpl(src_root: Path, dst_root: Path) -> list[str]:
    copied: list[str] = []
    for src in sorted(src_root.rglob("*")):
        if not src.is_file():
            continue
        rel = src.relative_to(src_root)
        name = rel.name[:-5] if rel.name.endswith(".tmpl") else rel.name
        dst = dst_root / rel.parent / name
        dst.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(src, dst)
        copied.append(dst.relative_to(dst_root).as_posix())
    return copied


def main() -> int:
    parser = argparse.ArgumentParser(description="Apply Hello World smoke-test kit to a clean workspace.")
    parser.add_argument("--target", type=Path, default=Path("."), help="Target workspace root directory.")
    parser.add_argument("--mode", choices=("tasks", "full"), default="full", help="Install tasks only or tasks + reference src.")
    parser.add_argument("--force", action="store_true", help="Allow writing into a non-empty src/ or tasks/todo/ directory.")
    args = parser.parse_args()

    target = args.target.resolve()
    src_dir = target / "src" / "main" / "default"
    tasks_dir = target / "tasks"

    if args.mode == "full" and src_dir.exists() and any(src_dir.rglob("*")) and not args.force:
        print(f"[REFUSED] {src_dir} is not empty. Run against a fresh clone or pass --force.", file=sys.stderr)
        return 1

    copied_tasks = copy_strip_tmpl(KIT_DIR / "tasks", tasks_dir)
    print(f"[OK] Installed {len(copied_tasks)} task file(s) into {tasks_dir}")
    for rel in copied_tasks:
        print(f"  - tasks/{rel}")

    if args.mode == "full":
        copied_src = copy_strip_tmpl(KIT_DIR / "fixtures", src_dir)
        print(f"[OK] Installed {len(copied_src)} reference source file(s) into {src_dir}")
        for rel in copied_src:
            print(f"  - src/main/default/{rel}")

    return 0


if __name__ == "__main__":
    sys.exit(main())
