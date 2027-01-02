"""What the prompt offers to complete: command names, their arguments, and project files after ``@``."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
from typing import Literal

from minimal.core import mentions
from minimal.core.host import Host


@dataclass
class Completion:
    """``items`` replace the text between the character indexes ``start`` and ``end``.

    ``kind`` is ``"command"`` (with a description of each in ``notes``), ``"mention"`` (files), ``"args"`` (from the
    command's ``complete``) or ``"none"``. ``ghost`` is the rest of the first command name that fits.
    """

    kind: Literal["command", "mention", "args", "none"] = "none"
    items: list[str] = field(default_factory=list)
    notes: list[str] = field(default_factory=list)
    start: int = 0
    end: int = 0
    ghost: str = ""


def _word(text: str, cursor: int) -> tuple[int, int]:
    """Where the word around ``cursor`` starts and ends."""
    start = end = cursor
    while start > 0 and not text[start - 1].isspace():
        start -= 1
    while end < len(text) and not text[end].isspace():
        end += 1
    return start, end


def complete(host: Host, text: str, cursor: int, report: Callable[[str, Exception], None]) -> Completion:
    """What completes ``text`` at ``cursor``. A command's ``complete`` that fails is passed to ``report(name, error)``."""
    start, end = _word(text, cursor)
    if start < cursor and text[start] == "@":
        found = mentions.match_files(text[start + 1 : cursor], mentions.project_files(host.status().cwd))
        if not found or found == [text[start + 1 : end]]:
            return Completion()
        return Completion("mention", found, [], start + 1, end)
    if not text.startswith("/") or "\n" in text or cursor != len(text):
        return Completion()
    name, space, args = text[1:].partition(" ")
    if space:
        try:
            found = host.complete_args(text)
        except Exception as e:
            report(name, e)
            return Completion()
        if not found or found == [args]:
            return Completion()
        return Completion("args", found, [], len(name) + 2, len(text))
    names = host.complete(text)
    if not names or names == [text]:
        return Completion()
    commands = host.commands()
    notes = [commands[line[1:]].description if line[1:] in commands else "" for line in names]
    ghost = next((line[len(text) :] for line in names if line != text), "")
    return Completion("command", names, notes, 0, len(text), ghost)
