"""Workspace tools exposed to sandboxed agents (Agents SDK ``Capability``).

Complements the SDK ``Shell`` capability (``exec_command``) with structured tools:

* ``run_python``   execute a Python snippet inside the sandbox
* ``read_file``    read a workspace file (paged)
* ``write_file``   create / overwrite / append a workspace file (``library/`` is read-only by policy)
* ``list_files``   list files under a workspace directory
* ``sync_library`` copy sources archived since the sandbox started into ``library/``

All paths are relative to the sandbox workspace root; the SDK rejects paths that escape it.
"""

from __future__ import annotations

import io
import uuid
from pathlib import Path, PurePosixPath
from typing import Literal

from agents import function_tool
from agents.sandbox.capabilities import Capability
from agents.tool import Tool

_INSTRUCTIONS = """\
## Sandbox workspace tools
The workspace contains `library/` (archived sources: S#.txt text, S#.json metadata, S#.links.json
hyperlinks and S#.pdf original PDFs; a read-only copy of the case library) and `work/` (your scratch space; files there are kept for audit).
- `run_python(code)`: run Python 3 (pandas, numpy, pypdf, bs4, rapidfuzz available) for parsing,
  counting, comparing figures or scanning many sources. Print what you need; output is truncated.
- `read_file` / `write_file` / `list_files`: inspect and save files (write under `work/`).
- `sync_library()`: pull sources archived after the sandbox started (e.g. by fetch_page).
- `exec_command`: shell (grep/rg, jq, pdftotext...). There is NO internet inside the sandbox.
Use the sandbox only when computation helps; references must still be recorded with record_reference.
"""

# Executed by the sandbox interpreter so the listing sees the agent's workspace.
_LIST_FILES = """\
import os
import stat
import sys

def list_directory(path, depth):
    with os.scandir(path) as entries:
        for entry in entries:
            if entry.name.startswith(".runs"):
                continue
            info = entry.stat(follow_symlinks=False)
            kind = "f" if stat.S_ISREG(info.st_mode) else stat.filemode(info.st_mode)[0]
            print(f"{kind} {info.st_size:10d}  {entry.path}")
            if depth > 1 and stat.S_ISDIR(info.st_mode):
                list_directory(entry.path, depth - 1)

path, depth = sys.argv[1:]
try:
    mode = os.lstat(path).st_mode
    if stat.S_ISDIR(mode) and not any(part.startswith(".runs") for part in path.split("/")):
        list_directory(path, int(depth))
except OSError as exc:
    sys.exit(str(exc))
"""


def _truncate(text: str, limit: int) -> str:
    if len(text) <= limit:
        return text
    return text[: limit // 2] + f"\n... [{len(text) - limit} chars truncated] ...\n" + text[-limit // 2 :]


def _is_library_path(path: str) -> bool:
    parts = PurePosixPath(path.lstrip("./")).parts
    return bool(parts) and parts[0] == "library"


class WorkspaceTools(Capability):
    type: Literal["workspace_tools"] = "workspace_tools"
    library_dir: str = ""            # host path of the case library (for sync_library)
    python_executable: str = "python3"
    exec_timeout_s: float = 60
    max_output_chars: int = 8000

    async def instructions(self, manifest) -> str | None:
        return _INSTRUCTIONS

    def tools(self) -> list[Tool]:
        if self.session is None:
            raise ValueError("WorkspaceTools capability is not bound to a SandboxSession")
        session = self.session
        python = self.python_executable
        timeout_default = self.exec_timeout_s
        limit = self.max_output_chars
        library_dir = self.library_dir

        async def _exists(path: str) -> bool:
            res = await session.exec("test", "-e", path, shell=False, timeout=10)
            return res.exit_code == 0

        @function_tool
        async def run_python(code: str, timeout_s: int = 60) -> str:
            """Run a Python 3 snippet inside the sandbox workspace and return stdout/stderr.

            Args:
                code: Complete Python source to execute (working directory = workspace root).
                timeout_s: Maximum run time in seconds.
            """
            script = f"work/.runs/run_{uuid.uuid4().hex[:8]}.py"
            try:
                await session.mkdir("work/.runs", parents=True)
                await session.write(Path(script), io.BytesIO(code.encode("utf-8")))
                res = await session.exec(
                    python, script, shell=False, timeout=min(float(timeout_s), timeout_default * 5)
                )
            except Exception as exc:
                return f"Execution failed: {type(exc).__name__}: {exc}"
            out = res.stdout.decode("utf-8", "replace")
            err = res.stderr.decode("utf-8", "replace")
            return (
                f"exit_code: {res.exit_code} (script saved as {script})\n"
                f"--- stdout ---\n{_truncate(out, limit)}\n"
                + (f"--- stderr ---\n{_truncate(err, limit // 2)}" if err.strip() else "")
            )

        @function_tool
        async def read_file(path: str, offset: int = 0, length: int = 6000) -> str:
            """Read a text file from the sandbox workspace.

            Args:
                path: Workspace-relative path, e.g. "library/S3.txt" or "work/notes.md".
                offset: Character offset to start from.
                length: Number of characters to return (max 12000).
            """
            try:
                data = (await session.read(Path(path))).read()
            except Exception as exc:
                return f"Cannot read {path}: {type(exc).__name__}: {exc}"
            text = data.decode("utf-8", "replace") if isinstance(data, bytes) else str(data)
            length = max(1, min(length, 12000))
            chunk = text[offset : offset + length]
            more = f" | next_offset={offset + len(chunk)}" if offset + len(chunk) < len(text) else " | end of file"
            return f"{path}: chars {offset}-{offset + len(chunk)} of {len(text)}{more}\n---\n{chunk}"

        @function_tool
        async def write_file(path: str, content: str, append: bool = False) -> str:
            """Create, overwrite or append to a text file in the sandbox workspace (use work/).

            Args:
                path: Workspace-relative path, e.g. "work/table.csv". library/ is read-only.
                content: Text to write.
                append: True to append instead of overwrite.
            """
            if _is_library_path(path):
                return "library/ is read-only; write under work/ instead."
            try:
                parent = str(PurePosixPath(path).parent)
                if parent not in ("", "."):
                    await session.mkdir(parent, parents=True)
                data = content.encode("utf-8")
                if append and await _exists(path):
                    data = (await session.read(Path(path))).read() + data
                await session.write(Path(path), io.BytesIO(data))
            except Exception as exc:
                return f"Cannot write {path}: {type(exc).__name__}: {exc}"
            return f"Wrote {len(data)} bytes to {path}."

        @function_tool
        async def list_files(path: str = ".", max_depth: int = 2) -> str:
            """List files and directories under a workspace path.

            Args:
                path: Workspace-relative directory.
                max_depth: Directory depth to descend (1-4).
            """
            depth = str(max(1, min(max_depth, 4)))
            try:
                res = await session.exec(
                    python, "-c", _LIST_FILES, path, depth, shell=False, timeout=20,
                )
            except Exception as exc:
                return f"Cannot list {path}: {type(exc).__name__}: {exc}"
            if res.exit_code != 0:
                return f"Cannot list {path}: {res.stderr.decode('utf-8', 'replace')[:300]}"
            lines = sorted(res.stdout.decode("utf-8", "replace").splitlines(), key=lambda l: l[13:])
            return _truncate("type       size  path\n" + "\n".join(lines), limit) if lines else f"{path} is empty."

        @function_tool
        async def sync_library() -> str:
            """Copy sources archived after the sandbox started into library/ (no arguments)."""
            if not library_dir:
                return "No case library configured."
            return await sync_library_into(session, Path(library_dir))

        return [run_python, read_file, write_file, list_files, sync_library]


async def sync_library_into(session, library_dir: Path) -> str:
    """Copy host library files that are missing in the sandbox ``library/`` directory."""
    res = await session.exec("ls", "-1", "library", shell=False, timeout=20)
    present = set(res.stdout.decode("utf-8", "replace").split()) if res.exit_code == 0 else set()
    copied = 0
    for file in sorted(library_dir.glob("S*.*")):
        if file.name in present or file.suffix not in (".txt", ".json"):
            continue
        await session.write(Path("library") / file.name, io.BytesIO(file.read_bytes()))
        copied += 1
    return f"Library synced: {copied} new file(s); {len(present) + copied} files available."
