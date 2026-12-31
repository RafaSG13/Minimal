"""The grep and glob tools, and the glob-to-regex translation they share."""

from __future__ import annotations

import os
import re
import subprocess
from pathlib import Path
from typing import Any, Iterator

from minimal.extensions.registry import Tool, TurnInterrupted
from minimal.tools.common import clip, free_roots, outside_workspace, resolve_path

GREP_LIMIT = 200
"""Most matching lines :func:`grep` returns."""
GLOB_LIMIT = 500
"""Most paths :func:`glob` returns."""
_LINE_CHARS = 300  # grep output lines are cut to this length (minified files)
_SKIP_DIRS = frozenset({"node_modules", "__pycache__"})  # pruned outside git, besides hidden dirs


def _display(path: str, cwd: str) -> str:
    """``path`` relative to ``cwd`` (resolved) when inside it, so it can be passed to ``read``."""
    return path[len(cwd) + 1 :] if _inside(path, cwd) and path != cwd else path


def _inside(path: str, folder: str) -> bool:
    """Whether ``path`` is ``folder`` or below it (both resolved)."""
    return path == folder or path.startswith(folder.rstrip("/") + "/")


def _files(root: Path, pattern: str | None = None) -> list[str]:
    """Sorted paths of the files under ``root`` that match the glob ``pattern``: ``git ls-files`` in a repo (honours
    .gitignore), else a walk.

    A pattern without ``/`` is matched against file names at any depth, one with ``/`` against paths relative to ``root``.
    """
    if not root.exists():
        raise FileNotFoundError(f"No such file or directory: {root}")
    pattern = pattern.removeprefix("./") if pattern else None
    by_name = pattern is not None and "/" not in pattern
    base = str(root)
    if root.is_file():
        base, names, by_name = str(root.parent), [root.name], True
    elif (listed := _git_files(root)) is not None:
        names = listed
    else:
        names = []
        for dirpath, dirnames, filenames in os.walk(root):
            dirnames[:] = [d for d in dirnames if not d.startswith(".") and d not in _SKIP_DIRS]
            names.extend(os.path.relpath(os.path.join(dirpath, name), root) for name in filenames)
    if pattern:
        match = glob_regex(pattern).fullmatch
        names = [n for n in names if match(n.rpartition("/")[2] if by_name else n)]
    names.sort(key=lambda n: n.split("/"))
    # isfile drops deleted-but-tracked files, submodule directories and dangling links, and devices, FIFOs and sockets,
    # which could block a read forever.
    return [path for path in (os.path.join(base, n) for n in names) if os.path.isfile(path)]


def _git_files(root: Path) -> list[str] | None:
    """What ``git ls-files`` lists under ``root``, relative to it; ``None`` outside a repository or without git."""
    try:
        proc = subprocess.run(
            # core.fsmonitor=false: a repository's own config must not make git run a command
            ["git", "-c", "core.fsmonitor=false", "ls-files", "-z", "--cached", "--others", "--exclude-standard"],
            cwd=root,
            capture_output=True,
            timeout=30,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if proc.returncode != 0:
        return None
    return [name for name in proc.stdout.decode("utf-8", "surrogateescape").split("\0") if name]


def glob_regex(pattern: str) -> re.Pattern[str]:
    """Translate a glob (``**``, ``*``, ``?``, ``[...]``, ``{a,b}``) into a regex for ``fullmatch``."""
    parts: list[str] = []
    depth = 0
    i = 0
    while i < len(pattern):
        c = pattern[i]
        if pattern.startswith("**/", i):
            parts.append("(?:.*/)?")
            i += 3
            continue
        if pattern.startswith("**", i):
            parts.append(".*")
            i += 2
            continue
        if c == "*":
            parts.append("[^/]*")
        elif c == "?":
            parts.append("[^/]")
        elif c == "[":
            j = pattern.find("]", i + 2)
            if j == -1:
                parts.append(re.escape("["))
            else:
                body = pattern[i + 1 : j]
                if body.startswith("!"):
                    body = "^" + body[1:]
                parts.append("[" + body.replace("\\", "\\\\") + "]")
                i = j
        elif c == "{":
            parts.append("(?:")
            depth += 1
        elif c == "}" and depth > 0:
            parts.append(")")
            depth -= 1
        elif c == "," and depth > 0:
            parts.append("|")
        else:
            parts.append(re.escape(c))
        i += 1
    return re.compile("".join(parts))


def _needles(pattern: str) -> tuple[bytes, ...] | None:
    """Texts one of which is in every line the case-sensitive regex ``pattern`` matches, or ``None`` if that is not plain
    to see: a file without any of them needs no line-by-line search.

    One text per top-level alternative, its longest literal run. Patterns with groups, classes or counts give ``None``.
    """
    if not pattern.isascii():
        return None
    needles: list[bytes] = []
    best = run = ""
    i = 0
    while i <= len(pattern):
        c = pattern[i] if i < len(pattern) else "|"  # the end closes the last alternative
        i += 1
        if c in "([{":
            return None
        if c == "\\":
            c = pattern[i]
            i += 1
            if not c.isalnum():
                run += c
                continue
            if c not in "bBdDsSwWAZ":
                return None
        elif c in "*?":
            run = run[:-1]  # the character before it may be missing
        elif c not in "|+.^$":
            run += c
            continue
        best, run = max(best, run, key=len), ""
        if c == "|":
            if not best:
                return None
            needles.append(best.encode())
            best = ""
    return tuple(needles)


_WHOLE_FILE_BYTES = 16_000_000
"""Files up to this size are searched in memory, bigger ones line by line."""


def _matches(path: str, regex: re.Pattern[str], needles: tuple[bytes, ...] | None) -> Iterator[tuple[int, str]]:
    """``(number, text)`` of each line of a file that ``regex`` matches; nothing if the file is unreadable or binary (NUL byte in the first 8 KiB).

    Lines are split on ``\\n`` (as :func:`~minimal.tools.files.read` numbers them) and lose their
    ``\\n`` or ``\\r\\n``; invalid UTF-8 is replaced. ``needles`` (:func:`_needles`) rules files out quickly.
    """
    try:
        with open(path, "rb") as f:
            data = f.read(_WHOLE_FILE_BYTES + 1)
            if b"\0" in data[:8192]:
                return
            if len(data) > _WHOLE_FILE_BYTES:
                del data
                f.seek(0)
                for n, raw in enumerate(f, 1):
                    line = raw.removesuffix(b"\n").removesuffix(b"\r").decode("utf-8", errors="replace")
                    if regex.search(line):
                        yield n, line
                return
    except OSError:
        return
    if needles is not None and not any(needle in data for needle in needles):
        return
    lines = data.decode("utf-8", errors="replace").split("\n")
    if not lines[-1]:
        lines.pop()  # what follows the last newline is not a line
    for n, line in enumerate(lines, 1):
        line = line.removesuffix("\r")
        if regex.search(line):
            yield n, line


# --- grep --------------------------------------------------------------------


def grep(input: dict, ctx: Any) -> str:
    """Return ``path:line:text`` for each line matching the regex ``pattern``, at most ``GREP_LIMIT``.

    A file that is a symlink to somewhere outside
    the places read freely (see :func:`~minimal.tools.common.outside_workspace`) and outside the
    searched ``path`` itself is skipped: ``path`` was approved, not its links.
    ``ctx.cancelled`` turning true stops the search before the next file with :class:`TurnInterrupted`.
    """
    regex = re.compile(input["pattern"], re.IGNORECASE if input.get("ignore_case") else 0)
    root = resolve_path(ctx, input.get("path", "."))
    needles = None if input.get("ignore_case") else _needles(input["pattern"])
    # The search root was approved, not what a link inside it points at: open only the resolved target.
    cwd, *others = map(str, free_roots(ctx))
    allowed = (cwd, *others, str(root))
    folders: dict[str, str] = {}  # folder -> resolved folder: resolving every path whole is most of the work

    out: list[str] = []
    for file in _files(root, input.get("glob")):
        if ctx.cancelled:
            raise TurnInterrupted("interrupted by the user")
        folder, name = os.path.split(file)
        if folder not in folders:
            folders[folder] = os.path.realpath(folder)
        target = os.path.join(folders[folder], name)
        if os.path.islink(target):
            target = os.path.realpath(target)
        if not any(_inside(target, place) for place in allowed):
            continue
        for n, line in _matches(target, regex, needles):
            out.append(f"{_display(file, cwd)}:{n}:{line[:_LINE_CHARS]}")
            if len(out) == GREP_LIMIT:
                out.append(f"... [stopped after {GREP_LIMIT} matches; narrow pattern, path or glob]")
                return clip("\n".join(out))
    if not out:
        return "No matches"
    return clip("\n".join(out))


GREP = Tool(
    name="grep",
    description=(
        "Search file contents with a Python regular expression. Returns path:line:text for each matching line "
        f"(at most {GREP_LIMIT}). Skips binary files, symlinks that lead outside the workspace and the searched path, "
        "and, in a git repo, files ignored by .gitignore. "
        "Use glob to filter files, e.g. '*.py' (no '/': matches file names at any depth) or 'src/**/*.ts'."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Regular expression (Python re syntax)"},
            "path": {"type": "string", "description": "File or directory to search (default: working directory)"},
            "glob": {
                "type": "string",
                "description": "Only search files matching this glob, e.g. '*.py' or 'src/**/*.{ts,tsx}'",
            },
            "ignore_case": {"type": "boolean", "description": "Case-insensitive match"},
        },
        "required": ["pattern"],
    },
    run=grep,
    confirm=outside_workspace,
    subject_key="path",
    read_only=True,
)


# --- glob --------------------------------------------------------------------


def glob(input: dict, ctx: Any) -> str:
    """List files under ``path`` matching ``pattern``, sorted by path, at most ``GLOB_LIMIT``."""
    root = resolve_path(ctx, input.get("path", "."))
    files = _files(root, input["pattern"])
    if not files:
        return "No files found"
    cwd = str(Path(ctx.cwd).resolve())
    out = [_display(f, cwd) for f in files[:GLOB_LIMIT]]
    if len(files) > GLOB_LIMIT:
        out.append(f"... [{len(files) - GLOB_LIMIT} more files]")
    return clip("\n".join(out))


GLOB = Tool(
    name="glob",
    description=(
        "Find files by path pattern. '**' matches any number of directories, '*' and '?' stay within one, "
        "'{a,b}' alternatives and '[abc]' classes work. A pattern without '/' matches file names at any depth "
        "('*.py'); with '/' it is matched against the path relative to path ('src/**/*.py'). "
        f"Returns at most {GLOB_LIMIT} paths. In a git repo, files ignored by .gitignore are skipped."
    ),
    input_schema={
        "type": "object",
        "properties": {
            "pattern": {"type": "string", "description": "Glob pattern, e.g. '**/*.py' or '*.md'"},
            "path": {"type": "string", "description": "Directory to search (default: working directory)"},
        },
        "required": ["pattern"],
    },
    run=glob,
    confirm=outside_workspace,
    subject_key="path",
    read_only=True,
)
