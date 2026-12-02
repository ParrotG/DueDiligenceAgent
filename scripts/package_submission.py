#!/usr/bin/env python3
"""Package the source code for the CA6123 submission (a .zip with the group number in its name).

Usage:  python scripts/package_submission.py --group 7 [--out ..]

Included: every file git tracks or would track (respects .gitignore), i.e. the source code,
config.toml, docs and tests. Never included: secrets (.env, .env.local), runtime data (data/),
dependencies and build output (.venv, node_modules, dist), caches, and the git history. The
archive is checked for these before it is written.
"""

from __future__ import annotations

import argparse
import subprocess
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PARTS = {".env", ".env.local", "data", ".venv", "node_modules", "dist", "__pycache__", ".git",
                   ".pytest_cache", ".copilot_approval_secret", "settings.override.toml"}
FORBIDDEN_SUFFIXES = {".pyc", ".db", ".db-wal", ".db-shm", ".sqlite"}


def files() -> list[Path]:
    out = subprocess.run(["git", "ls-files", "--cached", "--others", "--exclude-standard", "-z"], cwd=ROOT,
                         check=True, capture_output=True).stdout.decode()
    return sorted(ROOT / p for p in out.split("\0") if p and (ROOT / p).is_file())


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("--group", required=True, help="Group number, e.g. 7")
    ap.add_argument("--out", default=str(ROOT.parent), help="Output directory (default: the parent folder)")
    args = ap.parse_args()
    name = f"CA6123_Group{args.group}_DiligenceBrief"
    target = Path(args.out).resolve() / f"{name}.zip"
    chosen, skipped = [], []
    for f in files():
        rel = f.relative_to(ROOT)
        if FORBIDDEN_PARTS & set(rel.parts) or f.suffix in FORBIDDEN_SUFFIXES:
            skipped.append(rel)
            continue
        chosen.append(rel)
    with zipfile.ZipFile(target, "w", compression=zipfile.ZIP_DEFLATED) as z:
        for rel in chosen:
            z.write(ROOT / rel, f"{name}/{rel.as_posix()}")
    print(f"wrote {target} ({len(chosen)} files, {target.stat().st_size / 1e6:.1f} MB)")
    if skipped:
        print("skipped (secrets / data / build output):", ", ".join(map(str, skipped[:10])))
    secret = (ROOT / ".env.local")
    if secret.exists():
        key_line = next((ln for ln in secret.read_text().splitlines() if "API_KEY" in ln and "=" in ln), "")
        value = key_line.split("=", 1)[1].strip().strip('"') if key_line else ""
        if value:
            with zipfile.ZipFile(target) as z:
                leaked = [n for n in z.namelist() if value.encode() in z.read(n)]
            if leaked:
                target.unlink()
                print(f"ABORTED: the API key was found in {leaked}; archive removed.", file=sys.stderr)
                return 1
            print("checked: the API key from .env.local does not occur in the archive")
    return 0


if __name__ == "__main__":
    sys.exit(main())
