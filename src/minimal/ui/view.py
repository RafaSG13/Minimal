"""What the transcript shows for a tool call, as plain data the interface draws (:mod:`minimal.ui.protocol`)."""

from __future__ import annotations

import difflib
import itertools
import json
import re
from pathlib import Path
from typing import Any, cast

from minimal import glyphs
from minimal.extensions.components import Click, Component
from minimal.extensions.registry import CSS_VARIABLES, LogoSpec, StyledLine, style_variable
from minimal.providers.base import result_text
from minimal.ui.protocol import CodeBody, DiffBody, LinesBody, Node, Styled

MAX_LINES = 500
"""Most lines of a tool call's body that are sent."""

DIFF_CONTEXT = 2
"""Unchanged lines kept around each change of an edit's diff."""

MAX_LOCATE_BYTES = 2_000_000
"""Largest file searched for the line an edit starts at."""

_COLOR_OF = {variable: name for name, variable in CSS_VARIABLES.items()}
_ALIASES = {"primary": "accent", "border-accent": "secondary", "modal-overlay": "panel"}
_HUNK = re.compile(r"@@ -(\d+)(,\d+)? \+(\d+)(,\d+)? @@")
_READ_LINE = re.compile(r"(\d+)\t")


def wire_style(style: str) -> str:
    """``style`` as the protocol has it: ``$name`` and the CSS variables become the theme colour they stand for."""
    tokens = []
    for token in style.split():
        if token.startswith("$"):
            variable = style_variable(token[1:]) or token[1:]
            token = _COLOR_OF.get(variable) or _ALIASES.get(variable, "foreground")
        tokens.append(token)
    return " ".join(tokens)


def wire_lines(lines: list[StyledLine]) -> list[Styled]:
    """Lines an extension rendered (:func:`~minimal.extensions.registry.styled_lines`), ready to send."""
    return [[(text, wire_style(style)) for text, style in line] for line in lines]


_FENCE = re.compile(r" {0,3}(`{3,}|~{3,})\s*([^\s`]*)[^`]*$")
_ALERT = re.compile(r" {0,3}>\s*\[!(NOTE|TIP|IMPORTANT|WARNING|CAUTION)\]\s*(.*)$", re.I)
_QUOTED = re.compile(r" {0,3}> ?(.*)$")
_INLINE = re.compile(r"(\*\*|__|`)(.+?)\1|!?\[([^\]]*)\]\([^)]*\)")


def split_markdown(source: str) -> list[tuple[str, dict | None]]:
    """``source`` cut around the parts a renderer may draw (``Registry.register_renderer``): ``(Markdown, block)`` with
    what its renderer gets, less the width; ``None`` for the rest. A fence that is not closed ends with the text."""
    pieces: list[tuple[str, dict | None]] = []
    rest: list[str] = []

    def add(lines: list[str], block: dict) -> None:
        if any(line.strip() for line in rest):
            pieces.append(("\n".join(rest), None))
        rest.clear()
        pieces.append(("\n".join(lines), block))

    lines = source.split("\n")
    at = 0
    while at < len(lines):
        start = at
        at += 1
        if fence := _FENCE.match(lines[start]):
            mark = fence[1]
            closing = re.compile(rf" {{0,3}}{mark[0]}{{{len(mark)},}}\s*$")
            while at < len(lines) and not closing.match(lines[at]):
                at += 1
            body = "".join(line + "\n" for line in lines[start + 1 : at])
            at += 1
            if fence[2] and body.strip():
                language = fence[2].lower()
                add(lines[start:at], {"kind": f"fence:{language}", "language": language, "source": body, "closed": True})
            else:
                rest += lines[start:at]
        elif alert := _ALERT.match(lines[start]):
            said = [alert[2]] if alert[2] else []
            while at < len(lines) and (quoted := _QUOTED.match(lines[at])) and quoted[1].strip():
                said.append(quoted[1].strip())
                at += 1
            plain = _INLINE.sub(lambda m: m[2] or m[3] or "", " ".join(said))
            add(lines[start:at], {"kind": "blockquote:alert", "alert": alert[1].lower(), "text": plain})
        else:
            rest.append(lines[start])
    if any(line.strip() for line in rest):
        pieces.append(("\n".join(rest), None))
    return pieces


def node(component: Component, actions: dict[str, Click]) -> Node:
    """``component`` as the protocol has it. What its parts call is added to ``actions`` under the name the interface
    sends back."""
    kind, props = component.kind, component.props
    action = None
    if component.on_event is not None:
        action = component.key
        while action in actions:  # two alike: the author gave them no key
            action += "+"
        actions[action] = component.on_event
    drawn: dict[str, Any] = {"kind": kind, **props}
    if kind in ("row", "column"):
        drawn["children"] = [node(child, actions) for child in component.children]
    elif kind == "lines":
        drawn["lines"] = wire_lines(props["lines"])
    elif kind == "table":
        drawn["rows"] = [wire_lines(cells) for cells in props["rows"]]
    elif kind == "code":
        return code_body(props["text"], props["path"], props["start"])
    elif kind == "diff":
        return diff_body(props["diff"], props["path"])
    elif kind in ("progress", "chart"):
        drawn["style"] = wire_style(props["style"])
    elif kind == "grid":
        drawn["cells"] = wire_lines(props["cells"])
    if kind in ("grid", "button", "component"):
        drawn["action"] = action
    return cast(Node, drawn)


def _one_line(text: str, limit: int) -> str:
    line = " ".join(text.split())
    return line if len(line) <= limit else line[: limit - 1] + "…"


def tool_title(call: dict) -> Styled:
    """The heading of a tool call: ``$ command``, ``read path``, ``name {json}``."""
    name, inp = call["name"], call["input"]
    if name == "bash" and isinstance(inp.get("command"), str):
        return [("$ ", "muted"), (_one_line(inp["command"], 160), "bold")]
    title: Styled = [(name, "bold")]
    if name in ("read", "write", "edit") and isinstance(inp.get("path"), str):
        title.append((f" {inp['path']}", "secondary"))
        if name == "read" and ("offset" in inp or "limit" in inp):
            start = inp.get("offset", 1)
            end = start + inp["limit"] - 1 if isinstance(start, int) and isinstance(inp.get("limit"), int) else ""
            title.append((f":{start}-{end}", "muted"))
        if name == "write" and isinstance(inp.get("content"), str):
            title.append((f" ({len(inp['content'].splitlines())} lines)", "muted"))
        if name == "edit" and isinstance(inp.get("edits"), list):
            title.append((f" ({len(inp['edits'])} edits)", "muted"))
    elif inp:
        title.append((f" {_one_line(json.dumps(inp, ensure_ascii=False), 120)}", "muted"))
    return title


def _start_line(file: Path, old: str, new: str) -> int | None:
    """The 1-based line of ``file`` where an edit starts, or ``None`` if it cannot be found.

    ``old`` is looked for first; ``new`` is what a replayed (already applied) edit finds.
    """
    try:
        if file.stat().st_size > MAX_LOCATE_BYTES:
            return None
        text = file.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    for needle in (old, new):
        if needle and (found := text.find(needle)) >= 0:
            return text.count("\n", 0, found) + 1
    return None


def edit_diff(inp: dict, cwd: str) -> DiffBody | None:
    """The diff of an ``edit`` call, one hunk or more per replacement; ``None`` if its input is malformed."""
    path = inp.get("path")
    replacements = inp["edits"] if isinstance(inp.get("edits"), list) else [inp]
    hunks: list[str] = []
    numbers = True
    for edit in replacements:
        if not isinstance(edit, dict):
            continue
        old, new = edit.get("old_string"), edit.get("new_string")
        if not (isinstance(old, str) and isinstance(new, str)):
            continue
        start = _start_line(Path(cwd, path), old, new) if isinstance(path, str) else None
        numbers = numbers and start is not None
        offset = (start or 1) - 1
        lines = list(difflib.unified_diff(old.splitlines(), new.splitlines(), lineterm="", n=DIFF_CONTEXT))[2:]
        for line in lines:
            if line.startswith("@@") and (found := _HUNK.fullmatch(line)):
                before, count, after, total = found.groups()
                line = f"@@ -{int(before) + offset}{count or ',1'} +{int(after) + offset}{total or ',1'} @@"
            hunks.append(line)
    if not hunks:
        return None
    name = path if isinstance(path, str) else "file"
    return diff_body("\n".join([f"--- a/{name}", f"+++ b/{name}", *hunks]) + "\n", name, numbers)


def diff_body(diff: str, path: str, numbers: bool = True) -> DiffBody:
    """The unified ``diff`` of the file ``path``, cut to :data:`MAX_LINES` lines after its two headers."""
    lines = diff.rstrip("\n").split("\n")
    total = sum(not line.startswith("@@") for line in lines[2:])
    if len(lines) > MAX_LINES + 2:
        diff = _closed("\n".join(lines[: MAX_LINES + 2]) + "\n")
    return {"kind": "diff", "diff": diff, "path": path, "numbers": numbers, "total": total}


def _closed(diff: str) -> str:
    """``diff`` with the counts of its last hunk made to match the lines that are left of it."""
    at = diff.rfind("\n@@ ") + 1
    head, _, body = diff[at:].partition("\n")
    found = _HUNK.fullmatch(head)
    if found is None:
        return diff
    lines = body.splitlines()
    old = sum(line[:1] in (" ", "-") for line in lines)
    new = sum(line[:1] in (" ", "+") for line in lines)
    return f"{diff[:at]}@@ -{found[1]},{old} +{found[3]},{new} @@\n{body}"


def code_body(text: str, path: object, start: int = 1) -> CodeBody:
    """``text``, source of the file ``path``, cut to :data:`MAX_LINES`."""
    lines = text.split("\n")
    shown = "\n".join(lines[:MAX_LINES]).expandtabs(4)
    return {"kind": "code", "text": shown, "path": path if isinstance(path, str) else "", "start": start, "total": len(lines)}


def text_body(text: str, style: str, tail: bool = False) -> LinesBody:
    """``text`` in one style, cut to :data:`MAX_LINES` at the end that matters less."""
    lines = text.expandtabs(4).splitlines()
    kept = lines[-MAX_LINES:] if tail else lines[:MAX_LINES]
    return {"kind": "lines", "lines": [[(line, style)] for line in kept], "tail": tail, "total": len(lines)}


def lines_body(lines: list[StyledLine]) -> LinesBody:
    """What an extension's renderer drew for a tool call."""
    return {"kind": "lines", "lines": wire_lines(lines[:MAX_LINES]), "tail": False, "total": len(lines)}


def call_body(call: dict, cwd: str) -> DiffBody | CodeBody | None:
    """What a call shows before its result is in: an edit's diff, the content a ``write`` gives the file."""
    inp = call["input"]
    if call["name"] == "edit":
        return edit_diff(inp, cwd)
    if call["name"] == "write" and isinstance(inp.get("content"), str):
        return code_body(inp["content"].rstrip("\n"), inp.get("path"))
    return None


def result_body(call: dict, result: dict) -> CodeBody | LinesBody | None:
    """What a result shows, or ``None`` if the call's own body says it all (``edit`` and ``write``)."""
    output = result_text(result["content"]).strip("\n")  # a picture is [image: type, N bytes], never its data
    if result["is_error"]:
        return text_body(output, "error")
    if call["name"] in ("edit", "write") or not output:
        return None
    if call["name"] == "read":
        lines = output.split("\n")
        found = list(itertools.takewhile(bool, map(_READ_LINE.match, lines)))
        if found and found[0]:
            source = "\n".join(line[m.end() :] for line, m in zip(lines, found) if m)
            body = code_body(source, call["input"].get("path"), int(found[0][1]))
            if note := "\n".join(lines[len(found) :]).strip():
                body["note"] = note
            return body
    return text_body(output, "muted", tail=call["name"] == "bash")


class ToolDraft:
    """A tool call the model is still writing: its name, the file it is about, and how much of it there is."""

    HEAD_CHARS = 2_000
    """How much of the input is searched for the path."""

    _PATH = re.compile(r'"path"\s*:\s*("(?:[^"\\]|\\.)*")')

    def __init__(self, block_id: int, name: str) -> None:
        self.id = block_id
        self.name = name
        self.path = ""
        self.chars = 0
        self.lines = 0
        self._head = ""
        self._escape = ""  # a backslash at the end of the last chunk: its letter comes in the next one

    def feed(self, chunk: str) -> None:
        """Take the next piece of the input's JSON."""
        text = self._escape + chunk
        self._escape = "\\" if text.endswith("\\") else ""
        self.chars += len(chunk)
        self.lines += text.count("\\n")
        if not self.path and len(self._head) < self.HEAD_CHARS:
            self._head += chunk
            if found := self._PATH.search(self._head):
                self.path = json.loads(found.group(1), strict=False)

    def title(self) -> Styled:
        size = f" {self.lines} lines" if self.lines else f" {self.chars} characters" if self.chars else ""
        path: Styled = [(f" {self.path}", "secondary")] if self.path else []
        return [(self.name, "bold"), *path, (f" …{size}", "muted")]


def logo_cells(spec: LogoSpec) -> list[list[tuple[str, str, str]]]:
    """``spec``'s pixel art as ``(character, colour, background)`` cells: each row draws two pixel rows with half blocks."""
    art = list(spec.art)
    if len(art) % 2:
        art.append("." * len(art[0]))
    colors = {key: wire_style(color) for key, color in spec.colors.items()}
    rows = []
    for upper, lower in zip(art[0::2], art[1::2]):
        row = []
        for a, b in zip(upper, lower):
            top, bottom = colors.get(a), colors.get(b)
            if top is None:
                row.append((glyphs.LOWER_HALF, bottom, "") if bottom is not None else (" ", "", ""))
            else:
                row.append((glyphs.UPPER_HALF, top, bottom or ""))
        rows.append(row)
    return rows
